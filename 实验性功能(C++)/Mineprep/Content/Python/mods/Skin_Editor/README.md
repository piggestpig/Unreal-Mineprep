# MC 皮肤图片转换

`api.py` 在普通 Python 中使用 Pillow 处理图片，不需要 UE、面板或 ColorList。先在该 Python 环境安装 `Pillow`，把插件的 `Content/Python` 加入模块路径：

```python
import sys
sys.path.insert(0, 'E:/ue/Mineprep_5_8/Plugins/Mineprep/Content/Python')
from mods.Skin_Editor import api

slim = api.slim_arms('skin.png', 'skin_slim.png')
api.wide_arms('skin_slim.png', 'skin_wide.png')
api.keep_layer(slim, 'outer', 'skin_outer.png')
# 只转换左臂内层：
api.slim_arms('skin.png', 'left_inner.png', arm='left', layer='inner')
```

输入可以是文件路径或 Pillow Image；返回新的 RGBA Image，不修改输入对象。输出路径可省略，指定时写 PNG（已有文件会覆盖）。支持 64×64 及其整数倍方形皮肤，不支持旧版 64×32。左右按角色自身方向命名。宽转细会丢列，细转宽按原模组规则复制邻列补宽，并非无损逆变换；调用方须知道源布局，不能重复执行同一转换。

`arm` 可取 `both/right/left`，`layer` 可取 `both/inner/outer`。四块手臂区域的左上角如下，每块占 16×16 基础像素；实际面片宽度随宽臂/细臂布局变化。完整分层区域见 `LAYER_UV`，共用的手臂移位规则见 `arm_boxes()`。

| 手臂 | 内层 | 外层 |
|---|---|---|
| 右 | (40, 16) | (40, 32) |
| 左 | (32, 48) | (48, 48) |

`keep_layer` 只保留指定层的原 UV 区域，其余像素变透明，不搬移或合并层。转换直接复制 RGBA 像素，不插值、不做颜色空间转换。皮肤图片转换不会改变模型几何，使用细臂皮肤时还需选择匹配的模型。

## 与 UE 交换图片

在 **UE 编辑器 Python** 中导出纹理的源图片（不含材质渲染效果）：

```python
import unreal
task = unreal.AssetExportTask()
task.object = unreal.load_asset('/Game/Skins/MySkin')
task.filename = 'E:/Temp/skin.png'  # 父目录需已存在
task.exporter = unreal.TextureExporterPNG()
task.automated = True
task.prompt = False
task.replace_identical = True
assert unreal.Exporter.run_asset_export_task(task)
```

在外部 Python 中处理后，回到 UE 导入 PNG。下面创建或更新指定纹理资产，已有材质引用该资产时无需重新绑定；如果换了资产路径，需要自行更新材质引用。

```python
task = unreal.AssetImportTask()
task.filename = 'E:/Temp/skin_slim.png'
task.destination_path = '/Game/Skins'
task.destination_name = 'MySkinSlim'
task.automated = True
task.replace_existing = True
task.save = True
unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
texture = task.get_objects()[0]
texture.set_editor_property('srgb', True)
texture.set_editor_property('filter', unreal.TextureFilter.TF_NEAREST)
texture.set_editor_property('compression_settings', unreal.TextureCompressionSettings.TC_EDITOR_ICON)
assert unreal.EditorAssetLibrary.save_loaded_asset(texture)
```

这组设置适合带透明度的像素皮肤；导出需要纹理源数据，只有运行时 RT 的情况不在此示例范围内。原面板和画图功能保留，四个转换预设直接内嵌 UV 坐标，可独立复制运行，不导入 api.py；UE 内无需安装 Pillow。

---

# 角色装扮与模组目录结构

本模组保留 `Skin_Editor` 目录名（以兼容既有配置与外部脚本引用），面板显示名为「皮肤&装扮编辑器 / Skin & Wardrobe Editor」，除材质与皮肤绘制外，还提供「装扮」分页用于管理头发、帽子、面饰、背部与服装预设。

