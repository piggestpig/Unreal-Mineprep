// Copyright Epic Games, Inc. All Rights Reserved.
#include "MoviePipelinePanoramicBlender.h"
#include "MoviePipelinePanoramicPass.h"
#include "MovieRenderPipelineCoreModule.h"
#include "ImagePixelData.h"
#include "Async/ParallelFor.h"
#include "HAL/UnrealMemory.h"

namespace UE::MoviePipeline
{
DECLARE_CYCLE_STAT(TEXT("STAT_MoviePipeline_PanoBlendWait"), STAT_MoviePipeline_PanoBlendWait, STATGROUP_MoviePipeline);
DECLARE_CYCLE_STAT(TEXT("STAT_MoviePipeline_MineprepPanoBlend"), STAT_MoviePipeline_MineprepPanoBlend, STATGROUP_MoviePipeline);

namespace
{
	FORCEINLINE FLinearColor FetchSamplePixel(const EImagePixelType PixelType, const void* RawDataPtr, const int64 PixelIndex)
	{
		switch (PixelType)
		{
		case EImagePixelType::Float16:
			return FLinearColor(static_cast<const FFloat16Color*>(RawDataPtr)[PixelIndex]);
		case EImagePixelType::Float32:
			return static_cast<const FLinearColor*>(RawDataPtr)[PixelIndex];
		case EImagePixelType::Color:
			return FLinearColor(static_cast<const FColor*>(RawDataPtr)[PixelIndex]);
		default:
			return FLinearColor::Black;
		}
	}

	FORCEINLINE FLinearColor SamplePaneBilinear(
		const EImagePixelType PixelType,
		const void* RawDataPtr,
		const FIntPoint& SampleSize,
		const float PixelX,
		const float PixelY,
		bool& OutClipped)
	{
		if (PixelX < 0.0f || PixelX > static_cast<float>(SampleSize.X) ||
			PixelY < 0.0f || PixelY > static_cast<float>(SampleSize.Y))
		{
			OutClipped = true;
			return FLinearColor::Black;
		}

		OutClipped = false;
		const float CoordX = FMath::Clamp(PixelX - 0.5f, 0.0f, static_cast<float>(SampleSize.X - 1));
		const float CoordY = FMath::Clamp(PixelY - 0.5f, 0.0f, static_cast<float>(SampleSize.Y - 1));

		const int32 X0 = FMath::FloorToInt(CoordX);
		const int32 Y0 = FMath::FloorToInt(CoordY);
		const int32 X1 = FMath::Min(X0 + 1, SampleSize.X - 1);
		const int32 Y1 = FMath::Min(Y0 + 1, SampleSize.Y - 1);

		const float FracX = CoordX - static_cast<float>(X0);
		const float FracY = CoordY - static_cast<float>(Y0);

		const int64 Width = static_cast<int64>(SampleSize.X);
		const FLinearColor C00 = FetchSamplePixel(PixelType, RawDataPtr, static_cast<int64>(Y0) * Width + X0);
		const FLinearColor C10 = FetchSamplePixel(PixelType, RawDataPtr, static_cast<int64>(Y0) * Width + X1);
		const FLinearColor C01 = FetchSamplePixel(PixelType, RawDataPtr, static_cast<int64>(Y1) * Width + X0);
		const FLinearColor C11 = FetchSamplePixel(PixelType, RawDataPtr, static_cast<int64>(Y1) * Width + X1);

		FLinearColor Result =
			(C00 * (1.0f - FracX) + C10 * FracX) * (1.0f - FracY) +
			(C01 * (1.0f - FracX) + C11 * FracX) * FracY;
		Result.A = 1.0f;
		return Result;
	}

	FORCEINLINE float EvalCubicKernel(const float X, const float B, const float C)
	{
		const float AbsX = FMath::Abs(X);
		const float X2 = AbsX * AbsX;
		const float X3 = X2 * AbsX;
		if (AbsX <= 1.0f)
		{
			return ((12.0f - 9.0f * B - 6.0f * C) * X3 +
				(-18.0f + 12.0f * B + 6.0f * C) * X2 +
				(6.0f - 2.0f * B)) / 6.0f;
		}
		else if (AbsX < 2.0f)
		{
			return ((-B - 6.0f * C) * X3 +
				(6.0f * B + 30.0f * C) * X2 +
				(-12.0f * B - 48.0f * C) * AbsX +
				(8.0f * B + 24.0f * C)) / 6.0f;
		}
		return 0.0f;
	}

	FORCEINLINE FLinearColor SamplePaneCubic(
		const EImagePixelType PixelType,
		const void* RawDataPtr,
		const FIntPoint& SampleSize,
		const float PixelX,
		const float PixelY,
		const float CubicB,
		const float CubicC,
		bool& OutClipped)
	{
		if (PixelX < 0.0f || PixelX > static_cast<float>(SampleSize.X) ||
			PixelY < 0.0f || PixelY > static_cast<float>(SampleSize.Y))
		{
			OutClipped = true;
			return FLinearColor::Black;
		}

		OutClipped = false;
		const float CoordX = FMath::Clamp(PixelX - 0.5f, 0.0f, static_cast<float>(SampleSize.X - 1));
		const float CoordY = FMath::Clamp(PixelY - 0.5f, 0.0f, static_cast<float>(SampleSize.Y - 1));

		const int32 CenterX = FMath::FloorToInt(CoordX);
		const int32 CenterY = FMath::FloorToInt(CoordY);
		const float FracX = CoordX - static_cast<float>(CenterX);
		const float FracY = CoordY - static_cast<float>(CenterY);

		float WeightX[4];
		float WeightY[4];
		for (int32 i = 0; i < 4; ++i)
		{
			WeightX[i] = EvalCubicKernel(static_cast<float>(i - 1) - FracX, CubicB, CubicC);
			WeightY[i] = EvalCubicKernel(static_cast<float>(i - 1) - FracY, CubicB, CubicC);
		}

		const int64 Width = static_cast<int64>(SampleSize.X);
		FLinearColor Result(0.0f, 0.0f, 0.0f, 0.0f);
		for (int32 i = 0; i < 4; ++i)
		{
			const int32 SampleY = FMath::Clamp(CenterY + i - 1, 0, SampleSize.Y - 1);
			const int64 RowOffset = static_cast<int64>(SampleY) * Width;
			for (int32 j = 0; j < 4; ++j)
			{
				const int32 SampleX = FMath::Clamp(CenterX + j - 1, 0, SampleSize.X - 1);
				Result += (WeightX[j] * WeightY[i]) * FetchSamplePixel(PixelType, RawDataPtr, RowOffset + SampleX);
			}
		}
		Result.A = 1.0f;
		return Result;
	}

