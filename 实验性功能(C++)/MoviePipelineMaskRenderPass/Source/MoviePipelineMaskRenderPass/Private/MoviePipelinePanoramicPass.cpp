// Copyright Epic Games, Inc. All Rights Reserved.

#include "MoviePipelinePanoramicPass.h"
#include "CanvasTypes.h"
#include "Engine/TextureRenderTarget2D.h"
#include "Math/InverseRotationMatrix.h"
#include "Math/QuatRotationTranslationMatrix.h"
#include "SceneManagement.h"
#include "MoviePipelineSurfaceReader.h"
#include "SceneView.h"
#include "GameFramework/PlayerController.h"
#include "EngineModule.h"
#include "MovieRenderOverlappedImage.h"
#include "MoviePipelineOutputBuilder.h"
#include "MoviePipelinePanoramicBlender.h"
#include "MoviePipelineTelemetry.h"
#include "OpenColorIODisplayExtension.h"
#include "TextureResource.h"
#include "SceneUtils.h"
#include "Camera/CameraComponent.h"
#include "MoviePipelineUtils.h"
#include "RHIGlobals.h"

#include UE_INLINE_GENERATED_CPP_BY_NAME(MoviePipelinePanoramicPass)

UMoviePipelinePanoramicPass::UMoviePipelinePanoramicPass()
	: UMoviePipelineImagePassBase()
	, ProjectionType(EPanoramicProjectionType::Equirectangular360)
	, CaptureLayout(EPanoramicCaptureLayout::PaneGrid)
	, CubemapFaceFOV(96.0f)
	, LongitudeMin(-180.0f)
	, LongitudeMax(180.0f)
	, LatitudeMin(-90.0f)
	, LatitudeMax(90.0f)
	, FisheyeFOV(180.0f)
	, NumHorizontalSteps(5)
	, NumVerticalSteps(3)
	, bFollowCameraOrientation(true)
	, bStereo(false)
	, bDisablePanoramic(false)
	, StereoOutputFormat(EStereoOutputFormat::Separate)
	, EyeSeparation(3.0f)
	, EyeConvergenceDistance(1000000000.f)
	, bUsePoleMerge(false)
	, PoleMergeStartAngle(50.0f)
	, PoleMergeEndAngle(75.0f)
	, bAccumulatorIncludesAlpha(false)
	, bAllocateHistoryPerPane(true)
	, bPageToSystemMemory(false)
	, bShareOriginViewStates(true)
	, bFixStereoViewStateIndex(true)
	, bLegacyInclusiveYawMax(false)
	, DiagnosticMode(EPanoramicDiagnosticMode::None)
	, bHasWarnedSettings(false)
{
	PassIdentifier = FMoviePipelinePassIdentifier("Panoramic");
}

namespace
{
	TArray<float> DistributeValuesInInterval(float InMin, float InMax, int32 InNumDivisions, bool bInInclusiveMax)
	{
		TArray<float> Results;
		const int32 Count = FMath::Max(InNumDivisions, 1);
		Results.Reserve(Count);

		if (Count == 1 && bInInclusiveMax)
		{
			Results.Add(0.5f * (InMin + InMax));
			return Results;
		}

		const float Delta = (InMax - InMin) / static_cast<float>(FMath::Max(bInInclusiveMax ? Count - 1 : Count, 1));
		float CurrentValue = InMin;
		for (int32 Index = 0; Index < Count; ++Index)
		{
			Results.Add(CurrentValue);
			CurrentValue += Delta;
		}
		return Results;
	}

	/** Cell-centered distribution inside [InMin, InMax] (e.g. 3 steps in [-90, 90] -> -60, 0, +60; 5 steps -> -72, -36, 0, +36, +72). */
	TArray<float> DistributeCellCentersInInterval(float InMin, float InMax, int32 InNumDivisions)
	{
		TArray<float> Results;
		const int32 Count = FMath::Max(InNumDivisions, 1);
		Results.Reserve(Count);

		const float Step = (InMax - InMin) / static_cast<float>(Count);
		for (int32 Index = 0; Index < Count; ++Index)
		{
			Results.Add(InMin + Step * (static_cast<float>(Index) + 0.5f));
		}
		return Results;
	}

	/**
	 * Orthonormal local rotations for the 6 cubemap faces in UE camera space (+X Forward, +Y Right, +Z Up).
	 * 0: Front (+X), 1: Right (+Y), 2: Left (-Y), 3: Up (+Z), 4: Down (-Z), 5: Back (-X).
	 */
	FQuat GetCubemapFaceLocalQuat(int32 FaceIndex)
	{
		switch (FaceIndex)
		{
		case 0: // Front (+X)
			return FQuat::Identity;
		case 1: // Right (+Y)
			return FQuat(FVector::UnitZ(), HALF_PI);
		case 2: // Left (-Y)
			return FQuat(FVector::UnitZ(), -HALF_PI);
		case 3: // Up (+Z): negative rotation around +Y pitches +X upward to +Z
			return FQuat(FVector::UnitY(), -HALF_PI);
		case 4: // Down (-Z): positive rotation around +Y pitches +X downward to -Z
			return FQuat(FVector::UnitY(), HALF_PI);
		case 5: // Back (-X)
			return FQuat(FVector::UnitZ(), PI);
		default:
			return FQuat::Identity;
		}
	}

	float ComputePoleMergeScale(float AbsPitchDeg, bool bUsePoleMerge, float StartAngle, float EndAngle)
	{
		if (!bUsePoleMerge)
		{
			return 1.0f;
		}
		const float ClampedStart = FMath::Clamp(StartAngle, 0.0f, 89.0f);
		const float ClampedEnd = FMath::Clamp(FMath::Max(EndAngle, ClampedStart + 0.5f), 0.5f, 90.0f);
		if (AbsPitchDeg <= ClampedStart)
		{
			return 1.0f;
		}
		if (AbsPitchDeg >= ClampedEnd)
		{
			return 0.0f;
		}
		const float T = (AbsPitchDeg - ClampedStart) / (ClampedEnd - ClampedStart);
		return 1.0f - (T * T * (3.0f - 2.0f * T));
	}

	/** Minimum value of g(lon) = max(|cos(lon)|, |sin(lon)|) over [LonMinDeg, LonMaxDeg]. */
	float MinMaxAbsCosSinInLonRange(float LonMinDeg, float LonMaxDeg)
	{
		auto EvalG = [](float Deg) -> float
		{
			const float Rad = FMath::DegreesToRadians(Deg);
			return FMath::Max(FMath::Abs(FMath::Cos(Rad)), FMath::Abs(FMath::Sin(Rad)));
		};

		float MinVal = FMath::Min(EvalG(LonMinDeg), EvalG(LonMaxDeg));
		// Global minima of max(|cos|, |sin|) occur at odd multiples of 45 deg (value = sqrt(2)/2).
		static constexpr float CriticalLons[] = { -135.0f, -45.0f, 45.0f, 135.0f };
		for (float CritLon : CriticalLons)
		{
			if (CritLon >= LonMinDeg && CritLon <= LonMaxDeg)
			{
				MinVal = FMath::Min(MinVal, UE_HALF_SQRT_2);
			}
		}
		return MinVal;
	}

	/** Exact intersection test between spherical rectangle [LonMin, LonMax] x [LatMin, LatMax] and a cubemap face of half-tangent BoundTan. */
	bool DoesSphericalRectIntersectCubemapFace(
		int32 FaceIndex,
		float LonMinDeg,
		float LonMaxDeg,
		float LatMinDeg,
		float LatMaxDeg,
		float BoundTan)
	{
		if (FaceIndex == 3) // Up (+Z)
		{
			if (LatMaxDeg <= 0.0f)
			{
				return false;
			}
			if (LatMaxDeg >= 89.99f)
			{
				return true;
			}
			const float MinG = MinMaxAbsCosSinInLonRange(LonMinDeg, LonMaxDeg);
			return (FMath::Tan(FMath::DegreesToRadians(LatMaxDeg)) * BoundTan) >= (MinG - 1e-4f);
		}
		if (FaceIndex == 4) // Down (-Z)
		{
			if (LatMinDeg >= 0.0f)
			{
				return false;
			}
			if (LatMinDeg <= -89.99f)
			{
				return true;
			}
			const float MinG = MinMaxAbsCosSinInLonRange(LonMinDeg, LonMaxDeg);
			return (FMath::Tan(FMath::DegreesToRadians(-LatMinDeg)) * BoundTan) >= (MinG - 1e-4f);
		}

		// Horizontal faces: Front (0 deg), Right (+90 deg), Left (-90 deg), Back (180 deg)
		float CenterLonDeg = 0.0f;
		switch (FaceIndex)
		{
		case 0: CenterLonDeg = 0.0f; break;
		case 1: CenterLonDeg = 90.0f; break;
		case 2: CenterLonDeg = -90.0f; break;
		case 5: CenterLonDeg = 180.0f; break;
		default: return false;
		}

		const float HalfAngleDeg = FMath::RadiansToDegrees(FMath::Atan(BoundTan));
		float MinDeltaDeg = 360.0f;
		static constexpr float Shifts[] = { -360.0f, 0.0f, 360.0f };
		for (float Shift : Shifts)
		{
			const float C = CenterLonDeg + Shift;
			if (C >= LonMinDeg && C <= LonMaxDeg)
			{
				MinDeltaDeg = 0.0f;
				break;
			}
			const float Dist = FMath::Min(FMath::Abs(C - LonMinDeg), FMath::Abs(C - LonMaxDeg));
			MinDeltaDeg = FMath::Min(MinDeltaDeg, Dist);
		}

		if (MinDeltaDeg > HalfAngleDeg + 1e-3f)
		{
			return false;
		}

		const float BestCosLon = FMath::Cos(FMath::DegreesToRadians(MinDeltaDeg));
		const float MinAbsLatDeg = (LatMinDeg <= 0.0f && LatMaxDeg >= 0.0f)
			? 0.0f
			: FMath::Min(FMath::Abs(LatMinDeg), FMath::Abs(LatMaxDeg));
		const float MaxReachableLatDeg = FMath::RadiansToDegrees(FMath::Atan(BoundTan * BestCosLon));
		return MinAbsLatDeg <= (MaxReachableLatDeg + 1e-3f);
	}
} // anonymous namespace

