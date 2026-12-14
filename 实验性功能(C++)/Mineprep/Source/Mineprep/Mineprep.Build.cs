// Copyright Epic Games, Inc. All Rights Reserved.

using UnrealBuildTool;

public class Mineprep : ModuleRules
{
	public Mineprep(ReadOnlyTargetRules Target) : base(Target)
	{
		PCHUsage = ModuleRules.PCHUsageMode.UseExplicitOrSharedPCHs;
		AddEngineThirdPartyPrivateStaticDependencies(Target, "UEOpenExr");
		
		PublicIncludePaths.AddRange(
			new string[] {
				// ... add public include paths required here ...
			}
			);
				
		
		PrivateIncludePaths.AddRange(
			new string[] {
				// ... add other private include paths required here ...
			}
			);
			
		
		PublicDependencyModuleNames.AddRange(
			new string[] 
			{
				"Core",
				"ScriptableEditorWidgets",
				// ... add other public dependencies that you statically link with here ...
				"Slate",
				"SlateCore",
				"InputCore", // 添加 InputCore 模块依赖
				"Niagara", // 添加 Niagara 模块依赖
				"PhysicsCore", // 添加 PhysicsCore 模块依赖
				"MovieRenderPipelineCore",
			}
			);
			
		
		PrivateDependencyModuleNames.AddRange(
			new string[] 
			{
				"CoreUObject",
				"Engine",
				"MovieScene",
				"SequencerScripting",
				"Slate",
				"SlateCore",
				"Blutility",
				"UnrealEd",
				"AppFramework",
				"ToolWidgets",
				"LevelEditor",
				"PropertyEditor",
				"Sequencer",
				"LevelSequence",
				"LevelSequenceEditor",
				"MovieSceneTracks",
				"SettingsEditor",
				"BlueprintGraph",
				"EditorSubsystem",
				"NiagaraEditor",
				"InteractiveToolsFramework",
				"RenderCore",
				"RHI",
				"Renderer",
				"MovieRenderPipelineSettings",
				"MovieRenderPipelineRenderPasses",
				"MovieRenderPipelineEditor",
				"Mover",
				"Projects",
				"UMG",
				"ImageCore",
				// ... add private dependencies that you statically link with here ...	
			}
			);

		if (Target.bBuildEditor)
		{
			PrivateDependencyModuleNames.AddRange(
				new string[]
				{
					"MeshUtilitiesEngine",
					"MeshUtilitiesCommon",
					"AssetRegistry",
				}
				);
		}
		
		
		DynamicallyLoadedModuleNames.AddRange(
			new string[] 
			{
				// ... add any modules that your module loads dynamically here ...
			}
			);
	}
}