	FORCEINLINE FLinearColor PaneIdToFalseColor(const int32 PaneId)
	{
		static const FLinearColor Palette[] = {
			FLinearColor(0.15f, 0.55f, 0.95f, 1.0f), // Blue
			FLinearColor(0.15f, 0.85f, 0.35f, 1.0f), // Green
			FLinearColor(0.95f, 0.70f, 0.10f, 1.0f), // Amber
			FLinearColor(0.75f, 0.25f, 0.90f, 1.0f), // Purple
			FLinearColor(0.10f, 0.85f, 0.85f, 1.0f), // Cyan
			FLinearColor(0.95f, 0.35f, 0.65f, 1.0f), // Pink
			FLinearColor(0.60f, 0.90f, 0.15f, 1.0f), // Lime
			FLinearColor(0.95f, 0.45f, 0.15f, 1.0f), // Orange
			FLinearColor(0.45f, 0.45f, 0.95f, 1.0f), // Indigo
			FLinearColor(0.25f, 0.70f, 0.55f, 1.0f), // Teal
			FLinearColor(0.85f, 0.85f, 0.25f, 1.0f), // Yellow
			FLinearColor(0.85f, 0.50f, 0.85f, 1.0f), // Lavender
		};
		constexpr int32 PaletteSize = UE_ARRAY_COUNT(Palette);
		return Palette[FMath::Abs(PaneId) % PaletteSize];
	}

	FORCEINLINE FLinearColor HeatmapColor(const float T)
	{
		const float Clamped = FMath::Clamp(T, 0.0f, 1.0f);
		if (Clamped < 0.333f)
		{
			const float u = Clamped * 3.0f;
			return FLinearColor(0.0f, u, 1.0f - u * 0.5f, 1.0f);
		}
		else if (Clamped < 0.666f)
		{
			const float u = (Clamped - 0.333f) * 3.0f;
			return FLinearColor(u, 1.0f, 0.5f * (1.0f - u), 1.0f);
		}
		else
		{
			const float u = (Clamped - 0.666f) * 3.0f;
			return FLinearColor(1.0f, 1.0f - u, 0.0f, 1.0f);
		}
	}

	FORCEINLINE void ComputeAspectNormalizedCircleCoords(const int32 X, const int32 Y, const FIntPoint& Size, float& OutDX, float& OutDY)
	{
		const float U = (static_cast<float>(X) + 0.5f) / static_cast<float>(Size.X);
		const float V = (static_cast<float>(Y) + 0.5f) / static_cast<float>(Size.Y);
		const float NX = (U - 0.5f) * 2.0f;
		const float NY = (0.5f - V) * 2.0f;
		const float ScaleX = (Size.X > Size.Y) ? (static_cast<float>(Size.X) / static_cast<float>(Size.Y)) : 1.0f;
		const float ScaleY = (Size.Y > Size.X) ? (static_cast<float>(Size.Y) / static_cast<float>(Size.X)) : 1.0f;
		OutDX = NX * ScaleX;
		OutDY = NY * ScaleY;
	}

