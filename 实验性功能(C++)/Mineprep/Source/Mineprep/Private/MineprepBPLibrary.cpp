// Copyright Epic Games, Inc. All Rights Reserved.

#include "MineprepBPLibrary.h"
#include "Mineprep.h"
#include "MineprepSubsystem.h"
#include "Components/InstancedStaticMeshComponent.h"
#include "Engine/Texture2D.h"
#include "Engine/Texture2DDynamic.h"
#include "Engine/TextureRenderTarget2D.h"
#include "GenerateMips.h"
#include "ImageCoreUtils.h"
#include "Rendering/Texture2DResource.h"
#include "TextureResource.h"
#include "Engine/GameViewportClient.h"
#include "LevelEditorViewport.h"
#include "MoviePipeline.h"
#include "MoviePipelineBase.h"
#include "MoviePipelineExecutor.h"
#include "MoviePipelineQueueEngineSubsystem.h"
#include "MoviePipelineQueueSubsystem.h"
#include "Engine/BlendableInterface.h"
#include "PostProcess/PostProcessMaterialInputs.h"
#include "RenderingThread.h"
#include "RenderGraphUtils.h"
#include "RHIUtilities.h"
#include "ScreenPass.h"
#include "SceneViewExtension.h"
#include "Slate/SceneViewport.h"
#include "Slate/SlateViewportProvider.h"
#include "UnrealClient.h"
#include "Widgets/SViewport.h"
#include "Framework/Application/SlateApplication.h"
#include "Rendering/SlateRenderer.h"
#include "Internationalization/Text.h"
#include "Internationalization/TextLocalizationManager.h"
#include "Internationalization/TextNamespaceUtil.h"
#include "Internationalization/TextPackageNamespaceUtil.h"
#include "Engine/UserDefinedEnum.h"
#include "Components/Widget.h"
#include "ImageUtils.h"
#include "Slate/WidgetRenderer.h"
#include "Layout/WidgetPath.h"
#include "Containers/Ticker.h"
#include "Misc/Paths.h"
#include "Misc/CoreDelegates.h"
#include "Templates/Atomic.h"
#include "HAL/FileManager.h"
#include "Widgets/SToolTip.h"
#include "Misc/PackageName.h"
#include "UObject/Package.h"
#include "UObject/UObjectHash.h"
#include "Engine/SkeletalMesh.h"
#include "PhysicsEngine/PhysicsAsset.h"
#include "PhysicsEngine/SkeletalBodySetup.h"
#include "PhysicsEngine/PhysicsConstraintTemplate.h"
#include "PhysicsEngine/ConstraintInstance.h"
#include "PhysicsEngine/BoxElem.h"
#include "PhysicsEngine/BodyInstance.h"
#if WITH_EDITOR
#include "AssetRegistry/AssetRegistryModule.h"
#include "MeshUtilitiesCommon.h"
#include "MeshUtilitiesEngine.h"
#include "Rendering/SkeletalMeshRenderData.h"
#include "Rendering/SkinWeightVertexBuffer.h"
#include "Animation/Skeleton.h"
#include "ThumbnailRendering/ThumbnailManager.h"
#include "ThumbnailRendering/SkeletalMeshThumbnailRenderer.h"
#include "ThumbnailRendering/SkeletonThumbnailRenderer.h"
#include "UObject/GarbageCollection.h"
#include "MovieSceneScriptingChannel.h"
#include "Channels/MovieSceneFloatChannel.h"
#include "Channels/MovieSceneDoubleChannel.h"
#endif

bool Umineprep::SyncKeyTickResolution(const TArray<UMovieSceneScriptingKey*>& Keys)
{
#if WITH_EDITOR
    if (!IsInGameThread() || !GEditor)
    {
        UE_LOG(LogTemp, Warning, TEXT("SyncKeyTickResolution requires the editor GameThread."));
        return false;
    }
    TSet<UMovieSceneSection*> Sections;
    for (UMovieSceneScriptingKey* Key : Keys)
    {
        UMovieSceneSection* Section = Key ? Key->OwningSection.Get() : nullptr;
        if (!Section || !Section->GetTypedOuter<UMovieScene>())
        {
            UE_LOG(LogTemp, Warning, TEXT("SyncKeyTickResolution: key has no owning MovieScene section."));
            return false;
        }
        Sections.Add(Section);
    }
    for (UMovieSceneSection* Section : Sections)
    {
        const FFrameRate Rate = Section->GetTypedOuter<UMovieScene>()->GetTickResolution();
        bool bModified = false;
        auto Sync = [&](auto Channels)
        {
            for (auto* Channel : Channels)
            {
                if (Channel->GetTickResolution() != Rate)
                {
                    if (!bModified) { Section->Modify(); bModified = true; }
                    Channel->SetTickResolution(Rate);
                }
            }
        };
        Sync(Section->GetChannelProxy().GetChannels<FMovieSceneFloatChannel>());
        Sync(Section->GetChannelProxy().GetChannels<FMovieSceneDoubleChannel>());
    }
    return true;
#else
    return false;
#endif
}

bool Umineprep::ClearSkeletalThumbnailCache()
{
#if WITH_EDITOR
    if (!IsInGameThread() || !GEditor || GEditor->PlayWorld || GEditor->bIsSimulatingInEditor)
    {
        UE_LOG(LogTemp, Warning, TEXT("ClearSkeletalThumbnailCache requires the editor GameThread outside PIE/SIE."));
        return false;
    }
    if (IsGarbageCollecting() || UE::IsSavingPackage())
    {
        UE_LOG(LogTemp, Warning, TEXT("ClearSkeletalThumbnailCache cannot run during GC or package saving."));
        return false;
    }

    UThumbnailManager& Manager = UThumbnailManager::Get();
    // The registry is protected; inspect its reflected array without modifying it.
    const FArrayProperty* RegistryProperty = FindFProperty<FArrayProperty>(Manager.GetClass(), TEXT("RenderableThumbnailTypes"));
    const FStructProperty* EntryProperty = RegistryProperty ? CastField<FStructProperty>(RegistryProperty->Inner) : nullptr;
    if (!EntryProperty || EntryProperty->Struct->GetFName() != TEXT("ThumbnailRenderingInfo"))
    {
        UE_LOG(LogTemp, Warning, TEXT("ClearSkeletalThumbnailCache: unsupported thumbnail registry layout."));
        return false;
    }
    const TArray<FThumbnailRenderingInfo>& Entries = *RegistryProperty->ContainerPtrToValuePtr<TArray<FThumbnailRenderingInfo>>(&Manager);
    TArray<TPair<UClass*, UClass*>> RenderersToReset;
    TArray<UThumbnailRenderer*> OldRenderers;
    for (const FThumbnailRenderingInfo& Info : Entries)
    {
        UClass* AssetClass = Info.ClassNeedingThumbnail.Get();
        UClass* DefaultRenderer = AssetClass == USkeletalMesh::StaticClass() ? USkeletalMeshThumbnailRenderer::StaticClass()
            : AssetClass == USkeleton::StaticClass() ? USkeletonThumbnailRenderer::StaticClass() : nullptr;
        if (!DefaultRenderer || !Info.Renderer)
        {
            continue;
        }
        if (Info.Renderer->GetClass() != DefaultRenderer)
        {
            UE_LOG(LogTemp, Warning, TEXT("ClearSkeletalThumbnailCache: preserving custom renderer %s for %s."),
                *Info.Renderer->GetClass()->GetName(), *AssetClass->GetName());
            continue;
        }
        RenderersToReset.Emplace(AssetClass, DefaultRenderer);
        OldRenderers.Add(Info.Renderer.Get());
    }

    if (!RenderersToReset.IsEmpty())
    {
        FlushRenderingCommands();
        for (const auto& Entry : RenderersToReset)
        {
            Manager.UnregisterCustomRenderer(Entry.Key);
        }
        // Renderers created during engine startup can be rooted independently
        // of the registry. Unroot only the default instances just unregistered.
        for (UThumbnailRenderer* Renderer : OldRenderers)
        {
            if (Renderer->IsRooted())
            {
                Renderer->RemoveFromRoot();
            }
        }
        // First destroy the renderers (which release FPreviewScene references),
        // then collect the worlds that were still referenced during the first GC.
        CollectGarbage(GARBAGE_COLLECTION_KEEPFLAGS, true);
        CollectGarbage(GARBAGE_COLLECTION_KEEPFLAGS, true);
        FlushRenderingCommands();
        for (const auto& Entry : RenderersToReset)
        {
            Manager.RegisterCustomRenderer(Entry.Key, Entry.Value);
        }
    }
    UE_LOG(LogTemp, Display, TEXT("ClearSkeletalThumbnailCache: reset %d default thumbnail renderer(s)."), RenderersToReset.Num());
    return true;
#else
    UE_LOG(LogTemp, Warning, TEXT("ClearSkeletalThumbnailCache is only available in Editor builds."));
    return false;
#endif
}

bool Umineprep::SetISMCustomData(UInstancedStaticMeshComponent* Component, const TArray<float>& Values, int32 NumFloats)
{
    if (!IsInGameThread() || !IsValid(Component) || NumFloats <= 0
        || int64(Component->GetInstanceCount()) * NumFloats != Values.Num())
    {
        return false;
    }
    for (float Value : Values)
    {
        if (!FMath::IsFinite(Value))
        {
            return false;
        }
    }
    Component->Modify();
    Component->SetNumCustomDataFloats(NumFloats);
    return Values.IsEmpty() || Component->SetCustomData(0, Component->GetInstanceCount() - 1, MakeArrayView(Values), true);
}

struct FMineprepCaptureSource
{
    FViewport* Viewport = nullptr;
    FTextureRenderTargetResource* RenderTargetResource = nullptr;
    FIntPoint Size = FIntPoint::ZeroValue;
};

class FMineprepPostProcessStageCaptureExtension : public FSceneViewExtensionBase
{
public:
    FMineprepPostProcessStageCaptureExtension(
        const FAutoRegister& AutoRegister,
        FViewport* InTargetViewport,
        UWorld* InTargetWorld,
        EMineprepPostProcessStage InStage,
        FTextureRHIRef InTargetTexture,
        FIntPoint InTargetSize,
        bool bInMatchAnyViewport = false)
        : FSceneViewExtensionBase(AutoRegister)
        , TargetViewport(InTargetViewport)
        , TargetWorld(InTargetWorld)
        , CaptureStage(InStage)
        , CapturePass(MineprepToSceneViewPass(InStage))
        , TargetTexture(MoveTemp(InTargetTexture))
        , TargetSize(InTargetSize)
        , bMatchAnyViewport(bInMatchAnyViewport)
    {
    }

    bool WasCaptured() const
    {
        return bCaptured.Load();
    }

    virtual void SubscribeToPostProcessingPass(EPostProcessingPass Pass, const FSceneView& View, FAfterPassCallbackDelegateArray& InOutPassCallbacks, bool bIsPassEnabled) override
    {
        const bool bPassMatches = Pass == CapturePass
            || (CaptureStage == EMineprepPostProcessStage::SceneColorBeforeBloom && Pass == EPostProcessingPass::Tonemap);

        if (!bIsPassEnabled || bCaptured.Load() || !bPassMatches || !TargetTexture.IsValid())
        {
            return;
        }

        InOutPassCallbacks.Add(FAfterPassCallbackDelegate::CreateRaw(this, &FMineprepPostProcessStageCaptureExtension::CapturePass_RenderThread));
    }

protected:
    virtual bool IsActiveThisFrame_Internal(const FSceneViewExtensionContext& Context) const override
    {
        const bool bViewportMatches = bMatchAnyViewport || Context.Viewport == TargetViewport;

        return !bCaptured.Load()
            && bViewportMatches
            && (!TargetWorld.IsValid() || Context.GetWorld() == TargetWorld.Get());
    }

private:
    static EBlendableLocation MineprepToBlendableLocation(EMineprepPostProcessStage Stage)
    {
        switch (Stage)
        {
        case EMineprepPostProcessStage::SceneColorBeforeDOF:
            return BL_SceneColorBeforeDOF;
        case EMineprepPostProcessStage::SceneColorAfterDOF:
            return BL_SceneColorAfterDOF;
        case EMineprepPostProcessStage::TranslucencyAfterDOF:
            return BL_TranslucencyAfterDOF;
        case EMineprepPostProcessStage::SSRInput:
            return BL_SSRInput;
        case EMineprepPostProcessStage::SceneColorBeforeBloom:
            return BL_SceneColorBeforeBloom;
        case EMineprepPostProcessStage::ReplacingTonemapper:
            return BL_ReplacingTonemapper;
        case EMineprepPostProcessStage::SceneColorAfterTonemapping:
        default:
            return BL_SceneColorAfterTonemapping;
        }
    }

    static EPostProcessingPass MineprepToSceneViewPass(EMineprepPostProcessStage Stage)
    {
        switch (Stage)
        {
        case EMineprepPostProcessStage::SceneColorBeforeDOF:
            return EPostProcessingPass::BeforeDOF;
        case EMineprepPostProcessStage::SceneColorAfterDOF:
            return EPostProcessingPass::AfterDOF;
        case EMineprepPostProcessStage::TranslucencyAfterDOF:
            return EPostProcessingPass::TranslucencyAfterDOF;
        case EMineprepPostProcessStage::SSRInput:
            return EPostProcessingPass::SSRInput;
        case EMineprepPostProcessStage::SceneColorBeforeBloom:
            return EPostProcessingPass::MotionBlur;
        case EMineprepPostProcessStage::ReplacingTonemapper:
            return EPostProcessingPass::Tonemap;
        case EMineprepPostProcessStage::SceneColorAfterTonemapping:
        default:
            return EPostProcessingPass::Tonemap;
        }
    }

    static FScreenPassTextureSlice GetCaptureSlice(const EMineprepPostProcessStage Stage, const FPostProcessMaterialInputs& Inputs)
    {
        FScreenPassTextureSlice CaptureSlice = Inputs.GetSceneColorOutput(MineprepToBlendableLocation(Stage));

        if (!CaptureSlice.IsValid()
            && (Stage == EMineprepPostProcessStage::SceneColorBeforeBloom || Stage == EMineprepPostProcessStage::ReplacingTonemapper))
        {
            CaptureSlice = Inputs.GetInput(EPostProcessMaterialInput::SceneColor);
        }

        return CaptureSlice;
    }

    static FScreenPassTextureSlice GetPassthroughSlice(const EMineprepPostProcessStage Stage, const FPostProcessMaterialInputs& Inputs, const FScreenPassTextureSlice& CaptureSlice)
    {
        if (Stage == EMineprepPostProcessStage::SceneColorBeforeBloom || Stage == EMineprepPostProcessStage::ReplacingTonemapper)
        {
            return Inputs.GetSceneColorOutput(BL_SceneColorAfterTonemapping);
        }

        return CaptureSlice;
    }

    FScreenPassTexture CapturePass_RenderThread(FRDGBuilder& GraphBuilder, const FSceneView& View, const FPostProcessMaterialInputs& Inputs)
    {
        const FScreenPassTextureSlice CaptureSlice = GetCaptureSlice(CaptureStage, Inputs);
        const FScreenPassTextureSlice PassthroughSlice = GetPassthroughSlice(CaptureStage, Inputs, CaptureSlice);

        auto ReturnSlice = [&](const FScreenPassTextureSlice& Slice) -> FScreenPassTexture
        {
            if (Slice.IsValid())
            {
                if (Inputs.OverrideOutput.IsValid())
                {
                    AddDrawTexturePass(GraphBuilder, View, Slice, Inputs.OverrideOutput);
                    return Inputs.OverrideOutput;
                }

                return FScreenPassTexture::CopyFromSlice(GraphBuilder, Slice);
            }

            return Inputs.ReturnUntouchedSceneColorForPostProcessing(GraphBuilder);
        };

        if (!CaptureSlice.IsValid())
        {
            return ReturnSlice(PassthroughSlice);
        }

        FRDGTextureRef TargetTextureRDG = RegisterExternalTexture(GraphBuilder, TargetTexture, TEXT("MineprepPostProcessStageCaptureTarget"));
        if (TargetTextureRDG)
        {
            AddDrawTexturePass(
                GraphBuilder,
                FScreenPassViewInfo(View.GetFeatureLevel()),
                CaptureSlice,
                FScreenPassRenderTarget(TargetTextureRDG, FIntRect(FIntPoint::ZeroValue, TargetSize), ERenderTargetLoadAction::ENoAction));

            bCaptured.Store(true);
        }

        return ReturnSlice(PassthroughSlice);
    }

    FViewport* TargetViewport = nullptr;
    TWeakObjectPtr<UWorld> TargetWorld;
    EMineprepPostProcessStage CaptureStage = EMineprepPostProcessStage::SceneColorBeforeDOF;
    EPostProcessingPass CapturePass = EPostProcessingPass::BeforeDOF;
    FTextureRHIRef TargetTexture;
    FIntPoint TargetSize = FIntPoint::ZeroValue;
    TAtomic<bool> bCaptured = false;
    bool bMatchAnyViewport = false;
};

static TArray<TSharedPtr<FMineprepPostProcessStageCaptureExtension, ESPMode::ThreadSafe>> GMineprepPendingPostProcessCaptures;

static void MineprepPrunePendingPostProcessCaptures()
{
    for (int32 Index = GMineprepPendingPostProcessCaptures.Num() - 1; Index >= 0; --Index)
    {
        const TSharedPtr<FMineprepPostProcessStageCaptureExtension, ESPMode::ThreadSafe>& PendingCapture = GMineprepPendingPostProcessCaptures[Index];
        if (!PendingCapture.IsValid() || PendingCapture->WasCaptured())
        {
            GMineprepPendingPostProcessCaptures.RemoveAtSwap(Index);
        }
    }
}

static FTextureRHIRef MineprepResolveViewportSourceTexture(FViewport* Viewport);

static FSceneViewport* MineprepAsSceneViewport(FViewport* Viewport)
{
    return Viewport ? Viewport->AsSceneViewport() : nullptr;
}

static bool MineprepIsSimulateViewport(FViewport* Viewport)
{
    if (!GEditor || !GEditor->bIsSimulatingInEditor || !Viewport)
    {
        return false;
    }

    for (FLevelEditorViewportClient* LevelViewportClient : GEditor->GetLevelViewportClients())
    {
        if (LevelViewportClient && LevelViewportClient->Viewport == Viewport && LevelViewportClient->IsSimulateInEditorViewport())
        {
            return true;
        }
    }

    return false;
}

static bool MineprepIsViewportInActiveWindow(FViewport* Viewport, const TSharedPtr<SWindow>& ActiveWindow)
{
    FSceneViewport* SceneViewport = MineprepAsSceneViewport(Viewport);
    if (!SceneViewport)
    {
        return false;
    }

    if (ActiveWindow.IsValid())
    {
        if (TSharedPtr<SWindow> ViewportWindow = SceneViewport->FindWindow())
        {
            if (ViewportWindow == ActiveWindow)
            {
                return true;
            }
        }
    }

    return SceneViewport->IsForegroundWindow();
}

