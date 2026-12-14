// Copyright Epic Games, Inc. All Rights Reserved.
#pragma once

#include "MoviePipelineImagePassBase.h"
#include "MoviePipelinePanoramicBlenderBase.h"
#include "Templates/PimplPtr.h"
#include "MoviePipelinePanoramicPass.generated.h"

/** Stereo output format options */
UENUM(BlueprintType)
enum class EStereoOutputFormat : uint8
{
	/** Output separate left and right eye images */
	Separate UMETA(DisplayName = "Separate (L/R)"),
	/** Output single image with left and right side by side */
	SideBySide UMETA(DisplayName = "Side by Side"),
	/** Output single image with left on top and right on bottom */
	TopBottom UMETA(DisplayName = "Top/Bottom"),
	/** Output single anaglyph image (red-cyan) */
	Anaglyph UMETA(DisplayName = "Anaglyph (Red-Cyan)")
};

/** Panoramic output projection type */
UENUM(BlueprintType)
enum class EPanoramicProjectionType : uint8
{
	/** Standard 360x180 Equirectangular (ERP) projection */
	Equirectangular360 UMETA(DisplayName = "Equirectangular 360 (ERP)"),
	/** VR180 Half-Equirectangular (180x180, Longitude [-90, +90], Latitude [-90, +90]) */
	Equirectangular180 UMETA(DisplayName = "Equirectangular 180 (VR180 / HEQ)"),
	/** Custom longitude/latitude Equirectangular projection */
	EquirectangularCustom UMETA(DisplayName = "Equirectangular Custom Range"),
	/** Equidistant circular fisheye (r proportional to angle; e.g. 180 deg for Apple Immersive / fulldome) */
	FisheyeEquidistant UMETA(DisplayName = "Fisheye Equidistant"),
	/** Equisolid-angle circular fisheye (r proportional to 2*sin(angle/2)) */
	FisheyeEquisolid UMETA(DisplayName = "Fisheye Equisolid"),
	/** Single front 90x90 Equiangular Cubemap (EAC) face */
	EquiangularCubemapFace UMETA(DisplayName = "Equiangular Cubemap Face"),
	/** Central Cylindrical projection (horizontal angle x vertical tan(pitch)) */
	CentralCylindrical UMETA(DisplayName = "Central Cylindrical"),
	/** Mirror Ball spherical reflection projection */
	MirrorBall UMETA(DisplayName = "Mirror Ball")
};

/** Panoramic multi-view capture geometry */
UENUM(BlueprintType)
enum class EPanoramicCaptureLayout : uint8
{
	/** Traditional Pitch x Yaw perspective pane grid (supports Mono and Stereo ODS with rotating eye IPD) */
	PaneGrid UMETA(DisplayName = "Pane Grid (ODS)"),
	/** Orthogonal Cubemap faces (6 faces for 360 deg, 5 faces for front hemisphere <=180 deg, 1 face for <=90 deg).
	 *  In Stereo mode, renders Fixed-IPD Dual Cubemap (10 faces total for VR180, single optical center per eye). */
	Cubemap UMETA(DisplayName = "Cubemap (6/5 Faces, Fixed Stereo)")
};

/** Seam & coverage diagnostic visualization mode */
UENUM(BlueprintType)
enum class EPanoramicDiagnosticMode : uint8
{
	/** Normal blended color output */
	None UMETA(DisplayName = "None (Normal Render)"),
	/** False-color dominant contributing pane ID (bright red = zero coverage hole) */
	DominantPane UMETA(DisplayName = "Diagnostic: Dominant Pane ID"),
	/** Accumulated blend weight heatmap (bright red = zero coverage hole) */
	TotalWeight UMETA(DisplayName = "Diagnostic: Total Weight & Holes"),
	/** Linear luminance discrepancy across overlapping panes (bright yellow/red = seam mismatch, blue = hole) */
	SeamDifference UMETA(DisplayName = "Diagnostic: Overlap Seam Diff")
};