void UMoviePipelinePanoramicPass::GetEffectiveAngularBounds(float& OutLonMin, float& OutLonMax, float& OutLatMin, float& OutLatMax) const
{
	switch (ProjectionType)
	{
	case EPanoramicProjectionType::Equirectangular180:
		OutLonMin = -90.0f;
		OutLonMax = 90.0f;
		OutLatMin = -90.0f;
		OutLatMax = 90.0f;
		break;

	case EPanoramicProjectionType::EquirectangularCustom:
	case EPanoramicProjectionType::CentralCylindrical:
		OutLonMin = FMath::Clamp(LongitudeMin, -180.0f, 180.0f);
		OutLonMax = FMath::Clamp(LongitudeMax, -180.0f, 180.0f);
		if (OutLonMax <= OutLonMin)
		{
			OutLonMin = -180.0f;
			OutLonMax = 180.0f;
		}
		OutLatMin = FMath::Clamp(LatitudeMin, -90.0f, 90.0f);
		OutLatMax = FMath::Clamp(LatitudeMax, -90.0f, 90.0f);
		if (OutLatMax <= OutLatMin)
		{
			OutLatMin = -90.0f;
			OutLatMax = 90.0f;
		}
		break;

	case EPanoramicProjectionType::FisheyeEquidistant:
	case EPanoramicProjectionType::FisheyeEquisolid:
	{
		const float HalfFOV = FMath::Clamp(FisheyeFOV, 10.0f, 360.0f) * 0.5f;
		if (HalfFOV <= 90.0f)
		{
			OutLonMin = -HalfFOV;
			OutLonMax = HalfFOV;
			OutLatMin = -HalfFOV;
			OutLatMax = HalfFOV;
		}
		else
		{
			OutLonMin = -180.0f;
			OutLonMax = 180.0f;
			OutLatMin = -90.0f;
			OutLatMax = 90.0f;
		}
		break;
	}

	case EPanoramicProjectionType::EquiangularCubemapFace:
		OutLonMin = -45.0f;
		OutLonMax = 45.0f;
		OutLatMin = -45.0f;
		OutLatMax = 45.0f;
		break;

	case EPanoramicProjectionType::Equirectangular360:
	case EPanoramicProjectionType::MirrorBall:
	default:
		OutLonMin = -180.0f;
		OutLonMax = 180.0f;
		OutLatMin = -90.0f;
		OutLatMax = 90.0f;
		break;
	}
}

void UMoviePipelinePanoramicPass::GetActiveCubemapFaces(TArray<int32>& OutFaceIndices) const
{
	OutFaceIndices.Reset();

	switch (ProjectionType)
	{
	case EPanoramicProjectionType::Equirectangular360:
	case EPanoramicProjectionType::MirrorBall:
		OutFaceIndices = { 0, 1, 2, 3, 4, 5 };
		return;

	case EPanoramicProjectionType::Equirectangular180:
		// Front hemisphere [-90, +90] x [-90, +90] is 100% covered by Front, Right, Left, Up, Down (no Back face needed).
		OutFaceIndices = { 0, 1, 2, 3, 4 };
		return;

	case EPanoramicProjectionType::EquiangularCubemapFace:
		OutFaceIndices = { 0 };
		return;

	case EPanoramicProjectionType::FisheyeEquidistant:
	case EPanoramicProjectionType::FisheyeEquisolid:
	{
		const float HalfFOV = FMath::Clamp(FisheyeFOV, 10.0f, 360.0f) * 0.5f;
		OutFaceIndices.Add(0); // Front
		if (HalfFOV >= 45.0f - 0.01f)
		{
			OutFaceIndices.Add(1); // Right
			OutFaceIndices.Add(2); // Left
			OutFaceIndices.Add(3); // Up
			OutFaceIndices.Add(4); // Down
		}
		// Back face corners enter the FOV cone at 180 - atan(sqrt(2)) ~= 125.26 deg half-angle.
		const float BackFaceThresholdDeg = 180.0f - FMath::RadiansToDegrees(FMath::Atan(UE_SQRT_2));
		if (HalfFOV >= BackFaceThresholdDeg - 0.01f)
		{
			OutFaceIndices.Add(5); // Back
		}
		return;
	}

	case EPanoramicProjectionType::EquirectangularCustom:
	case EPanoramicProjectionType::CentralCylindrical:
	{
		float LonMin, LonMax, LatMin, LatMax;
		GetEffectiveAngularBounds(LonMin, LonMax, LatMin, LatMax);

		const float ClampedFaceFOV = FMath::Clamp(CubemapFaceFOV, 90.0f, 130.0f);
		const float BoundTan = FMath::Max(1.0f, FMath::Tan(FMath::DegreesToRadians(ClampedFaceFOV * 0.5f))) + 1e-3f;

		for (int32 FaceIndex = 0; FaceIndex < 6; ++FaceIndex)
		{
			if (DoesSphericalRectIntersectCubemapFace(FaceIndex, LonMin, LonMax, LatMin, LatMax, BoundTan))
			{
				OutFaceIndices.Add(FaceIndex);
			}
		}
		if (OutFaceIndices.Num() == 0)
		{
			OutFaceIndices.Add(0);
		}
		return;
	}

	default:
		OutFaceIndices = { 0, 1, 2, 3, 4, 5 };
		return;
	}
}

void UMoviePipelinePanoramicPass::GetActiveODSPoleCaps(TArray<int32>& OutPoleCapSigns) const
{
	OutPoleCapSigns.Reset();
	if (!bStereo || bDisablePanoramic || CaptureLayout != EPanoramicCaptureLayout::PaneGrid || !bUsePoleMerge)
	{
		return;
	}

	float LonMin, LonMax, LatMin, LatMax;
	GetEffectiveAngularBounds(LonMin, LonMax, LatMin, LatMax);
	const float StartAngle = FMath::Clamp(PoleMergeStartAngle, 0.0f, 89.0f);

	if (LatMax > StartAngle)
	{
		OutPoleCapSigns.Add(1); // Zenith (+Z)
	}
	if (LatMin < -StartAngle)
	{
		OutPoleCapSigns.Add(-1); // Nadir (-Z)
	}
}

float UMoviePipelinePanoramicPass::GetPoleCapFOV() const
{
	const float ClampedStart = FMath::Clamp(PoleMergeStartAngle, 0.0f, 89.0f);
	// Cover full circle down to StartAngle with a 12-degree total overscan margin so the transition band stays cleanly inside the cap frustum.
	return FMath::Clamp(2.0f * (90.0f - ClampedStart) + 12.0f, 90.0f, 130.0f);
}

FIntPoint UMoviePipelinePanoramicPass::GetPoleCapResolution(const FIntPoint& InPaneResolution) const
{
	// Square resolution ensures equal angular coverage along both cap U and V axes (and reuses the existing RT/SurfaceQueue when panes are already square).
	const int32 Side = FMath::Max(64, FMath::Max(InPaneResolution.X, InPaneResolution.Y));
	return FIntPoint(Side, Side);
}

int32 UMoviePipelinePanoramicPass::GetNumPanesPerEye() const
{
	if (bStereo && bDisablePanoramic)
	{
		return 1;
	}
	if (CaptureLayout == EPanoramicCaptureLayout::Cubemap)
	{
		TArray<int32> ActiveFaces;
		GetActiveCubemapFaces(ActiveFaces);
		return FMath::Max(1, ActiveFaces.Num());
	}
	TArray<int32> ActivePoleCaps;
	GetActiveODSPoleCaps(ActivePoleCaps);
	return FMath::Max(1, NumHorizontalSteps) * FMath::Max(1, NumVerticalSteps) + ActivePoleCaps.Num();
}

int32 UMoviePipelinePanoramicPass::ComputeViewStateIndex(int32 VerticalStepIndex, int32 HorizontalStepIndex, int32 PaneIndex, int32 EyeIndex) const
{
	const int32 NumEyeRenders = bStereo ? 2 : 1;
	const int32 EyeOffset = (EyeIndex < 0) ? 0 : EyeIndex;

	if (bFixStereoViewStateIndex || CaptureLayout == EPanoramicCaptureLayout::Cubemap || (bStereo && bDisablePanoramic))
	{
		return (PaneIndex * NumEyeRenders) + EyeOffset;
	}

	// Legacy UE 5.8 colliding formula (retained behind toggle purely for Round 1 A/B benchmarking).
	const int32 EffectiveH = FMath::Max(1, NumHorizontalSteps);
	return (VerticalStepIndex * EffectiveH * NumEyeRenders) + HorizontalStepIndex + EyeOffset;
}

