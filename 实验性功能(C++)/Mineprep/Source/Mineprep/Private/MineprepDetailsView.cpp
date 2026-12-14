#include "MineprepDetailsView.h"

#include "AddKeyframes.h"
#include "DetailCategoryBuilder.h"
#include "DetailLayoutBuilder.h"
#include "IDetailCustomization.h"
#include "IDetailPropertyRow.h"
#include "IDetailsView.h"
#include "Modules/ModuleManager.h"
#include "ObjectEditorUtils.h"
#include "PropertyEditorModule.h"
#include "PropertyHandle.h"
#include "UObject/UObjectGlobals.h"
#include "UObject/UnrealType.h"
#include "Widgets/Layout/SBorder.h"
#include "Widgets/Text/STextBlock.h"

namespace
{
class FObjectLayout : public IDetailCustomization
{
public:
    explicit FObjectLayout(UMineprepDetailsView* InOwner) : Owner(InOwner) {}
    void CustomizeDetails(IDetailLayoutBuilder& Builder) override
    {
        if (Owner.IsValid()) Owner->CustomizeDetails(Builder);
    }
private:
    TWeakObjectPtr<UMineprepDetailsView> Owner;
};

TSharedPtr<IPropertyHandle> Resolve(IDetailLayoutBuilder& Builder, const UClass* Class, const FString& Path)
{
    TArray<FString> Parts;
    Path.ParseIntoArray(Parts, TEXT("."), false);
    if (Parts.IsEmpty()) return nullptr;
    const FProperty* Root = Class->FindPropertyByName(*Parts[0]);
    if (!Root) return nullptr;
    // DetailLayoutBuilder indexes inherited fields under their declaring class.
    TSharedPtr<IPropertyHandle> Handle = Builder.GetProperty(Root->GetFName(), Root->GetOwnerStruct());
    for (int32 Index = 1; Index < Parts.Num() && Handle.IsValid() && Handle->IsValidHandle(); ++Index)
    {
        Handle = Handle->GetChildHandle(*Parts[Index], /*bRecurse=*/false);
    }
    return Handle.IsValid() && Handle->IsValidHandle() ? Handle : nullptr;
}
}

FText UMineprepDetailsView::CategoryText(const FString& Path) const
{
    if (const FText* Text = CategoryNameOverrides.Find(Path)) return *Text;
    return FObjectEditorUtils::GetCategoryText(FName(*Path));
}

FText UMineprepDetailsView::PropertyText(const TSharedRef<IPropertyHandle>& Handle, const FString& Path) const
{
    if (const FText* Text = PropertyNameOverrides.Find(Path)) return *Text;
    const FText Name = Handle->GetPropertyDisplayName();
    const FString Category = Handle->GetProperty()->GetMetaData(TEXT("Category"));
    if (LayoutMode != EMineprepDetailsLayout::Flat || Category.IsEmpty()) return Name;
    // Query the full category key before splitting: many translated leaves have no standalone key.
    FString Prefix = CategoryText(Category).ToString();
    Prefix.ReplaceInline(TEXT("|"), TEXT(" · "));
    return FText::Format(NSLOCTEXT("MineprepDetailsView", "PathLabel", "{0} · {1}"), FText::FromString(Prefix), Name);
}

void UMineprepDetailsView::Refresh() { BuildContentWidget(); }
void UMineprepDetailsView::OnObjectChanged() { BuildContentWidget(); }

void UMineprepDetailsView::NotifyPostChange(const FPropertyChangedEvent& Event, FEditPropertyChain* PropertyChain)
{
    FName MainName = Event.GetPropertyName();
    FString Path;
    for (auto* Node = PropertyChain ? PropertyChain->GetHead() : nullptr; Node; Node = Node->GetNextNode())
    {
        if (LayoutMode == EMineprepDetailsLayout::Native)
        {
            MainName = Node->GetValue()->GetFName();
            break;
        }
        if (!Path.IsEmpty()) Path += TEXT(".");
        Path += Node->GetValue()->GetName();
        if (SelectedPaths.Contains(Path)) MainName = Node->GetValue()->GetFName();
    }
    OnPropertyChangedBroadcast(MainName);
}

void UMineprepDetailsView::ReleaseSlateResources(bool bReleaseChildren)
{
    FCoreUObjectDelegates::OnObjectPropertyChanged.RemoveAll(this);
    View.Reset();
    Super::ReleaseSlateResources(bReleaseChildren);
}

void UMineprepDetailsView::OnViewedObjectPropertyChanged(UObject* ChangedObject, FPropertyChangedEvent&)
{
    // Other details panels update the same object but own separate property-node caches.
    if (ChangedObject == GetObject() && View) View->InvalidateCachedState();
}