class FCanvas;
class FOpenColorIODisplayExtension;

class UTextureRenderTarget2D;
struct FImageOverlappedAccumulator;
class FSceneViewFamily;
class FSceneView;
struct FAccumulatorPool;
struct FSceneViewStateSystemMemoryMirror;

struct FPanoPane : public UMoviePipelineImagePassBase::IViewCalcPayload
{
	// Need to split the shared data (between MoviePipeline and MovieGraph) and want to
	// avoid multiple inheritance in this struct.
	UE::MoviePipeline::FPanoramicPane Data;

	// Gimbal-lock-free quaternions for both GPU view matrix and CPU blender inverse projection.
	FQuat CameraQuat = FQuat::Identity;
	FQuat PrevCameraQuat = FQuat::Identity;
	FQuat CameraLocalQuat = FQuat::Identity;

	// Flat pane index within this eye (0 .. NumPanesPerEye - 1)
	int32 PaneIndex = 0;
	int32 NumPanesPerEye = 1;
	int32 ViewStateIndex = 0;
	bool bIsCubemapFace = false;
	// +1 = Zenith (+Z) mono pole cap, -1 = Nadir (-Z) mono pole cap, 0 = normal grid/cubemap pane
	int8 PoleCapSign = 0;
	// True when a single mono pole cap render is shared by both Left and Right eyes in Stereo ODS Pole Merge
	bool bIsSharedStereoPoleCap = false;
	float ProjectionOffsetX = 0.0f;
};

struct FPanoramicImagePixelDataPayload : public FImagePixelDataPayload
{
	virtual TSharedRef<FImagePixelDataPayload> Copy() const override
	{
		return MakeShared<FPanoramicImagePixelDataPayload>(*this);
	}
		
	virtual FIntPoint GetAccumulatorSize() const override
	{
		return Pane.Data.Resolution;
	}

	virtual FIntPoint GetOverlapPaddedSize() const override
	{
		return Pane.Data.Resolution;
	}

	virtual bool GetOverlapPaddedSizeIsValid(const FIntPoint InRawSize) const override
	{
		// Panoramic images don't support any additional padding/overlap.
		return InRawSize == Pane.Data.Resolution;
	}

	virtual void GetWeightFunctionParams(MoviePipeline::FTileWeight1D& WeightFunctionX, MoviePipeline::FTileWeight1D& WeightFunctionY) const override
	{
		// 
		WeightFunctionX.InitHelper(0, Pane.Data.Resolution.X, 0);
		WeightFunctionY.InitHelper(0, Pane.Data.Resolution.Y, 0);
	}

	FPanoPane Pane;
};
	
