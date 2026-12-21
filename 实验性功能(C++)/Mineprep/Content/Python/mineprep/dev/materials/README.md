# Mineprep 材质母版

在 UE 编辑器中显式导入 `from mineprep.dev import materials`。下面的命令会原位重建并保存对应的母材质。日常皮肤/生物导入只创建材质实例，直接读取工程母材质，不调用这些命令。

| 命令 | 更新范围 |
| --- | --- |
| `materials.build_face2d()` | 2D 表情母材质（`/Game/Mineprep/材质/Core/M_Face2D`） |
| `materials.build_face3d()` | 3D 表情母材质（`/Game/Mineprep/材质/Core/M_Face3D`） |
| `materials.build_all()` | 上述全部母材质，逐项保存 |

路径和版本号定义在 `mineprep.mob.face.protocol`。修改 HLSL 或节点连线后同步更新版本。

发布时可以排除 `mineprep/dev`。工程资源包应包含 `mineprep.mob.rig_assets.MATERIALS` 列出的母材质及其依赖（如 `LabPBR总材质函数`）。
