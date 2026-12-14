#pragma once

#include "Components/DetailsView.h"
#include "MineprepDetailsView.generated.h"

class IDetailLayoutBuilder;
class IPropertyHandle;

/** Per-property instance metadata, scoped to one details view. */
USTRUCT(BlueprintType)
struct MINEPREP_API FMineprepPropertyMetadata
{
    GENERATED_BODY()

    UPROPERTY(EditAnywhere, BlueprintReadWrite, Category="View")
    TMap<FName, FString> Meta;
};

UENUM(BlueprintType)
enum class EMineprepDetailsLayout : uint8
{
    Native,
    Flat,
    Custom
};

/** Object-backed property editing with per-view layout and text overrides. */
UCLASS(BlueprintType)
class MINEPREP_API UMineprepDetailsView : public UDetailsView
{
    GENERATED_BODY()

public:
    UPROPERTY(EditAnywhere, BlueprintReadWrite, Category="View")
    EMineprepDetailsLayout LayoutMode = EMineprepDetailsLayout::Native;

    /** Full property path -> category ID. Used in Custom mode. */
    UPROPERTY(EditAnywhere, BlueprintReadWrite, Category="View")
    TMap<FString, FString> CategoryOverrides;

    /** Original category path or custom category ID -> localized display text. */
    UPROPERTY(EditAnywhere, BlueprintReadWrite, Category="View")
    TMap<FString, FText> CategoryNameOverrides;

    /** Full property path -> final display text, including in Flat mode. */
    UPROPERTY(EditAnywhere, BlueprintReadWrite, Category="View")
    TMap<FString, FText> PropertyNameOverrides;

    /** Full property path -> instance metadata consumed by the native property editor. */
    UPROPERTY(EditAnywhere, BlueprintReadWrite, Category="View")
    TMap<FString, FMineprepPropertyMetadata> PropertyMetadataOverrides;

    /** Rebuild after changing view options at runtime, even for the same object. */
    UFUNCTION(BlueprintCallable, Category="View")
    void Refresh();

    void ReleaseSlateResources(bool bReleaseChildren) override;
    void PostEditChangeProperty(FPropertyChangedEvent& Event) override;
    using UDetailsView::NotifyPostChange;
    void NotifyPostChange(const FPropertyChangedEvent& Event, FEditPropertyChain* PropertyChain) override;

    // Callbacks owned by the per-view PropertyEditor customizations.
    void CustomizeDetails(IDetailLayoutBuilder& Builder);

protected:
    void BuildContentWidget() override;
    void OnObjectChanged() override;
    bool GetIsPropertyVisible(const FPropertyAndParent& PropertyAndParent) const override;
    bool GetIsRowVisible(FName RowName, FName ParentName) const override;

private:
    void OnViewedObjectPropertyChanged(UObject* ChangedObject, FPropertyChangedEvent& Event);
    FText CategoryText(const FString& Path) const;
    FText PropertyText(const TSharedRef<IPropertyHandle>& Handle, const FString& Path) const;
    TSharedPtr<IDetailsView> View;
    TSet<FString> SelectedPaths;
};