static FViewport* MineprepResolveViewportForCapture()
{
    const TSharedPtr<SWindow> ActiveWindow = FSlateApplication::IsInitialized()
        ? FSlateApplication::Get().GetActiveTopLevelWindow()
        : nullptr;

    if (GEditor && GEditor->bIsSimulatingInEditor)
    {
        FViewport* ActiveViewport = GEditor->GetActiveViewport();
        if (MineprepIsSimulateViewport(ActiveViewport))
        {
            return ActiveViewport;
        }

        for (FLevelEditorViewportClient* LevelViewportClient : GEditor->GetLevelViewportClients())
        {
            if (LevelViewportClient && LevelViewportClient->Viewport && LevelViewportClient->IsSimulateInEditorViewport())
            {
                if (!ActiveWindow.IsValid() || MineprepIsViewportInActiveWindow(LevelViewportClient->Viewport, ActiveWindow))
                {
                    return LevelViewportClient->Viewport;
                }
            }
        }
    }

    if (GEditor)
    {
        if (FViewport* PIEViewport = GEditor->GetPIEViewport())
        {
            if (!ActiveWindow.IsValid() || MineprepIsViewportInActiveWindow(PIEViewport, ActiveWindow))
            {
                return PIEViewport;
            }
        }
    }

    if (GEngine && GEngine->GameViewport)
    {
        if (FSceneViewport* GameViewport = GEngine->GameViewport->GetGameViewport())
        {
            if (MineprepIsViewportInActiveWindow(GameViewport, ActiveWindow))
            {
                return GameViewport;
            }
        }
    }

    if (GEditor)
    {
        if (FViewport* ActiveViewport = GEditor->GetActiveViewport())
        {
            if (!ActiveWindow.IsValid() || MineprepIsViewportInActiveWindow(ActiveViewport, ActiveWindow))
            {
                return ActiveViewport;
            }
        }
    }

    if (GEngine && GEngine->GameViewport)
    {
        if (FSceneViewport* GameViewport = GEngine->GameViewport->GetGameViewport())
        {
            return GameViewport;
        }
    }

    if (GEditor)
    {
        if (FViewport* ActiveViewport = GEditor->GetActiveViewport())
        {
            return ActiveViewport;
        }

        for (FLevelEditorViewportClient* LevelViewportClient : GEditor->GetLevelViewportClients())
        {
            if (LevelViewportClient && LevelViewportClient->AllowsCinematicControl() && LevelViewportClient->Viewport)
            {
                return LevelViewportClient->Viewport;
            }
        }
    }

    return nullptr;
}

static bool MineprepResolveViewportCaptureSize(FViewport*& OutViewport, FIntPoint& OutSize)
{
    OutViewport = MineprepResolveViewportForCapture();
    if (!OutViewport)
    {
        return false;
    }

    OutSize = OutViewport->GetRenderTargetTextureSizeXY();
    if (OutSize.X <= 0 || OutSize.Y <= 0)
    {
        OutSize = OutViewport->GetSizeXY();
    }

    return OutSize.X > 0 && OutSize.Y > 0;
}

static UMoviePipelineBase* MineprepGetActiveMoviePipelineFromExecutor(UMoviePipelineExecutorBase* Executor)
{
    if (!Executor)
    {
        return nullptr;
    }

    const FObjectPropertyBase* ActiveMoviePipelineProperty = FindFProperty<FObjectPropertyBase>(Executor->GetClass(), TEXT("ActiveMoviePipeline"));
    if (!ActiveMoviePipelineProperty)
    {
        return nullptr;
    }

    return Cast<UMoviePipelineBase>(ActiveMoviePipelineProperty->GetObjectPropertyValue_InContainer(Executor));
}

static UMoviePipelineBase* MineprepGetActiveMoviePipeline()
{
    if (GEditor)
    {
        if (UMoviePipelineQueueSubsystem* QueueSubsystem = GEditor->GetEditorSubsystem<UMoviePipelineQueueSubsystem>())
        {
            if (UMoviePipelineBase* Pipeline = MineprepGetActiveMoviePipelineFromExecutor(QueueSubsystem->GetActiveExecutor()))
            {
                return Pipeline;
            }
        }
    }

    if (GEngine)
    {
        if (UMoviePipelineQueueEngineSubsystem* QueueSubsystem = GEngine->GetEngineSubsystem<UMoviePipelineQueueEngineSubsystem>())
        {
            if (UMoviePipelineBase* Pipeline = MineprepGetActiveMoviePipelineFromExecutor(QueueSubsystem->GetActiveExecutor()))
            {
                return Pipeline;
            }
        }
    }

    return nullptr;
}

static bool MineprepResolveCaptureSource(FMineprepCaptureSource& OutSource)
{
    if (UMoviePipeline* MoviePipeline = Cast<UMoviePipeline>(MineprepGetActiveMoviePipeline()))
    {
        if (UTextureRenderTarget2D* PreviewRenderTarget = Cast<UTextureRenderTarget2D>(MoviePipeline->GetPreviewTexture()))
        {
            if (FTextureRenderTargetResource* PreviewRenderTargetResource = PreviewRenderTarget->GameThread_GetRenderTargetResource())
            {
                OutSource.RenderTargetResource = PreviewRenderTargetResource;
                OutSource.Size = FIntPoint(PreviewRenderTarget->SizeX, PreviewRenderTarget->SizeY);
                if (OutSource.Size.X > 0 && OutSource.Size.Y > 0)
                {
                    return true;
                }
            }
        }
    }

    FViewport* ActiveViewport = MineprepResolveViewportForCapture();
    if (!ActiveViewport)
    {
        return false;
    }

    FIntPoint CaptureSize = ActiveViewport->GetRenderTargetTextureSizeXY();
    if (CaptureSize.X <= 0 || CaptureSize.Y <= 0)
    {
        CaptureSize = ActiveViewport->GetSizeXY();
    }

    if (CaptureSize.X <= 0 || CaptureSize.Y <= 0)
    {
        return false;
    }

    OutSource.Viewport = ActiveViewport;
    OutSource.Size = CaptureSize;
    return true;
}

static FTextureRHIRef MineprepResolveViewportSourceTexture(FViewport* Viewport)
{
    if (!Viewport)
    {
        return nullptr;
    }

    if (FSceneViewport* SceneViewport = MineprepAsSceneViewport(Viewport))
    {
        if (TSharedPtr<SViewport> ViewportWidget = SceneViewport->GetViewportWidget().Pin())
        {
            if (!ViewportWidget->ShouldRenderDirectly())
            {
                return SceneViewport->GetRenderTargetTexture();
            }

            if (TSharedPtr<SWindow> Window = SceneViewport->FindWindow())
            {
                if (FSlateRenderer* SlateRenderer = FSlateApplication::Get().GetRenderer())
                {
                    if (ISlateViewportProvider* ViewportProvider = SlateRenderer->GetViewportProvider(*Window))
                    {
                        if (FRHITexture* BackBuffer = ViewportProvider->GetBackBufferResource())
                        {
                            return BackBuffer;
                        }
                    }
                    else if (FRHIViewport* ViewportRHI = static_cast<FRHIViewport*>(SlateRenderer->GetViewportResource(*Window)))
                    {
                        FTextureRHIRef BackBuffer = RHIGetViewportBackBuffer(ViewportRHI);
                        if (BackBuffer.IsValid())
                        {
                            return BackBuffer;
                        }
                    }
                }
            }
        }
    }

    return Viewport->GetRenderTargetTexture();
}




//////////////////////////////////////////////////////////////// Mineprep函数库


Umineprep::Umineprep(const FObjectInitializer& ObjectInitializer)
: Super(ObjectInitializer)
{

}


TArray<FText> Umineprep::RegisterPolyglotTexts(const TArray<FPolyglotTextData>& TextData)
{
    FTextLocalizationManager::Get().RegisterPolyglotTextData(MakeArrayView(TextData));

    TArray<FText> Texts;
    Texts.SetNum(TextData.Num());
    for (int32 Index = 0; Index < TextData.Num(); ++Index)
    {
        const FPolyglotTextData& Data = TextData[Index];
        if (Data.IsValid())
        {
            // GetText() 会再次逐项注册；直接查已注册文本，保留其本地化历史。
            FText::FindTextInLiveTable_Advanced(
                Data.GetNamespace(), Data.GetKey(), Texts[Index], &Data.GetNativeString());
        }
    }
    return Texts;
}

float Umineprep::SetEditorUIScale(float Scale)
{
    if (FSlateApplication::IsInitialized())
    {
        if (Scale < 0) return FSlateApplication::Get().GetApplicationScale();
        FSlateApplication::Get().SetApplicationScale(Scale);
    }
    return Scale;
}

bool Umineprep::DrawViewportToRenderTarget(UTextureRenderTarget2D* RenderTarget, bool bAutoResize, bool bBlockUntilReady)
{
    if (!RenderTarget || (!GEditor && !GEngine))
    {
        return false;
    }

    FMineprepCaptureSource CaptureSource;
    if (!MineprepResolveCaptureSource(CaptureSource))
    {
        return false;
    }

    const bool bShouldForceDraw = CaptureSource.Viewport && bBlockUntilReady;
    if (bShouldForceDraw)
    {
        CaptureSource.Viewport->Draw(false);
        FlushRenderingCommands();
    }

    const bool bNeedsResize = RenderTarget->SizeX != CaptureSource.Size.X || RenderTarget->SizeY != CaptureSource.Size.Y;
    if (bNeedsResize && !bAutoResize)
    {
        return false;
    }

    if (bNeedsResize && bAutoResize)
    {
        RenderTarget->ResizeTarget(CaptureSource.Size.X, CaptureSource.Size.Y);
    }

    FTextureRenderTargetResource* RenderTargetResource = RenderTarget->GameThread_GetRenderTargetResource();
    if (!RenderTargetResource || !RenderTargetResource->GetRenderTargetTexture())
    {
        return false;
    }

    FTextureRHIRef TargetTexture = RenderTargetResource->GetRenderTargetTexture();
    const FIntPoint SourceSize = CaptureSource.Size;
    const FIntPoint TargetSize(RenderTarget->SizeX, RenderTarget->SizeY);
    if (SourceSize.X <= 0 || SourceSize.Y <= 0 || TargetSize.X <= 0 || TargetSize.Y <= 0)
    {
        return false;
    }

    ENQUEUE_RENDER_COMMAND(MineprepDrawViewportToRenderTarget)(
        [CaptureSource, TargetTexture, SourceSize, TargetSize](FRHICommandListImmediate& RHICmdList)
        {
            FTextureRHIRef SourceTexture = CaptureSource.RenderTargetResource
                ? CaptureSource.RenderTargetResource->GetRenderTargetTexture()
                : MineprepResolveViewportSourceTexture(CaptureSource.Viewport);

            if (!SourceTexture.IsValid() || !TargetTexture.IsValid())
            {
                return;
            }

            FRDGBuilder GraphBuilder(RHICmdList);
            FRDGTextureRef SourceRDG = RegisterExternalTexture(GraphBuilder, SourceTexture, TEXT("MineprepViewportCaptureSource"));
            FRDGTextureRef TargetRDG = RegisterExternalTexture(GraphBuilder, TargetTexture, TEXT("MineprepViewportCaptureTarget"));
            if (!SourceRDG || !TargetRDG)
            {
                return;
            }

            AddDrawTexturePass(
                GraphBuilder,
                FScreenPassViewInfo(GMaxRHIFeatureLevel),
                FScreenPassTexture(SourceRDG, FIntRect(FIntPoint::ZeroValue, SourceSize)),
                FScreenPassRenderTarget(TargetRDG, FIntRect(FIntPoint::ZeroValue, TargetSize), ERenderTargetLoadAction::ENoAction));

            GraphBuilder.Execute();
        });

    if (bBlockUntilReady)
    {
        FlushRenderingCommands();
    }

    return true;
}

bool Umineprep::DrawPostProcessStageToRenderTarget(UTextureRenderTarget2D* RenderTarget, EMineprepPostProcessStage Stage, bool bAutoResize, bool bBlockUntilReady)
{
    if (!RenderTarget || (!GEditor && !GEngine))
    {
        return false;
    }

    FViewport* CaptureViewport = nullptr;
    FIntPoint CaptureSize = FIntPoint::ZeroValue;
    UWorld* CaptureWorld = nullptr;
    bool bMatchAnyViewport = false;

    if (UMoviePipelineBase* ActiveMoviePipeline = MineprepGetActiveMoviePipeline())
    {
        CaptureWorld = ActiveMoviePipeline->GetWorld();
        bMatchAnyViewport = CaptureWorld != nullptr;

        if (UMoviePipeline* MoviePipeline = Cast<UMoviePipeline>(ActiveMoviePipeline))
        {
            if (UTextureRenderTarget2D* PreviewRenderTarget = Cast<UTextureRenderTarget2D>(MoviePipeline->GetPreviewTexture()))
            {
                CaptureSize = FIntPoint(PreviewRenderTarget->SizeX, PreviewRenderTarget->SizeY);
            }
        }

        if ((CaptureSize.X <= 0 || CaptureSize.Y <= 0) && CaptureWorld)
        {
            if (UGameViewportClient* GameViewportClient = CaptureWorld->GetGameViewport())
            {
                CaptureViewport = GameViewportClient->Viewport;
                if (CaptureViewport)
                {
                    CaptureSize = CaptureViewport->GetRenderTargetTextureSizeXY();
                    if (CaptureSize.X <= 0 || CaptureSize.Y <= 0)
                    {
                        CaptureSize = CaptureViewport->GetSizeXY();
                    }
                }
            }
        }
    }
    else
    {
        if (!MineprepResolveViewportCaptureSize(CaptureViewport, CaptureSize))
        {
            return false;
        }

        if (FViewportClient* ViewportClient = CaptureViewport->GetClient())
        {
            CaptureWorld = ViewportClient->GetWorld();
        }
    }

    if ((CaptureSize.X <= 0 || CaptureSize.Y <= 0) && RenderTarget)
    {
        CaptureSize = FIntPoint(RenderTarget->SizeX, RenderTarget->SizeY);
    }

    if (CaptureSize.X <= 0 || CaptureSize.Y <= 0)
    {
        return false;
    }

    const bool bNeedsResize = RenderTarget->SizeX != CaptureSize.X || RenderTarget->SizeY != CaptureSize.Y;
    if (bNeedsResize && bAutoResize)
    {
        RenderTarget->ResizeTarget(CaptureSize.X, CaptureSize.Y);
    }

    FTextureRenderTargetResource* RenderTargetResource = RenderTarget->GameThread_GetRenderTargetResource();
    if (!RenderTargetResource || !RenderTargetResource->GetRenderTargetTexture())
    {
        return false;
    }

    const FIntPoint OutputSize(RenderTarget->SizeX, RenderTarget->SizeY);
    if (OutputSize.X <= 0 || OutputSize.Y <= 0)
    {
        return false;
    }

    MineprepPrunePendingPostProcessCaptures();

    TSharedRef<FMineprepPostProcessStageCaptureExtension, ESPMode::ThreadSafe> CaptureExtension =
        FSceneViewExtensions::NewExtension<FMineprepPostProcessStageCaptureExtension>(
            CaptureViewport,
            CaptureWorld,
            Stage,
            RenderTargetResource->GetRenderTargetTexture(),
            OutputSize,
            bMatchAnyViewport);

    if (CaptureViewport && bBlockUntilReady)
    {
        CaptureViewport->Draw(false);
    }

    if (bBlockUntilReady)
    {
        FlushRenderingCommands();
        MineprepPrunePendingPostProcessCaptures();
        return CaptureExtension->WasCaptured();
    }

    GMineprepPendingPostProcessCaptures.Add(CaptureExtension);
    return true;
}

static FString MineprepResolveWidgetScreenshotPath(const FString& Path)
{
    FString OutPath = Path;
    OutPath.TrimStartAndEndInline();

    if (OutPath.IsEmpty())
    {
        OutPath = FPaths::Combine(FPaths::ProjectSavedDir(), TEXT("Screenshots"), TEXT("WidgetScreenshot.png"));
    }
    else if (FPaths::IsRelative(OutPath))
    {
        OutPath = FPaths::Combine(FPaths::ProjectSavedDir(), TEXT("Screenshots"), OutPath);
    }

    OutPath = FPaths::ConvertRelativePathToFull(OutPath);
    if (FPaths::GetExtension(OutPath).IsEmpty())
    {
        OutPath += TEXT(".png");
    }

    IFileManager::Get().MakeDirectory(*FPaths::GetPath(OutPath), true);
    return OutPath;
}

static bool MineprepSaveColorBufferToPng(const TArray<FColor>& ColorData, int32 SizeX, int32 SizeY, const FString& FullPath)
{
    if (SizeX <= 0 || SizeY <= 0 || ColorData.Num() < SizeX * (int64)SizeY)
    {
        return false;
    }

    const FImageView ImageView(ColorData.GetData(), SizeX, SizeY);
    return FImageUtils::SaveImageByExtension(*FullPath, ImageView);
}

static FString MineprepCaptureSlateWidget(const TSharedRef<SWidget>& SlateWidget, TArray<FColor>& OutColorData, FIntVector& OutSize)
{
    OutColorData.Reset();
    OutSize = FIntVector::ZeroValue;

    if (!FSlateApplication::IsInitialized())
    {
        return TEXT("WidgetScreenshot: Slate is not initialized");
    }

    FSlateApplication& SlateApp = FSlateApplication::Get();

    // TakeScreenshot → GeneratePathToWidgetChecked：FindWidgetWindow 为真仍可能 assert。
    // 只在 Unchecked + Visible 成功时才走屏幕截图，并先按窗口和裁剪祖先求出真实可见区域，
    // 避免控件超出窗口/ScrollBox 时被 SlateRHIRenderer 裁切导致像素数不匹配而退回离屏渲染。
    FWidgetPath VisiblePath;
    if (SlateApp.GeneratePathToWidgetUnchecked(SlateWidget, VisiblePath, EVisibility::Visible))
    {
        TSharedPtr<SWindow> WidgetWindow;
        if (VisiblePath.IsValid())
        {
            WidgetWindow = VisiblePath.GetWindow();
        }
        if (WidgetWindow.IsValid())
        {
            const FArrangedWidget ArrangedWidget = VisiblePath.FindArrangedWidget(SlateWidget).Get(FArrangedWidget::GetNullWidget());
            const FVector2f Position = FVector2f(ArrangedWidget.Geometry.AbsolutePosition);
            const FVector2f Size = ArrangedWidget.Geometry.GetDrawSize();
            const FVector2f WindowPos = WidgetWindow->GetPositionInScreen();
            FVector2f WindowSize = WidgetWindow->GetViewportSize();
            if (WindowSize.X < 1.f || WindowSize.Y < 1.f)
            {
                WindowSize = WidgetWindow->GetSizeInScreen();
            }

            FSlateRect VisibleRect(Position.X, Position.Y, Position.X + Size.X, Position.Y + Size.Y);
            const FSlateRect WindowRect(WindowPos.X, WindowPos.Y, WindowPos.X + WindowSize.X, WindowPos.Y + WindowSize.Y);
            VisibleRect = VisibleRect.IntersectionWith(WindowRect);

            const int32 NumWidgets = VisiblePath.Widgets.Num();
            for (int32 Index = 0; Index < NumWidgets - 1; ++Index)
            {
                const FArrangedWidget& Ancestor = VisiblePath.Widgets[Index];
                if (Ancestor.Widget->GetClipping() != EWidgetClipping::Inherit)
                {
                    VisibleRect = VisibleRect.IntersectionWith(Ancestor.Geometry.GetLayoutBoundingRect());
                }
            }

            if (VisibleRect.IsValid() && !VisibleRect.IsEmpty())
            {
                const float OffsetX = Position.X - WindowPos.X;
                const float OffsetY = Position.Y - WindowPos.Y;
                int32 MinX = FMath::Max(0, FMath::CeilToInt(VisibleRect.Left - Position.X));
                int32 MinY = FMath::Max(0, FMath::CeilToInt(VisibleRect.Top - Position.Y));
                int32 MaxX = FMath::Min(FMath::FloorToInt(Size.X), FMath::FloorToInt(VisibleRect.Right - Position.X));
                int32 MaxY = FMath::Min(FMath::FloorToInt(Size.Y), FMath::FloorToInt(VisibleRect.Bottom - Position.Y));

                const int32 WinW = FMath::FloorToInt(WindowSize.X);
                const int32 WinH = FMath::FloorToInt(WindowSize.Y);
                while (MinX < MaxX && static_cast<int32>(static_cast<float>(MinX) + OffsetX) < 0)
                {
                    ++MinX;
                }
                while (MinY < MaxY && static_cast<int32>(static_cast<float>(MinY) + OffsetY) < 0)
                {
                    ++MinY;
                }
                while (MaxX > MinX && static_cast<int32>(static_cast<float>(MaxX) + OffsetX) > WinW)
                {
                    --MaxX;
                }
                while (MaxY > MinY && static_cast<int32>(static_cast<float>(MaxY) + OffsetY) > WinH)
                {
                    --MaxY;
                }

                const FIntRect ClippedArea(MinX, MinY, MaxX, MaxY);
                if (ClippedArea.Width() > 0 && ClippedArea.Height() > 0 &&
                    SlateApp.TakeScreenshot(SlateWidget, ClippedArea, OutColorData, OutSize))
                {
                    return FString();
                }
            }
        }
        else if (SlateApp.TakeScreenshot(SlateWidget, OutColorData, OutSize))
        {
            return FString();
        }
    }

    FVector2f DrawSize = SlateWidget->GetTickSpaceGeometry().GetLocalSize();
    if (DrawSize.X < 1.f || DrawSize.Y < 1.f)
    {
        DrawSize = SlateWidget->GetDesiredSize();
    }
    if (DrawSize.X < 1.f || DrawSize.Y < 1.f)
    {
        DrawSize = FVector2f(800.f, 600.f);
    }

    const FVector2D DrawSizeD(DrawSize);
    // Slate 输出线性颜色，由 sRGB RT 硬件执行单次 sRGB 编码；读取时关闭 LinearToGamma，避免二次 Gamma 发灰。
    FWidgetRenderer WidgetRenderer(/* bUseGammaCorrection */ false);
    WidgetRenderer.SetIsPrepassNeeded(true);

    UTextureRenderTarget2D* RenderTarget = FWidgetRenderer::CreateTargetFor(DrawSizeD, TF_Bilinear, /* bUseGammaCorrection */ true);
    if (!RenderTarget)
    {
        return TEXT("WidgetScreenshot: widget is not in the visible Slate tree, and offscreen RT create failed");
    }

    WidgetRenderer.DrawWidget(RenderTarget, SlateWidget, DrawSizeD, 0.f);
    FlushRenderingCommands();

    FTextureRenderTargetResource* Resource = RenderTarget->GameThread_GetRenderTargetResource();
    FReadSurfaceDataFlags ReadFlags(RCM_UNorm);
    ReadFlags.SetLinearToGamma(false);
    const bool bReadOk = Resource && Resource->ReadPixels(OutColorData, ReadFlags);
    OutSize = FIntVector(RenderTarget->SizeX, RenderTarget->SizeY, 0);
    RenderTarget->MarkAsGarbage();

    if (bReadOk && OutSize.X > 0 && OutSize.Y > 0 && OutColorData.Num() >= OutSize.X * (int64)OutSize.Y)
    {
        return FString();
    }

    FWidgetPath AnyPath;
    const bool bInAnyTree = SlateApp.GeneratePathToWidgetUnchecked(SlateWidget, AnyPath, EVisibility::All);
    return bInAnyTree
        ? TEXT("WidgetScreenshot: widget is in the Slate tree but not Visible; offscreen draw failed")
        : TEXT("WidgetScreenshot: widget is not in the Slate tree (closed tab / stale cache); offscreen draw failed");
}