```text
mods/Skin_Editor/
├── mod_manifest.toml          # 模组清单；打包与安装包同步时排除源工程目录与文件
├── wardrobe_catalog.py        # 预设扫描、清单模型（manifest.json）、缩略图解析与 GLB 几何/骨骼统计
├── wardrobe_models.py         # GLB 内容哈希缓存、骨架拓扑匹配与 UE 导入
├── wardrobe_ops.py            # 锚点挂接、槽位穿戴/替换、染色、同步身体材质
├── wardrobe_physics.py        # 轻量飘动（CR v4）与物理碰撞（PA v11）自动构建与互斥切换
├── wardrobe_panel.py          # 「装扮」分页 UI（缩略图卡片网格、紧凑横排技术摘要与 AutoEquip）
├── blender/                   # 本地 Blender 源工程（.blend / 参考图）与生成/渲染脚本（scripts/）
├── blockbench/                # 本地 Blockbench 源工程（.bbmodel），不分发、不入 Git
└── wardrobe_assets/           # 随模组分发的装扮成品目录（wardrobe_catalog.py 自动扫描）
    └── <preset_id>/
        ├── manifest.json      # 装扮元数据（主配置 + 可选 `lite` 精简骨架变体段）
        ├── model.glb          # 主版本轻量化 GLB 模型（完整多骨链）
        ├── model_lite.glb     # 可选精简骨架版 GLB 模型（与主版本共享几何与安全 UV）
        └── thumbnail.jpg      # 256×256 共用纯黑底压缩示意图（UE 导入时抠除黑底）
```

## 当前内置发型预设（单目录双规格）

| 资产 ID | 显示名 | 完整版骨架 | 精简版骨架（`lite`） | 同步身体材质 |
| --- | --- | --- | --- | --- |
| `hair_ponytail` | 长马尾 | 161 骨 / 40 链 | `hair_ponytail_lite` · 24 骨 / 7 链 | 支持（整像素安全 UV） |
| `hair_long` | 长发 | 145 骨 / 40 链 | `hair_long_lite` · 31 骨 / 9 链 | 支持（整像素安全 UV） |
| `hair_long_2` | 长发 2 | 7 骨 / 1 链（经典一体披风） | —（自带超轻骨架） | 支持（整像素安全 UV） |
| `hair_short` | 短发 | 101 骨 / 36 链 | `hair_short_lite` · 16 骨 / 6 链 | 支持（整像素安全 UV） |
| `hair_front` | 胸前长发 | 11 骨 / 2 链（独立 `hair_front` 槽位，可与后发叠戴） | — | 支持（整像素安全 UV） |

共 5 套预设、8 个变体；其中 3 套预设包含精简版。

## 面板交互与材质同步

- **胸前长发挂点**：优先挂到 `upper_body`。普通人形只有 `body` / `torso` 时，按参考姿势中腰部到头部根骨的中点补偿挂载位置；补偿随身体骨骼运动，不随转头改变。面板「位置偏移」仅显示用户微调量，不包含这部分补偿，重复穿戴和切换变体不会叠加位移。

- **单卡合并 + 右栏「精简版」开关（物理模式双向联动）**：左栏每款发型仅占 1 张缩略图卡片，无重复图；选中含精简变体的装扮时右栏标题行右侧显示「精简版」勾选框（无精简变体时自动隐藏）。切换「物理碰撞」时自动勾选精简版并原位热替换，切回「轻量飘动 / 静态」自动切回完整版。用户可在当前模式下手动覆盖；再次切换物理模式时重新采用上述默认。选中已穿戴发型时回读实际变体和物理/材质模式，不使用其他发型遗留的勾选状态。