/**
* Generates a panoramic image (potentially in stereo, stored top/bottom in the final sheet) in equirectangular projection space.
* Each render is a traditional 2D render and then they are blended together afterwards. For each horizontal step we render n
* many vertical steps. Each of these renders is called a 'Pane' to avoid confusion with the High Resolution 'Tiles' which only apply to 2D.
*/
UCLASS(BlueprintType)
class MOVIEPIPELINEMASKRENDERPASS_API UMoviePipelinePanoramicPass final : public UMoviePipelineImagePassBase
{
	GENERATED_BODY()

public:
	UMoviePipelinePanoramicPass();
	
protected:
	// UMoviePipelineRenderPass API
	virtual void SetupImpl(const MoviePipeline::FMoviePipelineRenderPassInitSettings& InPassInitSettings) override;
	virtual void RenderSample_GameThreadImpl(const FMoviePipelineRenderPassMetrics& InSampleState) override;
	virtual void TeardownImpl() override;
#if WITH_EDITOR
	virtual FText GetDisplayText() const override { return NSLOCTEXT("MovieRenderPipeline", "PanoramicRenderPassSetting_DisplayName", "Panoramic Rendering"); }
#endif
	virtual void MoviePipelineRenderShowFlagOverride(FEngineShowFlags& OutShowFlag) override;
	virtual void GatherOutputPassesImpl(TArray<FMoviePipelinePassIdentifier>& ExpectedRenderPasses) override;
	virtual bool IsAntiAliasingSupported() const { return true; }
	virtual int32 GetOutputFileSortingOrder() const override { return 1; }
	virtual FSceneViewStateInterface* GetSceneViewStateInterface(IViewCalcPayload* OptPayload) override;
	virtual FSceneViewStateInterface* GetExposureSceneViewStateInterface(IViewCalcPayload* OptPayload, int32 CubeFaceIndex) override;
	virtual void AddViewExtensions(FSceneViewFamilyContext& InContext, FMoviePipelineRenderPassMetrics& InOutSampleState) override;
	virtual bool IsAutoExposureAllowed(const FMoviePipelineRenderPassMetrics& InSampleState) const override { return AutoExposureViewStates.Num() > 0; }
	virtual FSceneView* GetSceneViewForSampleState(FSceneViewFamily* ViewFamily, FMoviePipelineRenderPassMetrics& InOutSampleState, IViewCalcPayload* OptPayload = nullptr) override;
	virtual TWeakObjectPtr<UTextureRenderTarget2D> GetOrCreateViewRenderTarget(const FIntPoint& InSize, IViewCalcPayload* OptPayload = nullptr) override;
	virtual TSharedPtr<FMoviePipelineSurfaceQueue, ESPMode::ThreadSafe> GetOrCreateSurfaceQueue(const FIntPoint& InSize, IViewCalcPayload* OptPayload = nullptr) override;
	// ~UMoviePipelineRenderPass

	// FGCObject Interface
	static void AddReferencedObjects(UObject* InThis, FReferenceCollector& Collector);
	// ~FGCObject Interface

	// UObject Interface
	virtual void BeginDestroy() override;
	// ~UObject Interface

	void ReleaseViewStates();
	void ScheduleReadbackAndAccumulation(const FMoviePipelineRenderPassMetrics& InSampleState, const FPanoPane& InPane, FCanvas& InCanvas);
	void GetFieldOfView(float& OutHorizontal, float& OutVertical, const bool bInStereo) const;
	FIntPoint GetPaneResolution(const FIntPoint& InSize) const;
	FIntPoint GetFrontResolution(FIntPoint Base) const;
	FIntPoint GetPayloadPaneResolution(const FIntPoint& InSize, IViewCalcPayload* OptPayload) const;
	void GetEffectiveAngularBounds(float& OutLonMin, float& OutLonMax, float& OutLatMin, float& OutLatMax) const;
	void GetActiveCubemapFaces(TArray<int32>& OutFaceIndices) const;
	void GetActiveODSPoleCaps(TArray<int32>& OutPoleCapSigns) const;
	float GetPoleCapFOV() const;
	FIntPoint GetPoleCapResolution(const FIntPoint& InPaneResolution) const;
	int32 GetNumPanesPerEye() const;
	int32 ComputeViewStateIndex(int32 VerticalStepIndex, int32 HorizontalStepIndex, int32 PaneIndex, int32 EyeIndex) const;

	virtual void UpdateTelemetry(FMoviePipelineShotRenderTelemetry* InTelemetry) const override;

public:

	/** Output panoramic projection type (360 ERP, VR180 HEQ, Fisheye, EAC, Cylindrical, Mirror Ball). */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Panoramic Settings")
	EPanoramicProjectionType ProjectionType = EPanoramicProjectionType::Equirectangular360;

	/** Multi-view capture layout: PaneGrid (ODS) or Cubemap (6/5 faces; Fixed-IPD Dual Cubemap in stereo). */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Panoramic Settings")
	EPanoramicCaptureLayout CaptureLayout = EPanoramicCaptureLayout::PaneGrid;

	/** Cubemap face FOV in degrees when CaptureLayout == Cubemap (e.g. 92.8 = 5% overscan, 96, 100).
	 *  Central 90 deg angular pixel density is preserved by scaling face resolution proportionally to tan(FOV/2). */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Panoramic Settings", meta = (EditCondition = "CaptureLayout == EPanoramicCaptureLayout::Cubemap", ClampMin = "90.0", ClampMax = "130.0"))
	float CubemapFaceFOV = 96.0f;