void UMoviePipelinePanoramicPass::MoviePipelineRenderShowFlagOverride(FEngineShowFlags& OutShowFlag)
{
	// Panoramics can't support screen-space edge effects.
	OutShowFlag.SetVignette(false);
	OutShowFlag.SetSceneColorFringe(false);
	OutShowFlag.SetPhysicalMaterialMasks(false);

	// Depth of Field is disabled for panoramic mode (causes stitching artifacts),
	// but enabled for stereo-only mode (bDisablePanoramic)
	if (!(bStereo && bDisablePanoramic))
	{
		OutShowFlag.SetDepthOfField(false);
	}
}

void UMoviePipelinePanoramicPass::ReleaseViewStates()
{
	// CRITICAL: ~FSceneViewStateReference() decrements ShareOriginTarget->ShareOriginRefCount, NOT Destroy().
	// Therefore AutoExposureViewStates MUST be destructed before OptionalPaneViewStates, and
	// OptionalPaneViewStates[1..N-1] MUST be destructed before OptionalPaneViewStates[0].
	if (AutoExposureViewStates.Num() > 0)
	{
		for (int32 Index = 0; Index < AutoExposureViewStates.Num(); ++Index)
		{
			if (FSceneViewStateInterface* Ref = AutoExposureViewStates[Index].GetReference())
			{
				Ref->ClearMIDPool();
			}
		}
		if (AutoExposureViewStates.Num() > 1)
		{
			AutoExposureViewStates.RemoveAt(1, AutoExposureViewStates.Num() - 1);
		}
		AutoExposureViewStates.Reset();
	}

	if (OptionalPaneViewStates.Num() > 0)
	{
		for (int32 Index = 0; Index < OptionalPaneViewStates.Num(); ++Index)
		{
			if (FSceneViewStateInterface* Ref = OptionalPaneViewStates[Index].GetReference())
			{
				Ref->ClearMIDPool();
			}
		}
		if (OptionalPaneViewStates.Num() > 1)
		{
			OptionalPaneViewStates.RemoveAt(1, OptionalPaneViewStates.Num() - 1);
		}
		OptionalPaneViewStates.Reset();
	}

	SystemMemoryMirror.Reset();
}

void UMoviePipelinePanoramicPass::BeginDestroy()
{
	ReleaseViewStates();
	Super::BeginDestroy();
}

void UMoviePipelinePanoramicPass::SetupImpl(const MoviePipeline::FMoviePipelineRenderPassInitSettings& InPassInitSettings)
{
	Super::SetupImpl(InPassInitSettings);

	// Clean up any leftover view states safely before re-allocating (e.g. consecutive shots).
	ReleaseViewStates();

	const FIntPoint PaneResolution = GetPaneResolution(InPassInitSettings.BackbufferResolution);
	const FIntPoint Front = GetFrontResolution(PaneResolution);
	const int32 Limit = GetMax2DTextureDimension();
	if (PaneResolution.X <= 0 || PaneResolution.Y <= 0 || Front.X > Limit || Front.Y > Limit)
	{
		UE_LOG(LogMovieRenderPipeline, Error, TEXT("Panoramic capture %dx%d exceeds RHI limit %d"), Front.X, Front.Y, Limit);
		GetPipeline()->RequestShutdown(true);
		return;
	}
	if (!bDisablePanoramic && CaptureLayout == EPanoramicCaptureLayout::PaneGrid)
	{
		float H, V, Left, Right, Bottom, Top;
		GetFieldOfView(H, V, bStereo);
		GetEffectiveAngularBounds(Left, Right, Bottom, Top);
		const int32 Columns = NumHorizontalSteps - int32(bLegacyInclusiveYawMax && bStereo && Right - Left >= 359.9f);
		if (Columns * H <= Right - Left || NumVerticalSteps < 3 || V <= FMath::Max(70.f, 110.f / (NumVerticalSteps - 1)))
		{
			UE_LOG(LogMovieRenderPipeline, Error, TEXT("Insufficient panoramic overlap: %dx%d panes, %.1fx%.1f degrees"), NumHorizontalSteps, NumVerticalSteps, H, V);
			GetPipeline()->RequestShutdown(true);
			return;
		}
	}
	GetOrCreateViewRenderTarget(PaneResolution);
	GetOrCreateSurfaceQueue(PaneResolution);
	if (Front != PaneResolution)
	{
		GetOrCreateViewRenderTarget(Front);
		GetOrCreateSurfaceQueue(Front);
	}

	TArray<int32> ActivePoleCaps;
	GetActiveODSPoleCaps(ActivePoleCaps);
	const int32 NumPoleCaps = ActivePoleCaps.Num();
	if (NumPoleCaps > 0)
	{
		const FIntPoint PoleCapResolution = GetPoleCapResolution(PaneResolution);
		if (PoleCapResolution != PaneResolution)
		{
			GetOrCreateViewRenderTarget(PoleCapResolution);
			GetOrCreateSurfaceQueue(PoleCapResolution);
		}
	}

	const int32 NumPanesPerEye = GetNumPanesPerEye();
	const int32 NumGridPanesPerEye = FMath::Max(1, NumPanesPerEye - NumPoleCaps);
	const int32 StereoMultiplier = bStereo ? 2 : 1;
	// Shared mono pole caps allocate 1 ViewState & 1 Accumulator per cap (shared by Left and Right eyes).
	const int32 NumPanoramicPanes = (NumGridPanesPerEye * StereoMultiplier) + NumPoleCaps;

	UE_LOG(LogMovieRenderPipeline, Log,
		TEXT("Mineprep Panoramic Setup: Proj=%d Layout=%d Stereo=%d DisablePano=%d OutputRes=%dx%d PaneRes=%dx%d PanesPerEye=%d PoleCaps=%d TotalPanes=%d History=%d ShareOrigin=%d FixStereoIdx=%d PageToSysMem=%d Diag=%d"),
		static_cast<int32>(ProjectionType),
		static_cast<int32>(CaptureLayout),
		bStereo ? 1 : 0,
		bDisablePanoramic ? 1 : 0,
		InPassInitSettings.BackbufferResolution.X,
		InPassInitSettings.BackbufferResolution.Y,
		PaneResolution.X,
		PaneResolution.Y,
		NumPanesPerEye,
		NumPoleCaps,
		NumPanoramicPanes,
		bAllocateHistoryPerPane ? 1 : 0,
		bShareOriginViewStates ? 1 : 0,
		bFixStereoViewStateIndex ? 1 : 0,
		bPageToSystemMemory ? 1 : 0,
		static_cast<int32>(DiagnosticMode));

	if (bAllocateHistoryPerPane)
	{
		if (bPageToSystemMemory)
		{
			SystemMemoryMirror = FSceneViewStateInterface::SystemMemoryMirrorAllocate();
		}

		// SetNum stabilizes element addresses before binding ShareOrigin pointers.
		OptionalPaneViewStates.SetNum(NumPanoramicPanes);

		if (bShareOriginViewStates && NumPanoramicPanes > 1)
		{
			for (int32 Index = 1; Index < NumPanoramicPanes; ++Index)
			{
				OptionalPaneViewStates[Index].ShareOrigin(&OptionalPaneViewStates[0]);
			}
		}

		// Root [0] MUST be allocated before any child that references it via ShareOrigin.
		for (int32 Index = 0; Index < NumPanoramicPanes; ++Index)
		{
			OptionalPaneViewStates[Index].Allocate(InPassInitSettings.FeatureLevel);
		}

		bool bManualExposureEnabled = false;
		APlayerCameraManager* PlayerCameraManager = GetPipeline()->GetWorld()->GetFirstPlayerController()->PlayerCameraManager;
		if (PlayerCameraManager && PlayerCameraManager->ViewTarget.Target)
		{
			UCameraComponent* CameraComponent = MovieSceneHelpers::CameraComponentFromActor(PlayerCameraManager->ViewTarget.Target);
			if (CameraComponent && CameraComponent->PostProcessBlendWeight > 0.0f && CameraComponent->PostProcessSettings.bOverride_AutoExposureMethod)
			{
				bManualExposureEnabled = CameraComponent->PostProcessSettings.AutoExposureMethod == AEM_Manual;
			}
		}

		// Set up view states for the auto-exposure cube map pass, if manual exposure isn't enabled
		if (!bManualExposureEnabled && UE::MoviePipeline::Panoramic::ComputeAutoExposureCubeCaptureSize(PaneResolution) > 0)
		{
			AutoExposureViewStates.SetNum(CubeFace_MAX);

			if (bShareOriginViewStates && OptionalPaneViewStates.Num() > 0)
			{
				// Share the same root origin as all panoramic panes (no nesting: OptionalPaneViewStates[0] has null ShareOriginTarget).
				for (int32 Index = 0; Index < CubeFace_MAX; ++Index)
				{
					AutoExposureViewStates[Index].ShareOrigin(&OptionalPaneViewStates[0]);
				}
			}
			else
			{
				// Legacy mode: auto-exposure cube faces share origin among themselves only.
				for (int32 Index = 1; Index < CubeFace_MAX; ++Index)
				{
					AutoExposureViewStates[Index].ShareOrigin(&AutoExposureViewStates[0]);
				}
			}

			for (int32 Index = 0; Index < CubeFace_MAX; ++Index)
			{
				AutoExposureViewStates[Index].Allocate(InPassInitSettings.FeatureLevel);
			}
		}
	}

	// One accumulator per panoramic pane.
	AccumulatorPool = MakeShared<TAccumulatorPool<FImageOverlappedAccumulator>, ESPMode::ThreadSafe>(NumPanoramicPanes);

	UE::MoviePipeline::FPanoramicProjectionSettings ProjSettings;
	ProjSettings.ProjectionType = ProjectionType;
	GetEffectiveAngularBounds(ProjSettings.LongitudeMin, ProjSettings.LongitudeMax, ProjSettings.LatitudeMin, ProjSettings.LatitudeMax);
	ProjSettings.FisheyeFOV = FisheyeFOV;
	ProjSettings.bUseODSPoleCaps = (NumPoleCaps > 0);
	ProjSettings.PoleMergeStartAngle = PoleMergeStartAngle;
	ProjSettings.PoleMergeEndAngle = PoleMergeEndAngle;
	ProjSettings.DiagnosticMode = DiagnosticMode;

	PanoramicOutputBlender = MakeShared<UE::MoviePipeline::FMoviePipelinePanoramicBlender>(
		GetPipeline()->OutputBuilder,
		InPassInitSettings.BackbufferResolution,
		bStereo,
		StereoOutputFormat,
		bStereo && bDisablePanoramic,
		ProjSettings);

	OCIOSceneViewExtension = FSceneViewExtensions::NewExtension<FOpenColorIODisplayExtension>();
	bHasWarnedSettings = false;
}

