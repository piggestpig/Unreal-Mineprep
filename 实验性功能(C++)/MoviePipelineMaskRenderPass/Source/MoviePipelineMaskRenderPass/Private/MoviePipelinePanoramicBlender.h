// Copyright Epic Games, Inc. All Rights Reserved.
#pragma once

#include "MovieRenderPipelineDataTypes.h"
#include "MoviePipelinePanoramicBlenderBase.h"
#include "MoviePipelinePanoramicPass.h"
#include "Tasks/TaskConcurrencyLimiter.h"

// Forward Declares
struct FImagePixelData;
class UMoviePipeline;

namespace UE::MoviePipeline
{
	struct FPanoramicProjectionSettings
	{
		EPanoramicProjectionType ProjectionType = EPanoramicProjectionType::Equirectangular360;
		float LongitudeMin = -180.0f;
		float LongitudeMax = 180.0f;
		float LatitudeMin = -90.0f;
		float LatitudeMax = 90.0f;
		float FisheyeFOV = 180.0f;
		bool bUseODSPoleCaps = false;
		float PoleMergeStartAngle = 50.0f;
		float PoleMergeEndAngle = 75.0f;
		EPanoramicDiagnosticMode DiagnosticMode = EPanoramicDiagnosticMode::None;
	};

	/**
	 * Local multi-projection CPU panoramic blender for a single eye.
	 * Supports ERP (360 / 180 / custom), Fisheye (Equidistant / Equisolid), EAC, Central Cylindrical, Mirror Ball,
	 * both PaneGrid (ODS) and Cubemap (6/5-face) capture layouts, and optional seam diagnostic outputs.
	 * Accumulates directly into the eye's OutputMap with concurrency=1 per eye (row-parallelized via ParallelFor)
	 * to avoid multi-GB temporary buffer pools.
	 */
	class FMineprepPanoramicEyeBlender
	{
	public:
		void Initialize(const FIntPoint InOutputResolution, const FPanoramicProjectionSettings& InSettings);
		void BlendSample_AnyThread(const TSharedPtr<FImagePixelData, ESPMode::ThreadSafe>& InData, const FPanoPane& Pane);
		void FetchFinalPixelDataLinearColor(TArray64<FLinearColor>& OutPixelData) const;
		void WriteFinalRows(FLinearColor* Output, int32 Stride) const;

		TUniquePtr<UE::Tasks::FTaskConcurrencyLimiter> TaskConcurrencyLimiter;

	private:
		bool IsPixelInsideProjection(int32 X, int32 Y) const;
		bool ComputeOutputDirection(int32 X, int32 Y, FVector& OutDirection) const;

		TArray64<FLinearColor> OutputMap;
		// Allocated only when Settings.bUseODSPoleCaps is true (RGB = mono pole cap color, A = cap frustum validity fade [0..1]).
		TArray64<FLinearColor> PoleCapMap;
		FIntPoint OutputMapSize = FIntPoint::ZeroValue;
		FPanoramicProjectionSettings Settings;

		// Precomputed trigonometric lookup tables for ERP / CentralCylindrical (eliminates per-pixel trig).
		TArray<float> LutCosTheta;
		TArray<float> LutSinTheta;
		TArray<float> LutCosPhi;
		TArray<float> LutSinPhi;
		TArray<float> LutCylZ;

		// Diagnostic buffers (allocated only when Settings.DiagnosticMode != None).
		TArray64<int16> DominantPaneId;
		TArray64<float> DominantPaneWeight;
		TArray64<float> OverlapMinLuma;
		TArray64<float> OverlapMaxLuma;
		TArray64<uint8> OverlapCount;
	};

	/**
	 * The FMoviePipelinePanoramicBlender acts as an intermediate destination before the regular OutputMerger of the MoviePipeline.
	 * It accumulates panoramic panes per eye into equirectangular or custom-projected output images and handles stereo compositing
	 * (including immediate per-eye delivery in Separate mode to cut peak CPU memory in half).
	 */
	class FMoviePipelinePanoramicBlender : public ::MoviePipeline::IMoviePipelineOutputMerger
	{
	public:
		FMoviePipelinePanoramicBlender(
			TSharedPtr<::MoviePipeline::IMoviePipelineOutputMerger> InOutputMerger,
			const FIntPoint InOutputResolution,
			bool bInStereo = false,
			EStereoOutputFormat InStereoOutputFormat = EStereoOutputFormat::Separate,
			bool bInDisablePanoramic = false,
			const FPanoramicProjectionSettings& InProjectionSettings = FPanoramicProjectionSettings());

	public:
		virtual FMoviePipelineMergerOutputFrame& QueueOutputFrame_GameThread(const FMoviePipelineFrameOutputState& CachedOutputState) override;
		virtual void OnCompleteRenderPassDataAvailable_AnyThread(TUniquePtr<FImagePixelData>&& InData) override;
		virtual void OnSingleSampleDataAvailable_AnyThread(TUniquePtr<FImagePixelData>&& InData) override;
		virtual void AbandonOutstandingWork() override;
		virtual int32 GetNumOutstandingFrames() const override;

	private:
		struct FPoolEntry
		{
			FMineprepPanoramicEyeBlender Blender;
			bool bActive = false;
			int32 OutputFrameNumber = INDEX_NONE;
			int32 EyeIndex = -1;
			std::atomic<int32> NumCompletedAccumulations{ 0 };

			// For bDisablePanoramic mode: store raw pixels directly (no panoramic blending needed)
			TArray64<FLinearColor> RawPixels;
		};

		// Pool entries are allocated on the heap so resizing PendingData never invalidates pointers held by worker threads.
		TArray<TUniquePtr<FPoolEntry>> PendingData;

		void ProcessPaneForEye(
			int32 ThisEyeIndex,
			const TSharedPtr<FImagePixelData, ESPMode::ThreadSafe>& SharedData,
			const TSharedRef<FPanoramicImagePixelDataPayload>& DataPayload);

		FCriticalSection GlobalQueueDataMutex;

		// OutputResolution is single-eye output resolution
		FIntPoint OutputResolution;

		TWeakPtr<::MoviePipeline::IMoviePipelineOutputMerger> OutputMerger;

		// Stereo and projection settings
		bool bStereo;
		EStereoOutputFormat StereoOutputFormat;
		bool bDisablePanoramic;
		FPanoramicProjectionSettings ProjectionSettings;
	};
}