	/** VR180 cubemap only. Both eyes use the same scale on the forward face. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category="Panoramic Settings", meta=(ClampMin="1", ClampMax="2"))
	float FrontFaceScale = 1.0f;

	/** Custom longitude range in degrees (used by EquirectangularCustom and CentralCylindrical). */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, AdvancedDisplay, Category = "Panoramic Settings", meta = (ClampMin = "-180.0", ClampMax = "180.0"))
	float LongitudeMin = -180.0f;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, AdvancedDisplay, Category = "Panoramic Settings", meta = (ClampMin = "-180.0", ClampMax = "180.0"))
	float LongitudeMax = 180.0f;

	/** Custom latitude range in degrees (used by EquirectangularCustom and CentralCylindrical). */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, AdvancedDisplay, Category = "Panoramic Settings", meta = (ClampMin = "-90.0", ClampMax = "90.0"))
	float LatitudeMin = -90.0f;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, AdvancedDisplay, Category = "Panoramic Settings", meta = (ClampMin = "-90.0", ClampMax = "90.0"))
	float LatitudeMax = 90.0f;

	/** Full field of view in degrees for Fisheye projections (e.g. 180 for VR180 / Apple Immersive / fulldome). */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, AdvancedDisplay, Category = "Panoramic Settings", meta = (ClampMin = "10.0", ClampMax = "360.0"))
	float FisheyeFOV = 180.0f;

	/**
	* How many different renders should the horizontal view be broken into (PaneGrid layout)? Higher numbers are less distorted but longer to render.
	*/
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Panoramic Settings", meta = (UIMin = "1", ClampMin = "1"))
	int32 NumHorizontalSteps;
	
	/**
	* How many different renders should the vertical view be broken into (PaneGrid layout)? Higher numbers are less distorted but longer to render.
	* This is typically less than horizontal as the vertical poles of an image will always have distortion in equirectangular projections.
	*/
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Panoramic Settings", meta = (UIMin = "1", ClampMin = "1"))
	int32 NumVerticalSteps;

	/**
	* Should the Pitch, Yaw and Roll of the camera be respected? If false, only the location will be taken from the camera.
	*/
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Panoramic Settings")
	bool bFollowCameraOrientation;
	
	/**
	* Filter used when blending panoramic. Bilinear is fastest (Samples a 2x2 pixel grid) and produces nearly as good results as the others which require sampling 4x4 pixels.
	*/
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Panoramic Settings")
	EMoviePipelinePanoramicFilterType Filter = EMoviePipelinePanoramicFilterType::Bilinear;
	
	/**
	* If true we will capture a stereo panorama. This doubles everything (all render times, memory requirements, etc.)
	* May need a significantly higher number of horizontal steps to look good when viewed in stereo.
	*/
    ///////////////////////////////////////////////////////mineprep
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Panoramic Settings")
	bool bStereo;

	/** If true, only render stereo left/right eye views without panoramic stitching. Requires bStereo to be enabled. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Panoramic Settings", meta = (EditCondition = "bStereo"))
	bool bDisablePanoramic;

	/** Output format for stereo rendering. Requires bStereo to be enabled. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Panoramic Settings", meta = (EditCondition = "bStereo"))
	EStereoOutputFormat StereoOutputFormat;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, AdvancedDisplay, Category = "Panoramic Settings")
	float EyeSeparation;
	
	UPROPERTY(EditAnywhere, BlueprintReadWrite, AdvancedDisplay, Category = "Panoramic Settings")
	float EyeConvergenceDistance;

	/** Renders co-located mono zenith/nadir pole caps in Stereo ODS PaneGrid mode and smoothly crossfades by latitude to true zero eye separation at the poles. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, AdvancedDisplay, Category = "Panoramic Settings", meta = (EditCondition = "bStereo"))
	bool bUsePoleMerge = false;

	/** Pitch angle (degrees) where pole merge begins fading eye separation. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, AdvancedDisplay, Category = "Panoramic Settings", meta = (EditCondition = "bStereo && bUsePoleMerge", ClampMin = "0.0", ClampMax = "89.0"))
	float PoleMergeStartAngle = 50.0f;

	/** Pitch angle (degrees) where eye separation reaches zero. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, AdvancedDisplay, Category = "Panoramic Settings", meta = (EditCondition = "bStereo && bUsePoleMerge", ClampMin = "1.0", ClampMax = "90.0"))
	float PoleMergeEndAngle = 75.0f;

	/**Advance used only. Allows you to override the Horizontal Field of View (if not zero). Can cause crashes or incomplete panoramas.*/
	UPROPERTY(EditAnywhere, BlueprintReadWrite, AdvancedDisplay, Category = "Panoramic Settings")
	float HorzFieldOfView = 0.f;

	/**Advance used only. Allows you to override the Vertical Field of View (if not zero). Can cause crashes or incomplete panoramas.*/
	UPROPERTY(EditAnywhere, BlueprintReadWrite, AdvancedDisplay, Category = "Panoramic Settings")
	float VertFieldOfView = 0.f;

	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Panoramic Settings")
	bool bAccumulatorIncludesAlpha;
	
	/**
	* Should we store the render scene history per individual render? This can consume a great deal of memory with many renders,
	* but enables TAA and other history-based effects (denoisers, auto-exposure, Lumen, etc.) to work.
	*/
	UPROPERTY(EditAnywhere, BlueprintReadWrite, AdvancedDisplay, Category = "Panoramic Settings")
	bool bAllocateHistoryPerPane;

	/*
	* If true, persistent GPU data per panoramic pane is mirrored to system memory, allowing higher resolutions, but increasing render time.
	*/
	UPROPERTY(EditAnywhere, BlueprintReadWrite, Category = "Render Settings")
	bool bPageToSystemMemory;

	/** Share world-space scene state (e.g., GlobalDistanceField) across all panes and auto-exposure cube faces via ShareOrigin(). */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, AdvancedDisplay, Category = "Render Settings")
	bool bShareOriginViewStates = true;

	/** Use corrected stereo ViewState indexing so adjacent horizontal panes do not collide and corrupt TSR/Lumen temporal history. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, AdvancedDisplay, Category = "Render Settings")
	bool bFixStereoViewStateIndex = true;

	/** Legacy 360 stereo behavior: include 360 deg as final yaw step (duplicates 0 deg). Keep false for uniform non-overlapping steps. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, AdvancedDisplay, Category = "Render Settings")
	bool bLegacyInclusiveYawMax = false;

	/** Diagnostic visualization mode for verifying coverage holes, blend weights, and seam luminance discrepancies. */
	UPROPERTY(EditAnywhere, BlueprintReadWrite, AdvancedDisplay, Category = "Render Settings")
	EPanoramicDiagnosticMode DiagnosticMode = EPanoramicDiagnosticMode::None;

protected:
	TSharedPtr<FAccumulatorPool, ESPMode::ThreadSafe> AccumulatorPool;

	// ToDo: One per high-res tile per pano-pane?
	TArray<FSceneViewStateReference> OptionalPaneViewStates;

	// When using an auto exposure render pass, holds view states for 6 cube faces
	TArray<FSceneViewStateReference> AutoExposureViewStates;

	/** The lifetime of this SceneViewExtension is only during the rendering process. It is destroyed as part of TearDown. */
	TSharedPtr<FOpenColorIODisplayExtension, ESPMode::ThreadSafe> OCIOSceneViewExtension;

	TSharedPtr<MoviePipeline::IMoviePipelineOutputMerger> PanoramicOutputBlender;
	bool bHasWarnedSettings;

	TPimplPtr<FSceneViewStateSystemMemoryMirror> SystemMemoryMirror;
};