void UMoviePipelinePanoramicPass::TeardownImpl()
{
	PanoramicOutputBlender.Reset();
	AccumulatorPool.Reset();

	ReleaseViewStates();

	OCIOSceneViewExtension.Reset();
	OCIOSceneViewExtension = nullptr;

	Super::TeardownImpl();
}

void UMoviePipelinePanoramicPass::AddReferencedObjects(UObject* InThis, FReferenceCollector& Collector)
{
	Super::AddReferencedObjects(InThis, Collector);

	UMoviePipelinePanoramicPass& This = *CastChecked<UMoviePipelinePanoramicPass>(InThis);
	for (int32 Index = 0; Index < This.OptionalPaneViewStates.Num(); ++Index)
	{
		if (FSceneViewStateInterface* Ref = This.OptionalPaneViewStates[Index].GetReference())
		{
			Ref->AddReferencedObjects(Collector);
		}
	}

	for (int32 Index = 0; Index < This.AutoExposureViewStates.Num(); ++Index)
	{
		if (FSceneViewStateInterface* Ref = This.AutoExposureViewStates[Index].GetReference())
		{
			Ref->AddReferencedObjects(Collector);
		}
	}
}

FSceneViewStateInterface* UMoviePipelinePanoramicPass::GetSceneViewStateInterface(IViewCalcPayload* OptPayload)
{
	check(OptPayload);
	FPanoPane* PanoPane = static_cast<FPanoPane*>(OptPayload);

	if (bAllocateHistoryPerPane && OptionalPaneViewStates.IsValidIndex(PanoPane->ViewStateIndex))
	{
		return OptionalPaneViewStates[PanoPane->ViewStateIndex].GetReference();
	}
	return nullptr;
}

FSceneViewStateInterface* UMoviePipelinePanoramicPass::GetExposureSceneViewStateInterface(IViewCalcPayload* OptPayload, int32 CubeFaceIndex)
{
	if (AutoExposureViewStates.Num() > 0)
	{
		return AutoExposureViewStates[FMath::Clamp(CubeFaceIndex, 0, AutoExposureViewStates.Num() - 1)].GetReference();
	}
	return nullptr;
}

void UMoviePipelinePanoramicPass::GatherOutputPassesImpl(TArray<FMoviePipelinePassIdentifier>& ExpectedRenderPasses)
{
	if (bStereo)
	{
		if (StereoOutputFormat == EStereoOutputFormat::Separate)
		{
			ExpectedRenderPasses.Add(FMoviePipelinePassIdentifier(TEXT("nDisplayLit_L")));
			ExpectedRenderPasses.Add(FMoviePipelinePassIdentifier(TEXT("nDisplayLit_R")));
		}
		else
		{
			Super::GatherOutputPassesImpl(ExpectedRenderPasses);
		}
	}
	else
	{
		Super::GatherOutputPassesImpl(ExpectedRenderPasses);
	}
}

void UMoviePipelinePanoramicPass::AddViewExtensions(FSceneViewFamilyContext& InContext, FMoviePipelineRenderPassMetrics& InOutSampleState)
{
	if (InOutSampleState.OCIOConfiguration && InOutSampleState.OCIOConfiguration->bIsEnabled)
	{
		FOpenColorIODisplayConfiguration* OCIOConfigNew = const_cast<FMoviePipelineRenderPassMetrics&>(InOutSampleState).OCIOConfiguration;
		FOpenColorIODisplayConfiguration& OCIOConfigCurrent = OCIOSceneViewExtension->GetDisplayConfiguration();

		if (OCIOConfigNew->ColorConfiguration.ConfigurationSource && OCIOConfigNew->ColorConfiguration.ConfigurationSource != OCIOConfigCurrent.ColorConfiguration.ConfigurationSource)
		{
			OCIOSceneViewExtension->SetDisplayConfiguration(*OCIOConfigNew);
		}

		InContext.ViewExtensions.Add(OCIOSceneViewExtension.ToSharedRef());
	}
}

FIntPoint UMoviePipelinePanoramicPass::GetFrontResolution(FIntPoint Base) const
{
	if (bDisablePanoramic || CaptureLayout != EPanoramicCaptureLayout::Cubemap ||
		ProjectionType != EPanoramicProjectionType::Equirectangular180)
		return Base;
	const int32 Side = FMath::CeilToInt(Base.X * FMath::Clamp(FrontFaceScale, 1.f, 2.f));
	return FIntPoint(Side, Side);
}

FIntPoint UMoviePipelinePanoramicPass::GetPaneResolution(const FIntPoint& InSize) const
{
	// Non-panoramic flat stereo uses full output resolution directly
	if (bStereo && bDisablePanoramic)
	{
		return InSize;
	}

	if (CaptureLayout == EPanoramicCaptureLayout::Cubemap)
	{
		float LonMin, LonMax, LatMin, LatMax;
		GetEffectiveAngularBounds(LonMin, LonMax, LatMin, LatMax);
		const float LonSpan = FMath::Max(1.0f, LonMax - LonMin);
		const float LatSpan = FMath::Max(1.0f, LatMax - LatMin);

		float Central90Res = 0.0f;
		switch (ProjectionType)
		{
		case EPanoramicProjectionType::FisheyeEquidistant:
		case EPanoramicProjectionType::FisheyeEquisolid:
		{
			const float ClampedFisheyeFOV = FMath::Clamp(FisheyeFOV, 10.0f, 360.0f);
			Central90Res = static_cast<float>(FMath::Min(InSize.X, InSize.Y)) * (90.0f / ClampedFisheyeFOV);
			break;
		}
		case EPanoramicProjectionType::EquiangularCubemapFace:
			Central90Res = static_cast<float>(FMath::Max(InSize.X, InSize.Y));
			break;
		case EPanoramicProjectionType::MirrorBall:
			Central90Res = static_cast<float>(FMath::Min(InSize.X, InSize.Y)) * 0.5f;
			break;
		default:
			Central90Res = FMath::Max(
				static_cast<float>(InSize.X) * (90.0f / LonSpan),
				static_cast<float>(InSize.Y) * (90.0f / LatSpan));
			break;
		}

		// Preserve central 90-degree angular pixel density when widening face FOV for overscan (e.g. 92.8 / 96 / 100 deg).
		const float ClampedFaceFOV = FMath::Clamp(CubemapFaceFOV, 90.0f, 130.0f);
		const float OverscanScale = FMath::Tan(FMath::DegreesToRadians(ClampedFaceFOV * 0.5f));
		const int32 FaceSize = FMath::Max(64, FMath::CeilToInt(Central90Res * OverscanScale));
		return FIntPoint(FaceSize, FaceSize);
	}

	// PaneGrid layout
	float HorizontalFoV;
	float VerticalFoV;
	GetFieldOfView(HorizontalFoV, VerticalFoV, bStereo);

	float EffectiveLonSpan = 360.0f;
	switch (ProjectionType)
	{
	case EPanoramicProjectionType::Equirectangular180:
		EffectiveLonSpan = 180.0f;
		break;
	case EPanoramicProjectionType::EquirectangularCustom:
	case EPanoramicProjectionType::CentralCylindrical:
	{
		float LonMin, LonMax, LatMin, LatMax;
		GetEffectiveAngularBounds(LonMin, LonMax, LatMin, LatMax);
		EffectiveLonSpan = FMath::Max(1.0f, LonMax - LonMin);
		break;
	}
	case EPanoramicProjectionType::FisheyeEquidistant:
	case EPanoramicProjectionType::FisheyeEquisolid:
		EffectiveLonSpan = FMath::Clamp(FisheyeFOV, 10.0f, 360.0f);
		break;
	case EPanoramicProjectionType::EquiangularCubemapFace:
		EffectiveLonSpan = 90.0f;
		break;
	default:
		EffectiveLonSpan = 360.0f;
		break;
	}

	const float HorizontalRes = (HorizontalFoV / EffectiveLonSpan) * static_cast<float>(InSize.X);
	const float AspectRatioTan = FMath::Tan(FMath::DegreesToRadians(VerticalFoV) * 0.5f) / FMath::Tan(FMath::DegreesToRadians(HorizontalFoV) * 0.5f);
	const float VerticalRes = HorizontalRes * AspectRatioTan;

	return FIntPoint(FMath::Max(64, FMath::CeilToInt(HorizontalRes)), FMath::Max(64, FMath::CeilToInt(VerticalRes)));
}