FString Umineprep::WidgetScreenshot(UWidget* Widget, const FString& Path, float Delay)
{
    TSharedPtr<SWidget> SlateWidget;
    if (Widget)
    {
        SlateWidget = Widget->TakeWidget();
    }
    else if (FSlateApplication::IsInitialized())
    {
        SlateWidget = FSlateApplication::Get().GetActiveTopLevelWindow();
    }

    if (!SlateWidget.IsValid())
    {
        const FString Error = TEXT("WidgetScreenshot: no widget or window to capture");
        UE_LOG(LogTemp, Warning, TEXT("%s"), *Error);
        return Error;
    }

    TArray<FColor> ColorData;
    FIntVector Size = FIntVector::ZeroValue;
    const FString CaptureError = MineprepCaptureSlateWidget(SlateWidget.ToSharedRef(), ColorData, Size);
    if (!CaptureError.IsEmpty())
    {
        UE_LOG(LogTemp, Warning, TEXT("%s"), *CaptureError);
        return CaptureError;
    }

    const FString FullPath = MineprepResolveWidgetScreenshotPath(Path);
    if (!MineprepSaveColorBufferToPng(ColorData, Size.X, Size.Y, FullPath))
    {
        const FString Error = FString::Printf(TEXT("WidgetScreenshot: failed to save %s"), *FullPath);
        UE_LOG(LogTemp, Warning, TEXT("%s"), *Error);
        return Error;
    }

    UE_LOG(LogTemp, Display, TEXT("WidgetScreenshot: saved %s (%dx%d)"), *FullPath, Size.X, Size.Y);
    if (Delay > 0.f && FMath::IsFinite(Delay))
    {
        TWeakPtr<SWidget> WeakWidget = SlateWidget;
        FTSTicker::GetCoreTicker().AddTicker(
            FTickerDelegate::CreateLambda([WeakWidget, FullPath](float)
            {
                const TSharedPtr<SWidget> Target = WeakWidget.Pin();
                FWidgetPath VisiblePath;
                if (!Target.IsValid() || !FSlateApplication::IsInitialized() ||
                    !FSlateApplication::Get().GeneratePathToWidgetUnchecked(
                        Target.ToSharedRef(), VisiblePath, EVisibility::Visible))
                {
                    UE_LOG(LogTemp, Warning,
                        TEXT("WidgetScreenshot: delayed capture skipped; widget is no longer visible"));
                    return false;
                }

                TArray<FColor> Pixels;
                FIntVector DelayedSize = FIntVector::ZeroValue;
                const FString Error = MineprepCaptureSlateWidget(
                    Target.ToSharedRef(), Pixels, DelayedSize);
                if (!Error.IsEmpty())
                {
                    UE_LOG(LogTemp, Warning, TEXT("%s"), *Error);
                }
                else if (!MineprepSaveColorBufferToPng(Pixels, DelayedSize.X, DelayedSize.Y, FullPath))
                {
                    UE_LOG(LogTemp, Warning, TEXT("WidgetScreenshot: delayed save failed: %s"), *FullPath);
                }
                else
                {
                    UE_LOG(LogTemp, Display, TEXT("WidgetScreenshot: refreshed %s (%dx%d)"),
                        *FullPath, DelayedSize.X, DelayedSize.Y);
                }
                return false;
            }), Delay);
    }
    return FullPath;
}

void Umineprep::SetTickRunOnAnyThread(UObject* Object, bool bRunOnAnyThread)
{
    if (!Object) return;

    if (AActor* Actor = Cast<AActor>(Object))
    {
        Actor->PrimaryActorTick.bRunOnAnyThread = bRunOnAnyThread;
    }
    else if (UActorComponent* Component = Cast<UActorComponent>(Object))
    {
        Component->PrimaryComponentTick.bRunOnAnyThread = bRunOnAnyThread;
    }
    return;
}

