# Mineprep 绑定母版

在 UE 编辑器中显式导入 `from mineprep.dev import rigs`。下面的命令会原位重建并保存对应的母版。日常挂载、烘焙和导入直接读取工程资产，不调用这些命令。

| 命令 | 更新范围 |
| --- | --- |
| `rigs.build_body('biped')` | 身体绑定，可选 `biped` 或 `quadruped` |
| `rigs.build_locomotor('generic')` | 运动绑定，可选 `biped`、`quadruped`、`spider`、`sniffer` 或 `generic` |
| `rigs.build_physics()` | 物理叠加绑定 |
| `rigs.build_face()` | 表情控制面板 |
| `rigs.build_face3d()` | 3D 表情修正绑定和后处理蓝图 |
| `rigs.build_bend()` | 硬弯绑定、硬弯蓝图和含 3D 表情的组合蓝图 |
| `rigs.build_hair()` | 头发动力学绑定和蓝图，需要 ControlRigDynamics |
| `rigs.build_all()` | 上述全部母版，逐项保存 |

共享路径、骨骼、版本和通道定义在 `mineprep.mob.rig_spec` 和 `mineprep.mob.face.protocol`。修改图后同步更新版本。组合蓝图依赖 3D 表情修正绑定，修改两者时先构建表情修正，再构建硬弯。

发布时可以排除 `mineprep/dev`。工程资源包应包含 `mineprep.mob.rig_assets` 中 `CONTROL_RIGS` 和 `ANIM_BLUEPRINTS` 列出的资产及其依赖。缺失时先检查资源包，普通挂载不会修改母版。