void UMoviePipelinePanoramicPass::GetFieldOfView(float& OutHorizontal, float& OutVertical, const bool bInStereo) const
{
	if (CaptureLayout == EPanoramicCaptureLayout::Cubemap && !(bStereo && bDisablePanoramic))
	{
		const float FaceFOV = FMath::Clamp(CubemapFaceFOV, 90.0f, 130.0f);
		OutHorizontal = FaceFOV;
		OutVertical = FaceFOV;
		return;
	}

	const float RawHorz = HorzFieldOfView > 0.0f ? HorzFieldOfView : 90.0f;
	const float RawVert = VertFieldOfView > 0.0f ? VertFieldOfView : 90.0f;
	OutHorizontal = FMath::Clamp(RawHorz, 1.0f, 179.0f);
	OutVertical = FMath::Clamp(RawVert, 1.0f, 179.0f);
}

FSceneView* UMoviePipelinePanoramicPass::GetSceneViewForSampleState(FSceneViewFamily* ViewFamily, FMoviePipelineRenderPassMetrics& InOutSampleState, IViewCalcPayload* OptPayload)
{
	check(OptPayload);
	FPanoPane* PanoPane = static_cast<FPanoPane*>(OptPayload);

	APlayerController* LocalPlayerController = GetPipeline()->GetWorld()->GetFirstPlayerController();

	int32 PaneSizeX;
	int32 PaneSizeY;
	FIntPoint ViewRectOffset;

	if (InOutSampleState.bAutoExposureCubePass)
	{
		int32 CubeCaptureSize = UE::MoviePipeline::Panoramic::ComputeAutoExposureCubeCaptureSize(PanoPane->Data.Resolution);
		check(CubeCaptureSize > 0);

		PaneSizeX = CubeCaptureSize;
		PaneSizeY = CubeCaptureSize;

		static const FIntPoint GCubeFaceViewRectOffsets[6] =
		{
			{ 0, 0 },
			{ 1, 0 },
			{ 2, 0 },
			{ 0, 1 },
			{ 1, 1 },
			{ 2, 1 },
		};
		ViewRectOffset = GCubeFaceViewRectOffsets[InOutSampleState.AutoExposureCubeFace] * FIntPoint(PaneSizeX, PaneSizeY);
	}
	else
	{
		PaneSizeX = PanoPane->Data.Resolution.X;
		PaneSizeY = PanoPane->Data.Resolution.Y;
		ViewRectOffset = FIntPoint(0, 0);
	}

	FSceneViewInitOptions ViewInitOptions;
	ViewInitOptions.ViewFamily = ViewFamily;
	ViewInitOptions.ViewOrigin = PanoPane->Data.CameraLocation;
	ViewInitOptions.SetViewRectangle(FIntRect(ViewRectOffset, ViewRectOffset + FIntPoint(PaneSizeX, PaneSizeY)));
	ViewInitOptions.ViewActor = LocalPlayerController ? LocalPlayerController->GetViewTarget() : nullptr;

	if (InOutSampleState.bAutoExposureCubePass)
	{
		ViewInitOptions.ViewRotationMatrix = CalcCubeFaceTransform(static_cast<ECubeFace>(InOutSampleState.AutoExposureCubeFace));
	}
	else
	{
		// Gimbal-lock-free inverse quaternion rotation matrix (critical for Up/Down +/-90 deg Cubemap faces).
		static const FMatrix UnrealCoordConv(
			FPlane(0, 0, 1, 0),
			FPlane(1, 0, 0, 0),
			FPlane(0, 1, 0, 0),
			FPlane(0, 0, 0, 1));
		ViewInitOptions.ViewRotationMatrix = FQuatRotationMatrix(PanoPane->CameraQuat.Inverse()) * UnrealCoordConv;
	}

	const float ViewFOV = InOutSampleState.bAutoExposureCubePass ? 90.0f : FMath::Clamp(PanoPane->Data.HorizontalFieldOfView, 1.0f, 179.0f);
	const float DofSensorScale = 1.0f;

	// Calculate a Projection Matrix matching our CPU blender's exact projection (square pixels for any aspect ratio).
	{
		float MinZ = GNearClippingPlane;
		if (LocalPlayerController && LocalPlayerController->PlayerCameraManager)
		{
			const float NearClipPlane = LocalPlayerController->PlayerCameraManager->GetCameraCacheView().PerspectiveNearClipPlane;
			MinZ = NearClipPlane > 0.0f ? NearClipPlane : MinZ;
		}
		PanoPane->Data.NearClippingPlane = MinZ;
		const float MaxZ = MinZ;
		const float HalfHFOVRad = FMath::DegreesToRadians(FMath::Max(0.001f, ViewFOV) * 0.5f);

		FMatrix BaseProjMatrix = FReversedZPerspectiveMatrix(
			HalfHFOVRad,
			static_cast<float>(PaneSizeX),
			static_cast<float>(PaneSizeY),
			MinZ,
			MaxZ);

		if (!InOutSampleState.bAutoExposureCubePass && PanoPane->Data.EyeIndex >= 0)
		{
			BaseProjMatrix.M[2][0] = PanoPane->ProjectionOffsetX;
		}

		ViewInitOptions.ProjectionMatrix = BaseProjMatrix;
	}

	ViewInitOptions.SceneViewStateInterface = InOutSampleState.bAutoExposureCubePass
		? GetExposureSceneViewStateInterface(OptPayload, InOutSampleState.AutoExposureCubeFace)
		: GetSceneViewStateInterface(OptPayload);
	ViewInitOptions.FOV = ViewFOV;
	ViewInitOptions.ExposureSceneViewStateInterface = GetExposureSceneViewStateInterface(OptPayload, 0);

	FSceneView* View = new FSceneView(ViewInitOptions);
	ViewFamily->Views.Add(View);
	View->ViewLocation = ViewInitOptions.ViewOrigin;

	if (InOutSampleState.bAutoExposureCubePass)
	{
		View->ViewRotation = ViewInitOptions.ViewRotationMatrix.Rotator();
		View->PreviousViewTransform = FTransform(View->ViewRotation, PanoPane->Data.PrevCameraLocation);
	}
	else
	{
		View->ViewRotation = PanoPane->CameraQuat.Rotator();
		View->PreviousViewTransform = FTransform(PanoPane->PrevCameraQuat, PanoPane->Data.PrevCameraLocation);
	}

	View->StartFinalPostprocessSettings(View->ViewLocation);
	BlendPostProcessSettings(View, InOutSampleState, OptPayload);

	View->FinalPostProcessSettings.DepthOfFieldSensorWidth *= DofSensorScale;

	if (InOutSampleState.bAutoExposureCubePass)
	{
		View->AntiAliasingMethod = AAM_None;
		View->PrimaryScreenPercentageMethod = EPrimaryScreenPercentageMethod::SpatialUpscale;
		if (InOutSampleState.AutoExposureCubeFace == 0)
		{
			View->bEyeAdaptationAllViewPixels = true;
		}
	}

	View->EndFinalPostprocessSettings(ViewInitOptions);
	return View;
}

FIntPoint UMoviePipelinePanoramicPass::GetPayloadPaneResolution(const FIntPoint& InSize, IViewCalcPayload* OptPayload) const
{
	if (OptPayload)
	{
		FPanoPane* PanoPane = static_cast<FPanoPane*>(OptPayload);
		return PanoPane->Data.Resolution;
	}
	return InSize;
}

TWeakObjectPtr<UTextureRenderTarget2D> UMoviePipelinePanoramicPass::GetOrCreateViewRenderTarget(const FIntPoint& InSize, IViewCalcPayload* OptPayload)
{
	return Super::GetOrCreateViewRenderTarget(GetPayloadPaneResolution(InSize, OptPayload), OptPayload);
}

TSharedPtr<FMoviePipelineSurfaceQueue, ESPMode::ThreadSafe> UMoviePipelinePanoramicPass::GetOrCreateSurfaceQueue(const FIntPoint& InSize, IViewCalcPayload* OptPayload)
{
	return Super::GetOrCreateSurfaceQueue(GetPayloadPaneResolution(InSize, OptPayload), OptPayload);
}