void Umineprep::GetWidgetTextUnderMouse(FString& OutWidgetText, FString& OutTooltipText)
{
    OutWidgetText.Empty();
    OutTooltipText.Empty();

    FString TooltipText;
    FString WidgetText;

    // 辅助 Lambda：打印 FText 的本地化信息
    auto PrintTextLocalizationInfo = [](const FText& Text, const FString& SourceDescription)
    {
        if (Text.IsEmpty()) return;
        
        // 获取本地化信息
        TOptional<FString> Namespace = FTextInspector::GetNamespace(Text);
        TOptional<FString> Key = FTextInspector::GetKey(Text);
        const FString* SourceString = FTextInspector::GetSourceString(Text);
        
        FString DisplayText = Text.ToString();
        FString NamespaceStr = Namespace.IsSet() ? Namespace.GetValue() : TEXT("");
        FString KeyStr = Key.IsSet() ? Key.GetValue() : TEXT("");
        FString SourceStr = SourceString ? *SourceString : TEXT("");
        
        // 检查是否是本地化文本
        bool bIsLocalized = Namespace.IsSet() && Key.IsSet();
        
        UE_LOG(LogTemp, Display, TEXT("========== 本地化文本信息 [%s] =========="), *SourceDescription);
        UE_LOG(LogTemp, Display, TEXT("  显示文本：%s"), *DisplayText);
        UE_LOG(LogTemp, Display, TEXT("  是否本地化：%s"), bIsLocalized ? TEXT("是") : TEXT("否"));
        UE_LOG(LogTemp, Display, TEXT("  Namespace：%s"), *NamespaceStr);
        UE_LOG(LogTemp, Display, TEXT("  Key：%s"), *KeyStr);
        UE_LOG(LogTemp, Display, TEXT("  SourceString：%s"), *SourceStr);
        UE_LOG(LogTemp, Display, TEXT("==========================================="));
    };

    if (FSlateApplication::IsInitialized())
    {
        TSharedPtr<SWindow> ActiveWindow = FSlateApplication::Get().GetActiveTopLevelWindow();
        FVector2D MousePos = FSlateApplication::Get().GetCursorPos();

        if (ActiveWindow.IsValid())
        {
            FWidgetPath WidgetPath = FSlateApplication::Get().LocateWindowUnderMouse(
                MousePos, 
                FSlateApplication::Get().GetInteractiveTopLevelWindows(),
                /*bIgnoreEnabledStatus=*/true);

            if (WidgetPath.IsValid())
            {
                for (int32 i = WidgetPath.Widgets.Num() - 1; i >= 0; --i)
                {
                    const FArrangedWidget& ArrangedWidget = WidgetPath.Widgets[i];
                    TSharedRef<SWidget> Widget = ArrangedWidget.Widget;

                    // 先尝试获取当前控件的tooltip
                    TSharedPtr<IToolTip> ToolTip = Widget->GetToolTip();
                    if (ToolTip.IsValid() && !ToolTip->IsEmpty())
                    {
                        // UE 5.7 的 MakeToolTip 直接返回 SToolTip。UE 5.8 改为 SDeferredToolTipText：
                        // 它实现 IToolTip，但不是 SToolTip。对 IToolTip 做 StaticCastSharedPtr<SToolTip>
                        // 会按 SToolTip 第二基类的偏移改指针，GetTextTooltip() 因此读到 0x270 并闪退。
                        // 先通过接口物化真正的控件，确认类型是 SToolTip 后再转换。
                        const TSharedRef<SWidget> TipWidget = ToolTip->AsWidget();
                        if (TipWidget->GetType() == FName(TEXT("SToolTip")))
                        {
                            const TSharedRef<SToolTip> SlateToolTip = StaticCastSharedRef<SToolTip>(TipWidget);
                            FText TooltipFText = SlateToolTip->GetTextTooltip();
                            TooltipText = TooltipFText.ToString();
                            // 打印 Tooltip 的本地化信息
                            PrintTextLocalizationInfo(TooltipFText, TEXT("Tooltip"));
                            // 当tooltip为"None"时，当作空字符串
                            if (TooltipText.Equals(TEXT("None")))
                            {
                                TooltipText.Empty();
                            }
                        }
                    }

                    // 检查控件类型并获取文本
                    FString WidgetType = Widget->GetType().ToString();
                    if (WidgetType.Contains(TEXT("SGraphPin")))
                    {
                        // GraphPin的tooltip通常包含了完整的类型信息,所以这里我们优先使用它
                        if (!TooltipText.IsEmpty())
                        {
                            WidgetText = TooltipText;
                            TooltipText.Empty(); // 避免重复显示
                        }
                    }
                    else if (WidgetType.Contains(TEXT("STextBlock")))
                    {
                        if (TSharedPtr<STextBlock> TextBlock = StaticCastSharedRef<STextBlock>(Widget))
                        {
                            FText TextFText = TextBlock->GetText();
                            WidgetText = TextFText.ToString();
                            // 打印 TextBlock 的本地化信息
                            PrintTextLocalizationInfo(TextFText, TEXT("STextBlock"));
                            // 找到文本也不要立即返回,继续向上查找父控件的tooltip
                        }
                    }
                    else if (WidgetType.Contains(TEXT("SButton")))
                    {
                        TSharedPtr<SButton> Button = StaticCastSharedRef<SButton>(Widget);
                        if (TSharedPtr<SWidget> ButtonContent = Button->GetContent())
                        {
                            FString ContentType = ButtonContent->GetType().ToString();
                            if (ContentType.Contains(TEXT("SHorizontalBox")))
                            {
                                if (TSharedPtr<SHorizontalBox> HBox = StaticCastSharedRef<SHorizontalBox>(ButtonContent.ToSharedRef()))
                                {
                                    if (FChildren* Children = HBox->GetChildren())
                                    {
                                        for (int32 ChildIndex = 0; ChildIndex < Children->Num(); ++ChildIndex)
                                        {
                                            TSharedRef<SWidget> Child = Children->GetChildAt(ChildIndex);
                                            FString ChildType = Child->GetType().ToString();
                                            if (ChildType.Contains(TEXT("STextBlock")))
                                            {
                                                if (TSharedPtr<STextBlock> TextBlock = StaticCastSharedRef<STextBlock>(Child))
                                                {
                                                    FText TextFText = TextBlock->GetText();
                                                    FString TextBlockText = TextFText.ToString();
                                                    if (!TextBlockText.IsEmpty())
                                                    {
                                                        WidgetText = TextBlockText;
                                                        // 打印按钮内部 TextBlock 的本地化信息
                                                        PrintTextLocalizationInfo(TextFText, TEXT("Button内部STextBlock"));
                                                        break;  // 跳出内部循环,继续向上查找父控件的tooltip
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                            else if (ContentType.Contains(TEXT("STextBlock")))
                            {
                                if (TSharedPtr<STextBlock> TextBlock = StaticCastSharedRef<STextBlock>(ButtonContent.ToSharedRef()))
                                {
                                    FText TextFText = TextBlock->GetText();
                                    WidgetText = TextFText.ToString();
                                    // 打印按钮内部 TextBlock 的本地化信息
                                    PrintTextLocalizationInfo(TextFText, TEXT("Button内部STextBlock"));
                                }
                            }
                        }
                    }

                    // 如果已经找到了text和tooltip，就可以提前返回了
                    if (!WidgetText.IsEmpty() && !TooltipText.IsEmpty())
                    {
                        OutWidgetText = WidgetText;
                        OutTooltipText = TooltipText;
                        return;
                    }
                }

                // 遍历完整个路径后，输出结果
                OutWidgetText = WidgetText;
                OutTooltipText = TooltipText;
            }
        }
    }
}

// 辅助 Lambda：尝试对一个 STextBlock 执行本地化设置，返回是否成功设置
static int32 LocTextBlock(TSharedPtr<STextBlock> TextBlock, const FString& NewText)
{
    if (!TextBlock.IsValid()) return 0;

    if (!NewText.IsEmpty())
    {
        // 直接设置指定文本
        UE_LOG(LogTemp, Display, TEXT("LocWidgetTextUnderMouse: 直接设置 '%s' -> '%s'"), *TextBlock->GetText().ToString(), *NewText);
        TextBlock->SetText(FText::FromString(NewText));
        return 1;
    }

    // NewText 为空：获取当前显示文本，在本地化表中查找
    FString DisplayName = TextBlock->GetText().ToString();
    if (DisplayName.IsEmpty()) return 0;

    FText LocalizedName;
    bool bFound = FText::FindTextInLiveTable_Advanced(
        FTextKey(TEXT("UObjectDisplayNames")),
        FTextKey(*DisplayName),
        LocalizedName,
        &DisplayName);

    if (bFound)
    {
        UE_LOG(LogTemp, Display, TEXT("LocWidgetTextUnderMouse: 本地化成功 '%s' -> '%s'"), *DisplayName, *LocalizedName.ToString());
        TextBlock->SetText(LocalizedName);
        return 1;
    }
    else
    {
        UE_LOG(LogTemp, Warning, TEXT("LocWidgetTextUnderMouse: 未在本地化表中找到 Key='%s'"), *DisplayName);
        return 0;
    }
}

int32 Umineprep::LocWidgetTextUnderMouse(const FString& NewText)
{
    int32 SetCount = 0;
    if (!FSlateApplication::IsInitialized()) return SetCount;

    FVector2D MousePos = FSlateApplication::Get().GetCursorPos();
    FWidgetPath WidgetPath = FSlateApplication::Get().LocateWindowUnderMouse(
        MousePos,
        FSlateApplication::Get().GetInteractiveTopLevelWindows(),
        /*bIgnoreEnabledStatus=*/true);

    if (!WidgetPath.IsValid()) return SetCount;

    for (int32 i = WidgetPath.Widgets.Num() - 1; i >= 0; --i)
    {
        TSharedRef<SWidget> Widget = WidgetPath.Widgets[i].Widget;
        FString WidgetType = Widget->GetType().ToString();

        if (WidgetType.Contains(TEXT("STextBlock")))
        {
            SetCount += LocTextBlock(StaticCastSharedRef<STextBlock>(Widget), NewText);
            break;
        }
        else if (WidgetType.Contains(TEXT("SButton")))
        {
            TSharedPtr<SButton> Button = StaticCastSharedRef<SButton>(Widget);
            if (TSharedPtr<SWidget> Content = Button->GetContent())
            {
                FString ContentType = Content->GetType().ToString();
                if (ContentType.Contains(TEXT("STextBlock")))
                {
                    SetCount += LocTextBlock(StaticCastSharedRef<STextBlock>(Content.ToSharedRef()), NewText);
                    break;
                }
                else if (ContentType.Contains(TEXT("SHorizontalBox")))
                {
                    TSharedPtr<SHorizontalBox> HBox = StaticCastSharedRef<SHorizontalBox>(Content.ToSharedRef());
                    if (FChildren* Children = HBox->GetChildren())
                    {
                        for (int32 j = 0; j < Children->Num(); ++j)
                        {
                            TSharedRef<SWidget> Child = Children->GetChildAt(j);
                            if (Child->GetType().ToString().Contains(TEXT("STextBlock")))
                            {
                                SetCount += LocTextBlock(StaticCastSharedRef<STextBlock>(Child), NewText);
                                break;
                            }
                        }
                    }
                    if (SetCount > 0) break;
                }
            }
        }
    }

    if (SetCount == 0)
    {
        UE_LOG(LogTemp, Warning, TEXT("LocWidgetTextUnderMouse: 鼠标下未找到可设置的文本控件"));
    }
    return SetCount;
}

FComponentMaterialInfo Umineprep::GetMaterialInfo(UMovieSceneComponentMaterialTrack* Track)
{
	if (!Track)
	{
		FFrame::KismetExecutionMessage(TEXT("Cannot call GetMaterialInfo on a null track"), ELogVerbosity::Error);
		return FComponentMaterialInfo();
	}

	return Track->GetMaterialInfo();
}

bool Umineprep::CleanMaterial(UMaterial* Material)
{
	if (!Material)
	{
		return false;
	}

	// 确保MaterialGraph被创建
	if (!Material->MaterialGraph)
	{
		Material->MaterialGraph = CastChecked<UMaterialGraph>(FBlueprintEditorUtils::CreateNewGraph(Material, NAME_None, UMaterialGraph::StaticClass(), UMaterialGraphSchema::StaticClass()));
		Material->MaterialGraph->Material = Material;
	}

	// 在获取未使用节点前先完全重建图表
	Material->MaterialGraph->RebuildGraph();
	
	// 强制更新材质连接关系
	Material->MaterialGraph->LinkMaterialExpressionsFromGraph();

	// 获取所有未使用的节点
	TArray<UEdGraphNode*> UnusedNodes;
	Material->MaterialGraph->GetUnusedExpressions(UnusedNodes);

	if (UnusedNodes.Num() > 0)
	{
		// 创建事务
		const FScopedTransaction Transaction(NSLOCTEXT("Mineprep", "MineprepCleanMaterial", "Clean Unused Material Expressions"));
		
		Material->Modify();
		Material->MaterialGraph->Modify();

		int32 NodesDeleted = 0;
		
		// 删除所有未使用的节点
		for (int32 Index = 0; Index < UnusedNodes.Num(); ++Index)
		{
			if (UMaterialGraphNode* GraphNode = Cast<UMaterialGraphNode>(UnusedNodes[Index]))
			{
				UMaterialExpression* MaterialExpression = GraphNode->MaterialExpression;
				if (!MaterialExpression)
				{
					continue;
				}

				// 删除节点前先断开所有连接
				GraphNode->BreakAllNodeLinks();

				// 删除节点
				FBlueprintEditorUtils::RemoveNode(nullptr, GraphNode, true);

				MaterialExpression->Modify();
				Material->GetExpressionCollection().RemoveExpression(MaterialExpression);
				Material->RemoveExpressionParameter(MaterialExpression);
				MaterialExpression->MarkAsGarbage();
				NodesDeleted++;
			}
		}

		// 重新刷新图表确保所有更改都生效
		Material->MaterialGraph->RebuildGraph();
		Material->MaterialGraph->LinkMaterialExpressionsFromGraph();

		// 标记材质为脏
		Material->MarkPackageDirty();

		// 如果需要,还可以强制刷新材质
		Material->PreEditChange(nullptr);
		Material->PostEditChange();
		
		return NodesDeleted > 0;
	}

	return false;
}

bool Umineprep::SetProjectSetting(const FString& SettingName, const FString& Value)
{
    // 获取Settings模块
    ISettingsModule* SettingsModule = FModuleManager::GetModulePtr<ISettingsModule>("Settings");
    if (!SettingsModule)
    {
        return false;
    }

    // 遍历所有容器
    TArray<FName> ContainerNames;
    SettingsModule->GetContainerNames(ContainerNames);

    for (const FName& ContainerName : ContainerNames)
    {
        TSharedPtr<ISettingsContainer> Container = SettingsModule->GetContainer(ContainerName);
        if (!Container.IsValid())
        {
            continue;
        }

        // 遍历所有类别
        TArray<TSharedPtr<ISettingsCategory>> Categories;
        Container->GetCategories(Categories);

        for (const TSharedPtr<ISettingsCategory>& Category : Categories)
        {
            // 遍历所有分段
            TArray<TSharedPtr<ISettingsSection>> Sections;
            Category->GetSections(Sections);

            for (const TSharedPtr<ISettingsSection>& Section : Sections)
            {
                if (UObject* SectionObj = Section->GetSettingsObject().Get())
                {
                    // 遍历设置对象的所有属性
                    for (TFieldIterator<FProperty> PropIt(SectionObj->GetClass()); PropIt; ++PropIt)
                    {
                        FProperty* Property = *PropIt;
                        if (Property->HasAnyPropertyFlags(CPF_Config) && Property->GetName() == SettingName)
                        {
                            // 创建事务
                            const FScopedTransaction Transaction(NSLOCTEXT("Mineprep", "SetProjectSetting", "Set Project Setting"));
                            
                            // 修改对象
                            SectionObj->Modify();
                            
                            // 设置属性值
                            void* ValuePtr = Property->ContainerPtrToValuePtr<void>(SectionObj);
                            Property->ImportText_Direct(*Value, ValuePtr, SectionObj, 0 );

                            // 通知更改
                            FPropertyChangedEvent ChangeEvent(Property);
                            SectionObj->PostEditChangeProperty(ChangeEvent);
                            
                            // 保存配置到相应的 ini 文件
                            const FString& ConfigFileName = SectionObj->GetDefaultConfigFilename();
                            SectionObj->TryUpdateDefaultConfigFile(ConfigFileName,true);
                            
                            // 调用 SaveConfig() 来确保更改被立即写入
                            SectionObj->SaveConfig();
                            
                            return true;
                        }
                    }
                }
            }
        }
    }
    return false;
}

FString Umineprep::GetProjectSetting(const FString& SettingName)
{
    // 获取Settings模块
    ISettingsModule* SettingsModule = FModuleManager::GetModulePtr<ISettingsModule>("Settings");
    if (!SettingsModule)
    {
        return FString();
    }

    // 遍历所有容器
    TArray<FName> ContainerNames;
    SettingsModule->GetContainerNames(ContainerNames);

    for (const FName& ContainerName : ContainerNames)
    {
        TSharedPtr<ISettingsContainer> Container = SettingsModule->GetContainer(ContainerName);
        if (!Container.IsValid())
        {
            continue;
        }

        // 遍历所有类别
        TArray<TSharedPtr<ISettingsCategory>> Categories;
        Container->GetCategories(Categories);

        for (const TSharedPtr<ISettingsCategory>& Category : Categories)
        {
            //UE_LOG(LogTemp, Display, TEXT("Category Name: %s"), *Category->GetName().ToString());
            // 遍历所有分段
            TArray<TSharedPtr<ISettingsSection>> Sections;
            Category->GetSections(Sections);

            for (const TSharedPtr<ISettingsSection>& Section : Sections)
            {
                //UE_LOG(LogTemp, Display, TEXT("Section Name: %s"), *Section->GetName().ToString());
                if (UObject* SectionObj = Section->GetSettingsObject().Get())
                {
                    // 遍历设置对象的所有属性
                    for (TFieldIterator<FProperty> PropIt(SectionObj->GetClass()); PropIt; ++PropIt)
                    {
                        FProperty* Property = *PropIt;
                        if (Property->HasAnyPropertyFlags(CPF_Config) && Property->GetName() == SettingName)
                        {
                            FString OutString;
                            const void* PropertyValue = Property->ContainerPtrToValuePtr<void>(SectionObj);
                            
                            // 将属性值转换为字符串
                            Property->ExportTextItem_Direct(OutString, PropertyValue, PropertyValue, SectionObj, PPF_None);
                            
                            return OutString;
                        }
                    }
                }
            }
        }
    }
    return FString();
}

void Umineprep::OpenProjectSetting(const FName& ContainerName, const FName& CategoryName, const FName& SectionName)
{
    FModuleManager::LoadModuleChecked<ISettingsModule>("Settings").ShowViewer(ContainerName, CategoryName, SectionName);
}


bool Umineprep::ExposeStructVariables(UUserDefinedStruct* Structure) 
{
    if (!Structure) return false;

    Structure->Modify();
    bool bModified = false;
    for (TFieldIterator<FProperty> PropIt(Structure); PropIt; ++PropIt)
    {
        FProperty* Property = *PropIt;
        // 添加CPF_Interp标志
        Property->SetPropertyFlags(CPF_Interp);
        UE_LOG(LogTemp, Display, TEXT("Property Name: %s"), *PropIt->GetName());
        bModified = true;
    }

    if (bModified)
    {
        Structure->MarkPackageDirty();
    }
    return bModified;
}

namespace
{
	void GetUserEnumLocEntry(const UUserDefinedEnum* UserEnum, int32 Index, FString& OutKey, FString& OutSource)
	{
		OutSource = UserEnum->GetDisplayNameTextByIndex(Index).ToString();
		if (OutSource.IsEmpty())
		{
			OutSource = UserEnum->GetNameStringByIndex(Index);
		}
		const FString KeyName = OutSource.Replace(TEXT(" "), TEXT(""));
		OutKey = FString::Printf(TEXT("%s.%s"), *UserEnum->GetName(), *KeyName);
	}

	void ApplyUserEnumLocKeys(UUserDefinedEnum* UserEnum)
	{
		FString PackageNamespace = TextNamespaceUtil::GetPackageNamespace(UserEnum);
		if (PackageNamespace.IsEmpty())
		{
			PackageNamespace = TextNamespaceUtil::EnsurePackageNamespace(UserEnum);
		}
		const FString FullNamespace = TextNamespaceUtil::BuildFullNamespace(
			TEXT("UObjectDisplayNames"), PackageNamespace, true);

		TArray<TPair<FName, FText>> Pending;
		for (int32 i = 0; i < UserEnum->NumEnums() - 1; ++i)
		{
			FString LocKey;
			FString Source;
			GetUserEnumLocEntry(UserEnum, i, LocKey, Source);

			const FName EnumEntryName(*UserEnum->GetNameStringByIndex(i));
			const FText* Existing = UserEnum->DisplayNameMap.Find(EnumEntryName);
			const FString ExistingNs = Existing ? FTextInspector::GetNamespace(*Existing).Get(FString()) : FString();
			const FString ExistingKey = Existing ? FTextInspector::GetKey(*Existing).Get(FString()) : FString();
			if (Existing && ExistingNs == FullNamespace && ExistingKey == LocKey)
			{
				continue;
			}

			FText NewText = FText::AsLocalizable_Advanced(FullNamespace, LocKey, *Source);
			Pending.Emplace(EnumEntryName, MoveTemp(NewText));
		}

		if (Pending.Num() == 0)
		{
			return;
		}

		const FScopedTransaction Transaction(NSLOCTEXT("Mineprep", "SetEnumKey", "Set Enum Loc Keys"));
		UserEnum->Modify();

		for (TPair<FName, FText>& Pair : Pending)
		{
			UserEnum->DisplayNameMap.Add(Pair.Key, Pair.Value);

			UE_LOG(LogTemp, Display, TEXT("GatherPropertyNames SetEnumKey %s ns='%s' key='%s'"),
				*Pair.Key.ToString(),
				*FTextInspector::GetNamespace(Pair.Value).Get(FString()),
				*FTextInspector::GetKey(Pair.Value).Get(FString()));
		}

		UserEnum->MarkPackageDirty();
		UserEnum->PostEditChange();
	}
}

void Umineprep::GatherPropertyNames(UObject* BlueprintObject, TArray<FString>& OutTypes, TArray<FString>& OutKeys, TArray<FString>& OutSourceStrings, const bool SetEnumKey)
{
    OutTypes.Empty();
    OutKeys.Empty();
    OutSourceStrings.Empty();

    if (!BlueprintObject) return;

    UUserDefinedStruct* UserStruct = Cast<UUserDefinedStruct>(BlueprintObject);
    UBlueprint* Blueprint = Cast<UBlueprint>(BlueprintObject);
    UUserDefinedEnum* UserEnum = Cast<UUserDefinedEnum>(BlueprintObject);

    // 处理用户自定义结构体
    if (UserStruct)
    {
        for (TFieldIterator<FProperty> PropIt(UserStruct); PropIt; ++PropIt)
        {
            FProperty* Property = *PropIt;
            if (Property)
            {
                FString PropertyName = Property->GetName();
                // 处理带序列化数字后缀的变量名
                int32 UnderscoreIndex;
                if (PropertyName.FindChar('_', UnderscoreIndex) && PropertyName.Len() > UnderscoreIndex + 2)
                {
                    // 检查下划线后是否跟着一个数字
                    if (PropertyName.Mid(UnderscoreIndex + 1, 1).IsNumeric())
                    {
                        PropertyName = PropertyName.Left(UnderscoreIndex);
                    }
                }

                // 获取用于Polyglot本地化的Key（Namespace固定为"UObjectDisplayNames"）
                FString LocalizationKey = Property->GetFullGroupName(false);
                OutTypes.Add(TEXT("结构体变量"));
                OutKeys.Add(LocalizationKey);
                OutSourceStrings.Add(PropertyName);
            }
        }
    }
    // 处理用户自定义枚举
    else if (UserEnum)
    {
        if (SetEnumKey)
        {
            ApplyUserEnumLocKeys(UserEnum);
        }
        for (int32 i = 0; i < UserEnum->NumEnums() - 1; ++i)  // NumEnums() - 1 排除隐藏的 _MAX 值
        {
            FString LocalizationKey;
            FString DisplayName;
            GetUserEnumLocEntry(UserEnum, i, LocalizationKey, DisplayName);
            OutTypes.Add(TEXT("枚举值"));
            OutKeys.Add(LocalizationKey);
            OutSourceStrings.Add(DisplayName);
        }
    }
    // 处理材质实例/材质接口
    else if (UMaterialInterface* MatInterface = Cast<UMaterialInterface>(BlueprintObject))
    {
        TArray<FMaterialParameterInfo> ParamInfos;
        TArray<FGuid> ParamGuids;

        // 标量参数
        MatInterface->GetAllScalarParameterInfo(ParamInfos, ParamGuids);
        for (const FMaterialParameterInfo& Info : ParamInfos)
        {
            FString ParamName = Info.Name.ToString();
            OutTypes.Add(TEXT("标量参数"));
            OutKeys.Add(ParamName);
            OutSourceStrings.Add(ParamName);
        }

        // 向量参数
        ParamInfos.Empty(); ParamGuids.Empty();
        MatInterface->GetAllVectorParameterInfo(ParamInfos, ParamGuids);
        for (const FMaterialParameterInfo& Info : ParamInfos)
        {
            FString ParamName = Info.Name.ToString();
            OutTypes.Add(TEXT("向量参数"));
            OutKeys.Add(ParamName);
            OutSourceStrings.Add(ParamName);
        }

        // 纹理参数
        ParamInfos.Empty(); ParamGuids.Empty();
        MatInterface->GetAllTextureParameterInfo(ParamInfos, ParamGuids);
        for (const FMaterialParameterInfo& Info : ParamInfos)
        {
            FString ParamName = Info.Name.ToString();
            OutTypes.Add(TEXT("纹理参数"));
            OutKeys.Add(ParamName);
            OutSourceStrings.Add(ParamName);
        }
    }
    // 处理粒子系统
    else if (UNiagaraSystem* NiagaraSystem = Cast<UNiagaraSystem>(BlueprintObject))
    {
        TArray<FNiagaraVariable> UserParams;
        NiagaraSystem->GetExposedParameters().GetUserParameters(UserParams);
        for (const FNiagaraVariable& Param : UserParams)
        {
            FString ParamName = Param.GetName().ToString();
            OutTypes.Add(TEXT("粒子参数"));
            OutKeys.Add(ParamName);
            OutSourceStrings.Add(ParamName);
        }
    }
    // 处理蓝图资产
    else if (Blueprint)
    {
        // 获取生成的类，用于获取实际的FProperty
        UBlueprintGeneratedClass* GeneratedClass = Cast<UBlueprintGeneratedClass>(Blueprint->GeneratedClass);

        for (FBPVariableDescription& VarDesc : Blueprint->NewVariables)
        {
            if (VarDesc.PropertyFlags & CPF_DisableEditOnInstance) continue; // 检查变量是否公开

            FString LocalizationKey;
            // 尝试从生成的类中获取对应的FProperty以获取准确的Key
            if (GeneratedClass)
            {
                FProperty* Property = GeneratedClass->FindPropertyByName(VarDesc.VarName);
                if (Property)
                {
                    LocalizationKey = Property->GetFullGroupName(false);
                }
            }

            if (LocalizationKey.IsEmpty())
            {
                // 如果无法获取，使用蓝图路径作为备用Key
                LocalizationKey = FString::Printf(TEXT("%s_C.%s"), *Blueprint->GetPathName(), *VarDesc.VarName.ToString());
            }

            OutTypes.Add(TEXT("蓝图变量"));
            OutKeys.Add(LocalizationKey);
            // 使用引擎API将变量名转换为显示名称（分割单词、首字母大写）
            FString DisplayString = FName::NameToDisplayString(VarDesc.VarName.ToString(), false);
            OutSourceStrings.Add(DisplayString);
        }

        for (UEdGraph* FunctionGraph : Blueprint->FunctionGraphs)
        {
            if (!FunctionGraph) continue;

            FString FunctionName = FunctionGraph->GetName();
            UK2Node_FunctionEntry* EntryNode = nullptr;
            for (UEdGraphNode* Node : FunctionGraph->Nodes)
            {
                EntryNode = Cast<UK2Node_FunctionEntry>(Node);
                if (EntryNode) break;
            }

            if (EntryNode)
            {
                if (!EntryNode->MetaData.bCallInEditor) continue; // 检查函数是否可在编辑器中调用
            }
            else continue; // 如果没有入口节点，跳过此函数

            // 函数的Key通常是 "ClassName.FunctionName"
            FString LocalizationKey;
            if (GeneratedClass)
            {
                UFunction* Function = GeneratedClass->FindFunctionByName(FName(*FunctionName));
                if (Function)
                {
                    LocalizationKey = Function->GetFullGroupName(false);
                }
            }

            if (LocalizationKey.IsEmpty())
            {
                LocalizationKey = FString::Printf(TEXT("%s_C.%s"), *Blueprint->GetPathName(), *FunctionName);
            }

            OutTypes.Add(TEXT("蓝图函数"));
            OutKeys.Add(LocalizationKey);
            // 使用引擎API将函数名转换为显示名称（分割单词、首字母大写）
            FString DisplayString = FName::NameToDisplayString(FunctionName, false);
            OutSourceStrings.Add(DisplayString);
        }
    }
}



void Umineprep::BindNiagaraParam(UMovieSceneNiagaraParameterTrack* ParameterTrack, FNiagaraVariable Parameter, TArray<uint8> DefaultValueData)
{

    if (ParameterTrack != nullptr)
    {
        UMovieSceneNiagaraVectorParameterTrack *VectorTrack = Cast<UMovieSceneNiagaraVectorParameterTrack>(ParameterTrack);
        if (VectorTrack != nullptr)
        {
            VectorTrack->SetChannelsUsed(DefaultValueData.Num()/sizeof(float));
        }

        ParameterTrack->SetParameter(Parameter);
        ParameterTrack->SetDisplayName(FText::FromName(Parameter.GetName()));
        UMovieSceneSection* ParameterSection = ParameterTrack->CreateNewSection();
        ParameterTrack->SetSectionChannelDefaults(ParameterSection, DefaultValueData);
        ParameterSection->SetRange(TRange<FFrameNumber>::All());
        ParameterTrack->AddSection(*ParameterSection);
    }
}


void Umineprep::SetGlobalGravity(FVector Gravity)
{
    UWorld* World = GWorld;
    FPhysScene* PhysScene = World->GetPhysicsScene();
    PhysScene->SetUpForFrame(
        &Gravity,
        FApp::GetDeltaTime(),
        UPhysicsSettings::Get()->MinPhysicsDeltaTime,
        UPhysicsSettings::Get()->MaxPhysicsDeltaTime,
        UPhysicsSettings::Get()->MaxSubstepDeltaTime,
        UPhysicsSettings::Get()->MaxSubsteps,
        UPhysicsSettings::Get()->bSubstepping
    );
}


void Umineprep::SwitchEditorMode(FName ModeID)
{
	GLevelEditorModeTools().ActivateMode(ModeID);
}

bool Umineprep::IsEditorModeActive(FName ModeID)
{
    return GLevelEditorModeTools().IsModeActive(ModeID);
}

bool Umineprep::ActivateScriptableTool(UBlueprint* ToolBlueprint)
{
    // 0. 验证蓝图并获取 ToolIdentifier
    if (!ToolBlueprint)
    {
        return false;
    }

    // 获取类的完整路径作为 ToolIdentifier
    UClass* GeneratedClass = ToolBlueprint->GeneratedClass;
    FString ToolIdentifier;
    GeneratedClass->GetClassPathName().ToString(ToolIdentifier);
    UE_LOG(LogTemp, Log, TEXT("ActivateScriptableTool: 蓝图 '%s' -> ToolIdentifier: %s"), *ToolBlueprint->GetName(), *ToolIdentifier);

    // 1. 获取 Level Editor 的模式管理器
    FEditorModeTools& ModeTools = GLevelEditorModeTools();
    const FEditorModeID ScriptableToolsModeID = TEXT("EM_ScriptableToolsEditorMode");

    // 2. 激活 Scriptable Tools 模式
    if (!ModeTools.IsModeActive(ScriptableToolsModeID))
    {
        ModeTools.ActivateMode(ScriptableToolsModeID);
    }

    // 3. 获取 Scriptable 模式实例 (UEdMode*)
    UEdMode* ScriptableMode = ModeTools.GetActiveScriptableMode(ScriptableToolsModeID);
    if (!ScriptableMode)
    {
        UE_LOG(LogTemp, Warning, TEXT("ActivateScriptableTool: 无法获取 ScriptableToolsEditorMode 实例"));
        return false;
    }

    // 4. 获取 ToolManager
    UInteractiveToolManager* ToolManager = ScriptableMode->GetToolManager();
    if (!ToolManager)
    {
        UE_LOG(LogTemp, Warning, TEXT("ActivateScriptableTool: 无法获取 ToolManager"));
        return false;
    }

    // 5. 检查是否可以激活工具
    if (!ToolManager->CanActivateTool(EToolSide::Mouse, ToolIdentifier))
    {
        UE_LOG(LogTemp, Warning, TEXT("ActivateScriptableTool: 无法激活工具 '%s'，请确保该蓝图继承自 EditorScriptableTool 并已在 Scriptable Tools 模式中注册"), *ToolIdentifier);
        return false;
    }

    // 6. 选择并激活工具
    if (!ToolManager->SelectActiveToolType(EToolSide::Mouse, ToolIdentifier))
    {
        UE_LOG(LogTemp, Warning, TEXT("ActivateScriptableTool: SelectActiveToolType 失败，ToolIdentifier: %s"), *ToolIdentifier);
        return false;
    }

    bool bActivated = ToolManager->ActivateTool(EToolSide::Mouse);
    if (!bActivated)
    {
        UE_LOG(LogTemp, Warning, TEXT("ActivateScriptableTool: ActivateTool 失败，ToolIdentifier: %s"), *ToolIdentifier);
        return false;
    }

    return true;
}

void Umineprep::ShowEditorNotification(
    const FString& Message,
    const FString& SubText,
    EEditorNotificationState State,
    float Duration,
    bool bUseThrobber)
{
    FNotificationInfo Info(FText::FromString(Message));

    // 次级说明文字
    if (!SubText.IsEmpty())
    {
        Info.SubText = FText::FromString(SubText);
    }

    // 自动消失时间（<=0 则保持直到手动关闭）
    Info.ExpireDuration = Duration > 0.0f ? Duration : 0.0f;
    Info.bFireAndForget = Duration > 0.0f;

    // 是否显示旋转加载动画（仅 Pending 时有意义）
    Info.bUseThrobber = bUseThrobber;

    // 淡出动画时长
    Info.FadeOutDuration = 0.5f;
    Info.FadeInDuration  = 0.2f;

    // 允许点击关闭
    Info.bUseSuccessFailIcons = (State == EEditorNotificationState::Success || State == EEditorNotificationState::Fail);

    TSharedPtr<SNotificationItem> NotificationItem =
        FSlateNotificationManager::Get().AddNotification(Info);

    if (NotificationItem.IsValid())
    {
        SNotificationItem::ECompletionState CompletionState;
        switch (State)
        {
            case EEditorNotificationState::Pending:
                CompletionState = SNotificationItem::CS_Pending;
                break;
            case EEditorNotificationState::Success:
                CompletionState = SNotificationItem::CS_Success;
                break;
            case EEditorNotificationState::Fail:
                CompletionState = SNotificationItem::CS_Fail;
                break;
            default:
                CompletionState = SNotificationItem::CS_None;
                break;
        }
        NotificationItem->SetCompletionState(CompletionState);
    }
}

bool Umineprep::FinishBuildTexture(UTexture* Texture)
{
#if WITH_EDITOR
    if (!Texture)
    {
        return false;
    }

    auto NeedsRebuild = [](UTexture* InTexture)
    {
        if (InTexture->IsDefaultTexture())
        {
            return true;
        }
        if (UTexture2D* Texture2D = Cast<UTexture2D>(InTexture))
        {
            const FTexturePlatformData* PlatformData = Texture2D->GetPlatformData();
            return PlatformData == nullptr || (PlatformData->Mips.Num() == 0 && PlatformData->VTData == nullptr);
        }
        return false;
    };

    Texture->BlockOnAnyAsyncBuild();
    if (NeedsRebuild(Texture))
    {
        const UTexture::EUpdateResourceFlags Flags = static_cast<UTexture::EUpdateResourceFlags>(
            static_cast<uint32>(UTexture::EUpdateResourceFlags::ForceRebuild) |
            static_cast<uint32>(UTexture::EUpdateResourceFlags::Synchronous));
        Texture->UpdateResourceWithParams(Flags);
        Texture->BlockOnAnyAsyncBuild();
    }
    return !NeedsRebuild(Texture);
#else
    return false;
#endif
}

namespace
{
    void MineprepCopyPixelRows(
        uint8* Dst,
        const uint8* Src,
        int32 Width,
        int32 Height,
        int32 BytesPerPixel,
        int64 SrcPitch,
        bool bSwapRB,
        EPixelFormat Format)
    {
        const int64 DstPitch = static_cast<int64>(Width) * BytesPerPixel;
        const bool bSwapU8 = bSwapRB && BytesPerPixel == 4 && (Format == PF_B8G8R8A8 || Format == PF_R8G8B8A8);
        const bool bSwapF16 = bSwapRB && BytesPerPixel == 8 && Format == PF_FloatRGBA;
        const bool bSwapF32 = bSwapRB && BytesPerPixel == 16 && Format == PF_A32B32G32R32F;

        if (!bSwapU8 && !bSwapF16 && !bSwapF32)
        {
            if (SrcPitch == DstPitch)
            {
                FMemory::Memcpy(Dst, Src, static_cast<SIZE_T>(DstPitch * Height));
                return;
            }
            for (int32 Y = 0; Y < Height; ++Y)
            {
                FMemory::Memcpy(
                    Dst + static_cast<int64>(Y) * DstPitch,
                    Src + static_cast<int64>(Y) * SrcPitch,
                    static_cast<SIZE_T>(DstPitch));
            }
            return;
        }

        for (int32 Y = 0; Y < Height; ++Y)
        {
            const uint8* SrcRow = Src + static_cast<int64>(Y) * SrcPitch;
            uint8* DstRow = Dst + static_cast<int64>(Y) * DstPitch;
            if (bSwapU8)
            {
                for (int32 X = 0; X < Width; ++X)
                {
                    const int64 Off = static_cast<int64>(X) * 4;
                    DstRow[Off + 0] = SrcRow[Off + 2];
                    DstRow[Off + 1] = SrcRow[Off + 1];
                    DstRow[Off + 2] = SrcRow[Off + 0];
                    DstRow[Off + 3] = SrcRow[Off + 3];
                }
            }
            else if (bSwapF16)
            {
                const uint16* Src16 = reinterpret_cast<const uint16*>(SrcRow);
                uint16* Dst16 = reinterpret_cast<uint16*>(DstRow);
                for (int32 X = 0; X < Width; ++X)
                {
                    const int64 Off = static_cast<int64>(X) * 4;
                    Dst16[Off + 0] = Src16[Off + 2];
                    Dst16[Off + 1] = Src16[Off + 1];
                    Dst16[Off + 2] = Src16[Off + 0];
                    Dst16[Off + 3] = Src16[Off + 3];
                }
            }
            else
            {
                const float* Src32 = reinterpret_cast<const float*>(SrcRow);
                float* Dst32 = reinterpret_cast<float*>(DstRow);
                for (int32 X = 0; X < Width; ++X)
                {
                    const int64 Off = static_cast<int64>(X) * 4;
                    Dst32[Off + 0] = Src32[Off + 2];
                    Dst32[Off + 1] = Src32[Off + 1];
                    Dst32[Off + 2] = Src32[Off + 0];
                    Dst32[Off + 3] = Src32[Off + 3];
                }
            }
        }
    }

    void MineprepSwapRBInPlace(uint8* Data, int64 PixelCount, ETextureRenderTargetFormat Format)
    {
        if (Format == RTF_RGBA8 || Format == RTF_RGBA8_SRGB)
        {
            for (int64 I = 0; I < PixelCount; ++I)
            {
                uint8* P = Data + I * 4;
                Swap(P[0], P[2]);
            }
        }
        else if (Format == RTF_RGBA16f)
        {
            uint16* P16 = reinterpret_cast<uint16*>(Data);
            for (int64 I = 0; I < PixelCount; ++I)
            {
                Swap(P16[I * 4 + 0], P16[I * 4 + 2]);
            }
        }
        else if (Format == RTF_RGBA32f)
        {
            float* P32 = reinterpret_cast<float*>(Data);
            for (int64 I = 0; I < PixelCount; ++I)
            {
                Swap(P32[I * 4 + 0], P32[I * 4 + 2]);
            }
        }
    }

    enum class EMineprepRHIReadMode : uint8
    {
        Unsupported,
        Color8,
        Float16,
        Linear32,
    };

    EMineprepRHIReadMode MineprepClassifyRHIReadMode(EPixelFormat Format)
    {
        switch (Format)
        {
        case PF_G8:
        case PF_R8G8:
        case PF_B8G8R8A8:
        case PF_R8G8B8A8:
            return EMineprepRHIReadMode::Color8;
        case PF_FloatRGBA:
            return EMineprepRHIReadMode::Float16;
        case PF_R16F:
        case PF_R16F_FILTER:
        case PF_G16R16F:
        case PF_R32_FLOAT:
        case PF_G32R32F:
        case PF_A32B32G32R32F:
        case PF_A2B10G10R10:
        case PF_G16:
        case PF_G16R16:
        case PF_A16B16G16R16:
            return EMineprepRHIReadMode::Linear32;
        default:
            return EMineprepRHIReadMode::Unsupported;
        }
    }

    bool MineprepReadRHISurfaceToImage(
        FRHICommandListImmediate& RHICmdList,
        FRHITexture* RHI,
        EPixelFormat PixelFormat,
        bool bSRGB,
        const FIntRect& Rect,
        FImage& OutImage)
    {
        if (!RHI || Rect.Min.X < 0 || Rect.Min.Y < 0 ||
            Rect.Max.X > static_cast<int32>(RHI->GetSizeX()) ||
            Rect.Max.Y > static_cast<int32>(RHI->GetSizeY()) ||
            Rect.Width() <= 0 || Rect.Height() <= 0)
        {
            return false;
        }

        const EMineprepRHIReadMode Mode = MineprepClassifyRHIReadMode(PixelFormat);
        if (Mode == EMineprepRHIReadMode::Unsupported)
        {
            return false;
        }

        FReadSurfaceDataFlags ReadFlags(RCM_MinMax, CubeFace_MAX);
        const int32 W = Rect.Width();
        const int32 H = Rect.Height();

        if (Mode == EMineprepRHIReadMode::Color8)
        {
            const EGammaSpace Gamma = (bSRGB && (PixelFormat == PF_B8G8R8A8 || PixelFormat == PF_R8G8B8A8))
                ? EGammaSpace::sRGB
                : EGammaSpace::Linear;
            ReadFlags.SetLinearToGamma(Gamma == EGammaSpace::sRGB);
            TArray<FColor> Pixels;
            RHICmdList.ReadSurfaceData(RHI, Rect, Pixels, ReadFlags);
            if (Pixels.Num() != W * H)
            {
                return false;
            }
            OutImage.Init(W, H, 1, ERawImageFormat::BGRA8, Gamma);
            FMemory::Memcpy(OutImage.RawData.GetData(), Pixels.GetData(), static_cast<SIZE_T>(Pixels.Num()) * sizeof(FColor));
            return true;
        }
        if (Mode == EMineprepRHIReadMode::Float16)
        {
            TArray<FFloat16Color> Pixels;
            RHICmdList.ReadSurfaceFloatData(RHI, Rect, Pixels, ReadFlags);
            if (Pixels.Num() != W * H)
            {
                return false;
            }
            OutImage.Init(W, H, 1, ERawImageFormat::RGBA16F, EGammaSpace::Linear);
            FMemory::Memcpy(OutImage.RawData.GetData(), Pixels.GetData(), static_cast<SIZE_T>(Pixels.Num()) * sizeof(FFloat16Color));
            return true;
        }

        TArray<FLinearColor> Pixels;
        RHICmdList.ReadSurfaceData(RHI, Rect, Pixels, ReadFlags);
        if (Pixels.Num() != W * H)
        {
            return false;
        }
        OutImage.Init(W, H, 1, ERawImageFormat::RGBA32F, EGammaSpace::Linear);
        FMemory::Memcpy(OutImage.RawData.GetData(), Pixels.GetData(), static_cast<SIZE_T>(Pixels.Num()) * sizeof(FLinearColor));
        return true;
    }

    bool MineprepWriteImageToRawBuffer(
        const FImage& SrcImage,
        ETextureRenderTargetFormat OutFormat,
        uint8* DstPtr,
        int64 OutByteSize,
        bool bSwapRB)
    {
        if (OutFormat == RTF_RGB10A2 || !DstPtr)
        {
            return false;
        }
        const EPixelFormat DstPF = GetPixelFormatFromRenderTargetFormat(OutFormat);
        const int32 DstBpp = (DstPF != PF_Unknown) ? GPixelFormats[DstPF].BlockBytes : 0;
        const int32 W = SrcImage.SizeX;
        const int32 H = SrcImage.SizeY;
        if (DstBpp <= 0 || W <= 0 || H <= 0)
        {
            return false;
        }
        const int64 PixelCount = static_cast<int64>(W) * H;
        const int64 NeededBytes = PixelCount * DstBpp;
        if (OutByteSize < NeededBytes)
        {
            return false;
        }

        if (OutFormat == RTF_RG8)
        {
            FImage Temp;
            const FImageView View = (SrcImage.Format == ERawImageFormat::BGRA8)
                ? static_cast<FImageView>(SrcImage)
                : ([&]() {
                    Temp.Init(W, H, 1, ERawImageFormat::BGRA8, EGammaSpace::Linear);
                    FImageCore::CopyImage(SrcImage, Temp);
                    return static_cast<FImageView>(Temp);
                }());
            const FColor* SrcColors = reinterpret_cast<const FColor*>(View.RawData);
            for (int64 I = 0; I < PixelCount; ++I)
            {
                DstPtr[I * 2 + 0] = SrcColors[I].R;
                DstPtr[I * 2 + 1] = SrcColors[I].G;
            }
            return true;
        }
        if (OutFormat == RTF_RG16f)
        {
            FImage Temp;
            const FImageView View = (SrcImage.Format == ERawImageFormat::RGBA16F)
                ? static_cast<FImageView>(SrcImage)
                : ([&]() {
                    Temp.Init(W, H, 1, ERawImageFormat::RGBA16F, EGammaSpace::Linear);
                    FImageCore::CopyImage(SrcImage, Temp);
                    return static_cast<FImageView>(Temp);
                }());
            const uint16* Src16 = reinterpret_cast<const uint16*>(View.RawData);
            uint16* Dst16 = reinterpret_cast<uint16*>(DstPtr);
            for (int64 I = 0; I < PixelCount; ++I)
            {
                Dst16[I * 2 + 0] = Src16[I * 4 + 0];
                Dst16[I * 2 + 1] = Src16[I * 4 + 1];
            }
            return true;
        }
        if (OutFormat == RTF_RG32f)
        {
            FImage Temp;
            const FImageView View = (SrcImage.Format == ERawImageFormat::RGBA32F)
                ? static_cast<FImageView>(SrcImage)
                : ([&]() {
                    Temp.Init(W, H, 1, ERawImageFormat::RGBA32F, EGammaSpace::Linear);
                    FImageCore::CopyImage(SrcImage, Temp);
                    return static_cast<FImageView>(Temp);
                }());
            const float* Src32 = reinterpret_cast<const float*>(View.RawData);
            float* Dst32 = reinterpret_cast<float*>(DstPtr);
            for (int64 I = 0; I < PixelCount; ++I)
            {
                Dst32[I * 2 + 0] = Src32[I * 4 + 0];
                Dst32[I * 2 + 1] = Src32[I * 4 + 1];
            }
            return true;
        }

        ERawImageFormat::Type DstRawFmt = ERawImageFormat::Invalid;
        EGammaSpace DstGamma = EGammaSpace::Linear;
        switch (OutFormat)
        {
        case RTF_R8:         DstRawFmt = ERawImageFormat::G8;      DstGamma = EGammaSpace::Linear; break;
        case RTF_RGBA8:      DstRawFmt = ERawImageFormat::BGRA8;   DstGamma = EGammaSpace::Linear; break;
        case RTF_RGBA8_SRGB: DstRawFmt = ERawImageFormat::BGRA8;   DstGamma = EGammaSpace::sRGB;   break;
        case RTF_R16f:       DstRawFmt = ERawImageFormat::R16F;    DstGamma = EGammaSpace::Linear; break;
        case RTF_RGBA16f:    DstRawFmt = ERawImageFormat::RGBA16F; DstGamma = EGammaSpace::Linear; break;
        case RTF_R32f:       DstRawFmt = ERawImageFormat::R32F;    DstGamma = EGammaSpace::Linear; break;
        case RTF_RGBA32f:    DstRawFmt = ERawImageFormat::RGBA32F; DstGamma = EGammaSpace::Linear; break;
        default:
            return false;
        }

        FImageView DstView(DstPtr, W, H, 1, DstRawFmt, DstGamma);
        FImageCore::CopyImage(SrcImage, DstView);
        if (bSwapRB)
        {
            MineprepSwapRBInPlace(DstPtr, PixelCount, OutFormat);
        }
        return true;
    }

    bool MineprepPixelFormatToRTFormat(EPixelFormat PF, bool bSRGB, ETextureRenderTargetFormat& OutFormat)
    {
        switch (PF)
        {
        case PF_G8:            OutFormat = RTF_R8; return true;
        case PF_R8G8:          OutFormat = RTF_RG8; return true;
        case PF_B8G8R8A8:
        case PF_R8G8B8A8:      OutFormat = bSRGB ? RTF_RGBA8_SRGB : RTF_RGBA8; return true;
        case PF_R16F:
        case PF_R16F_FILTER:   OutFormat = RTF_R16f; return true;
        case PF_G16R16F:       OutFormat = RTF_RG16f; return true;
        case PF_FloatRGBA:     OutFormat = RTF_RGBA16f; return true;
        case PF_R32_FLOAT:     OutFormat = RTF_R32f; return true;
        case PF_G32R32F:       OutFormat = RTF_RG32f; return true;
        case PF_A32B32G32R32F: OutFormat = RTF_RGBA32f; return true;
        case PF_A2B10G10R10:   OutFormat = RTF_RGB10A2; return true;
        default:               return false;
        }
    }
}

bool Umineprep::GetTexturePixelFormat(UTexture* Texture, TEnumAsByte<ETextureRenderTargetFormat>& OutFormat)
{
    if (!IsInGameThread() || !Texture)
    {
        return false;
    }
    ETextureRenderTargetFormat Resolved = RTF_RGBA8_SRGB;
    if (UTextureRenderTarget2D* RT = Cast<UTextureRenderTarget2D>(Texture))
    {
        if (RT->OverrideFormat == PF_Unknown)
        {
            OutFormat = RT->RenderTargetFormat;
            return true;
        }
        if (MineprepPixelFormatToRTFormat(RT->GetFormat(), RT->IsSRGB(), Resolved))
        {
            OutFormat = Resolved;
            return true;
        }
        return false;
    }
    if (UTexture2D* Tex2D = Cast<UTexture2D>(Texture))
    {
        const FTexturePlatformData* PlatformData = Tex2D->GetPlatformData();
        if (PlatformData && MineprepPixelFormatToRTFormat(PlatformData->PixelFormat, Tex2D->SRGB != 0, Resolved))
        {
            OutFormat = Resolved;
            return true;
        }
        return false;
    }
    if (UTexture2DDynamic* DynTex = Cast<UTexture2DDynamic>(Texture))
    {
        if (MineprepPixelFormatToRTFormat(DynTex->Format, DynTex->SRGB != 0, Resolved))
        {
            OutFormat = Resolved;
            return true;
        }
        return false;
    }
    return false;
}

UTexture2D* Umineprep::CreateTransientTexture2D(
    int32 Width,
    int32 Height,
    ETextureRenderTargetFormat Format,
    enum TextureFilter Filter,
    enum TextureAddress Address,
    int64 DataAddress,
    int64 DataByteSize,
    int32 SrcPitch,
    bool bSwapRB)
{
    if (!IsInGameThread() || Width <= 0 || Height <= 0)
    {
        return nullptr;
    }

    const int32 MaxDim = static_cast<int32>(GetMax2DTextureDimension());
    if (Width > MaxDim || Height > MaxDim)
    {
        UE_LOG(LogTemp, Warning, TEXT("CreateTransientTexture2D: size %dx%d exceeds max dimension %d."), Width, Height, MaxDim);
        return nullptr;
    }

    const EPixelFormat PixelFormat = GetPixelFormatFromRenderTargetFormat(Format);
    if (PixelFormat == PF_Unknown || !GPixelFormats[PixelFormat].Supported)
    {
        UE_LOG(LogTemp, Warning, TEXT("CreateTransientTexture2D: unsupported format %d."), static_cast<int32>(Format));
        return nullptr;
    }

    const FPixelFormatInfo& FormatInfo = GPixelFormats[PixelFormat];
    if (FormatInfo.BlockSizeX != 1 || FormatInfo.BlockSizeY != 1 || FormatInfo.BlockBytes <= 0)
    {
        return nullptr;
    }

    const int32 BytesPerPixel = FormatInfo.BlockBytes;
    const int64 DstPitch = static_cast<int64>(Width) * BytesPerPixel;
    const int64 TotalBytes = DstPitch * Height;
    if (TotalBytes <= 0 || TotalBytes > MAX_int32)
    {
        return nullptr;
    }

    int64 EffectivePitch = DstPitch;
    if (DataAddress != 0)
    {
        EffectivePitch = (SrcPitch > 0) ? static_cast<int64>(SrcPitch) : DstPitch;
        if (DataByteSize <= 0 || EffectivePitch < DstPitch)
        {
            return nullptr;
        }
        const int64 RequiredBytes = EffectivePitch * (Height - 1) + DstPitch;
        if (DataByteSize < RequiredBytes)
        {
            UE_LOG(LogTemp, Warning, TEXT("CreateTransientTexture2D: buffer too small (%lld < %lld)."), DataByteSize, RequiredBytes);
            return nullptr;
        }
    }

    UTexture2D* NewTexture = UTexture2D::CreateTransient(Width, Height, PixelFormat);
    if (!NewTexture || !NewTexture->GetPlatformData() || NewTexture->GetPlatformData()->Mips.Num() == 0)
    {
        return nullptr;
    }

    NewTexture->SRGB = (Format == RTF_RGBA8_SRGB);
    NewTexture->Filter = Filter;
    NewTexture->AddressX = Address;
    NewTexture->AddressY = Address;
    NewTexture->NeverStream = true;
#if WITH_EDITORONLY_DATA
    NewTexture->MipGenSettings = TMGS_NoMipmaps;
#endif
    NewTexture->bNotOfflineProcessed = true;

    FTexture2DMipMap& Mip0 = NewTexture->GetPlatformData()->Mips[0];
    uint8* MipData = static_cast<uint8*>(Mip0.BulkData.Lock(LOCK_READ_WRITE));
    if (!MipData)
    {
        if (Mip0.BulkData.IsLocked())
        {
            Mip0.BulkData.Unlock();
        }
        return nullptr;
    }

    if (DataAddress != 0)
    {
        const uint8* SrcPtr = reinterpret_cast<const uint8*>(static_cast<uintptr_t>(DataAddress));
        MineprepCopyPixelRows(MipData, SrcPtr, Width, Height, BytesPerPixel, EffectivePitch, bSwapRB, PixelFormat);
    }
    else
    {
        FMemory::Memzero(MipData, static_cast<SIZE_T>(TotalBytes));
    }
    Mip0.BulkData.Unlock();
    NewTexture->UpdateResource();
    return NewTexture;
}

bool Umineprep::UpdateTexturePixels(
    UTexture* Texture,
    int64 DataAddress,
    int64 DataByteSize,
    ETextureRenderTargetFormat SourceFormat,
    int32 SrcPitch,
    int32 DestX,
    int32 DestY,
    int32 Width,
    int32 Height,
    bool bSwapRB,
    bool bFlush)
{
    if (!IsInGameThread() || !Texture || DataAddress == 0 || DataByteSize <= 0)
    {
        return false;
    }

    const EPixelFormat SourcePixelFormat = GetPixelFormatFromRenderTargetFormat(SourceFormat);
    if (SourcePixelFormat == PF_Unknown)
    {
        return false;
    }

    int32 TexW = 0;
    int32 TexH = 0;
    EPixelFormat PixelFormat = PF_Unknown;

    FTextureRenderTargetResource* RTResource = nullptr;
    FTexture2DResource* Tex2DResource = nullptr;
    FTexture2DDynamicResource* DynResource = nullptr;
    bool bRTAutoGenerateMips = false;
    FGenerateMipsParams RTMipsParams;

    if (UTextureRenderTarget2D* RT = Cast<UTextureRenderTarget2D>(Texture))
    {
        if (RT->GetSampleCount() != ETextureRenderTargetSampleCount::RTSC_1)
        {
            UE_LOG(LogTemp, Warning, TEXT("UpdateTexturePixels: MSAA render target is not supported."));
            return false;
        }
        TexW = RT->SizeX;
        TexH = RT->SizeY;
        PixelFormat = RT->GetFormat();
        RTResource = RT->GameThread_GetRenderTargetResource();
        if (!RTResource && TexW > 0 && TexH > 0)
        {
            RT->UpdateResource();
            RTResource = RT->GameThread_GetRenderTargetResource();
        }
        if (!RTResource)
        {
            return false;
        }
        bRTAutoGenerateMips = RT->bAutoGenerateMips != 0;
        if (bRTAutoGenerateMips)
        {
            RTMipsParams = FGenerateMipsParams{
                RT->MipsSamplerFilter == TF_Nearest ? SF_Point : (RT->MipsSamplerFilter == TF_Trilinear ? SF_Trilinear : SF_Bilinear),
                RT->MipsAddressU == TA_Wrap ? AM_Wrap : (RT->MipsAddressU == TA_Mirror ? AM_Mirror : AM_Clamp),
                RT->MipsAddressV == TA_Wrap ? AM_Wrap : (RT->MipsAddressV == TA_Mirror ? AM_Mirror : AM_Clamp)
            };
        }
    }
    else if (UTexture2D* Tex2D = Cast<UTexture2D>(Texture))
    {
        if (Tex2D->IsCurrentlyVirtualTextured())
        {
            UE_LOG(LogTemp, Warning, TEXT("UpdateTexturePixels: virtual texture is not supported."));
            return false;
        }
        const FTexturePlatformData* PlatformData = Tex2D->GetPlatformData();
        if (!PlatformData || PlatformData->Mips.Num() == 0)
        {
            return false;
        }
        TexW = PlatformData->SizeX;
        TexH = PlatformData->SizeY;
        PixelFormat = PlatformData->PixelFormat;
#if WITH_EDITOR
        if (Tex2D->IsStreamable())
        {
            Tex2D->TemporarilyDisableStreaming();
        }
#endif
        if (!Tex2D->GetResource())
        {
            Tex2D->UpdateResource();
        }
        Tex2DResource = Tex2D->GetResource() ? Tex2D->GetResource()->GetTexture2DResource() : nullptr;
        if (!Tex2DResource)
        {
            return false;
        }
    }
    else if (UTexture2DDynamic* DynTex = Cast<UTexture2DDynamic>(Texture))
    {
        TexW = DynTex->SizeX;
        TexH = DynTex->SizeY;
        PixelFormat = DynTex->Format;
        if (!DynTex->GetResource())
        {
            DynTex->UpdateResource();
        }
        DynResource = static_cast<FTexture2DDynamicResource*>(DynTex->GetResource());
        if (!DynResource)
        {
            return false;
        }
    }
    else
    {
        return false;
    }

    if (TexW <= 0 || TexH <= 0 || PixelFormat == PF_Unknown)
    {
        return false;
    }

    const FPixelFormatInfo& FormatInfo = GPixelFormats[PixelFormat];
    if (FormatInfo.BlockSizeX != 1 || FormatInfo.BlockSizeY != 1 || FormatInfo.BlockBytes <= 0)
    {
        UE_LOG(LogTemp, Warning, TEXT("UpdateTexturePixels: compressed or unsupported pixel format (%s)."), FormatInfo.Name);
        return false;
    }

    bool bEffectiveSwapRB = bSwapRB;
    if (SourcePixelFormat != PixelFormat)
    {
        if (SourcePixelFormat == PF_B8G8R8A8 && PixelFormat == PF_R8G8B8A8)
        {
            bEffectiveSwapRB = !bSwapRB;
        }
        else
        {
            UE_LOG(
                LogTemp,
                Warning,
                TEXT("UpdateTexturePixels: source pixel format (%s) does not match target (%s)."),
                GPixelFormats[SourcePixelFormat].Name,
                FormatInfo.Name);
            return false;
        }
    }

    const int32 RegionW = (Width < 0) ? (TexW - DestX) : Width;
    const int32 RegionH = (Height < 0) ? (TexH - DestY) : Height;
    if (DestX < 0 || DestY < 0 || RegionW <= 0 || RegionH <= 0 ||
        DestX + RegionW > TexW || DestY + RegionH > TexH)
    {
        return false;
    }

    const int32 BytesPerPixel = FormatInfo.BlockBytes;
    const int64 DstPitch = static_cast<int64>(RegionW) * BytesPerPixel;
    const int64 EffectivePitch = (SrcPitch > 0) ? static_cast<int64>(SrcPitch) : DstPitch;
    if (EffectivePitch < DstPitch)
    {
        return false;
    }

    const int64 RequiredBytes = EffectivePitch * (RegionH - 1) + DstPitch;
    const int64 StagingBytes = DstPitch * RegionH;
    if (DataByteSize < RequiredBytes || StagingBytes <= 0 || StagingBytes > MAX_int32)
    {
        return false;
    }

    TSharedRef<TArray<uint8>, ESPMode::ThreadSafe> Staging = MakeShared<TArray<uint8>, ESPMode::ThreadSafe>();
    Staging->SetNumUninitialized(static_cast<int32>(StagingBytes));
    const uint8* SrcPtr = reinterpret_cast<const uint8*>(static_cast<uintptr_t>(DataAddress));
    MineprepCopyPixelRows(Staging->GetData(), SrcPtr, RegionW, RegionH, BytesPerPixel, EffectivePitch, bEffectiveSwapRB, PixelFormat);

    const FUpdateTextureRegion2D Region(
        static_cast<uint32>(DestX),
        static_cast<uint32>(DestY),
        0,
        0,
        static_cast<uint32>(RegionW),
        static_cast<uint32>(RegionH));
    const uint32 TightPitch = static_cast<uint32>(DstPitch);

    if (RTResource)
    {
        ENQUEUE_RENDER_COMMAND(MineprepUpdateRenderTargetPixels)(
            [RTResource, Region, TightPitch, Staging, bRTAutoGenerateMips, RTMipsParams](FRHICommandListImmediate& RHICmdList)
            {
                RTResource->FlushDeferredResourceUpdate(RHICmdList);
                FRHITexture* TargetRHI = RTResource->GetRenderTargetTexture();
                FRHITexture* ShaderRHI = RTResource->TextureRHI;
                auto Upload = [&](FRHITexture* RHI)
                {
                    if (!RHI)
                    {
                        return;
                    }
                    if (Region.DestX + Region.Width > RHI->GetSizeX() || Region.DestY + Region.Height > RHI->GetSizeY())
                    {
                        return;
                    }
                    RHICmdList.UpdateTexture2D(RHI, 0, Region, TightPitch, Staging->GetData());
                };
                Upload(TargetRHI);
                const bool bGenMips = bRTAutoGenerateMips && TargetRHI && TargetRHI->GetNumMips() > 1;
                if (ShaderRHI && ShaderRHI != TargetRHI && !bGenMips)
                {
                    Upload(ShaderRHI);
                }
                RHICmdList.EnqueueLambda([Staging](FRHICommandList&) {});
                if (bGenMips)
                {
                    FRDGBuilder GraphBuilder(RHICmdList);
                    FRDGTextureRef TargetRDG = RegisterExternalTexture(GraphBuilder, TargetRHI, TEXT("MineprepUpdateRTMips"));
                    FGenerateMips::Execute(GraphBuilder, GMaxRHIFeatureLevel, TargetRDG, RTMipsParams);
                    if (ShaderRHI && ShaderRHI != TargetRHI)
                    {
                        FRDGTextureRef ShaderRDG = RegisterExternalTexture(GraphBuilder, ShaderRHI, TEXT("MineprepUpdateRTShader"));
                        AddCopyTexturePass(GraphBuilder, TargetRDG, ShaderRDG, FRHICopyTextureInfo());
                    }
                    GraphBuilder.Execute();
                }
            });
    }
    else if (Tex2DResource)
    {
        ENQUEUE_RENDER_COMMAND(MineprepUpdateTexture2DPixels)(
            [Tex2DResource, Region, TightPitch, Staging](FRHICommandListImmediate& RHICmdList)
            {
                if (!Tex2DResource->TextureRHI.IsValid() || Tex2DResource->GetCurrentFirstMip() != 0)
                {
                    return;
                }
                FRHITexture* RHI = Tex2DResource->TextureRHI->GetTexture2D();
                if (!RHI || Region.DestX + Region.Width > RHI->GetSizeX() || Region.DestY + Region.Height > RHI->GetSizeY())
                {
                    return;
                }
                RHICmdList.UpdateTexture2D(RHI, 0, Region, TightPitch, Staging->GetData());
                RHICmdList.EnqueueLambda([Staging](FRHICommandList&) {});
            });
    }
    else if (DynResource)
    {
        ENQUEUE_RENDER_COMMAND(MineprepUpdateDynamicTexturePixels)(
            [DynResource, Region, TightPitch, Staging](FRHICommandListImmediate& RHICmdList)
            {
                FTextureRHIRef RHI = DynResource->GetTexture2DRHI();
                if (!RHI.IsValid() || Region.DestX + Region.Width > RHI->GetSizeX() || Region.DestY + Region.Height > RHI->GetSizeY())
                {
                    return;
                }
                RHICmdList.UpdateTexture2D(RHI.GetReference(), 0, Region, TightPitch, Staging->GetData());
                RHICmdList.EnqueueLambda([Staging](FRHICommandList&) {});
            });
    }

    if (bFlush)
    {
        FlushRenderingCommands();
    }
    return true;
}

bool Umineprep::ReadTexturePixels(
    UTexture* Texture,
    int64 OutDataAddress,
    int64 OutByteSize,
    ETextureRenderTargetFormat OutFormat,
    int32 SrcX,
    int32 SrcY,
    int32 Width,
    int32 Height,
    bool bSwapRB)
{
    if (!IsInGameThread() || !Texture || OutDataAddress == 0 || OutByteSize <= 0)
    {
        return false;
    }

    FImage SrcImage;
    bool bHasImage = false;

    if (UTextureRenderTarget2D* RT = Cast<UTextureRenderTarget2D>(Texture))
    {
        if (RT->GetSampleCount() != ETextureRenderTargetSampleCount::RTSC_1)
        {
            return false;
        }
        const int32 TexW = RT->SizeX;
        const int32 TexH = RT->SizeY;
        const int32 ReadW = (Width < 0) ? (TexW - SrcX) : Width;
        const int32 ReadH = (Height < 0) ? (TexH - SrcY) : Height;
        if (TexW <= 0 || TexH <= 0 || SrcX < 0 || SrcY < 0 || ReadW <= 0 || ReadH <= 0 ||
            SrcX + ReadW > TexW || SrcY + ReadH > TexH)
        {
            return false;
        }

        FTextureRenderTargetResource* RTResource = RT->GameThread_GetRenderTargetResource();
        if (!RTResource)
        {
            return false;
        }
        const EPixelFormat PixelFormat = RT->GetFormat();
        const bool bSRGB = RT->IsSRGB();
        const FIntRect Rect(SrcX, SrcY, SrcX + ReadW, SrcY + ReadH);

        ENQUEUE_RENDER_COMMAND(MineprepReadRenderTargetPixels)(
            [RTResource, PixelFormat, bSRGB, Rect, &SrcImage, &bHasImage](FRHICommandListImmediate& RHICmdList)
            {
                RTResource->FlushDeferredResourceUpdate(RHICmdList);
                bHasImage = MineprepReadRHISurfaceToImage(
                    RHICmdList,
                    RTResource->GetRenderTargetTexture(),
                    PixelFormat,
                    bSRGB,
                    Rect,
                    SrcImage);
            });
        FlushRenderingCommands();
    }
    else if (UTexture2D* Tex2D = Cast<UTexture2D>(Texture))
    {
#if WITH_EDITORONLY_DATA
        if (Tex2D->Source.IsValid())
        {
            const int32 TexW = Tex2D->Source.GetSizeX();
            const int32 TexH = Tex2D->Source.GetSizeY();
            const int32 ReadW = (Width < 0) ? (TexW - SrcX) : Width;
            const int32 ReadH = (Height < 0) ? (TexH - SrcY) : Height;
            if (TexW <= 0 || TexH <= 0 || SrcX < 0 || SrcY < 0 || ReadW <= 0 || ReadH <= 0 ||
                SrcX + ReadW > TexW || SrcY + ReadH > TexH)
            {
                return false;
            }

            FImage FullImage;
            if (!FImageUtils::GetTexture2DSourceImage(Tex2D, FullImage) ||
                SrcX + ReadW > FullImage.SizeX || SrcY + ReadH > FullImage.SizeY)
            {
                return false;
            }
            if (SrcX == 0 && SrcY == 0 && ReadW == FullImage.SizeX && ReadH == FullImage.SizeY)
            {
                SrcImage = MoveTemp(FullImage);
            }
            else
            {
                const int64 Bpp = ERawImageFormat::GetBytesPerPixel(FullImage.Format);
                const int64 FullPitch = static_cast<int64>(FullImage.SizeX) * Bpp;
                const int64 CropPitch = static_cast<int64>(ReadW) * Bpp;
                SrcImage.Init(ReadW, ReadH, 1, FullImage.Format, FullImage.GammaSpace);
                const uint8* FullPtr = FullImage.RawData.GetData();
                uint8* CropPtr = SrcImage.RawData.GetData();
                for (int32 Y = 0; Y < ReadH; ++Y)
                {
                    FMemory::Memcpy(
                        CropPtr + static_cast<int64>(Y) * CropPitch,
                        FullPtr + static_cast<int64>(SrcY + Y) * FullPitch + static_cast<int64>(SrcX) * Bpp,
                        static_cast<SIZE_T>(CropPitch));
                }
            }
            bHasImage = true;
        }
        else
#endif
        {
            const FTexturePlatformData* PlatformData = Tex2D->GetPlatformData();
            FTextureResource* Resource = Tex2D->GetResource();
            if (!PlatformData || PlatformData->Mips.Num() == 0 || !Resource)
            {
                return false;
            }
            const int32 TexW = PlatformData->SizeX;
            const int32 TexH = PlatformData->SizeY;
            const int32 ReadW = (Width < 0) ? (TexW - SrcX) : Width;
            const int32 ReadH = (Height < 0) ? (TexH - SrcY) : Height;
            if (TexW <= 0 || TexH <= 0 || SrcX < 0 || SrcY < 0 || ReadW <= 0 || ReadH <= 0 ||
                SrcX + ReadW > TexW || SrcY + ReadH > TexH)
            {
                return false;
            }

            const EPixelFormat PixelFormat = PlatformData->PixelFormat;
            const bool bSRGB = Tex2D->SRGB;
            const FIntRect Rect(SrcX, SrcY, SrcX + ReadW, SrcY + ReadH);
            ENQUEUE_RENDER_COMMAND(MineprepReadTexture2DPixels)(
                [Resource, PixelFormat, bSRGB, Rect, &SrcImage, &bHasImage](FRHICommandListImmediate& RHICmdList)
                {
                    FRHITexture* RHI = Resource->TextureRHI.GetReference();
                    bHasImage = MineprepReadRHISurfaceToImage(RHICmdList, RHI, PixelFormat, bSRGB, Rect, SrcImage);
                });
            FlushRenderingCommands();
        }
    }
    else if (UTexture2DDynamic* DynTex = Cast<UTexture2DDynamic>(Texture))
    {
        FTexture2DDynamicResource* DynResource = static_cast<FTexture2DDynamicResource*>(DynTex->GetResource());
        const int32 TexW = DynTex->SizeX;
        const int32 TexH = DynTex->SizeY;
        const int32 ReadW = (Width < 0) ? (TexW - SrcX) : Width;
        const int32 ReadH = (Height < 0) ? (TexH - SrcY) : Height;
        if (!DynResource || TexW <= 0 || TexH <= 0 || SrcX < 0 || SrcY < 0 || ReadW <= 0 || ReadH <= 0 ||
            SrcX + ReadW > TexW || SrcY + ReadH > TexH)
        {
            return false;
        }
        const EPixelFormat PixelFormat = DynTex->Format;
        const bool bSRGB = DynTex->SRGB;
        const FIntRect Rect(SrcX, SrcY, SrcX + ReadW, SrcY + ReadH);
        ENQUEUE_RENDER_COMMAND(MineprepReadDynamicTexturePixels)(
            [DynResource, PixelFormat, bSRGB, Rect, &SrcImage, &bHasImage](FRHICommandListImmediate& RHICmdList)
            {
                FTextureRHIRef RHI = DynResource->GetTexture2DRHI();
                bHasImage = MineprepReadRHISurfaceToImage(RHICmdList, RHI.GetReference(), PixelFormat, bSRGB, Rect, SrcImage);
            });
        FlushRenderingCommands();
    }
    else
    {
        return false;
    }

    if (!bHasImage)
    {
        return false;
    }

    uint8* DstPtr = reinterpret_cast<uint8*>(static_cast<uintptr_t>(OutDataAddress));
    return MineprepWriteImageToRawBuffer(SrcImage, OutFormat, DstPtr, OutByteSize, bSwapRB);
}

#if WITH_EDITOR
namespace
{
    EPhysicsType ToUePhysicsType(EMineprepBodyPhysicsMode Mode)
    {
        return Mode == EMineprepBodyPhysicsMode::Kinematic ? PhysType_Kinematic
            : (Mode == EMineprepBodyPhysicsMode::Simulated ? PhysType_Simulated : PhysType_Default);
    }

    EAngularConstraintMotion ToUeAngularMotion(EMineprepAngularMotion Motion)
    {
        return Motion == EMineprepAngularMotion::Locked ? ACM_Locked
            : (Motion == EMineprepAngularMotion::Free ? ACM_Free : ACM_Limited);
    }

    template <typename... TArgs>
    bool AreFinite(TArgs... Values)
    {
        return (FMath::IsFinite(Values) && ...);
    }

    bool ResolveLongPackageAndAssetName(
        const FString& AssetPath,
        FString& OutPackageName,
        FString& OutAssetName,
        FString& OutError)
    {
        OutPackageName = AssetPath.TrimStartAndEnd();
        if (OutPackageName.IsEmpty())
        {
            OutError = TEXT("AssetPath cannot be empty.");
            return false;
        }
        int32 SlashIndex = INDEX_NONE;
        int32 DotIndex = INDEX_NONE;
        if (OutPackageName.FindLastChar(TEXT('/'), SlashIndex) && OutPackageName.FindLastChar(TEXT('.'), DotIndex) && DotIndex > SlashIndex)
        {
            OutPackageName.LeftInline(DotIndex, EAllowShrinking::No);
        }

        FText Reason;
        if (!FPackageName::IsValidLongPackageName(OutPackageName, false, &Reason))
        {
            OutError = FString::Printf(TEXT("Invalid AssetPath '%s': %s"), *AssetPath, *Reason.ToString());
            return false;
        }
        OutAssetName = FPackageName::GetLongPackageAssetName(OutPackageName);
        if (OutAssetName.IsEmpty())
        {
            OutError = FString::Printf(TEXT("Could not resolve asset name from '%s'."), *AssetPath);
            return false;
        }
        return true;
    }

    bool ValidatePhysicsInputs(
        const FReferenceSkeleton& RefSkeleton,
        const FString& MeshName,
        const TArray<FMineprepPhysicsBox>& Boxes,
        const TArray<FMineprepPhysicsJoint>& Joints,
        const TArray<FMineprepDisabledBodyPair>& DisabledPairs,
        TMap<FName, int32>& OutBodyIndexByName,
        FString& OutError)
    {
        OutBodyIndexByName.Reset();
        OutBodyIndexByName.Reserve(Boxes.Num());

        for (int32 Index = 0; Index < Boxes.Num(); ++Index)
        {
            const FMineprepPhysicsBox& BoxSpec = Boxes[Index];
            if (BoxSpec.BoneName == NAME_None || RefSkeleton.FindBoneIndex(BoxSpec.BoneName) == INDEX_NONE)
            {
                OutError = FString::Printf(TEXT("Bone '%s' (Boxes[%d]) is invalid or missing in '%s'."), *BoxSpec.BoneName.ToString(), Index, *MeshName);
                return false;
            }
            if (OutBodyIndexByName.Contains(BoxSpec.BoneName))
            {
                OutError = FString::Printf(TEXT("Duplicate body bone '%s' at Boxes[%d]."), *BoxSpec.BoneName.ToString(), Index);
                return false;
            }
            if (!AreFinite(
                    BoxSpec.Center.X, BoxSpec.Center.Y, BoxSpec.Center.Z,
                    BoxSpec.Rotation.Pitch, BoxSpec.Rotation.Yaw, BoxSpec.Rotation.Roll,
                    BoxSpec.Size.X, BoxSpec.Size.Y, BoxSpec.Size.Z) ||
                BoxSpec.Size.GetMin() < KINDA_SMALL_NUMBER ||
                !AreFinite(BoxSpec.MassScale, BoxSpec.MassOverrideKg, BoxSpec.LinearDamping, BoxSpec.AngularDamping) ||
                BoxSpec.MassScale <= 0.0f ||
                BoxSpec.MassOverrideKg < 0.0f ||
                BoxSpec.LinearDamping < 0.0f ||
                BoxSpec.AngularDamping < 0.0f)
            {
                OutError = FString::Printf(TEXT("Invalid transform, size, mass, or damping for body '%s'."), *BoxSpec.BoneName.ToString());
                return false;
            }
            OutBodyIndexByName.Add(BoxSpec.BoneName, Index);
        }

        for (int32 Index = 0; Index < Joints.Num(); ++Index)
        {
            const FMineprepPhysicsJoint& JointSpec = Joints[Index];
            if (!OutBodyIndexByName.Contains(JointSpec.ChildBone) ||
                !OutBodyIndexByName.Contains(JointSpec.ParentBone) ||
                JointSpec.ChildBone == JointSpec.ParentBone)
            {
                OutError = FString::Printf(
                    TEXT("Joint[%d] (%s -> %s) must reference two distinct bodies in Boxes."),
                    Index,
                    *JointSpec.ChildBone.ToString(),
                    *JointSpec.ParentBone.ToString());
                return false;
            }
            const float Limits[3] = { JointSpec.Swing1LimitDegrees, JointSpec.Swing2LimitDegrees, JointSpec.TwistLimitDegrees };
            for (float Limit : Limits)
            {
                if (!FMath::IsFinite(Limit) || Limit < 0.0f || Limit > 180.0f)
                {
                    OutError = FString::Printf(TEXT("Joint[%d] angular limit degrees must be in [0, 180]."), Index);
                    return false;
                }
            }
        }

        for (int32 Index = 0; Index < DisabledPairs.Num(); ++Index)
        {
            const FMineprepDisabledBodyPair& Pair = DisabledPairs[Index];
            if (!OutBodyIndexByName.Contains(Pair.BodyA) ||
                !OutBodyIndexByName.Contains(Pair.BodyB) ||
                Pair.BodyA == Pair.BodyB)
            {
                OutError = FString::Printf(
                    TEXT("DisabledPairs[%d] (%s, %s) must reference two distinct bodies in Boxes."),
                    Index,
                    *Pair.BodyA.ToString(),
                    *Pair.BodyB.ToString());
                return false;
            }
        }

        return true;
    }

    void ResetPhysicsAssetForRebuild(UPhysicsAsset* PhysicsAsset)
    {
        // Programmatic overwrite destroys replaced subobjects instead of recording a full undo transaction.
        PhysicsAsset->ClearAllPhysicsMeshes();
        PhysicsAsset->SkeletalBodySetups.Reset();
        PhysicsAsset->ConstraintSetup.Reset();
        PhysicsAsset->CollisionDisableTable.Reset();
#if WITH_EDITORONLY_DATA
        PhysicsAsset->EditorBodyFlags.Reset();
#endif
        PhysicsAsset->BoundsBodies.Reset();
        PhysicsAsset->BodySetupIndexMap.Reset();

        TArray<UObject*> OldSubobjects;
        GetObjectsWithOuter(PhysicsAsset, OldSubobjects, EGetObjectsFlags::None);
        for (UObject* Subobj : OldSubobjects)
        {
            if (Subobj && (Subobj->IsA<USkeletalBodySetup>() || Subobj->IsA<UPhysicsConstraintTemplate>()))
            {
                Subobj->ClearFlags(RF_Public | RF_Standalone);
                Subobj->Rename(nullptr, GetTransientPackage(), REN_DontCreateRedirectors | REN_NonTransactional);
                Subobj->MarkAsGarbage();
            }
        }
    }
}
#endif

TArray<FMineprepBoneBounds> Umineprep::GetBoneLocalBounds(
    USkeletalMesh* SkeletalMesh,
    FString& OutError,
    int32 LODIndex,
    bool bDominantWeightOnly)
{
    TArray<FMineprepBoneBounds> OutBounds;
    OutError.Reset();

#if WITH_EDITOR
    if (!IsInGameThread() || !IsValid(SkeletalMesh))
    {
        OutError = !IsInGameThread() ? TEXT("GetBoneLocalBounds must be called on the GameThread.") : TEXT("SkeletalMesh is null or invalid.");
        return OutBounds;
    }
    if (LODIndex < 0 || !SkeletalMesh->IsValidLODIndex(LODIndex))
    {
        OutError = FString::Printf(TEXT("Invalid LODIndex %d for SkeletalMesh '%s'."), LODIndex, *SkeletalMesh->GetName());
        return OutBounds;
    }

    const FSkeletalMeshRenderData* RenderData = SkeletalMesh->GetResourceForRendering();
    if (!RenderData || !RenderData->LODRenderData.IsValidIndex(LODIndex))
    {
        OutError = FString::Printf(TEXT("RenderData unavailable for LOD %d of '%s'."), LODIndex, *SkeletalMesh->GetName());
        return OutBounds;
    }

    const FSkeletalMeshLODRenderData& LODRenderData = RenderData->LODRenderData[LODIndex];
    const bool bPosCPU = LODRenderData.StaticVertexBuffers.PositionVertexBuffer.GetAllowCPUAccess();
    const bool bTanCPU = LODRenderData.StaticVertexBuffers.StaticMeshVertexBuffer.GetAllowCPUAccess();
    const bool bWeightCPU = LODRenderData.SkinWeightVertexBuffer.GetNeedsCPUAccess();
    if (!bPosCPU || !bTanCPU || !bWeightCPU)
    {
        OutError = FString::Printf(
            TEXT("CPU buffers are not readable for LOD %d of '%s' (Position=%d, Tangent=%d, SkinWeight=%d)."),
            LODIndex,
            *SkeletalMesh->GetName(),
            bPosCPU ? 1 : 0,
            bTanCPU ? 1 : 0,
            bWeightCPU ? 1 : 0);
        return OutBounds;
    }

    TArray<FBoneVertInfo> BoneVertInfos;
    FMeshUtilitiesEngine::CalcBoneVertInfos(SkeletalMesh, BoneVertInfos, bDominantWeightOnly, LODIndex);

    const FReferenceSkeleton& RefSkeleton = SkeletalMesh->GetRefSkeleton();
    const int32 RawBoneCount = RefSkeleton.GetRawBoneNum();
    if (BoneVertInfos.Num() != RawBoneCount)
    {
        OutError = FString::Printf(
            TEXT("CalcBoneVertInfos returned %d entries for %d raw bones on '%s'."),
            BoneVertInfos.Num(),
            RawBoneCount,
            *SkeletalMesh->GetName());
        return OutBounds;
    }

    const TArray<FTransform>& LocalPose = RefSkeleton.GetRefBonePose();
    OutBounds.Reserve(RawBoneCount);

    for (int32 BoneIndex = 0; BoneIndex < RawBoneCount; ++BoneIndex)
    {
        FMineprepBoneBounds Entry;
        Entry.BoneName = RefSkeleton.GetBoneName(BoneIndex);
        const int32 ParentIndex = RefSkeleton.GetParentIndex(BoneIndex);
        Entry.ParentBoneName = (ParentIndex != INDEX_NONE) ? RefSkeleton.GetBoneName(ParentIndex) : NAME_None;
        Entry.LocalTransform = LocalPose.IsValidIndex(BoneIndex) ? LocalPose[BoneIndex] : FTransform::Identity;

        const TArray<FVector3f>& Positions = BoneVertInfos[BoneIndex].Positions;
        Entry.VertexCount = Positions.Num();
        if (Positions.Num() > 0)
        {
            FBox Bounds(ForceInit);
            for (const FVector3f& Pos : Positions)
            {
                Bounds += FVector(Pos);
            }
            if (Bounds.IsValid)
            {
                Entry.LocalMin = Bounds.Min;
                Entry.LocalMax = Bounds.Max;
                Entry.bHasBounds = true;
            }
        }

        OutBounds.Add(MoveTemp(Entry));
    }

    return OutBounds;
#else
    OutError = TEXT("GetBoneLocalBounds is only available in Editor builds.");
    return OutBounds;
#endif
}

UPhysicsAsset* Umineprep::BuildBoxPhysicsAsset(
    USkeletalMesh* ReferenceMesh,
    const FString& AssetPath,
    const TArray<FMineprepPhysicsBox>& Boxes,
    const TArray<FMineprepPhysicsJoint>& Joints,
    const TArray<FMineprepDisabledBodyPair>& DisabledPairs,
    FString& OutError,
    bool bOverwriteExisting)
{
    OutError.Reset();

#if WITH_EDITOR
    if (!IsInGameThread() || !IsValid(ReferenceMesh) || Boxes.IsEmpty())
    {
        OutError = !IsInGameThread() ? TEXT("BuildBoxPhysicsAsset must be called on the GameThread.")
            : (!IsValid(ReferenceMesh) ? TEXT("ReferenceMesh is null or invalid.") : TEXT("Boxes array cannot be empty."));
        return nullptr;
    }

    FString PackageName;
    FString AssetName;
    TMap<FName, int32> BodyIndexByName;
    if (!ResolveLongPackageAndAssetName(AssetPath, PackageName, AssetName, OutError) ||
        !ValidatePhysicsInputs(ReferenceMesh->GetRefSkeleton(), ReferenceMesh->GetName(), Boxes, Joints, DisabledPairs, BodyIndexByName, OutError))
    {
        return nullptr;
    }

    UPackage* Package = FindPackage(nullptr, *PackageName);
    if (!Package && FPackageName::DoesPackageExist(PackageName))
    {
        Package = LoadPackage(nullptr, *PackageName, LOAD_None);
    }
    if (!Package)
    {
        Package = CreatePackage(*PackageName);
    }
    if (!Package)
    {
        OutError = FString::Printf(TEXT("Failed to create or load package '%s'."), *PackageName);
        return nullptr;
    }

    UObject* ExistingObject = StaticFindObjectFast(UObject::StaticClass(), Package, *AssetName);
    UPhysicsAsset* PhysicsAsset = Cast<UPhysicsAsset>(ExistingObject);
    if (ExistingObject && !PhysicsAsset)
    {
        OutError = FString::Printf(TEXT("Asset '%s' already exists as '%s', expected UPhysicsAsset."), *PackageName, *ExistingObject->GetClass()->GetName());
        return nullptr;
    }

    bool bCreatedNew = false;
    if (PhysicsAsset)
    {
        if (!bOverwriteExisting)
        {
            OutError = FString::Printf(TEXT("PhysicsAsset '%s' already exists and bOverwriteExisting is false."), *PackageName);
            return nullptr;
        }
        ResetPhysicsAssetForRebuild(PhysicsAsset);
    }
    else
    {
        PhysicsAsset = NewObject<UPhysicsAsset>(Package, *AssetName, RF_Public | RF_Standalone | RF_Transactional);
        if (!PhysicsAsset)
        {
            OutError = FString::Printf(TEXT("Failed to create UPhysicsAsset '%s'."), *PackageName);
            return nullptr;
        }
        bCreatedNew = true;
    }

    PhysicsAsset->SetPreviewMesh(ReferenceMesh, false);
    PhysicsAsset->SkeletalBodySetups.Reserve(Boxes.Num());
    for (const FMineprepPhysicsBox& BoxSpec : Boxes)
    {
        USkeletalBodySetup* BodySetup = NewObject<USkeletalBodySetup>(PhysicsAsset, NAME_None, RF_Transactional);
        BodySetup->BoneName = BoxSpec.BoneName;
        BodySetup->CollisionTraceFlag = CTF_UseSimpleAsComplex;
        BodySetup->PhysicsType = ToUePhysicsType(BoxSpec.PhysicsMode);
        BodySetup->CollisionReponse = BoxSpec.bCollisionEnabled
            ? EBodyCollisionResponse::BodyCollision_Enabled
            : EBodyCollisionResponse::BodyCollision_Disabled;
        BodySetup->bConsiderForBounds = BoxSpec.bConsiderForBounds;
        BodySetup->DefaultInstance.MassScale = BoxSpec.MassScale;
        BodySetup->DefaultInstance.LinearDamping = BoxSpec.LinearDamping;
        BodySetup->DefaultInstance.AngularDamping = BoxSpec.AngularDamping;
        if (BoxSpec.MassOverrideKg > 0.0f)
        {
            BodySetup->DefaultInstance.SetMassOverride(BoxSpec.MassOverrideKg, true);
        }

        FKBoxElem BoxElem(BoxSpec.Size.X, BoxSpec.Size.Y, BoxSpec.Size.Z);
        BoxElem.Center = BoxSpec.Center;
        BoxElem.Rotation = BoxSpec.Rotation;
        BodySetup->AggGeom.BoxElems.Add(BoxElem);

        BodySetup->InvalidatePhysicsData();
        BodySetup->CreatePhysicsMeshes();
        PhysicsAsset->SkeletalBodySetups.Add(BodySetup);
    }

    PhysicsAsset->UpdateBodySetupIndexMap();
    PhysicsAsset->UpdateBoundsBodiesArray();
#if WITH_EDITORONLY_DATA
    PhysicsAsset->EditorBodyFlags.SetNumZeroed(PhysicsAsset->SkeletalBodySetups.Num());
#endif

    PhysicsAsset->ConstraintSetup.Reserve(Joints.Num());
    for (const FMineprepPhysicsJoint& JointSpec : Joints)
    {
        UPhysicsConstraintTemplate* Constraint = NewObject<UPhysicsConstraintTemplate>(PhysicsAsset, NAME_None, RF_Transactional);
        FConstraintInstance& Instance = Constraint->DefaultInstance;
        Instance.JointName = (JointSpec.JointName != NAME_None) ? JointSpec.JointName : JointSpec.ChildBone;
        Instance.ConstraintBone1 = JointSpec.ChildBone;
        Instance.ConstraintBone2 = JointSpec.ParentBone;
        Instance.SetLinearLimits(LCM_Locked, LCM_Locked, LCM_Locked, 0.0f);
        Instance.SetAngularSwing1Limit(ToUeAngularMotion(JointSpec.Swing1Motion), JointSpec.Swing1LimitDegrees);
        Instance.SetAngularSwing2Limit(ToUeAngularMotion(JointSpec.Swing2Motion), JointSpec.Swing2LimitDegrees);
        Instance.SetAngularTwistLimit(ToUeAngularMotion(JointSpec.TwistMotion), JointSpec.TwistLimitDegrees);
        Instance.SetDisableCollision(JointSpec.bDisableCollision);
        Instance.ProfileInstance.bEnableProjection = JointSpec.bEnableProjection;
        Instance.SnapTransformsToDefault(EConstraintTransformComponentFlags::All, PhysicsAsset);
        Constraint->SetDefaultProfile(Instance);
        PhysicsAsset->ConstraintSetup.Add(Constraint);

        if (JointSpec.bDisableCollision)
        {
            PhysicsAsset->DisableCollision(BodyIndexByName[JointSpec.ChildBone], BodyIndexByName[JointSpec.ParentBone]);
        }
    }

    for (const FMineprepDisabledBodyPair& Pair : DisabledPairs)
    {
        PhysicsAsset->DisableCollision(BodyIndexByName[Pair.BodyA], BodyIndexByName[Pair.BodyB]);
    }

    PhysicsAsset->RefreshPhysicsAssetChange();
    PhysicsAsset->MarkPackageDirty();
    if (bCreatedNew)
    {
        FAssetRegistryModule::AssetCreated(PhysicsAsset);
    }

    return PhysicsAsset;
#else
    OutError = TEXT("BuildBoxPhysicsAsset is only available in Editor builds.");
    return nullptr;
#endif
}

FMineprepPhysicsAssetInfo Umineprep::InspectPhysicsAsset(
    UPhysicsAsset* PhysicsAsset,
    FString& OutError)
{
    FMineprepPhysicsAssetInfo OutInfo;
    OutError.Reset();

    if (!IsValid(PhysicsAsset))
    {
        OutError = TEXT("PhysicsAsset is null or invalid.");
        return OutInfo;
    }

    auto FromUePhysicsType = [](EPhysicsType Type) -> EMineprepBodyPhysicsMode
    {
        return Type == PhysType_Kinematic ? EMineprepBodyPhysicsMode::Kinematic
            : (Type == PhysType_Simulated ? EMineprepBodyPhysicsMode::Simulated : EMineprepBodyPhysicsMode::Default);
    };
    auto FromUeAngularMotion = [](EAngularConstraintMotion Motion) -> EMineprepAngularMotion
    {
        return Motion == ACM_Locked ? EMineprepAngularMotion::Locked
            : (Motion == ACM_Free ? EMineprepAngularMotion::Free : EMineprepAngularMotion::Limited);
    };

    const int32 NumBodies = PhysicsAsset->SkeletalBodySetups.Num();
    OutInfo.Bodies.Reserve(NumBodies);
    for (const TObjectPtr<USkeletalBodySetup>& BodySetup : PhysicsAsset->SkeletalBodySetups)
    {
        if (!BodySetup)
        {
            continue;
        }
        FMineprepPhysicsBodyInfo BodyInfo;
        BodyInfo.BoneName = BodySetup->BoneName;
        BodyInfo.PhysicsMode = FromUePhysicsType(BodySetup->PhysicsType);
        BodyInfo.bCollisionEnabled = (BodySetup->CollisionReponse == EBodyCollisionResponse::BodyCollision_Enabled);
        BodyInfo.bConsiderForBounds = BodySetup->bConsiderForBounds;
        BodyInfo.ShapeCount = BodySetup->AggGeom.GetElementCount();
        OutInfo.Bodies.Add(BodyInfo);
    }

    OutInfo.Joints.Reserve(PhysicsAsset->ConstraintSetup.Num());
    for (const TObjectPtr<UPhysicsConstraintTemplate>& Constraint : PhysicsAsset->ConstraintSetup)
    {
        if (!Constraint)
        {
            continue;
        }
        const FConstraintInstance& Instance = Constraint->DefaultInstance;
        FMineprepPhysicsJoint JointInfo;
        JointInfo.JointName = Instance.JointName;
        JointInfo.ChildBone = Instance.ConstraintBone1;
        JointInfo.ParentBone = Instance.ConstraintBone2;
        JointInfo.Swing1Motion = FromUeAngularMotion(Instance.GetAngularSwing1Motion());
        JointInfo.Swing1LimitDegrees = Instance.GetAngularSwing1Limit();
        JointInfo.Swing2Motion = FromUeAngularMotion(Instance.GetAngularSwing2Motion());
        JointInfo.Swing2LimitDegrees = Instance.GetAngularSwing2Limit();
        JointInfo.TwistMotion = FromUeAngularMotion(Instance.GetAngularTwistMotion());
        JointInfo.TwistLimitDegrees = Instance.GetAngularTwistLimit();
        JointInfo.bDisableCollision = Instance.IsCollisionDisabled();
        JointInfo.bEnableProjection = Instance.ProfileInstance.bEnableProjection;
        OutInfo.Joints.Add(JointInfo);
    }

    OutInfo.DisabledPairs.Reserve(PhysicsAsset->CollisionDisableTable.Num());
    for (const TPair<FRigidBodyIndexPair, bool>& Entry : PhysicsAsset->CollisionDisableTable)
    {
        if (Entry.Value)
        {
            continue;
        }
        const int32 IndexA = Entry.Key.Indices[0];
        const int32 IndexB = Entry.Key.Indices[1];
        if (IndexA < 0 || IndexA >= NumBodies || IndexB < 0 || IndexB >= NumBodies)
        {
            continue;
        }
        const USkeletalBodySetup* SetupA = PhysicsAsset->SkeletalBodySetups[IndexA];
        const USkeletalBodySetup* SetupB = PhysicsAsset->SkeletalBodySetups[IndexB];
        if (!SetupA || !SetupB)
        {
            continue;
        }
        FMineprepDisabledBodyPair Pair;
        Pair.BodyA = SetupA->BoneName;
        Pair.BodyB = SetupB->BoneName;
        OutInfo.DisabledPairs.Add(Pair);
    }

    return OutInfo;
}

namespace
{
    struct FModalDialogSuppressFrame
    {
        TMap<FString, FString> AnswerRules;
        TArray<FMineprepSuppressedDialog> Records;
    };

    TArray<FModalDialogSuppressFrame> GModalDialogSuppressStack;
    TDelegate<EAppReturnType::Type(EAppMsgCategory, EAppMsgType::Type, const FText&, const FText&)> GPrevModalMessageDialog;
    bool GbModalDialogDelegateHooked = false;
    TAtomic<bool> GbModalDialogSuppressActive{ false };

    const TCHAR* MessageTypeToName(EAppMsgType::Type MessageType)
    {
        switch (MessageType)
        {
        case EAppMsgType::Ok: return TEXT("Ok");
        case EAppMsgType::YesNo: return TEXT("YesNo");
        case EAppMsgType::OkCancel: return TEXT("OkCancel");
        case EAppMsgType::YesNoCancel: return TEXT("YesNoCancel");
        case EAppMsgType::CancelRetryContinue: return TEXT("CancelRetryContinue");
        case EAppMsgType::YesNoYesAllNoAll: return TEXT("YesNoYesAllNoAll");
        case EAppMsgType::YesNoYesAllNoAllCancel: return TEXT("YesNoYesAllNoAllCancel");
        case EAppMsgType::YesNoYesAll: return TEXT("YesNoYesAll");
        default: return TEXT("Unknown");
        }
    }

    TArray<FString> MessageTypeToOptions(EAppMsgType::Type MessageType)
    {
        switch (MessageType)
        {
        case EAppMsgType::Ok:
            return { TEXT("Ok") };
        case EAppMsgType::YesNo:
            return { TEXT("Yes"), TEXT("No") };
        case EAppMsgType::OkCancel:
            return { TEXT("Ok"), TEXT("Cancel") };
        case EAppMsgType::YesNoCancel:
            return { TEXT("Yes"), TEXT("No"), TEXT("Cancel") };
        case EAppMsgType::CancelRetryContinue:
            return { TEXT("Cancel"), TEXT("Retry"), TEXT("Continue") };
        case EAppMsgType::YesNoYesAllNoAll:
            return { TEXT("Yes"), TEXT("No"), TEXT("YesAll"), TEXT("NoAll") };
        case EAppMsgType::YesNoYesAllNoAllCancel:
            return { TEXT("Yes"), TEXT("No"), TEXT("YesAll"), TEXT("NoAll"), TEXT("Cancel") };
        case EAppMsgType::YesNoYesAll:
            return { TEXT("Yes"), TEXT("No"), TEXT("YesAll") };
        default:
            return { TEXT("Ok") };
        }
    }

    const TCHAR* ReturnTypeToName(EAppReturnType::Type ReturnType)
    {
        switch (ReturnType)
        {
        case EAppReturnType::No: return TEXT("No");
        case EAppReturnType::Yes: return TEXT("Yes");
        case EAppReturnType::YesAll: return TEXT("YesAll");
        case EAppReturnType::NoAll: return TEXT("NoAll");
        case EAppReturnType::Cancel: return TEXT("Cancel");
        case EAppReturnType::Ok: return TEXT("Ok");
        case EAppReturnType::Retry: return TEXT("Retry");
        case EAppReturnType::Continue: return TEXT("Continue");
        default: return TEXT("No");
        }
    }

    EAppReturnType::Type SafeDefaultForMessageType(EAppMsgType::Type MessageType)
    {
        switch (MessageType)
        {
        case EAppMsgType::Ok:
            return EAppReturnType::Ok;
        case EAppMsgType::YesNo:
        case EAppMsgType::YesNoYesAllNoAll:
        case EAppMsgType::YesNoYesAll:
            return EAppReturnType::No;
        case EAppMsgType::OkCancel:
        case EAppMsgType::YesNoCancel:
        case EAppMsgType::CancelRetryContinue:
        case EAppMsgType::YesNoYesAllNoAllCancel:
            return EAppReturnType::Cancel;
        default:
            return EAppReturnType::No;
        }
    }

    bool TryParseReturnChoice(const FString& RawChoice, EAppMsgType::Type MessageType, EAppReturnType::Type& OutResult)
    {
        FString Token = RawChoice;
        Token.TrimStartAndEndInline();
        Token.ReplaceInline(TEXT("_"), TEXT(""));
        Token.ReplaceInline(TEXT("-"), TEXT(""));
        Token.ReplaceInline(TEXT(" "), TEXT(""));
        if (Token.IsEmpty())
        {
            return false;
        }

        EAppReturnType::Type Candidate = EAppReturnType::No;
        if (Token.Equals(TEXT("Yes"), ESearchCase::IgnoreCase) || Token.Equals(TEXT("True"), ESearchCase::IgnoreCase))
        {
            Candidate = (MessageType == EAppMsgType::Ok || MessageType == EAppMsgType::OkCancel)
                ? EAppReturnType::Ok
                : EAppReturnType::Yes;
        }
        else if (Token.Equals(TEXT("No"), ESearchCase::IgnoreCase) || Token.Equals(TEXT("False"), ESearchCase::IgnoreCase))
        {
            Candidate = (MessageType == EAppMsgType::OkCancel)
                ? EAppReturnType::Cancel
                : EAppReturnType::No;
        }
        else if (Token.Equals(TEXT("Ok"), ESearchCase::IgnoreCase))
        {
            Candidate = (MessageType == EAppMsgType::YesNo || MessageType == EAppMsgType::YesNoCancel
                || MessageType == EAppMsgType::YesNoYesAllNoAll || MessageType == EAppMsgType::YesNoYesAllNoAllCancel
                || MessageType == EAppMsgType::YesNoYesAll)
                ? EAppReturnType::Yes
                : EAppReturnType::Ok;
        }
        else if (Token.Equals(TEXT("Cancel"), ESearchCase::IgnoreCase))
        {
            Candidate = EAppReturnType::Cancel;
        }
        else if (Token.Equals(TEXT("YesAll"), ESearchCase::IgnoreCase))
        {
            Candidate = EAppReturnType::YesAll;
        }
        else if (Token.Equals(TEXT("NoAll"), ESearchCase::IgnoreCase))
        {
            Candidate = EAppReturnType::NoAll;
        }
        else if (Token.Equals(TEXT("Retry"), ESearchCase::IgnoreCase))
        {
            Candidate = EAppReturnType::Retry;
        }
        else if (Token.Equals(TEXT("Continue"), ESearchCase::IgnoreCase))
        {
            Candidate = EAppReturnType::Continue;
        }
        else
        {
            return false;
        }

        const FString CandidateName = ReturnTypeToName(Candidate);
        if (!MessageTypeToOptions(MessageType).Contains(CandidateName))
        {
            return false;
        }

        OutResult = Candidate;
        return true;
    }

    EAppReturnType::Type HandleSuppressedModalDialog(
        EAppMsgCategory InCategory,
        EAppMsgType::Type InMessageType,
        const FText& InMessage,
        const FText& InTitle)
    {
        if (!IsInGameThread())
        {
            if (GbModalDialogSuppressActive.Load())
            {
                const EAppReturnType::Type SafeResult = SafeDefaultForMessageType(InMessageType);
                UE_LOG(LogTemp, Warning, TEXT("[SuppressedDialog][OffGameThread] %s | %s -> %s (type=%s)"),
                    *InTitle.ToString(), *InMessage.ToString().Replace(TEXT("\n"), TEXT(" ")),
                    ReturnTypeToName(SafeResult), MessageTypeToName(InMessageType));
                return SafeResult;
            }
            return FPlatformMisc::MessageBoxExt(InMessageType, *InMessage.ToString(), *InTitle.ToString());
        }

        if (GModalDialogSuppressStack.IsEmpty())
        {
            if (GPrevModalMessageDialog.IsBound())
            {
                return GPrevModalMessageDialog.Execute(InCategory, InMessageType, InMessage, InTitle);
            }
            return SafeDefaultForMessageType(InMessageType);
        }

        FModalDialogSuppressFrame& Frame = GModalDialogSuppressStack.Last();
        const FString TitleStr = InTitle.ToString();
        const FString MessageStr = InMessage.ToString();

        EAppReturnType::Type Result = SafeDefaultForMessageType(InMessageType);
        bool bMatchedPreset = false;
        const TCHAR* RuleNote = TEXT("");

        // Longest-substring match (case-insensitive against title or message).
        // Never depend on TMap iteration order: equal-length conflicts or invalid choices fall back safely.
        int32 BestLen = 0;
        TArray<const TPair<FString, FString>*> BestRules;
        for (const TPair<FString, FString>& Rule : Frame.AnswerRules)
        {
            if (Rule.Key.IsEmpty())
            {
                continue;
            }
            if (TitleStr.Contains(Rule.Key, ESearchCase::IgnoreCase)
                || MessageStr.Contains(Rule.Key, ESearchCase::IgnoreCase))
            {
                const int32 Len = Rule.Key.Len();
                if (Len > BestLen)
                {
                    BestLen = Len;
                    BestRules.Reset();
                    BestRules.Add(&Rule);
                }
                else if (Len == BestLen)
                {
                    BestRules.Add(&Rule);
                }
            }
        }

        if (BestRules.Num() > 0)
        {
            bool bValid = true;
            bool bConflict = false;
            EAppReturnType::Type Chosen = Result;
            for (int32 Idx = 0; Idx < BestRules.Num(); ++Idx)
            {
                EAppReturnType::Type Parsed = Result;
                if (!TryParseReturnChoice(BestRules[Idx]->Value, InMessageType, Parsed))
                {
                    bValid = false;
                    RuleNote = TEXT(", invalid_rule");
                    break;
                }
                if (Idx == 0)
                {
                    Chosen = Parsed;
                }
                else if (Parsed != Chosen)
                {
                    bConflict = true;
                    RuleNote = TEXT(", ambiguous_rule");
                    break;
                }
            }
            if (bValid && !bConflict)
            {
                Result = Chosen;
                bMatchedPreset = true;
            }
        }

        FMineprepSuppressedDialog Record;
        Record.Title = TitleStr;
        Record.Message = MessageStr;
        Record.MessageType = MessageTypeToName(InMessageType);
        Record.Options = MessageTypeToOptions(InMessageType);
        Record.Returned = ReturnTypeToName(Result);
        Record.bMatchedPreset = bMatchedPreset;
        Frame.Records.Add(Record);

        UE_LOG(LogTemp, Warning, TEXT("[SuppressedDialog] %s | %s -> %s (type=%s, preset=%s%s)"),
            *TitleStr, *MessageStr.Replace(TEXT("\n"), TEXT(" ")),
            *Record.Returned, *Record.MessageType,
            bMatchedPreset ? TEXT("true") : TEXT("false"), RuleNote);

        return Result;
    }

    void RestoreModalDialogDelegateIfIdle()
    {
        if (GbModalDialogDelegateHooked && GModalDialogSuppressStack.IsEmpty())
        {
            GbModalDialogSuppressActive.Store(false);
            FCoreDelegates::ModalMessageDialog = GPrevModalMessageDialog;
            GPrevModalMessageDialog.Unbind();
            GbModalDialogDelegateHooked = false;
        }
    }
}

int32 Umineprep::PushModalDialogSuppressor(const TMap<FString, FString>& AnswerRules)
{
    if (!IsInGameThread())
    {
        UE_LOG(LogTemp, Warning, TEXT("[Mineprep] PushModalDialogSuppressor must be called on the game thread."));
        return -1;
    }

    if (!GbModalDialogDelegateHooked)
    {
        GPrevModalMessageDialog = FCoreDelegates::ModalMessageDialog;
        FCoreDelegates::ModalMessageDialog.BindStatic(&HandleSuppressedModalDialog);
        GbModalDialogDelegateHooked = true;
    }

    FModalDialogSuppressFrame& Frame = GModalDialogSuppressStack.AddDefaulted_GetRef();
    Frame.AnswerRules = AnswerRules;
    GbModalDialogSuppressActive.Store(true);
    return GModalDialogSuppressStack.Num();
}

TArray<FMineprepSuppressedDialog> Umineprep::PopModalDialogSuppressor()
{
    TArray<FMineprepSuppressedDialog> OutRecords;
    if (!IsInGameThread())
    {
        UE_LOG(LogTemp, Warning, TEXT("[Mineprep] PopModalDialogSuppressor must be called on the game thread."));
        return OutRecords;
    }

    if (!GModalDialogSuppressStack.IsEmpty())
    {
        OutRecords = MoveTemp(GModalDialogSuppressStack.Last().Records);
        GModalDialogSuppressStack.Pop();
    }

    RestoreModalDialogDelegateIfIdle();
    return OutRecords;
}

void Umineprep::ResetModalDialogSuppression()
{
    if (!IsInGameThread())
    {
        return;
    }

    GModalDialogSuppressStack.Reset();
    RestoreModalDialogDelegateIfIdle();
}