- **像素锐利缩略图与技术参数**：左栏采用 `wrapbox` 卡片网格展示 `256×256` 高清发丝示意图（纯黑底 JPEG 压缩约 10 KB，UE 侧导入时按边缘连通域自动抠除黑色背景并以 `TF_NEAREST` 瞬态加载，零 `.uasset` 脏包），右栏顶部采用紧凑横排显示示意图与实时解析的技术元数据（资产 ID、默认挂点、顶点数、面数、骨骼数及已穿戴状态）。外部自定义目录支持同名 `<stem>.jpg/.png`、子目录 `thumbnail.jpg/.png` 或清单 `"thumbnail"` 字段。
- **自动切换装扮（`WardrobeOptions.AutoEquip`，默认 `True`）**：点击左侧装扮预设卡片即直接应用到当前选中角色；点击当前槽位已穿戴的同一装扮时自动跳过，避免重置已调好的染色、偏移或物理模式。
- **同步身体材质（默认） / 吸取头顶发色**：材质按钮行默认选中「同步身体材质」（位于左侧，未选中项变暗，与上方物理模式一致），切换发型时自动保留当前选中的材质与物理模式；全部 5 套预设、8 个变体均采用整像素对齐的安全 64×64 MC 皮肤头发区 UV（`Head_Base_Top` + `Head_Base_Back`，无半格断头像素、0 脸部串色），切换至「吸取头顶发色」或自定义发色时自动还原中性灰度底材质再染色。
- **启用辅助碰撞箱**：面板仅切换宿主 Actor 的 `启用辅助碰撞箱` 布尔开关，不改写用户自定义骨骼网格体的碰撞箱映射；生物首次放置时的辅助碰撞箱自动对齐由 `VanillaMobLoader/aux_collision.py` 负责。

## 物理模式架构（三档互斥）

1. **静态（`static`）**：关闭物理模拟与动画蓝图，零开销跟随锚点骨骼。
2. **轻量飘动（`dynamics`，`CR_MineprepHairDynamics` v4 + `ABP_MineprepHairDynamics`）**：
   - 通过序列化组件属性 `ANIMATION_BLUEPRINT` + `anim_class = ABP_MineprepHairDynamics_C` 挂载（而非瞬态 PostProcess 覆盖），在编辑器视口、PIE、Sequencer 与 MRQ 渲染中均持久生效。
   - 解算器在 `PrepareForExecution` / `BeginExecution` 均通过 `RigUnit_ItemExists(Bone(root))` 守卫，独立打开 Control Rig 资产可零报错编译。
   - 粒子配置 `TargetMode = 1.0`（父骨相对方向性）+ `TargetVelocityInfluence = 0.25` + `Damping = 1.2` + `GravityMultiplier = 0.22`，避免下段发骨被拉回垂直导致“中部前冲”。
3. **物理碰撞（`collision`，`WARDROBE_PA_VERSION = '11'`）**：
   - 自动构建无自碰撞胶囊体 `PA_<id>`，所有发束刚体两两禁用互撞，仅与角色辅助碰撞箱和场景碰撞；全部发链刚体启用 `consider_for_bounds = True` 并配合装扮组件 `bounds_scale = 1.5`，防止视口/渲染剔除闪烁与缩略图异常放大。
   - 自动识别末梢 `*_tip` 标记骨（`leaf_bone_has_forward_mesh`），跳过无前向延伸网格的末梢悬空胶囊体；2 节短链改以 `root` 为共享 Kinematic 锚点并合并末梢截面跨度。
   - 胶囊体半径按蒙皮截面厚度自适应（`0.30 × thin_span`，宽发幕 `2.0–4.2 cm` 覆盖约 85% 全宽，单束细发 `1.5–3.0 cm`）。
   - 关节按发链首段方向区分悬臂与竖直下垂：多节悬臂链采用 `swing1: 9° → 26°`，竖直下垂链采用 `16° → 28°`，单节短链另设限位；`angular_damping: 8.5 → 4.5`。分级 **SLERP 角度方向/速度弹簧驱动**中，长悬臂链如高马尾按 `18 × remaining^1.35` 承托拱起弧度，竖直下垂链及短链按 `5 × remaining` 保持轻盈摆幅。

## 打包与扩展

- **打包排除**：[mod_manifest.toml](mod_manifest.toml) 的 `[build].paths_exclude_pattern` 已排除 `/blender/`、`/blockbench/`、`*.blend`、`*.blend1`、`*.bbmodel`，对外打包与安装包同步时仅包含代码与 `wardrobe_assets/` 中的导出成品。
- **外部装扮扩展**：在 `wardrobe_assets/<preset_id>/` 或面板「自定义装扮 GLB 目录」下放入 `manifest.json` 和导出的 `.glb` 后，点击「刷新装扮库」即可加载使用。
- **离线单测**：纯 Python 逻辑测试位于 `Plugins/Mineprep/Content/Python/tests/test_wardrobe.py`。