void UMoviePipelinePanoramicPass::RenderSample_GameThreadImpl(const FMoviePipelineRenderPassMetrics& InSampleState)
{
	Super::RenderSample_GameThreadImpl(InSampleState);
	if (!PanoramicOutputBlender) return;

	UMoviePipelinePrimaryConfig* PrimaryConfig = GetPipeline()->GetPipelinePrimaryConfig();
	UMoviePipelineExecutorShot* CurrentShot = GetPipeline()->GetActiveShotList()[GetPipeline()->GetCurrentShotIndex()];

	const FIntPoint PaneResolution = GetPaneResolution(InSampleState.BackbufferSize);

	// Auto-exposure cube pass (first sample only, shared across all panes)
	if (AutoExposureViewStates.Num() && InSampleState.SpatialSampleIndex == 0 && InSampleState.TemporalSampleIndex == 0)
	{
		FMoviePipelineRenderPassMetrics InOutSampleState = UE::MoviePipeline::GetRenderPassMetrics(PrimaryConfig, CurrentShot, InSampleState, PaneResolution);
		InOutSampleState.bAutoExposureCubePass = true;
		// Force AAM_None before CalculateViewFamily() so UMoviePipelineImagePassBase::CalculateViewFamily() does not overwrite View->AntiAliasingMethod back to TSR.
		InOutSampleState.AntiAliasingMethod = EAntiAliasingMethod::AAM_None;
		InOutSampleState.BackbufferSize = PaneResolution;
		InOutSampleState.TileIndexes = FIntPoint(-1, -1);

		FPanoPane Pane;
		Pane.Data.OriginalCameraLocation = InSampleState.FrameInfo.CurrViewLocation;
		Pane.Data.PrevOriginalCameraLocation = InSampleState.FrameInfo.PrevViewLocation;
		Pane.Data.OriginalCameraRotation = InSampleState.FrameInfo.CurrViewRotation;
		Pane.Data.PrevOriginalCameraRotation = InSampleState.FrameInfo.PrevViewRotation;
		Pane.Data.CameraLocation = InSampleState.FrameInfo.CurrViewLocation;
		Pane.Data.PrevCameraLocation = InSampleState.FrameInfo.PrevViewLocation;
		Pane.Data.CameraRotation = InSampleState.FrameInfo.CurrViewRotation;
		Pane.Data.PrevCameraRotation = InSampleState.FrameInfo.PrevViewRotation;
		Pane.Data.CameraLocalRotation = FRotator::ZeroRotator;
		Pane.CameraQuat = FQuat(InSampleState.FrameInfo.CurrViewRotation);
		Pane.PrevCameraQuat = FQuat(InSampleState.FrameInfo.PrevViewRotation);
		Pane.CameraLocalQuat = FQuat::Identity;
		Pane.Data.EyeIndex = -1;
		Pane.Data.VerticalStepIndex = 0;
		Pane.Data.HorizontalStepIndex = 0;
		Pane.Data.NumHorizontalSteps = 1;
		Pane.Data.NumVerticalSteps = 1;
		Pane.Data.EyeSeparation = EyeSeparation;
		Pane.Data.EyeConvergenceDistance = EyeConvergenceDistance;
		Pane.Data.bUseLocalRotation = bFollowCameraOrientation;
		Pane.Data.FilterType = Filter;
		Pane.Data.HorizontalFieldOfView = 90.0f;
		Pane.Data.VerticalFieldOfView = 90.0f;
		Pane.Data.Resolution = PaneResolution;

		TSharedPtr<FSceneViewFamilyContext> ViewFamily = CalculateViewFamily(InOutSampleState, &Pane);
		TWeakObjectPtr<UTextureRenderTarget2D> ViewRenderTarget = GetOrCreateViewRenderTarget(PaneResolution);
		check(ViewRenderTarget.IsValid());

		FRenderTarget* RenderTarget = ViewRenderTarget->GameThread_GetRenderTargetResource();
		check(RenderTarget);

		FCanvas Canvas = FCanvas(RenderTarget, nullptr, GetPipeline()->GetWorld(), ViewFamily->GetFeatureLevel(), FCanvas::CDM_DeferDrawing, 1.0f);
		GetRendererModule().BeginRenderingViewFamily(&Canvas, ViewFamily.Get());
	}

	const bool bFlatStereo = bStereo && bDisablePanoramic;
	const bool bCubemapMode = !bFlatStereo && (CaptureLayout == EPanoramicCaptureLayout::Cubemap);

	TArray<int32> ActiveCubemapFaces;
	TArray<float> PitchValues;
	TArray<float> YawValues;
	int32 EffectiveHorizontalSteps = 1;
	int32 EffectiveVerticalSteps = 1;

	if (bFlatStereo)
	{
		EffectiveHorizontalSteps = 1;
		EffectiveVerticalSteps = 1;
	}
	else if (bCubemapMode)
	{
		GetActiveCubemapFaces(ActiveCubemapFaces);
		EffectiveHorizontalSteps = ActiveCubemapFaces.Num();
		EffectiveVerticalSteps = 1;
	}
	else
	{
		EffectiveHorizontalSteps = FMath::Max(1, NumHorizontalSteps);
		EffectiveVerticalSteps = FMath::Max(1, NumVerticalSteps);

		float LonMin, LonMax, LatMin, LatMax;
		GetEffectiveAngularBounds(LonMin, LonMax, LatMin, LatMax);
		const float LonSpan = LonMax - LonMin;

		PitchValues = DistributeValuesInInterval(-55.0f, 55.0f, EffectiveVerticalSteps, /*InclusiveMax*/true);
		if (LonSpan >= 359.9f)
		{
			YawValues = DistributeValuesInInterval(0.0f, 360.0f, EffectiveHorizontalSteps, bLegacyInclusiveYawMax && bStereo);
		}
		else
		{
			// Partial horizontal span (e.g. VR180 [-90, +90]): cell-centered yaws (3 steps -> -60, 0, +60; 5 steps -> -72, -36, 0, +36, +72).
			YawValues = DistributeCellCentersInInterval(LonMin, LonMax, EffectiveHorizontalSteps);
		}
	}

	TArray<int32> ActivePoleCaps;
	GetActiveODSPoleCaps(ActivePoleCaps);
	const int32 NumGridPanesPerEye = EffectiveHorizontalSteps * EffectiveVerticalSteps;
	const int32 NumPanesPerEye = NumGridPanesPerEye + ActivePoleCaps.Num();
	const int32 NumEyeRenders = bStereo ? 2 : 1;

	const FQuat CurrSourceQuat = (bFollowCameraOrientation || bFlatStereo) ? FQuat(InSampleState.FrameInfo.CurrViewRotation) : FQuat::Identity;
	const FQuat PrevSourceQuat = (bFollowCameraOrientation || bFlatStereo) ? FQuat(InSampleState.FrameInfo.PrevViewRotation) : FQuat::Identity;

	auto RenderSinglePane = [&](FMoviePipelineRenderPassMetrics& SampleState, FPanoPane& Pane)
	{
		if (bAllocateHistoryPerPane && bPageToSystemMemory)
		{
			FSceneViewStateInterface* SceneViewState = GetSceneViewStateInterface(&Pane);
			check(SceneViewState);
			SceneViewState->SystemMemoryMirrorRestore(SystemMemoryMirror.Get());
		}

		const bool bRequiresHistory = (SampleState.AntiAliasingMethod == EAntiAliasingMethod::AAM_TemporalAA) || (SampleState.AntiAliasingMethod == EAntiAliasingMethod::AAM_TSR);
		if (!bAllocateHistoryPerPane && bRequiresHistory)
		{
			if (!bHasWarnedSettings)
			{
				bHasWarnedSettings = true;
				UE_LOGF(LogMovieRenderPipeline, Warning, "Panoramic Renders do not support TAA/TSR without enabling bAllocateHistoryPerPane! Forcing AntiAliasing off.");
			}
			SampleState.AntiAliasingMethod = EAntiAliasingMethod::AAM_None;
		}

		TSharedPtr<FSceneViewFamilyContext> ViewFamily = CalculateViewFamily(SampleState, &Pane);

		TWeakObjectPtr<UTextureRenderTarget2D> ViewRenderTarget = GetOrCreateViewRenderTarget(Pane.Data.Resolution, &Pane);
		check(ViewRenderTarget.IsValid());

		FRenderTarget* RenderTarget = ViewRenderTarget->GameThread_GetRenderTargetResource();
		check(RenderTarget);

		FCanvas Canvas = FCanvas(RenderTarget, nullptr, GetPipeline()->GetWorld(), ViewFamily->GetFeatureLevel(), FCanvas::CDM_DeferDrawing, 1.0f);
		GetRendererModule().BeginRenderingViewFamily(&Canvas, ViewFamily.Get());

		ENQUEUE_RENDER_COMMAND(TransitionTextureSRVState)(
		[RenderTarget](FRHICommandListImmediate& RHICmdList) mutable
		{
			RHICmdList.Transition(FRHITransitionInfo(RenderTarget->GetRenderTargetTexture(), ERHIAccess::RTV, ERHIAccess::SRVGraphicsPixel));
		});

		ScheduleReadbackAndAccumulation(SampleState, Pane, Canvas);

		if (bAllocateHistoryPerPane && bPageToSystemMemory)
		{
			FSceneViewStateInterface* SceneViewState = GetSceneViewStateInterface(&Pane);
			check(SceneViewState);
			SceneViewState->SystemMemoryMirrorBackup(SystemMemoryMirror.Get());
		}
	};

	// Loop Eye outermost so Separate mode finishes Eye 0 completely, submits nDisplayLit_L, and recycles its blender before Eye 1 finishes.
	for (int32 EyeLoopIndex = 0; EyeLoopIndex < NumEyeRenders; ++EyeLoopIndex)
	{
		const int32 StereoIndex = bStereo ? EyeLoopIndex : -1;

		for (int32 VerticalStepIndex = 0; VerticalStepIndex < EffectiveVerticalSteps; ++VerticalStepIndex)
		{
			for (int32 HorizontalStepIndex = 0; HorizontalStepIndex < EffectiveHorizontalSteps; ++HorizontalStepIndex)
			{
				const int32 FlatPaneIndex = (VerticalStepIndex * EffectiveHorizontalSteps) + HorizontalStepIndex;
				const FIntPoint CaptureSize = bCubemapMode && ActiveCubemapFaces[HorizontalStepIndex] == 0
					? GetFrontResolution(PaneResolution) : PaneResolution;
				FMoviePipelineRenderPassMetrics InOutSampleState = UE::MoviePipeline::GetRenderPassMetrics(PrimaryConfig, CurrentShot, InSampleState, CaptureSize);

				FPanoPane Pane;
				Pane.Data.OriginalCameraLocation = InSampleState.FrameInfo.CurrViewLocation;
				Pane.Data.PrevOriginalCameraLocation = InSampleState.FrameInfo.PrevViewLocation;
				Pane.Data.OriginalCameraRotation = InSampleState.FrameInfo.CurrViewRotation;
				Pane.Data.PrevOriginalCameraRotation = InSampleState.FrameInfo.PrevViewRotation;
				Pane.Data.EyeIndex = StereoIndex;
				Pane.Data.VerticalStepIndex = VerticalStepIndex;
				Pane.Data.HorizontalStepIndex = HorizontalStepIndex;
				Pane.Data.NumHorizontalSteps = EffectiveHorizontalSteps;
				Pane.Data.NumVerticalSteps = EffectiveVerticalSteps;
				Pane.Data.EyeSeparation = EyeSeparation;
				Pane.Data.EyeConvergenceDistance = EyeConvergenceDistance;
				Pane.Data.bUseLocalRotation = bFollowCameraOrientation;
				Pane.Data.FilterType = Filter;
				Pane.PaneIndex = FlatPaneIndex;
				Pane.NumPanesPerEye = NumPanesPerEye;
				Pane.bIsCubemapFace = bCubemapMode;
				Pane.PoleCapSign = 0;
				Pane.bIsSharedStereoPoleCap = false;
				Pane.ViewStateIndex = ComputeViewStateIndex(VerticalStepIndex, HorizontalStepIndex, FlatPaneIndex, StereoIndex);

				float SignedEyeOffset = 0.0f;

				// Compute gimbal-lock-free camera orientation & stereo eye position
				if (bFlatStereo)
				{
					Pane.CameraLocalQuat = FQuat::Identity;
					Pane.CameraQuat = CurrSourceQuat;
					Pane.PrevCameraQuat = PrevSourceQuat;

					if (StereoIndex >= 0)
					{
						SignedEyeOffset = (StereoIndex == 0) ? (-EyeSeparation * 0.5f) : (EyeSeparation * 0.5f);
						Pane.Data.CameraLocation = Pane.Data.OriginalCameraLocation + CurrSourceQuat.RotateVector(FVector(0.0f, SignedEyeOffset, 0.0f));
						Pane.Data.PrevCameraLocation = Pane.Data.PrevOriginalCameraLocation + PrevSourceQuat.RotateVector(FVector(0.0f, SignedEyeOffset, 0.0f));
					}
					else
					{
						Pane.Data.CameraLocation = Pane.Data.OriginalCameraLocation;
						Pane.Data.PrevCameraLocation = Pane.Data.PrevOriginalCameraLocation;
					}
				}
				else if (bCubemapMode)
				{
					const int32 CubeFaceIndex = ActiveCubemapFaces[HorizontalStepIndex];
					const FQuat FaceLocalQuat = GetCubemapFaceLocalQuat(CubeFaceIndex);
					Pane.CameraLocalQuat = FaceLocalQuat;
					Pane.CameraQuat = CurrSourceQuat * FaceLocalQuat;
					Pane.PrevCameraQuat = PrevSourceQuat * FaceLocalQuat;

					if (StereoIndex >= 0)
					{
						// Fixed-IPD Dual Cubemap: all 5/6 faces of each eye share ONE fixed optical center at +/- IPD/2 along camera Right.
						SignedEyeOffset = (StereoIndex == 0) ? (-EyeSeparation * 0.5f) : (EyeSeparation * 0.5f);
						Pane.Data.CameraLocation = Pane.Data.OriginalCameraLocation + CurrSourceQuat.RotateVector(FVector(0.0f, SignedEyeOffset, 0.0f));
						Pane.Data.PrevCameraLocation = Pane.Data.PrevOriginalCameraLocation + PrevSourceQuat.RotateVector(FVector(0.0f, SignedEyeOffset, 0.0f));
					}
					else
					{
						Pane.Data.CameraLocation = Pane.Data.OriginalCameraLocation;
						Pane.Data.PrevCameraLocation = Pane.Data.PrevOriginalCameraLocation;
					}
				}
				else
				{
					// PaneGrid (ODS Stereo or Mono)
					const float HorizontalRotDeg = YawValues[HorizontalStepIndex];
					const float VerticalRotDeg = PitchValues[VerticalStepIndex];

					const FQuat HorizQuat(FVector::UnitZ(), FMath::DegreesToRadians(HorizontalRotDeg));
					const FQuat VertQuat(FVector::UnitY(), FMath::DegreesToRadians(-VerticalRotDeg));
					const FQuat LocalQuat = HorizQuat * VertQuat;

					Pane.CameraLocalQuat = LocalQuat;
					Pane.CameraQuat = CurrSourceQuat * LocalQuat;
					Pane.PrevCameraQuat = PrevSourceQuat * LocalQuat;

					if (StereoIndex >= 0)
					{
						const float PoleScale = ComputePoleMergeScale(FMath::Abs(VerticalRotDeg), bUsePoleMerge, PoleMergeStartAngle, PoleMergeEndAngle);
						SignedEyeOffset = ((StereoIndex == 0) ? (-EyeSeparation * 0.5f) : (EyeSeparation * 0.5f)) * PoleScale;
						Pane.Data.CameraLocation = Pane.Data.OriginalCameraLocation + Pane.CameraQuat.RotateVector(FVector(0.0f, SignedEyeOffset, 0.0f));
						Pane.Data.PrevCameraLocation = Pane.Data.PrevOriginalCameraLocation + Pane.PrevCameraQuat.RotateVector(FVector(0.0f, SignedEyeOffset, 0.0f));
					}
					else
					{
						Pane.Data.CameraLocation = Pane.Data.OriginalCameraLocation;
						Pane.Data.PrevCameraLocation = Pane.Data.PrevOriginalCameraLocation;
					}
				}

				Pane.Data.CameraRotation = Pane.CameraQuat.Rotator();
				Pane.Data.PrevCameraRotation = Pane.PrevCameraQuat.Rotator();
				Pane.Data.CameraLocalRotation = Pane.CameraLocalQuat.Rotator();

				// Field of View (must be determined before computing off-axis convergence ProjectionOffsetX)
				if (bFlatStereo)
				{
					APlayerController* PC = GetPipeline()->GetWorld()->GetFirstPlayerController();
					if (PC && PC->PlayerCameraManager)
					{
						const float CameraFOV = FMath::Clamp(PC->PlayerCameraManager->GetFOVAngle(), 1.0f, 179.0f);
						Pane.Data.HorizontalFieldOfView = CameraFOV;
						const float AspectRatio = static_cast<float>(PaneResolution.X) / static_cast<float>(FMath::Max(1, PaneResolution.Y));
						Pane.Data.VerticalFieldOfView = FMath::RadiansToDegrees(2.0f * FMath::Atan(FMath::Tan(FMath::DegreesToRadians(CameraFOV) * 0.5f) / AspectRatio));
					}
					else
					{
						GetFieldOfView(Pane.Data.HorizontalFieldOfView, Pane.Data.VerticalFieldOfView, bStereo);
					}
				}
				else
				{
					GetFieldOfView(Pane.Data.HorizontalFieldOfView, Pane.Data.VerticalFieldOfView, bStereo);
				}

				// Off-axis projection convergence offset:
				// For a point straight ahead at distance D = EyeConvergenceDistance, view-space x_v = -SignedEyeOffset, z_v = D.
				// In UE row-vector clip space, x_ndc = (x_v / z_v) * (1 / tan(HalfHFOV)) + M[2][0].
				// Zero disparity at z_v = D requires M[2][0] = (SignedEyeOffset / D) * (1 / tan(HalfHFOV)).
				if (StereoIndex >= 0 && EyeConvergenceDistance > KINDA_SMALL_NUMBER && !bCubemapMode)
				{
					const float HalfHFOVRad = FMath::DegreesToRadians(FMath::Clamp(Pane.Data.HorizontalFieldOfView, 1.0f, 179.0f) * 0.5f);
					const float InvTanHalfHFOV = 1.0f / FMath::Max(FMath::Tan(HalfHFOVRad), KINDA_SMALL_NUMBER);
					Pane.ProjectionOffsetX = (SignedEyeOffset / EyeConvergenceDistance) * InvTanHalfHFOV;
				}
				else
				{
					Pane.ProjectionOffsetX = 0.0f;
				}

				Pane.Data.Resolution = CaptureSize;

				RenderSinglePane(InOutSampleState, Pane);
			}
		}

		// Render shared co-located mono zenith/nadir pole caps right after Eye 0 finishes its grid panes,
		// so Eye 0 can complete and deliver immediately in Separate mode while Eye 1 reuses the exact same mono cap pixels (0.0 px pole disparity).
		if (EyeLoopIndex == 0 && ActivePoleCaps.Num() > 0)
		{
			const float CapFOV = GetPoleCapFOV();
			const FIntPoint CapResolution = GetPoleCapResolution(PaneResolution);

			for (int32 CapIdx = 0; CapIdx < ActivePoleCaps.Num(); ++CapIdx)
			{
				const int32 CapSign = ActivePoleCaps[CapIdx];
				const int32 CubeFaceIndex = (CapSign > 0) ? 3 : 4; // 3 = Up (+Z), 4 = Down (-Z)
				const FQuat CapLocalQuat = GetCubemapFaceLocalQuat(CubeFaceIndex);

				FMoviePipelineRenderPassMetrics CapSampleState = UE::MoviePipeline::GetRenderPassMetrics(PrimaryConfig, CurrentShot, InSampleState, CapResolution);

				FPanoPane CapPane;
				CapPane.Data.OriginalCameraLocation = InSampleState.FrameInfo.CurrViewLocation;
				CapPane.Data.PrevOriginalCameraLocation = InSampleState.FrameInfo.PrevViewLocation;
				CapPane.Data.OriginalCameraRotation = InSampleState.FrameInfo.CurrViewRotation;
				CapPane.Data.PrevOriginalCameraRotation = InSampleState.FrameInfo.PrevViewRotation;
				CapPane.Data.CameraLocation = CapPane.Data.OriginalCameraLocation;
				CapPane.Data.PrevCameraLocation = CapPane.Data.PrevOriginalCameraLocation;
				CapPane.CameraLocalQuat = CapLocalQuat;
				CapPane.CameraQuat = CurrSourceQuat * CapLocalQuat;
				CapPane.PrevCameraQuat = PrevSourceQuat * CapLocalQuat;
				CapPane.Data.CameraRotation = CapPane.CameraQuat.Rotator();
				CapPane.Data.PrevCameraRotation = CapPane.PrevCameraQuat.Rotator();
				CapPane.Data.CameraLocalRotation = CapPane.CameraLocalQuat.Rotator();
				CapPane.Data.EyeIndex = -2; // Shared mono pole cap (blended into both Eye 0 and Eye 1)
				CapPane.Data.VerticalStepIndex = EffectiveVerticalSteps;
				CapPane.Data.HorizontalStepIndex = CapIdx;
				CapPane.Data.NumHorizontalSteps = EffectiveHorizontalSteps;
				CapPane.Data.NumVerticalSteps = EffectiveVerticalSteps;
				CapPane.Data.EyeSeparation = 0.0f;
				CapPane.Data.EyeConvergenceDistance = EyeConvergenceDistance;
				CapPane.Data.bUseLocalRotation = bFollowCameraOrientation;
				CapPane.Data.FilterType = Filter;
				CapPane.Data.HorizontalFieldOfView = CapFOV;
				CapPane.Data.VerticalFieldOfView = CapFOV;
				CapPane.Data.Resolution = CapResolution;
				CapPane.PaneIndex = NumGridPanesPerEye + CapIdx;
				CapPane.NumPanesPerEye = NumPanesPerEye;
				CapPane.bIsCubemapFace = false;
				CapPane.PoleCapSign = static_cast<int8>(CapSign);
				CapPane.bIsSharedStereoPoleCap = true;
				CapPane.ProjectionOffsetX = 0.0f;
				CapPane.ViewStateIndex = (NumGridPanesPerEye * NumEyeRenders) + CapIdx;

				RenderSinglePane(CapSampleState, CapPane);
			}
		}
	}
}