void UMineprepDetailsView::PostEditChangeProperty(FPropertyChangedEvent& Event)
{
    Super::PostEditChangeProperty(Event);
    // UDetailsView already rebuilds for its own display options.
    if (IsDesignTime() && Event.MemberProperty &&
        (Event.MemberProperty->GetOwnerStruct() == StaticClass() ||
         Event.GetMemberPropertyName() == GET_MEMBER_NAME_CHECKED(UDetailsView, PropertiesToShow) ||
         Event.GetMemberPropertyName() == GET_MEMBER_NAME_CHECKED(UDetailsView, CategoriesToShow)))
        Refresh();
}

bool UMineprepDetailsView::GetIsPropertyVisible(const FPropertyAndParent& PropertyAndParent) const
{
    if (LayoutMode == EMineprepDetailsLayout::Native) return Super::GetIsPropertyVisible(PropertyAndParent);
    // A selected row owns its native children, even if they declare other categories.
    FString Path;
    for (int32 Index = PropertyAndParent.ParentProperties.Num() - 1; Index >= 0; --Index)
    {
        Path += PropertyAndParent.ParentProperties[Index]->GetName();
        if (SelectedPaths.Contains(Path)) return true;
        Path += TEXT(".");
    }
    Path += PropertyAndParent.Property.GetName();
    return SelectedPaths.Contains(Path);
}

bool UMineprepDetailsView::GetIsRowVisible(FName RowName, FName ParentName) const
{
    if (LayoutMode == EMineprepDetailsLayout::Native) return Super::GetIsRowVisible(RowName, ParentName);
    return ParentName == TEXT("NoCategory") || ParentName.ToString().StartsWith(TEXT("MineprepDetails."));
}

void UMineprepDetailsView::BuildContentWidget()
{
    FCoreUObjectDelegates::OnObjectPropertyChanged.RemoveAll(this);
    View.Reset();
    SelectedPaths.Reset();
    if (!GetDisplayWidget()) return;
    UObject* Target = GetObject();
    if (!Target)
    {
        GetDisplayWidget()->SetContent(SNew(STextBlock).Text(NSLOCTEXT("MineprepDetailsView", "NoObject", "No object selected")));
        return;
    }

    FDetailsViewArgs Args;
    Args.NameAreaSettings = FDetailsViewArgs::HideNameArea;
    Args.bUpdatesFromSelection = false;
    Args.bLockable = false;
    Args.bShowPropertyMatrixButton = false;
    Args.NotifyHook = this;
    Args.ViewIdentifier = ViewIdentifier;
    Args.bAllowSearch = bAllowFiltering;
    Args.bShowOptions = bAllowFiltering;
    Args.bAllowFavoriteSystem = bAllowFavoriteSystem;
    Args.bShowModifiedPropertiesOption = bShowModifiedPropertiesOption;
    Args.bShowKeyablePropertiesOption = bShowKeyablePropertiesOption;
    Args.bShowAnimatedPropertiesOption = bShowAnimatedPropertiesOption;
    Args.bShowScrollBar = bShowScrollBar;
    Args.bForceHiddenPropertyVisibility = bForceHiddenPropertyVisibility;
    Args.ColumnWidth = ColumnWidth;
    Args.bShowCustomFilterOption = LayoutMode == EMineprepDetailsLayout::Native
        && (!PropertiesToShow.IsEmpty() || !CategoriesToShow.IsEmpty());
    auto& Module = FModuleManager::LoadModuleChecked<FPropertyEditorModule>("PropertyEditor");
    View = Module.CreateDetailView(Args);
    View->SetKeyframeHandler(Mineprep::AddKeyframes::MakeKeyframeHandler());
    View->SetIsPropertyVisibleDelegate(FIsPropertyVisible::CreateUObject(this, &UMineprepDetailsView::GetIsPropertyVisible));
    View->SetIsCustomRowVisibleDelegate(FIsCustomRowVisible::CreateUObject(this, &UMineprepDetailsView::GetIsRowVisible));
    View->SetCustomFilterLabel(NSLOCTEXT("MineprepDetailsView", "ShowAll", "Show All Parameters"));
    View->SetCustomFilterDelegate(FSimpleDelegate::CreateWeakLambda(this, [this]
    {
        ToggleShowingOnlyAllowedProperties();
        if (View) View->ForceRefresh();
    }));
    const bool bNative = LayoutMode == EMineprepDetailsLayout::Native;
    if (!bNative || !PropertyMetadataOverrides.IsEmpty() || !PropertyNameOverrides.IsEmpty() || !CategoryNameOverrides.IsEmpty())
    {
        const auto Layout = FOnGetDetailCustomizationInstance::CreateLambda([Owner = TWeakObjectPtr(this)]
        {
            return MakeShared<FObjectLayout>(Owner.Get());
        });
        // A per-class registration would replace the engine's own customization.
        if (bNative) View->SetGenericLayoutDetailsDelegate(Layout);
        else View->RegisterInstancedCustomPropertyLayout(Target->GetClass(), Layout);
    }
    View->SetObject(Target);
    FCoreUObjectDelegates::OnObjectPropertyChanged.AddUObject(this, &UMineprepDetailsView::OnViewedObjectPropertyChanged);
    GetDisplayWidget()->SetContent(View.ToSharedRef());
}