	FORCEINLINE float ComputePoleMergeAlpha(const float AbsLatDeg, const float StartAngle, const float EndAngle)
	{
		const float ClampedStart = FMath::Clamp(StartAngle, 0.0f, 89.0f);
		const float ClampedEnd = FMath::Clamp(FMath::Max(EndAngle, ClampedStart + 0.5f), 0.5f, 90.0f);
		if (AbsLatDeg <= ClampedStart)
		{
			return 0.0f;
		}
		if (AbsLatDeg >= ClampedEnd)
		{
			return 1.0f;
		}
		const float T = (AbsLatDeg - ClampedStart) / (ClampedEnd - ClampedStart);
		return T * T * (3.0f - 2.0f * T);
	}
} // anonymous namespace

// ============================================================================
// FMineprepPanoramicEyeBlender
// ============================================================================

void FMineprepPanoramicEyeBlender::Initialize(const FIntPoint InOutputResolution, const FPanoramicProjectionSettings& InSettings)
{
	OutputMapSize = InOutputResolution;
	Settings = InSettings;

	const int64 NumPixels = static_cast<int64>(OutputMapSize.X) * static_cast<int64>(OutputMapSize.Y);
	OutputMap.SetNumUninitialized(NumPixels, EAllowShrinking::No);
	if (NumPixels > 0)
	{
		FMemory::Memzero(OutputMap.GetData(), NumPixels * sizeof(FLinearColor));
	}

	if (Settings.bUseODSPoleCaps)
	{
		PoleCapMap.SetNumUninitialized(NumPixels, EAllowShrinking::No);
		if (NumPixels > 0)
		{
			FMemory::Memzero(PoleCapMap.GetData(), NumPixels * sizeof(FLinearColor));
		}
	}
	else
	{
		PoleCapMap.Empty();
	}

	// Precompute trigonometric LUTs for Equirectangular and Central Cylindrical projections
	LutCosTheta.Reset();
	LutSinTheta.Reset();
	LutCosPhi.Reset();
	LutSinPhi.Reset();
	LutCylZ.Reset();

	const bool bIsERP =
		Settings.ProjectionType == EPanoramicProjectionType::Equirectangular360 ||
		Settings.ProjectionType == EPanoramicProjectionType::Equirectangular180 ||
		Settings.ProjectionType == EPanoramicProjectionType::EquirectangularCustom;
	const bool bIsCyl = (Settings.ProjectionType == EPanoramicProjectionType::CentralCylindrical);

	if (bIsERP || bIsCyl)
	{
		double LonMinDeg = -180.0;
		double LonMaxDeg = 180.0;
		double LatMinDeg = -90.0;
		double LatMaxDeg = 90.0;

		if (Settings.ProjectionType == EPanoramicProjectionType::Equirectangular180)
		{
			LonMinDeg = -90.0;
			LonMaxDeg = 90.0;
		}
		else if (Settings.ProjectionType == EPanoramicProjectionType::EquirectangularCustom || bIsCyl)
		{
			LonMinDeg = FMath::Clamp(static_cast<double>(Settings.LongitudeMin), -180.0, 180.0);
			LonMaxDeg = FMath::Clamp(static_cast<double>(Settings.LongitudeMax), -180.0, 180.0);
			if (LonMaxDeg <= LonMinDeg)
			{
				LonMinDeg = -180.0;
				LonMaxDeg = 180.0;
			}
			LatMinDeg = FMath::Clamp(static_cast<double>(Settings.LatitudeMin), -90.0, 90.0);
			LatMaxDeg = FMath::Clamp(static_cast<double>(Settings.LatitudeMax), -90.0, 90.0);
			if (LatMaxDeg <= LatMinDeg)
			{
				LatMinDeg = -90.0;
				LatMaxDeg = 90.0;
			}
		}

		LutCosTheta.SetNumUninitialized(OutputMapSize.X);
		LutSinTheta.SetNumUninitialized(OutputMapSize.X);
		const double LonSpan = LonMaxDeg - LonMinDeg;
		const double InvW = 1.0 / static_cast<double>(FMath::Max(OutputMapSize.X, 1));
		for (int32 X = 0; X < OutputMapSize.X; ++X)
		{
			const double U = (static_cast<double>(X) + 0.5) * InvW;
			const double ThetaRad = FMath::DegreesToRadians(LonMinDeg + LonSpan * U);
			LutCosTheta[X] = static_cast<float>(FMath::Cos(ThetaRad));
			LutSinTheta[X] = static_cast<float>(FMath::Sin(ThetaRad));
		}

		const double InvH = 1.0 / static_cast<double>(FMath::Max(OutputMapSize.Y, 1));
		if (bIsERP)
		{
			LutCosPhi.SetNumUninitialized(OutputMapSize.Y);
			LutSinPhi.SetNumUninitialized(OutputMapSize.Y);
			const double LatSpan = LatMaxDeg - LatMinDeg;
			for (int32 Y = 0; Y < OutputMapSize.Y; ++Y)
			{
				const double V = (static_cast<double>(Y) + 0.5) * InvH;
				// Top row (Y=0) is +LatMax (north pole), bottom row (Y=H-1) is LatMin (south pole).
				const double PhiRad = FMath::DegreesToRadians(LatMaxDeg - LatSpan * V);
				LutCosPhi[Y] = static_cast<float>(FMath::Cos(PhiRad));
				LutSinPhi[Y] = static_cast<float>(FMath::Sin(PhiRad));
			}
		}
		else
		{
			LutCylZ.SetNumUninitialized(OutputMapSize.Y);
			const double TanMin = FMath::Tan(FMath::DegreesToRadians(FMath::Clamp(LatMinDeg, -85.0, 85.0)));
			const double TanMax = FMath::Tan(FMath::DegreesToRadians(FMath::Clamp(LatMaxDeg, -85.0, 85.0)));
			for (int32 Y = 0; Y < OutputMapSize.Y; ++Y)
			{
				const double V = (static_cast<double>(Y) + 0.5) * InvH;
				LutCylZ[Y] = static_cast<float>(FMath::Lerp(TanMax, TanMin, V));
			}
		}
	}

	// Allocate diagnostic buffers only when diagnostic mode is active
	if (Settings.DiagnosticMode != EPanoramicDiagnosticMode::None)
	{
		DominantPaneId.SetNumUninitialized(NumPixels, EAllowShrinking::No);
		DominantPaneWeight.SetNumUninitialized(NumPixels, EAllowShrinking::No);
		OverlapMinLuma.SetNumUninitialized(NumPixels, EAllowShrinking::No);
		OverlapMaxLuma.SetNumUninitialized(NumPixels, EAllowShrinking::No);
		OverlapCount.SetNumUninitialized(NumPixels, EAllowShrinking::No);

		ParallelFor(OutputMapSize.Y, [this](int32 Y)
		{
			const int64 RowStart = static_cast<int64>(Y) * static_cast<int64>(OutputMapSize.X);
			for (int32 X = 0; X < OutputMapSize.X; ++X)
			{
				const int64 Idx = RowStart + X;
				DominantPaneId[Idx] = -1;
				DominantPaneWeight[Idx] = 0.0f;
				OverlapMinLuma[Idx] = FLT_MAX;
				OverlapMaxLuma[Idx] = -FLT_MAX;
				OverlapCount[Idx] = 0;
			}
		});
	}
	else
	{
		DominantPaneId.Empty();
		DominantPaneWeight.Empty();
		OverlapMinLuma.Empty();
		OverlapMaxLuma.Empty();
		OverlapCount.Empty();
	}

	// Concurrency = 1 per eye: each pane task saturates all worker cores via ParallelFor over rows
	// and writes directly into OutputMap without needing a multi-GB temporary buffer pool.
	TaskConcurrencyLimiter = MakeUnique<UE::Tasks::FTaskConcurrencyLimiter>(1);
}

bool FMineprepPanoramicEyeBlender::IsPixelInsideProjection(const int32 X, const int32 Y) const
{
	switch (Settings.ProjectionType)
	{
	case EPanoramicProjectionType::FisheyeEquidistant:
	case EPanoramicProjectionType::FisheyeEquisolid:
	case EPanoramicProjectionType::MirrorBall:
	{
		float DX, DY;
		ComputeAspectNormalizedCircleCoords(X, Y, OutputMapSize, DX, DY);
		return (DX * DX + DY * DY) <= 1.0f;
	}
	default:
		return true;
	}
}

bool FMineprepPanoramicEyeBlender::ComputeOutputDirection(const int32 X, const int32 Y, FVector& OutDirection) const
{
	switch (Settings.ProjectionType)
	{
	case EPanoramicProjectionType::Equirectangular360:
	case EPanoramicProjectionType::Equirectangular180:
	case EPanoramicProjectionType::EquirectangularCustom:
	{
		const float CosPhi = LutCosPhi[Y];
		OutDirection = FVector(CosPhi * LutCosTheta[X], CosPhi * LutSinTheta[X], LutSinPhi[Y]);
		return true;
	}
	case EPanoramicProjectionType::CentralCylindrical:
	{
		const float Z = LutCylZ[Y];
		const float InvLen = FMath::InvSqrt(1.0f + Z * Z);
		OutDirection = FVector(LutCosTheta[X] * InvLen, LutSinTheta[X] * InvLen, Z * InvLen);
		return true;
	}
	case EPanoramicProjectionType::FisheyeEquidistant:
	{
		float DX, DY;
		ComputeAspectNormalizedCircleCoords(X, Y, OutputMapSize, DX, DY);
		const float R2 = DX * DX + DY * DY;
		if (R2 > 1.0f)
		{
			return false;
		}
		const float R = FMath::Sqrt(R2);
		const float HalfFOVRad = FMath::DegreesToRadians(FMath::Clamp(Settings.FisheyeFOV, 10.0f, 360.0f) * 0.5f);
		const float Angle = R * HalfFOVRad;
		const float SinA = FMath::Sin(Angle);
		const float CosA = FMath::Cos(Angle);
		const float InvR = (R > KINDA_SMALL_NUMBER) ? (1.0f / R) : 0.0f;
		OutDirection = FVector(CosA, SinA * DX * InvR, SinA * DY * InvR);
		return true;
	}
	case EPanoramicProjectionType::FisheyeEquisolid:
	{
		float DX, DY;
		ComputeAspectNormalizedCircleCoords(X, Y, OutputMapSize, DX, DY);
		const float R2 = DX * DX + DY * DY;
		if (R2 > 1.0f)
		{
			return false;
		}
		const float R = FMath::Sqrt(R2);
		const float QuarterFOVRad = FMath::DegreesToRadians(FMath::Clamp(Settings.FisheyeFOV, 10.0f, 360.0f) * 0.25f);
		const float SinQuarter = FMath::Sin(QuarterFOVRad);
		const float Angle = 2.0f * FMath::Asin(FMath::Clamp(R * SinQuarter, 0.0f, 1.0f));
		const float SinA = FMath::Sin(Angle);
		const float CosA = FMath::Cos(Angle);
		const float InvR = (R > KINDA_SMALL_NUMBER) ? (1.0f / R) : 0.0f;
		OutDirection = FVector(CosA, SinA * DX * InvR, SinA * DY * InvR);
		return true;
	}
	case EPanoramicProjectionType::EquiangularCubemapFace:
	{
		const float U = (static_cast<float>(X) + 0.5f) / static_cast<float>(OutputMapSize.X);
		const float V = (static_cast<float>(Y) + 0.5f) / static_cast<float>(OutputMapSize.Y);
		const float Alpha = (U - 0.5f) * HALF_PI;
		const float Beta = (0.5f - V) * HALF_PI;
		const float TanA = FMath::Tan(Alpha);
		const float TanB = FMath::Tan(Beta);
		const float InvLen = FMath::InvSqrt(1.0f + TanA * TanA + TanB * TanB);
		OutDirection = FVector(InvLen, TanA * InvLen, TanB * InvLen);
		return true;
	}
	case EPanoramicProjectionType::MirrorBall:
	{
		float DX, DY;
		ComputeAspectNormalizedCircleCoords(X, Y, OutputMapSize, DX, DY);
		const float R2 = DX * DX + DY * DY;
		if (R2 > 1.0f)
		{
			return false;
		}
		const float NZ = FMath::Sqrt(FMath::Max(0.0f, 1.0f - R2));
		// Reflect incoming ray I=(-1, 0, 0) about hemisphere normal N=(NZ, DX, DY) so center maps to +X forward.
		OutDirection = FVector(2.0f * NZ * NZ - 1.0f, 2.0f * NZ * DX, 2.0f * NZ * DY);
		return true;
	}
	default:
		return false;
	}
}

void FMineprepPanoramicEyeBlender::BlendSample_AnyThread(const TSharedPtr<FImagePixelData, ESPMode::ThreadSafe>& InData, const FPanoPane& Pane)
{
	if (!InData.IsValid())
	{
		return;
	}

	TaskConcurrencyLimiter->Push(UE_SOURCE_LOCATION, [
		this,
		Pane,
		InData](uint32 /*Slot*/)
	{
		SCOPE_CYCLE_COUNTER(STAT_MoviePipeline_MineprepPanoBlend);

		const FIntPoint SampleSize = InData->GetSize();
		if (SampleSize.X <= 0 || SampleSize.Y <= 0 || OutputMapSize.X <= 0 || OutputMapSize.Y <= 0)
		{
			return;
		}

		const bool bIsPoleCap = (Pane.PoleCapSign != 0);
		if (bIsPoleCap && PoleCapMap.Num() != static_cast<int64>(OutputMapSize.X) * static_cast<int64>(OutputMapSize.Y))
		{
			return;
		}

		const EImagePixelType PixelType = InData->GetType();
		const void* RawDataPtr = nullptr;
		int64 RawSizeBytes = 0;
		InData->GetRawData(RawDataPtr, RawSizeBytes);
		if (!RawDataPtr)
		{
			return;
		}

		// Orthonormal basis of this pane in target panoramic space (gimbal-lock-free FQuat).
		const FQuat SampleQuat = Pane.Data.bUseLocalRotation ? Pane.CameraLocalQuat : Pane.CameraQuat;
		const FVector PaneFwd = SampleQuat.RotateVector(FVector::ForwardVector);
		const FVector PaneRight = SampleQuat.RotateVector(FVector::RightVector);
		const FVector PaneUp = SampleQuat.RotateVector(FVector::UpVector);

		const float ClampedHFOV = FMath::Clamp(Pane.Data.HorizontalFieldOfView, 1.0f, 179.0f);
		const float TanHalfHFOV = FMath::Tan(FMath::DegreesToRadians(ClampedHFOV * 0.5f));
		const float TanHalfVFOV = TanHalfHFOV * (static_cast<float>(SampleSize.Y) / static_cast<float>(SampleSize.X));
		const float InvTanHalfHFOV = 1.0f / TanHalfHFOV;
		const float InvTanHalfVFOV = 1.0f / TanHalfVFOV;
		const float ProjectionOffsetX = Pane.ProjectionOffsetX;

		// Conservative frustum bounding cone cosine for fast per-row / per-pixel rejection.
		const float CosHalfDiag = FMath::InvSqrt(1.0f + TanHalfHFOV * TanHalfHFOV + TanHalfVFOV * TanHalfVFOV) * 0.98f;
		const float PaneFwdHorzLen = FMath::Sqrt(PaneFwd.X * PaneFwd.X + PaneFwd.Y * PaneFwd.Y);

		// Cosine angular falloff constants for PaneGrid (zero trig in hot loop via InvSqrt(1 + u^2)).
		const float CosHalfHFOV = FMath::InvSqrt(1.0f + TanHalfHFOV * TanHalfHFOV);
		const float CosHalfVFOV = FMath::InvSqrt(1.0f + TanHalfVFOV * TanHalfVFOV);
		const float InvOneMinusCosH = 1.0f / FMath::Max(1.0f - CosHalfHFOV, KINDA_SMALL_NUMBER);
		const float InvOneMinusCosV = 1.0f / FMath::Max(1.0f - CosHalfVFOV, KINDA_SMALL_NUMBER);

		// Symmetric smoothstep feathering constants for Cubemap faces (preserves central 90 deg sharpness).
		const bool bIsCubemap = Pane.bIsCubemapFace;
		const float EdgeTan = TanHalfHFOV;
		const bool bHardCubemap = bIsCubemap && (EdgeTan <= 1.001f);
		const float PixelSafeScale = FMath::Max(0.95f, (static_cast<float>(SampleSize.X) - 2.0f) / static_cast<float>(SampleSize.X));
		const float CubemapOuterBound = bHardCubemap
			? 1.0001f
			: FMath::Max(1.0f + (EdgeTan - 1.0f) * 0.5f, EdgeTan * PixelSafeScale);
		const float CubemapInnerBound = bHardCubemap ? 1.0001f : (1.0f / CubemapOuterBound);
		const float InvCubemapBand = (!bHardCubemap && CubemapOuterBound > CubemapInnerBound + 1e-5f)
			? (1.0f / (CubemapOuterBound - CubemapInnerBound))
			: 0.0f;

		const bool bUseBilinear = (Pane.Data.FilterType == EMoviePipelinePanoramicFilterType::Bilinear);
		float CubicB = 0.0f;
		float CubicC = 0.5f;
		if (!bUseBilinear)
		{
			const FPanoramicPane::FCubicInterpolationParams CubicParams = FPanoramicPane::FCubicInterpolationParams::GetParamsForType(Pane.Data.FilterType);
			CubicB = CubicParams.ParamB;
			CubicC = CubicParams.ParamC;
		}

		const bool bIsERP =
			Settings.ProjectionType == EPanoramicProjectionType::Equirectangular360 ||
			Settings.ProjectionType == EPanoramicProjectionType::Equirectangular180 ||
			Settings.ProjectionType == EPanoramicProjectionType::EquirectangularCustom;
		const bool bDiagnostic = (Settings.DiagnosticMode != EPanoramicDiagnosticMode::None);
		const int16 PaneId16 = static_cast<int16>(Pane.PaneIndex);
		const double Yaw = FMath::RadiansToDegrees(FMath::Atan2(PaneFwd.Y, PaneFwd.X));
		const double Arc = Settings.LongitudeMax - Settings.LongitudeMin;

		ParallelFor(OutputMapSize.Y, [&](int32 Y)
		{
			int32 First = 0, End = OutputMapSize.X;
			if (bIsERP)
			{
				// Intersect this latitude with the same conservative cone as the pixel test.
				const float Radius = LutCosPhi[Y] * PaneFwdHorzLen;
				const float Threshold = CosHalfDiag - LutSinPhi[Y] * static_cast<float>(PaneFwd.Z);
				if (Radius < Threshold) return;
				if (Radius > SMALL_NUMBER && Threshold > -Radius && Arc > 0)
				{
					const double HalfWidth = FMath::RadiansToDegrees(FMath::Acos(FMath::Clamp(Threshold / Radius, -1.f, 1.f)));
					// Wrapped intervals and polar rows keep the full-width fallback.
					if (FMath::Abs(Yaw) + HalfWidth < 180.0)
					{
						const double Density = OutputMapSize.X / Arc;
						First = FMath::Max(0, FMath::FloorToInt((Yaw - HalfWidth - Settings.LongitudeMin) * Density) - 1);
						End = FMath::Min(End, FMath::CeilToInt((Yaw + HalfWidth - Settings.LongitudeMin) * Density) + 1);
					}
				}
			}

			const float RowPoleT = (bIsPoleCap && bIsERP && bDiagnostic)
				? ComputePoleMergeAlpha(
					FMath::RadiansToDegrees(FMath::Asin(FMath::Clamp(FMath::Abs(LutSinPhi[Y]), 0.0f, 1.0f))),
					Settings.PoleMergeStartAngle,
					Settings.PoleMergeEndAngle)
				: 0.0f;

			const int64 RowStart = static_cast<int64>(Y) * static_cast<int64>(OutputMapSize.X);
			for (int32 X = First; X < End; ++X)
			{
				FVector OutputDir;
				if (!ComputeOutputDirection(X, Y, OutputDir))
				{
					continue;
				}

				if (bIsPoleCap && (OutputDir.Z * static_cast<double>(Pane.PoleCapSign)) <= 0.0)
				{
					continue;
				}

				const float LocalX = static_cast<float>(FVector::DotProduct(OutputDir, PaneFwd));
				if (LocalX <= CosHalfDiag)
				{
					continue;
				}

				const float InvLocalX = 1.0f / LocalX;
				const float U = static_cast<float>(FVector::DotProduct(OutputDir, PaneRight)) * InvLocalX;
				const float V = static_cast<float>(FVector::DotProduct(OutputDir, PaneUp)) * InvLocalX;

				const float NdcX = U * InvTanHalfHFOV + ProjectionOffsetX;
				const float NdcY = V * InvTanHalfVFOV;
				if (FMath::Abs(NdcX) >= 1.0f || FMath::Abs(NdcY) >= 1.0f)
				{
					continue;
				}

				if (bIsPoleCap)
				{
					const float EdgeMax = FMath::Max(FMath::Abs(NdcX), FMath::Abs(NdcY));
					float CapFade = 1.0f;
					if (EdgeMax > 0.90f)
					{
						const float S = FMath::Clamp((1.0f - EdgeMax) / 0.10f, 0.0f, 1.0f);
						CapFade = S * S * (3.0f - 2.0f * S);
					}
					if (CapFade <= KINDA_SMALL_NUMBER)
					{
						continue;
					}

					const float PixelX = (NdcX * 0.5f + 0.5f) * static_cast<float>(SampleSize.X);
					const float PixelY = (0.5f - NdcY * 0.5f) * static_cast<float>(SampleSize.Y);

					bool bClipped = false;
					FLinearColor SampleColor = bUseBilinear
						? SamplePaneBilinear(PixelType, RawDataPtr, SampleSize, PixelX, PixelY, bClipped)
						: SamplePaneCubic(PixelType, RawDataPtr, SampleSize, PixelX, PixelY, CubicB, CubicC, bClipped);

					if (!bClipped)
					{
						const int64 DestIdx = RowStart + X;
						PoleCapMap[DestIdx] = FLinearColor(SampleColor.R, SampleColor.G, SampleColor.B, CapFade);

						if (bDiagnostic)
						{
							const float PoleT = bIsERP
								? RowPoleT
								: ComputePoleMergeAlpha(
									FMath::RadiansToDegrees(FMath::Asin(FMath::Clamp(FMath::Abs(static_cast<float>(OutputDir.Z)), 0.0f, 1.0f))),
									Settings.PoleMergeStartAngle,
									Settings.PoleMergeEndAngle);
							const float EffectivePoleT = PoleT * CapFade;
							if (EffectivePoleT > 0.5f)
							{
								DominantPaneWeight[DestIdx] = 1e6f;
								DominantPaneId[DestIdx] = PaneId16;
							}
							if (EffectivePoleT > 0.02f && EffectivePoleT < 0.98f)
							{
								const float Luma = FMath::Max(0.0f, 0.2126f * SampleColor.R + 0.7152f * SampleColor.G + 0.0722f * SampleColor.B);
								OverlapMinLuma[DestIdx] = FMath::Min(OverlapMinLuma[DestIdx], Luma);
								OverlapMaxLuma[DestIdx] = FMath::Max(OverlapMaxLuma[DestIdx], Luma);
								if (OverlapCount[DestIdx] < 255)
								{
									OverlapCount[DestIdx]++;
								}
							}
						}
					}
					continue;
				}

				float Weight = 0.0f;
				if (bIsCubemap)
				{
					const float TMax = FMath::Max(FMath::Abs(U), FMath::Abs(V));
					if (bHardCubemap)
					{
						Weight = (TMax <= 1.0001f) ? 1.0f : 0.0f;
					}
					else if (TMax >= CubemapOuterBound)
					{
						continue;
					}
					else if (TMax <= CubemapInnerBound)
					{
						Weight = 1.0f;
					}
					else
					{
						const float S = (CubemapOuterBound - TMax) * InvCubemapBand;
						Weight = S * S * (3.0f - 2.0f * S);
					}
				}
				else
				{
					const float CosAngleX = FMath::InvSqrt(1.0f + U * U);
					const float CosAngleY = FMath::InvSqrt(1.0f + V * V);
					const float WeightX = FMath::Max(CosAngleX - CosHalfHFOV, 0.0f) * InvOneMinusCosH;
					const float WeightY = FMath::Max(CosAngleY - CosHalfVFOV, 0.0f) * InvOneMinusCosV;
					const float SampleWeight = WeightX * WeightY;
					Weight = SampleWeight * SampleWeight;
				}

				if (Weight <= KINDA_SMALL_NUMBER)
				{
					continue;
				}

				const float PixelX = (NdcX * 0.5f + 0.5f) * static_cast<float>(SampleSize.X);
				const float PixelY = (0.5f - NdcY * 0.5f) * static_cast<float>(SampleSize.Y);

				bool bClipped = false;
				FLinearColor SampleColor = bUseBilinear
					? SamplePaneBilinear(PixelType, RawDataPtr, SampleSize, PixelX, PixelY, bClipped)
					: SamplePaneCubic(PixelType, RawDataPtr, SampleSize, PixelX, PixelY, CubicB, CubicC, bClipped);

				if (!bClipped)
				{
					const int64 DestIdx = RowStart + X;
					FLinearColor& Dest = OutputMap[DestIdx];
					Dest.R += SampleColor.R * Weight;
					Dest.G += SampleColor.G * Weight;
					Dest.B += SampleColor.B * Weight;
					Dest.A += Weight;

					if (bDiagnostic)
					{
						if (Weight > DominantPaneWeight[DestIdx])
						{
							DominantPaneWeight[DestIdx] = Weight;
							DominantPaneId[DestIdx] = PaneId16;
						}
						if (Weight > 0.02f)
						{
							const float Luma = FMath::Max(0.0f, 0.2126f * SampleColor.R + 0.7152f * SampleColor.G + 0.0722f * SampleColor.B);
							OverlapMinLuma[DestIdx] = FMath::Min(OverlapMinLuma[DestIdx], Luma);
							OverlapMaxLuma[DestIdx] = FMath::Max(OverlapMaxLuma[DestIdx], Luma);
							if (OverlapCount[DestIdx] < 255)
							{
								OverlapCount[DestIdx]++;
							}
						}
					}
				}
			}
		});
	});
}

void FMineprepPanoramicEyeBlender::FetchFinalPixelDataLinearColor(TArray64<FLinearColor>& OutPixelData) const
{
	OutPixelData.SetNumUninitialized(OutputMap.Num());
	WriteFinalRows(OutPixelData.GetData(), OutputMapSize.X);
}

void FMineprepPanoramicEyeBlender::WriteFinalRows(FLinearColor* Output, int32 Stride) const
{
	const int64 NumPixels = OutputMap.Num();
	const EPanoramicDiagnosticMode DiagMode = Settings.DiagnosticMode;
	const bool bUsePoleCaps = Settings.bUseODSPoleCaps && (PoleCapMap.Num() == NumPixels);
	const bool bIsERP =
		Settings.ProjectionType == EPanoramicProjectionType::Equirectangular360 ||
		Settings.ProjectionType == EPanoramicProjectionType::Equirectangular180 ||
		Settings.ProjectionType == EPanoramicProjectionType::EquirectangularCustom;

	ParallelFor(OutputMapSize.Y, [&](int32 Y)
	{
		const float RowPoleT = (bUsePoleCaps && bIsERP)
			? ComputePoleMergeAlpha(
				FMath::RadiansToDegrees(FMath::Asin(FMath::Clamp(FMath::Abs(LutSinPhi[Y]), 0.0f, 1.0f))),
				Settings.PoleMergeStartAngle,
				Settings.PoleMergeEndAngle)
			: 0.0f;

		FLinearColor* Row = Output + int64(Y) * Stride;
		const int64 RowStart = static_cast<int64>(Y) * static_cast<int64>(OutputMapSize.X);
		for (int32 X = 0; X < OutputMapSize.X; ++X)
		{
			const int64 Idx = RowStart + X;
			const FLinearColor Accum = OutputMap[Idx];
			const bool bHasGrid = (Accum.A > KINDA_SMALL_NUMBER);

			bool bHasCap = false;
			FLinearColor CapEntry(0.0f, 0.0f, 0.0f, 0.0f);
			float EffectivePoleT = 0.0f;
			if (bUsePoleCaps)
			{
				CapEntry = PoleCapMap[Idx];
				bHasCap = (CapEntry.A > KINDA_SMALL_NUMBER);
				if (bHasCap)
				{
					float PoleT = RowPoleT;
					if (!bIsERP)
					{
						FVector Dir;
						if (ComputeOutputDirection(X, Y, Dir))
						{
							const float AbsLatDeg = FMath::RadiansToDegrees(FMath::Asin(FMath::Clamp(FMath::Abs(static_cast<float>(Dir.Z)), 0.0f, 1.0f)));
							PoleT = ComputePoleMergeAlpha(AbsLatDeg, Settings.PoleMergeStartAngle, Settings.PoleMergeEndAngle);
						}
					}
					EffectivePoleT = bHasGrid ? (PoleT * CapEntry.A) : 1.0f;
				}
			}

			auto EvalFinalColor = [&]() -> FLinearColor
			{
				FLinearColor GridColor(0.0f, 0.0f, 0.0f, 1.0f);
				if (bHasGrid)
				{
					const float InvW = 1.0f / Accum.A;
					GridColor = FLinearColor(Accum.R * InvW, Accum.G * InvW, Accum.B * InvW, 1.0f);
				}

				if (EffectivePoleT <= KINDA_SMALL_NUMBER)
				{
					return GridColor;
				}
				if (EffectivePoleT >= 1.0f - KINDA_SMALL_NUMBER)
				{
					return FLinearColor(CapEntry.R, CapEntry.G, CapEntry.B, 1.0f);
				}
				return FLinearColor(
					FMath::Lerp(GridColor.R, CapEntry.R, EffectivePoleT),
					FMath::Lerp(GridColor.G, CapEntry.G, EffectivePoleT),
					FMath::Lerp(GridColor.B, CapEntry.B, EffectivePoleT),
					1.0f);
			};

			if (DiagMode == EPanoramicDiagnosticMode::None)
			{
				Row[X] = EvalFinalColor();
				continue;
			}

			// Diagnostic modes distinguish outside-projection-circle pixels from actual zero-coverage holes.
			if (!IsPixelInsideProjection(X, Y))
			{
				Row[X] = FLinearColor(0.02f, 0.02f, 0.02f, 1.0f);
				continue;
			}

			const bool bHasCoverage = bHasGrid || bHasCap;

			if (DiagMode == EPanoramicDiagnosticMode::DominantPane)
			{
				if (!bHasCoverage || DominantPaneId[Idx] < 0)
				{
					// Bright red marks zero-coverage hole
					Row[X] = FLinearColor(8.0f, 0.0f, 0.0f, 1.0f);
				}
				else
				{
					FLinearColor BaseColor = PaneIdToFalseColor(DominantPaneId[Idx]);
					// Slightly brighten overlap transition zones so blend widths are visible
					if (OverlapCount[Idx] >= 2)
					{
						BaseColor = FLinearColor::LerpUsingHSV(BaseColor, FLinearColor::White, 0.35f);
					}
					Row[X] = BaseColor;
				}
			}
			else if (DiagMode == EPanoramicDiagnosticMode::TotalWeight)
			{
				if (!bHasCoverage)
				{
					// Bright red marks zero-coverage hole
					Row[X] = FLinearColor(8.0f, 0.0f, 0.0f, 1.0f);
				}
				else
				{
					const float CombinedWeight = bUsePoleCaps
						? (Accum.A * (1.0f - EffectivePoleT) + (bHasCap ? CapEntry.A : 0.0f) * EffectivePoleT)
						: Accum.A;
					// Map total weight [0 .. 2.0] to blue -> green -> yellow -> red
					Row[X] = HeatmapColor(CombinedWeight * 0.5f);
				}
			}
			else // EPanoramicDiagnosticMode::SeamDifference
			{
				if (!bHasCoverage)
				{
					// Bright blue marks zero-coverage hole
					Row[X] = FLinearColor(0.0f, 0.0f, 8.0f, 1.0f);
				}
				else if (OverlapCount[Idx] < 2)
				{
					// Dimmed scene luminance outside overlap zones so geometry stays readable
					const FLinearColor FinalColor = EvalFinalColor();
					const float Luma = FMath::Clamp(0.2126f * FinalColor.R + 0.7152f * FinalColor.G + 0.0722f * FinalColor.B, 0.0f, 4.0f);
					const float Dim = Luma * 0.12f;
					Row[X] = FLinearColor(Dim, Dim, Dim, 1.0f);
				}
				else
				{
					const float MinL = OverlapMinLuma[Idx];
					const float MaxL = OverlapMaxLuma[Idx];
					const float Diff = FMath::Max(0.0f, MaxL - MinL);
					const float RefL = FMath::Max(0.05f, 0.5f * (MaxL + MinL));
					// Relative discrepancy (0% -> black, 50%+ -> bright red)
					const float Metric = FMath::Clamp(Diff / (RefL * 0.5f), 0.0f, 1.0f);
					Row[X] = HeatmapColor(Metric);
				}
			}
		}
	});
}

// ============================================================================
// FMoviePipelinePanoramicBlender
// ============================================================================

FMoviePipelinePanoramicBlender::FMoviePipelinePanoramicBlender(
	TSharedPtr<::MoviePipeline::IMoviePipelineOutputMerger> InOutputMerger,
	const FIntPoint InOutputResolution,
	bool bInStereo,
	EStereoOutputFormat InStereoOutputFormat,
	bool bInDisablePanoramic,
	const FPanoramicProjectionSettings& InProjectionSettings)
	: OutputResolution(InOutputResolution)
	, OutputMerger(InOutputMerger)
	, bStereo(bInStereo)
	, StereoOutputFormat(InStereoOutputFormat)
	, bDisablePanoramic(bInDisablePanoramic)
	, ProjectionSettings(InProjectionSettings)
{
}

void FMoviePipelinePanoramicBlender::OnCompleteRenderPassDataAvailable_AnyThread(TUniquePtr<FImagePixelData>&& InData)
{
	// Copy the payload at the start because pixel data will be shared across async tasks.
	TSharedRef<FPanoramicImagePixelDataPayload> DataPayload = StaticCastSharedRef<FPanoramicImagePixelDataPayload>(InData->GetPayload<FPanoramicImagePixelDataPayload>()->Copy());
	TSharedPtr<FImagePixelData, ESPMode::ThreadSafe> SharedData(InData.Release());

	if (bStereo && DataPayload->Pane.bIsSharedStereoPoleCap)
	{
		ProcessPaneForEye(0, SharedData, DataPayload);
		ProcessPaneForEye(1, SharedData, DataPayload);
	}
	else
	{
		ProcessPaneForEye(DataPayload->Pane.Data.EyeIndex, SharedData, DataPayload);
	}
}

void FMoviePipelinePanoramicBlender::ProcessPaneForEye(
	const int32 ThisEyeIndex,
	const TSharedPtr<FImagePixelData, ESPMode::ThreadSafe>& SharedData,
	const TSharedRef<FPanoramicImagePixelDataPayload>& DataPayload)
{
	const int32 OutputFrameNumber = DataPayload->SampleState.OutputState.OutputFrameNumber;

	FPoolEntry* TargetBlender = nullptr;
	FPoolEntry* OtherEyeBlender = nullptr;
	{
		FScopeLock ScopeLock(&GlobalQueueDataMutex);

		for (TUniquePtr<FPoolEntry>& Item : PendingData)
		{
			if (Item->OutputFrameNumber == OutputFrameNumber && Item->EyeIndex == ThisEyeIndex && Item->bActive)
			{
				TargetBlender = Item.Get();
				break;
			}
		}

		if (!TargetBlender)
		{
			for (TUniquePtr<FPoolEntry>& Item : PendingData)
			{
				if (!Item->bActive)
				{
					TargetBlender = Item.Get();
					break;
				}
			}
			if (!TargetBlender)
			{
				TUniquePtr<FPoolEntry> NewEntry = MakeUnique<FPoolEntry>();
				int32 NewIndex = PendingData.Add(MoveTemp(NewEntry));
				TargetBlender = PendingData[NewIndex].Get();
			}
			check(TargetBlender);
			TargetBlender->OutputFrameNumber = OutputFrameNumber;
			TargetBlender->EyeIndex = ThisEyeIndex;
			TargetBlender->bActive = true;
			TargetBlender->NumCompletedAccumulations = 0;

			if (!bDisablePanoramic)
			{
				TargetBlender->Blender.Initialize(OutputResolution, ProjectionSettings);
			}
		}
	}

	if (bDisablePanoramic)
	{
		// Non-panoramic flat stereo: store raw pixels directly
		const FIntPoint Size = SharedData->GetSize();
		const int64 NumPixels = static_cast<int64>(Size.X) * static_cast<int64>(Size.Y);
		const EImagePixelType PixelType = SharedData->GetType();
		const void* RawDataPtr = nullptr;
		int64 RawSizeBytes = 0;
		SharedData->GetRawData(RawDataPtr, RawSizeBytes);

		FScopeLock ScopeLock(&GlobalQueueDataMutex);
		TargetBlender->RawPixels.SetNumUninitialized(NumPixels);
		if (RawDataPtr && NumPixels > 0)
		{
			if (PixelType == EImagePixelType::Float32)
			{
				FMemory::Memcpy(TargetBlender->RawPixels.GetData(), RawDataPtr, NumPixels * sizeof(FLinearColor));
			}
			else if (PixelType == EImagePixelType::Float16)
			{
				const FFloat16Color* Src = static_cast<const FFloat16Color*>(RawDataPtr);
				for (int64 i = 0; i < NumPixels; ++i)
				{
					TargetBlender->RawPixels[i] = FLinearColor(Src[i]);
				}
			}
			else if (PixelType == EImagePixelType::Color)
			{
				const FColor* Src = static_cast<const FColor*>(RawDataPtr);
				for (int64 i = 0; i < NumPixels; ++i)
				{
					TargetBlender->RawPixels[i] = FLinearColor(Src[i]);
				}
			}
		}
	}
	else
	{
		TargetBlender->Blender.BlendSample_AnyThread(SharedData, DataPayload->Pane);
	}

	const bool bIsStereo = (ThisEyeIndex >= 0);
	const bool bImmediatePerEyeDelivery = bIsStereo && (StereoOutputFormat == EStereoOutputFormat::Separate);
	bool bReadyToDeliver = false;
	{
		FScopeLock ScopeLock(&GlobalQueueDataMutex);
		const int32 NumCompleted = ++TargetBlender->NumCompletedAccumulations;
		const int32 ExpectedSamples = FMath::Max(1, DataPayload->Pane.NumPanesPerEye);
		const bool bLastSampleThisEye = (NumCompleted == ExpectedSamples);

		if (bLastSampleThisEye)
		{
			if (bIsStereo && !bImmediatePerEyeDelivery)
			{
				// SideBySide / TopBottom / Anaglyph require both eyes ready before compositing
				const int32 OtherEyeIndex = (ThisEyeIndex == 0) ? 1 : 0;
				for (TUniquePtr<FPoolEntry>& Item : PendingData)
				{
					if (Item->OutputFrameNumber == OutputFrameNumber && Item->EyeIndex == OtherEyeIndex && Item->bActive)
					{
						OtherEyeBlender = Item.Get();
						break;
					}
				}
				if (OtherEyeBlender && OtherEyeBlender->NumCompletedAccumulations == ExpectedSamples)
				{
					bReadyToDeliver = true;
				}
			}
			else
			{
				// Mono, or Stereo Separate (deliver each eye immediately as soon as it finishes!)
				bReadyToDeliver = true;
			}
		}
	}

	if (bReadyToDeliver)
	{
		SCOPE_CYCLE_COUNTER(STAT_MoviePipeline_PanoBlendWait);

		if (!bDisablePanoramic)
		{
			TargetBlender->Blender.TaskConcurrencyLimiter->Wait();
			if (OtherEyeBlender)
			{
				OtherEyeBlender->Blender.TaskConcurrencyLimiter->Wait();
			}
		}

		if (ensure(OutputMerger.IsValid()))
		{
			const int32 OutputSizeX = OutputResolution.X;
			const int32 OutputSizeY = OutputResolution.Y;
			const int64 EyePixelCount = static_cast<int64>(OutputSizeX) * static_cast<int64>(OutputSizeY);

			if (bImmediatePerEyeDelivery)
			{
				// Immediate per-eye delivery in Separate mode: cuts peak CPU memory in half.
				TArray64<FLinearColor> EyePixels;
				if (bDisablePanoramic)
				{
					EyePixels = MoveTemp(TargetBlender->RawPixels);
				}
				else
				{
					TargetBlender->Blender.FetchFinalPixelDataLinearColor(EyePixels);
				}

				TSharedRef<FPanoramicImagePixelDataPayload> EyePayload = StaticCastSharedRef<FPanoramicImagePixelDataPayload>(DataPayload->Copy());
				EyePayload->Pane.Data.EyeIndex = ThisEyeIndex;
				EyePayload->PassIdentifier = FMoviePipelinePassIdentifier(ThisEyeIndex == 0 ? TEXT("nDisplayLit_L") : TEXT("nDisplayLit_R"));
				TUniquePtr<TImagePixelData<FLinearColor>> EyePixelData = MakeUnique<TImagePixelData<FLinearColor>>(
					FIntPoint(OutputSizeX, OutputSizeY), MoveTemp(EyePixels), EyePayload);
				OutputMerger.Pin()->OnCompleteRenderPassDataAvailable_AnyThread(MoveTemp(EyePixelData));
			}
			else if (bIsStereo && OtherEyeBlender)
			{
				FPoolEntry* Left = TargetBlender->EyeIndex == 0 ? TargetBlender : OtherEyeBlender;
				FPoolEntry* Right = TargetBlender->EyeIndex == 0 ? OtherEyeBlender : TargetBlender;
				auto WriteEye = [&](FPoolEntry* Eye, FLinearColor* Dest, int32 Stride)
				{
					if (!bDisablePanoramic)
					{
						Eye->Blender.WriteFinalRows(Dest, Stride);
						return;
					}
					check(Eye->RawPixels.Num() == EyePixelCount);
					for (int32 Y = 0; Y < OutputSizeY; ++Y)
						FMemory::Memcpy(Dest + int64(Y) * Stride, Eye->RawPixels.GetData() + int64(Y) * OutputSizeX, int64(OutputSizeX) * sizeof(FLinearColor));
				};

				switch (StereoOutputFormat)
				{
				case EStereoOutputFormat::SideBySide:
				case EStereoOutputFormat::TopBottom:
				{
					const bool bSBS = StereoOutputFormat == EStereoOutputFormat::SideBySide;
					const FIntPoint Size(bSBS ? OutputSizeX * 2 : OutputSizeX, bSBS ? OutputSizeY : OutputSizeY * 2);
					TArray64<FLinearColor> CombinedPixels;
					CombinedPixels.SetNumUninitialized(EyePixelCount * 2);
					WriteEye(Left, CombinedPixels.GetData(), Size.X);
					WriteEye(Right, CombinedPixels.GetData() + (bSBS ? OutputSizeX : EyePixelCount), Size.X);
					OutputMerger.Pin()->OnCompleteRenderPassDataAvailable_AnyThread(
						MakeUnique<TImagePixelData<FLinearColor>>(Size, MoveTemp(CombinedPixels), DataPayload->Copy()));
					break;
				}

				case EStereoOutputFormat::Anaglyph:
				{
					TArray64<FLinearColor> LeftPixels, RightPixels, AnaglyphPixels;
					LeftPixels.SetNumUninitialized(EyePixelCount);
					RightPixels.SetNumUninitialized(EyePixelCount);
					WriteEye(Left, LeftPixels.GetData(), OutputSizeX);
					WriteEye(Right, RightPixels.GetData(), OutputSizeX);
					AnaglyphPixels.SetNumUninitialized(EyePixelCount);

					ParallelFor(OutputSizeY, [&](int32 Y)
					{
						const int64 RowStart = static_cast<int64>(Y) * static_cast<int64>(OutputSizeX);
						for (int32 X = 0; X < OutputSizeX; ++X)
						{
							const int64 i = RowStart + X;
							const float LeftLuminance = 0.299f * LeftPixels[i].R + 0.587f * LeftPixels[i].G + 0.114f * LeftPixels[i].B;
							AnaglyphPixels[i] = FLinearColor(
								LeftLuminance,
								RightPixels[i].G,
								RightPixels[i].B,
								FMath::Max(LeftPixels[i].A, RightPixels[i].A));
						}
					});
					LeftPixels.Empty();
					RightPixels.Empty();

					TSharedRef<FPanoramicImagePixelDataPayload> AnaglyphPayload = StaticCastSharedRef<FPanoramicImagePixelDataPayload>(DataPayload->Copy());
					TUniquePtr<TImagePixelData<FLinearColor>> AnaglyphPixelData = MakeUnique<TImagePixelData<FLinearColor>>(
						FIntPoint(OutputSizeX, OutputSizeY), MoveTemp(AnaglyphPixels), AnaglyphPayload);
					OutputMerger.Pin()->OnCompleteRenderPassDataAvailable_AnyThread(MoveTemp(AnaglyphPixelData));
					break;
				}

				default:
					break;
				}
			}
			else
			{
				// Mono: output single image
				TArray64<FLinearColor> OutPixels;
				TargetBlender->Blender.FetchFinalPixelDataLinearColor(OutPixels);
				TUniquePtr<TImagePixelData<FLinearColor>> FinalPixelData = MakeUnique<TImagePixelData<FLinearColor>>(
					FIntPoint(OutputSizeX, OutputSizeY), MoveTemp(OutPixels), DataPayload->Copy());
				OutputMerger.Pin()->OnCompleteRenderPassDataAvailable_AnyThread(MoveTemp(FinalPixelData));
			}
		}

		// Release pool entry/entries back to the pool under lock so another frame thread cannot race on bActive.
		{
			FScopeLock ScopeLock(&GlobalQueueDataMutex);
			TargetBlender->RawPixels.Empty();
			TargetBlender->bActive = false;
			if (OtherEyeBlender)
			{
				OtherEyeBlender->RawPixels.Empty();
				OtherEyeBlender->bActive = false;
			}
		}
	}
}

void FMoviePipelinePanoramicBlender::OnSingleSampleDataAvailable_AnyThread(TUniquePtr<FImagePixelData>&& InData)
{
	ensure(OutputMerger.IsValid());
	OutputMerger.Pin()->OnSingleSampleDataAvailable_AnyThread(MoveTemp(InData));
}

static FMoviePipelineMergerOutputFrame MoviePipelineDummyOutputFrame;

FMoviePipelineMergerOutputFrame& FMoviePipelinePanoramicBlender::QueueOutputFrame_GameThread(const FMoviePipelineFrameOutputState& CachedOutputState)
{
	check(0);
	return MoviePipelineDummyOutputFrame;
}

void FMoviePipelinePanoramicBlender::AbandonOutstandingWork()
{
	FScopeLock ScopeLock(&GlobalQueueDataMutex);
	for (TUniquePtr<FPoolEntry>& Item : PendingData)
	{
		if (Item && Item->bActive && Item->Blender.TaskConcurrencyLimiter.IsValid())
		{
			Item->Blender.TaskConcurrencyLimiter->Wait();
		}
		if (Item)
		{
			Item->RawPixels.Empty();
			Item->bActive = false;
		}
	}
	PendingData.Empty();
}

int32 FMoviePipelinePanoramicBlender::GetNumOutstandingFrames() const
{
	FScopeLock ScopeLock(const_cast<FCriticalSection*>(&GlobalQueueDataMutex));
	int32 ActiveCount = 0;
	for (const TUniquePtr<FPoolEntry>& Item : PendingData)
	{
		if (Item && Item->bActive)
		{
			ActiveCount++;
		}
	}
	return ActiveCount;
}

} // UE::MoviePipeline
