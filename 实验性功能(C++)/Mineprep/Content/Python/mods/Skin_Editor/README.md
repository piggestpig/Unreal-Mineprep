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

# 角色装扮、手持物品与模组目录结构

本模组保留 `Skin_Editor` 目录名（以兼容既有配置与外部脚本引用），面板显示名为「皮肤&装扮编辑器 / Skin & Wardrobe Editor」，除材质与皮肤绘制外，提供「装扮」分页（头发、帽子、面饰、背部与服装预设）与「物品」分页（资源包 / 本地图片 / UE 资产左右手持与任意骨骼挂接）。

```text
mods/Skin_Editor/
├── mod_manifest.toml          # 模组清单；打包与安装包同步时排除源工程目录与文件
├── wardrobe_catalog.py        # 预设扫描、清单模型（manifest.json）、缩略图解析与 GLB 几何/骨骼统计
├── wardrobe_models.py         # GLB 内容哈希缓存、骨架拓扑匹配与 UE 导入
├── wardrobe_ops.py            # 统一挂点解析（含独立头 Host=Head 与直臂末端推导）、槽位穿戴/替换与蓝图恢复挂接
├── wardrobe_physics.py        # 轻量飘动（CR v4）与物理碰撞（PA v11）自动构建、辅助碰撞箱按需校准与互斥切换
├── wardrobe_panel.py          # 「装扮」分页 UI（缩略图卡片网格、紧凑横排技术摘要、外层剃头与 AutoEquip）
├── skin_shave.py              # 头部外层皮肤剃除与还原（另存 /Game/mc/tex + InlineMaterialInstance 持久 MID）
├── item_ops.py                # 手持物品业务层（握姿预设、三来源导入与 8 位哈希隔离、左右互换与最近记录）
├── item_panel.py              # 「物品」分页 UI（资源包搜索/常用/最近、本地图片、UE 资产与左右手握姿微调）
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
- **头身分离与蓝图统一挂接**：装扮与手持组件统一以 `Mineprep.Wardrobe.*` Tag 描述宿主、槽位与基础变换，穿戴/卸下/切换物理后通过蓝图公共入口 `actor.call_method('恢复装扮挂接', ())`（`BFL_MC_Wardrobe`）恢复挂接，普通非 MC 角色自动回退 Python 挂接。头身分离角色的头部装扮（`hair` / `hat` / `face_acc`）默认挂到独立 `Head` 组件原点（写入 `Mineprep.Wardrobe.Host=Head`，空 Socket），自动继承头部缩放与位移；无独立头时自动回退身体 `head` 骨。
- **剔除头部外层皮肤**。立体发型与皮肤外层穿插时，在「装扮」页底部点击「剔除头部外层皮肤」。勾选「保留正面」可保留眼镜、刘海和额饰。支持内置独立头部，以及带有玩家模型标记的 Steve 和 Alex 一体模型。仅处理 64×64 及其整数倍皮肤的头部外层六个面。离线处理图片可用 `api.shave_head_outer(img, keep_front=True)`。
- **恢复原皮肤**。副本保存在 `/Game/mc/tex/<原名>_nohat[_f]_<8位哈希>`，同一原图的相同结果会复用。组件 Tag 记录原贴图路径，角色使用独立的动态材质。换肤、移动原贴图或调整材质槽之前，请先点击「恢复原皮肤」。若原图丢失、材质槽缺失或当前贴图与记录不符，操作会停止并保留记录。将贴图和槽位恢复到对应状态后即可重试。
- **命令行打开与跳页**：面板为单例窗口（`_unique_ = True`），可在 UE Python 控制台直接执行：

```python
import mods.Skin_Editor as skin_editor
skin_editor.show('wardrobe')  # 支持 'materials' / 'paint' / 'wardrobe' / 'items'、中文页名或 0..3
skin_editor.show('items')
```
- **启用辅助碰撞箱**时调用 `mineprep.mob.aux_collision.sync_actor_aux_collision(actor, enable=True)`，一次更新碰撞表和开关。过期的 Mannequin / Y-up 表按显示身体重新生成。仅缺少 `MC角色网格体.` 前缀时保留原骨骼的自定义变换。默认关闭。

## 手持物品（「物品」分页）

- **三类来源**：
  1. **资源包**：通过 `mineprep.inventory.search_items` 支持全部物品中英文搜索、下拉选择与 12 格「常用 / 最近装备」快捷卡片；点选仅做像素图标预览，点击装备时才调用 `mineprep.import_item` 生成或复用 `/Game/mc/item/▣<name>`。
  2. **本地图片**：支持 PNG / WebP / JPG，按 8 位内容 SHA-256 哈希隔离导入到 `/Game/mc/item_c/<hash8>/item/▣<stem>_<hash8>`，不污染默认资源包资产。
  3. **UE 资产**：直接挂接已有 `StaticMesh` 或 `SkeletalMesh`（支持从内容浏览器一键载入），不重新导入。
- **握点解析与自定义骨骼**：
  - 按 `right_hand`/`left_hand` → `hand_r`/`hand_l` → `right_arm`/`left_arm` 优先级自动解析握点；直臂角色自动根据骨骼局部包围盒推导手臂末端偏移（兼容 Steve 宽臂、Alex 细臂与骷髅等）。
  - 缺少手部骨骼的非人形角色自动禁用默认快捷装备，可在「握姿微调 → 挂点骨骼」中手动指定任意骨骼（如 `head`）。
- **握姿预设与撤销**。内置工具、弓、通用和自定义四种握姿。选择新物品后可先调整参数，点击装备才替换已有物品。点击已装备的手位可继续微调当前物品。左右互换时按槽位标签重新挂接原组件，保留材质覆盖和用户微调。装备、调姿、左右互换与卸下均支持一步撤销。
- **性能与生命周期**。首次打开物品页才创建控件和加载图标，预览缓存最多 24 张，单张最长边不超过 256 像素。预览尺寸不影响导入精度。WebP 的完整透明图在工程的 `Intermediate/Mineprep/Items` 中转存为 PNG。装备编辑仅用于关卡编辑器，运行时不要用编辑器属性通知重建 Mover。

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