void UMineprepDetailsView::CustomizeDetails(IDetailLayoutBuilder& Builder)
{
    const UClass* Class = Builder.GetBaseClass();
    if (!Class) return;
    for (const auto& Pair : PropertyMetadataOverrides)
    {
        if (auto Handle = Resolve(Builder, Class, Pair.Key))
        {
            for (const auto& Metadata : Pair.Value.Meta) Handle->SetInstanceMetaData(Metadata.Key, Metadata.Value);
        }
        else UE_LOG(LogTemp, Warning, TEXT("MineprepDetailsView: property '%s' not found for metadata overrides."), *Pair.Key);
    }
    if (LayoutMode == EMineprepDetailsLayout::Native)
    {
        for (const auto& Pair : PropertyNameOverrides)
            if (auto Handle = Resolve(Builder, Class, Pair.Key)) Handle->SetPropertyDisplayName(Pair.Value);
        for (const auto& Pair : CategoryNameOverrides) Builder.EditCategory(*Pair.Key, Pair.Value);
        return;
    }

    TArray<TSharedRef<IPropertyHandle>> Selected;
    for (const FName Name : PropertiesToShow)
    {
        if (auto Handle = Resolve(Builder, Class, Name.ToString())) Selected.Add(Handle.ToSharedRef());
        else UE_LOG(LogTemp, Warning, TEXT("MineprepDetailsView: property '%s' not found; use a full path."), *Name.ToString());
    }
    // Match source categories before applying display overrides. Stop at a matching parent.
    TFunction<void(TSharedRef<IPropertyHandle>)> SelectCategory = [&](TSharedRef<IPropertyHandle> Handle)
    {
        const FString Category = Handle->GetProperty()->GetMetaData(TEXT("Category"));
        if (CategoriesToShow.ContainsByPredicate([&](FName Allowed)
            { return Category == Allowed.ToString() || Category.StartsWith(Allowed.ToString() + TEXT("|")); }))
        {
            Selected.Add(Handle);
        }
        else if (CastField<FStructProperty>(Handle->GetProperty()))
        {
            uint32 Count = 0;
            Handle->GetNumChildren(Count);
            for (uint32 Index = 0; Index < Count; ++Index)
                if (auto Child = Handle->GetChildHandle(Index); Child && Child->IsValidHandle()) SelectCategory(Child.ToSharedRef());
        }
    };
    for (TFieldIterator<FProperty> It(Class); It; ++It)
    {
        if (!It->HasAnyPropertyFlags(CPF_Edit) && !bForceHiddenPropertyVisibility) continue;
        auto Root = Builder.GetProperty(It->GetFName(), It->GetOwnerStruct());
        if (!Root->IsValidHandle()) continue;
        if (!CategoriesToShow.IsEmpty()) SelectCategory(Root);
        else if (PropertiesToShow.IsEmpty()) Selected.Add(Root);
        Builder.HideProperty(Root);
    }
    // Actor customizations also add rows without a root property handle (Transform,
    // replication, etc.). Hide their source categories, then use separate category IDs
    // for our selected rows so those custom rows cannot leak into the filtered view.
    TArray<FName> SourceCategories;
    Builder.GetCategoryNames(SourceCategories);
    for (FName Category : SourceCategories) Builder.HideCategory(Category);
    SelectedPaths.Reset();
    for (const auto& Handle : Selected)
    {
        const FString Path = Handle->GeneratePathToProperty();
        bool bAlreadySelected;
        SelectedPaths.Add(Path, &bAlreadySelected);
        if (bAlreadySelected) continue;
        FString Category;
        if (LayoutMode == EMineprepDetailsLayout::Custom)
        {
            const FString* Override = CategoryOverrides.Find(Path);
            Category = Override ? *Override : Handle->GetProperty()->GetMetaData(TEXT("Category"));
        }
        const FName CategoryID = LayoutMode == EMineprepDetailsLayout::Flat
            ? FName(TEXT("NoCategory")) : FName(*(TEXT("MineprepDetails.") + Category));
        Builder.EditCategory(CategoryID, Category.IsEmpty() ? FText::GetEmpty() : CategoryText(Category))
            .AddProperty(Handle, EPropertyLocation::Common)
            .DisplayName(PropertyText(Handle, Path));
    }
}