void UMoviePipelinePanoramicPass::ScheduleReadbackAndAccumulation(const FMoviePipelineRenderPassMetrics& InSampleState, const FPanoPane& InPane, FCanvas& InCanvas)
{
	if (InSampleState.bDiscardResult)
	{
		return;
	}

	TSharedPtr<FAccumulatorPool::FAccumulatorInstance, ESPMode::ThreadSafe> SampleAccumulator = nullptr;
	{
		SCOPE_CYCLE_COUNTER(STAT_MoviePipeline_WaitForAvailableAccumulator);

		FMoviePipelinePassIdentifier PanePassIdentifier;
		if (InPane.bIsSharedStereoPoleCap)
		{
			PanePassIdentifier = FMoviePipelinePassIdentifier(FString::Printf(TEXT("%s_polecap_%d"), *PassIdentifier.Name, InPane.PoleCapSign > 0 ? 0 : 1));
		}
		else if (bStereo && bDisablePanoramic)
		{
			PanePassIdentifier = FMoviePipelinePassIdentifier(InPane.Data.EyeIndex == 0 ? TEXT("Eye0") : TEXT("Eye1"));
		}
		else if (bStereo)
		{
			PanePassIdentifier = FMoviePipelinePassIdentifier(FString::Printf(TEXT("%s_p%d_eye%d"), *PassIdentifier.Name, InPane.PaneIndex, InPane.Data.EyeIndex));
		}
		else
		{
			PanePassIdentifier = FMoviePipelinePassIdentifier(FString::Printf(TEXT("%s_p%d"), *PassIdentifier.Name, InPane.PaneIndex));
		}
		SampleAccumulator = AccumulatorPool->BlockAndGetAccumulator_GameThread(InSampleState.OutputState.OutputFrameNumber, PanePassIdentifier);
	}

	TSharedRef<FPanoramicImagePixelDataPayload, ESPMode::ThreadSafe> FramePayload = MakeShared<FPanoramicImagePixelDataPayload, ESPMode::ThreadSafe>();
	FramePayload->PassIdentifier = PassIdentifier;
	FramePayload->SampleState = InSampleState;
	FramePayload->SortingOrder = GetOutputFileSortingOrder();
	FramePayload->Pane = InPane;

	if (FramePayload->Pane.bIsSharedStereoPoleCap)
	{
		FramePayload->Debug_OverrideFilename = FString::Printf(TEXT("/%s_SS_%d_TS_%d_TileX_%d_TileY_%d_PoleCap_%d.%d.exr"),
			*FramePayload->PassIdentifier.Name, FramePayload->SampleState.SpatialSampleIndex, FramePayload->SampleState.TemporalSampleIndex,
			FramePayload->SampleState.TileIndexes.X, FramePayload->SampleState.TileIndexes.Y, FramePayload->Pane.PoleCapSign > 0 ? 0 : 1,
			FramePayload->SampleState.OutputState.OutputFrameNumber);
	}
	else if (FramePayload->Pane.Data.EyeIndex >= 0)
	{
		FramePayload->Debug_OverrideFilename = FString::Printf(TEXT("/%s_SS_%d_TS_%d_TileX_%d_TileY_%d_Pane_%d_Eye_%d.%d.exr"),
			*FramePayload->PassIdentifier.Name, FramePayload->SampleState.SpatialSampleIndex, FramePayload->SampleState.TemporalSampleIndex,
			FramePayload->SampleState.TileIndexes.X, FramePayload->SampleState.TileIndexes.Y, FramePayload->Pane.PaneIndex,
			FramePayload->Pane.Data.EyeIndex, FramePayload->SampleState.OutputState.OutputFrameNumber);
	}
	else
	{
		FramePayload->Debug_OverrideFilename = FString::Printf(TEXT("/%s_SS_%d_TS_%d_TileX_%d_TileY_%d_Pane_%d.%d.exr"),
			*FramePayload->PassIdentifier.Name, FramePayload->SampleState.SpatialSampleIndex, FramePayload->SampleState.TemporalSampleIndex,
			FramePayload->SampleState.TileIndexes.X, FramePayload->SampleState.TileIndexes.Y, FramePayload->Pane.PaneIndex,
			FramePayload->SampleState.OutputState.OutputFrameNumber);
	}

	TSharedPtr<FMoviePipelineSurfaceQueue, ESPMode::ThreadSafe> LocalSurfaceQueue = GetOrCreateSurfaceQueue(InSampleState.BackbufferSize, static_cast<IViewCalcPayload*>(&FramePayload->Pane));
	TSharedPtr<MoviePipeline::IMoviePipelineOutputMerger> OutputMerger = PanoramicOutputBlender;

	MoviePipeline::FImageSampleAccumulationArgs AccumulationArgs;
	{
		AccumulationArgs.OutputMerger = OutputMerger;
		AccumulationArgs.ImageAccumulator = StaticCastSharedPtr<FImageOverlappedAccumulator>(SampleAccumulator->Accumulator);
		AccumulationArgs.bAccumulateAlpha = bAccumulatorIncludesAlpha;
	}

	auto Callback = [this, FramePayload, AccumulationArgs, SampleAccumulator](TUniquePtr<FImagePixelData>&& InPixelData)
	{
		const bool bFinalSample = FramePayload->IsLastTile() && FramePayload->IsLastTemporalSample();

		FMoviePipelineBackgroundAccumulateTask Task;
		Task.LastCompletionEvent = SampleAccumulator->TaskPrereq;

		FGraphEventRef Event = Task.Execute([PixelData = MoveTemp(InPixelData), AccumulationArgs, bFinalSample, SampleAccumulator]() mutable
		{
			MoviePipeline::AccumulateSample_TaskThread(MoveTemp(PixelData), AccumulationArgs);
			if (bFinalSample)
			{
				SampleAccumulator->bIsActive = false;
				SampleAccumulator->TaskPrereq = nullptr;
			}
		});
		SampleAccumulator->TaskPrereq = Event;
		this->OutstandingTasks.Add(Event);
	};

	FRenderTarget* RenderTarget = InCanvas.GetRenderTarget();

	ENQUEUE_RENDER_COMMAND(CanvasRenderTargetResolveCommand)(
		[LocalSurfaceQueue, FramePayload, Callback, RenderTarget](FRHICommandListImmediate& RHICmdList) mutable
		{
			LocalSurfaceQueue->OnRenderTargetReady_RenderThread(RenderTarget->GetRenderTargetTexture(), FramePayload, MoveTemp(Callback));
		});
}

void UMoviePipelinePanoramicPass::UpdateTelemetry(FMoviePipelineShotRenderTelemetry* InTelemetry) const
{
	InTelemetry->bUsesPanoramic = true;
}
