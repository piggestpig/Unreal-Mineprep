# 模型来源

要把模型放进关卡并添加动作，见 [UE 动画制作速查](../MCAnimConverter/QUICKSTART.md)。

勾选左栏「放置NPC」，单选有本地 Java GLB 和内置动作集的生物。选择动画风格后，可在右栏直接放置，或点击左栏风格框下方的「生成蓝图」，生成可拖入场景或 PCG `背景生物散布器` 的轻量子蓝图。蓝图默认保存到 `/Game/mc/entity/<名称>/BP_<名称>_NPC`，重名时自动追加语义或数字后缀。

NPC 默认使用一体模型，「尝试头身分离」与普通生物分别记忆。自定义保存名称不会改变物种的移动方式。脚本显式传入 `overwrite=True` 时，移动、障碍和行为配置从父类默认值重新应用物种预设，未指定缩放时恢复为 1 倍。

脚本可用 `mineprep.spawn_mob('pig', npc=True)` 直接放置内置生物。需要导入选项时用 `from mods.VanillaMobLoader import api` 后调用 `api.spawn('zombie', npc=True, face='2d', try_split_head=True)` 或 `api.build_npc_blueprint('zombie', face='2d', try_split_head=True)`，均返回异步任务。

进度回调 `on_progress(text)` 接收可随编辑器语言更新的 `unreal.Text`。界面可直接显示，写日志时用 `str(text)`。返回结果的 `name` 仍为字符串。

面板通过 CEM 目录浏览。默认勾选「优先使用层级模型（Java GLB）」，单选时优先导入匹配的本地 GLB。多选、取消勾选或文件缺失时使用 CEM。已有 GLB 导入失败时会显示文件路径与错误。

Java GLB 清单中的编辑骨架配置由 [HUMANOIDS](java_models.py) 与 [QUADRUPEDS](java_models.py) 统一管理：`HUMANOIDS` 中的 31 个人形模型（含无独立双臂的折叠抱臂系 `villager`、`villager_baby`、`wandering_trader`、`witch`，以及上肢已挂在 `body` 下的 `copper_golem`）默认使用 `biped` 编辑骨架（`body` 和 `pelvis` 的参考枢轴都位于两髋中点，头、双臂与抱臂跟随 `body`，双腿跟随 `pelvis`）；`QUADRUPEDS`（37 个四足及其幼体：在首批 30 个常见扁平四足基础上纳入 `camel`、`camel_baby`、`horse`、`horse_baby`、`armadillo`、`armadillo_baby` 与 `ravager`）默认使用 `quadruped_edit` 编辑骨架（`pelvis` 与 `body` 共置于后髋中心对称线高度，前腿及附着在 `root` 下的 `head` / `head_parts` / `neck` / `hump` / `upper_body` / `left_chest` / `right_chest` / `egg_belly` 跟随 `body`，已有层级如 `head_parts -> head`、`neck -> head` 与 `body -> tail` 保持原父子连接，后腿及挂在 `root` 下的 `tail` / `tail1` 跟随 `pelvis`，`tail2` 挂在 `tail1` 下；另注：`armadillo` / `armadillo_baby` 在 `root` 下保留原版卷壳节点 `cube`，默认展开态预览时会遮挡躯干与四肢，属已知限制）。模组导入时从原版 GLB 生成对应骨架，默认网格名为 `SKM_<Name>`。脚本传 `edit_rig=False` 可导入原版 Java 扁平层级，未指定名称时使用 `_Raw` 后缀。需要并存 Java 与 CEM 输出时，为另一份指定独立的 `name`。

`mineprep.paths.glb` 默认指向安装包内的 `Blender扩展资源/GLB`。在 `Mineprep_config.txt` 的 `Settings` 中设置 `glb_dir` 可指定另一处绝对目录，例如 `"glb_dir": "E:/Models/Minecraft/GLB"`。设置在 Mineprep 初始化时读取。自定义目录缺文件时使用 CEM。

新资产默认保存到 `/Game/mc/entity/<名称>/`。Java 模型使用与 CEM 相同的 LabPBR 皮肤材质，半透明层使用 LabPBR 半透明材质。重新导入会保留已有 Skeleton，骨骼名称或父子关系改变时需另存。贴图按内嵌图像内容复用，材质按贴图和 LabPBR 模板复用。换皮会创建新版本，旧资产继续供已有引用使用。

勾选「尝试头身分离」后，本地 Java GLB 可按 `head` 骨骼分支拆分。同一文件夹保留 `SKM_<名称>`，并生成 `SKM_<名称>_body` 与 `SKM_<名称>_head`，三个模型引用一体模型的材质和皮肤贴图。身体保留完整骨架，头部以自身枢轴为原点、沿原 `head` 骨骼的局部轴导出。玩家 biped 的独立头部面向 +X，附加到身体时局部变换为单位变换。无 head 分支、蒙皮跨界或使用 CEM 时，返回原因并沿用一体模型。

支持为收录在 [facial_templates.json](../../mineprep/mob/face/facial_templates.json) 中的本地 Java GLB 构建统一面部表情（面板「面部表情」选择 `无` / `2D` / `3D`，或脚本参数 `face='none' | '2d' | '3d'`）：
- **头身分离、能力元数据与自动命名**：脚本未显式传入 `try_split_head` 时，人形启用表情默认头身分离、四足/其他默认一体模型；显式传 `try_split_head=True/False` 或在面板勾选/取消勾选「尝试头身分离」均严格尊重用户选择（对 `horse` 等 `head_parts` 下含同级吻部/鬃毛的复合头会安全提示并沿用一体模型）。未指定自定义保存名称时，自动追加 `_2D` / `_3D` 后缀（如 `player_2D`、`player_3D`），避免不同表情模式冲突。导入时仅按物种与模式导出/注册有效 `face_*` 曲线（17 条标准协议，含独立 `face_pupil_scale` 与 `face_eye_wide`），并写入 UE 资产元数据标签（`Mineprep.FaceMode` / `Mineprep.FaceSpecVersion` / `Mineprep.FaceCurves` / `Mineprep.FaceCurveDrivers`），下游可通过 `mineprep.face.describe_actor_capabilities(target)` 统一自省。
- **`face='2d'`**：保持原版极简方块宣传片风格，将面部（支持单正面、斜倾面与动物 `±Y` 双侧面）切分到独立 `Face2D` 材质槽并生成干净底皮 `UV1`（零改图抹除静态死眼/眉毛），按物种自动配置 `/Game/Mineprep/材质/Core/M_Face2D`（`v14`，支持 `face_mouth_y` 上下移嘴与 `face_mouth_round` 方↔圆张嘴、视线范围 `[-2, 2]`、`BrowFollowBlink` 标量开关及 `05_眼部效果` 分组下的 4 个高光/发光参数，默认高光贴图为 `/Game/Mineprep/材质/Tex/眼睛高光_透明`，同目录另内置双点/单点/柔光/星星/爱心 5 张高光贴图）实例，并在骨架上仅注册该物种实际支持的标准 `face_*` 材质曲线。核心材质通过 `Mineprep.FaceMaterialVersion` 记录简单版本号，版本不一致时仅 `warn` 提醒、不自动覆盖用户手改材质（需重建时显式传 `rebuild=True`）。
- **`face='3d'`**：构建刚性不拉扯的浅眼窝、纤薄立体眉毛（正面与侧面微米级分面防 Interchange 法线焊接）、真实内凹 3D 口腔（大眼模板采用浮贴曲线 `anime_patch`）、`face_root` 面部子骨骼树、与 2D 同名的有效 `face_*` Morph Targets，以及按物种实际需要生成的矫正形变（最多 7 条：`_mc_eye_wide_pos`、`_mc_mouth_neg_cancel`、`_mc_mouth_open_round`、`_mc_blink_wide_l/r`、`_mc_brow_rot_sq_l/r`），由骨架无关后处理解算器 `/Game/Mineprep/生物模型rigs/Core/CR_MineprepFace3DSolver` v4 + 模板 `/Game/Mineprep/生物模型rigs/Core/ABP_MineprepFace3D`（挂载在 `USkeletalMesh.post_process_anim_blueprint`）实时驱动，保证睁眼不拉扯鼻梁（眼洞移动顶边带 `-0.025 cm` 微内缩防止 UE Interchange 共点焊接）、负值抿嘴无穿插、圆嘴张开自然收角、睁眼+闭眼零漏缝。**全程仅使用 1 个 UV 通道（`UV0`）**，通过顶点色 `COLOR_0`（含 `A=0.79` 眼白、`A=0.88` 瞳孔局部高光 UV 与 `A∈[1/255,48/255]` 嘴环纵向缩放编码）配合 `/Game/Mineprep/材质/Core/M_Face3D`（`v13`，含 `Temporal Responsiveness = 1` 时域稳定输出、`MouthCavityColor` 与 `BrowColor` 向量参数（默认 `Alpha = 0` 沿用皮肤眼上位置 `brow_l`/`brow_r` 纹理，原版未画眉的 Steve/Alex 自动填充发色）、与 2D 统一的 4 个 `05_眼部效果` 参数（接入 `LabPBR总材质函数` 的 `重载自发光` 引脚）及 `UVSlideMode=0/1`）自动抹除 3D 唇周残留的 2D 扁平嘴像素（绵羊保留 `keep_3d_lip_uv=true`）并冻结外圈嘴周皮肤（鼻、脸颊、胡须外缘全程静止），**一体模型与头身分离模型完全通吃**。勾选面板「显示详情」（或脚本传 `face_options={...}`）可调整 3D 眼窝/口腔/眉毛尺寸与以下选项并自动持久化：
  - **上排牙齿 (`UseTeeth`)**：默认关闭（`False`），呈现纯深色口腔；开启后生成内嵌上排白牙。
  - **口腔颜色 (`MouthCavityColor`)**：默认深黑 `#0d0b0d`，导入后也可直接在材质实例中修改。
  - **眨眼带动眉毛 (`BrowFollowBlink`)**：默认关闭（`False`，眨眼与眉毛完全解耦，由 `face_brow_y_l/r` 独立控制）；开启后闭眼时眉毛完整下移约一格（2D/3D 通用）。
  修改参数后点击「重新导入生物」即可原地更新模型。面板默认选中 `2D` 表情。

支持为本地 Java GLB 启用**四肢弯曲**与**通用 3D 外层挤出**：
- **四肢弯曲（面板「四肢弯曲」`关闭 / 硬弯 / 平滑 / 分段`，或脚本 `bend='none' | 'sharp' | 'smooth' | 'segment'`）**：`sharp` 模式在关节处切分护环与斜接环，由骨架无关后处理解算器 `CR_MineprepBendSolver` v4（`ABP_MineprepBendSolver` / `ABP_MineprepFace3DBend`）实时驱动 `*_miter` 骨骼，并将所有硬弯关节的弯曲分量（Swing）限幅在 `<= 90°`（完整保留轴向扭转 Twist 并向末端手/脚传递），防止过弯时刚性下肢穿插崩坏；`smooth` 平滑弯曲适合超过 90° 的柔性深弯折；`segment` 分段模式将四肢按 50% 偏外铰链（肘 `-1 px` / 膝 `+1 px`，90° 开口收紧至 1 px 且保留 3 px 下段伸出，不蜷缩也不大开口）切分为两段刚性方盒，主肢体与 2D 外层切口均采用互不共面的错层平面条带 UV 封口（像素条带沿外侧面笔直延续，无三角拼缝与串色，3D 挤出外层沿用其自带像素侧壁），并通过下段宽厚双轴微缩（~0.25 mm）消除多轴弯折 Z-fighting（躯干沿用平滑弯曲，无需身体后处理蓝图，配合 `CR_MC_Biped` v9 分层/偏心 IK 开箱即用）。自动后缀 `_Sharp` / `_Smooth` / `_Segment`。
- **通用 3D 外层挤出（面板「外层挤出」`关闭 / 全部 / 仅头部 / 仅身体`，或脚本 `extrude='none' | 'all' | 'head' | 'body'`）**：实现位于模组内 [extrude.py](extrude.py)，将玩家等外层壳（`hat` / `jacket` / `left_sleeve` / `right_sleeve` / `left_pants` / `right_pants`）替换为预切片单面体素侧面几何，并在导入后自动对非 `Face2D` 皮肤 `MaterialInstanceConstant` 设置 `base_property_overrides.two_sided = False`（无需改动任何主材质或 Custom HLSL），换任意 64×64 皮肤贴图即实时呈现立体刘海、发丝、领口与袖口。对四肢弯折中线上的水平像素切片做归属侧微移以防 `*_miter` 误抓，完整兼容微倒角、2D/3D 表情、硬弯/平滑弯曲与头身分离。自动后缀分别为 `_Extrude`（`all`）、`_ExtrudeHead`（`head`）、`_ExtrudeBody`（`body`），并写入 `Mineprep.ExtrudeMode` 元数据用于缓存复用校验。

头身拆分实现在模组内的 `gltf.split_head`，由 `java_models.split_source` 管理生成文件；GLB 读写复用核心 `mineprep.model`，不另设顶层拆分模块。导入生成的骨骼网格体自动通过 `skeleton_compat.py` 配置 `CompatibleSkeletons`（指向内置 `SK_MC_Biped_Rigid/Bend`、`SK_pig`、`SK_MC_Head(_3D)` 或兼容成体骨架，不修改内置插件骨架）与 `BoneTranslationRetargetingMode`（人形非根骨统一 `AnimationRelative`），直接复用内置动画库。

生成的编辑骨架 GLB 缓存在模组的 `__pycache__/resources/generated/humanoid_edit/` 与 `quadruped_edit/`，文件名为 `<模型>_<8 位内容哈希>.glb`。导入后的资产可能引用此文件作为重新导入来源。制作新动画时，可以用构建结果中的 `rig_profile`（`'biped'`、`'quadruped_edit'` 或 `None`）确认编辑骨架。

# 物理资产生成

导入骨骼网格体完成后，`api.build_entity()` 和 `api.spawn()` 默认会检查并绑定物理资产（`physics=True`）：

- **资产命名与复用**：按显式传入的 `asset_name` 完整生成并绑定 `PA_<名称>`；成功头身分离时，`SKM_<名称>` 与 `SKM_<名称>_body` 共用 `PA_<名称>`，独立头部 `SKM_<名称>_head` 另外生成 `PA_<名称>_head`。使用 `SPLIT_ACTOR` 放置时，`Head` 附着组件本身保持 `NoCollision` 且不参与模拟，不与全身碰撞体重复碰撞；`SKM_<名称>_head` 仅在单独放置时使用自身物理资产。放置后的生物组件默认保持不开启物理模拟（`SimulatePhysics = False`）。
- **重导保留与显式重建**：`reload=True` 重新导入网格体时，若 `rebuild_physics=False`（默认）会优先复用已绑定或同目录下兼容的物理资产（仅在尚无可用物理资产时补建），不覆盖手工调整过的盒体；若 `PA_<名称>` 已存在但与当前骨架不兼容，则保留原资产不覆盖、输出 warning 并改用唯一后缀命名（后续重导优先复用该新物理资产）。传 `rebuild_physics=True` 才重建并覆盖目标物理资产。传 `physics=False` 可跳过自动生成。
- **`biped` 盒体规则与回退**：当插件提供盒体构建绑定 `unreal.mineprep.build_box_physics_asset` 且可通过资产关联 GLB 的纯 Python `mineprep.model.glb_bone_bounds()`（或在无可用 GLB 时回退可选实验接口 `get_bone_local_bounds`）获取骨骼局部顶点包围盒时，对于 `rig_profile == 'biped'` 启用 `VanillaMobLoader/physics.py` 拟合盒体：`root` 保留小型代理盒、无约束且屏蔽内部碰撞；`pelvis` 保留小型无碰撞代理盒并约束连接 `body` / `left_leg` / `right_leg`（带合理质量覆盖）；主肢体之间默认**保留相互碰撞**，使用内缩与关节退让盒体，自动排除外层皮肤骨骼并消除初始重叠。对存在长袍下摆且躯干包围盒明显下探覆盖腿部的人形（如灾厄村民、僵尸村民等），自动将 `body` 下缘裁剪至髋部高度以免挤压腿部厚度；对带有抱臂骨骼 `arms` 的模型，检查 `arms` 及其子孙骨骼（如 `left_shoulder`、`right_hand`、`middlearm_r1`）的包围盒与源 GLB 贴图 Alpha 通道（`villager` 系、`evoker`、`vindicator`、`illusioner` 合并 `arms` 子树作为胸前抱臂刚体，在无独立 `left_arm`/`right_arm` 或贴图不透明时替代双臂并约束到 `body` 且屏蔽 `arms-body` 内部碰撞；`arms` 全透明的 `pillager` 仍保留独立双臂）。
- **非 `biped` 通用盒体规则**：对非人形 Java GLB（含 `quadruped_edit` 四足编辑骨架，自动跳过无顶点的 `pelvis`）、`edit_rig=False` 原始扁平骨架（含未列入编辑清单的标准网格模型如村民）、单体/复杂 CEM 以及组合 CEM 模型，启用 `compute_generic_physics_layout` 自动生成通用盒体物理资产：存在空 `root` 时保留一致的小型无约束代理盒并屏蔽对内碰撞，保持蓝图 `SetAllBodiesBelowSimulatePhysics("root", ..., false)` 行为统一；保留骨骼层级关系并基于核心躯干与组件空间表面距离构建连通 Prim 关节树；主碰撞体对非着地侧执行适度内缩（大尺度轴向约 `14%` 缩放余量并随角色尺度计算相邻分离间隙与近邻禁用边距）以避免落地自碰撞反弹；有主骨骼祖先的装饰/外层/覆盖件交由父骨骼自动刚性带动，直接挂在 `root` 或空枢轴下的面饰与嵌套配件则生成无碰撞辅助体并 `Locked` 约束至宿主骨骼；为优先确保密集关节体 Chaos 模拟稳定，**所有直接相连的约束对与退让后仍临近（`< close_margin`）/穿插的肢体对均禁用相互碰撞**（仅远端非相邻刚体保留互撞；作为稳定性取舍，相邻肢体大角度弯折后可能轻度穿入），并钳制极小部件与最重主体的质量比上限（`<= 14:1`）。
- **引擎默认回退与保存校验**：当 `build_box_physics_asset` 不可用、既无匹配可读 GLB 又缺少可选 `get_bone_local_bounds`（或布局构建失败）时，均附带 warning 回退到引擎 `SkeletalMeshEditorSubsystem.create_physics_asset` 默认生成。回退生成遇到同名已有资产时同样保留旧资产而不删除，改为新建唯一名称的物理资产并绑定；保存物理资产失败时（`save_loaded_asset` 返回 `False` 或异常）会输出 warning。
- **放置期辅助碰撞箱自动对齐（[aux_collision.py](aux_collision.py)）**：`importer.place()` 放置带 `辅助碰撞箱` 属性的新骨骼生物 Actor 时会调用 `sync_actor_aux_collision(actor, force=True)` 一次性按当前骨架生成辅助碰撞箱（替代旧版 Mannequin `spine_03` / Y-up `head` 蓝图默认值），构建回退顺序为 **1. 已有 `PhysicsAsset` 盒体 → 2. 可选 C++ `get_bone_local_bounds` → 3. 标准 Z-up 人形比例**，供头发等装扮物理碰撞使用。
- **自动生成骑乘插槽（[mount_sockets.py](mount_sockets.py)）**：`api.build_entity()`、`api.spawn()` 与 `library_builder` 在完成骨骼网格导入和物理资产绑定后，会按骨骼局部包围盒自动计算并写入 `mount`（以及多座坐骑/直立生物的 `mount2`~`mount4`）插槽，兼容 `基础生物模型 -> 骑乘`（独立骨架写入 `Skeleton` 且保留已有手调插槽不覆盖；使用共享内置 `SK_MC_Biped_*` 骨架且体型显著偏离标准玩家时写入 `SkeletalMesh` 级覆盖插槽，不改动共享骨架）。

# 名称与搜索

卡片、详情、提示和新放置 Actor 的标签使用当前语言的生物名称，支持简中、英文、台湾繁体和香港繁体。切换语言后重新打开面板即可刷新全部显示；已有 Actor 标签不自动更名。

搜索同时匹配四语名称、英文 ID、文件名和常用幼体别名，多个词取交集。例如 `僵尸 baby`、`oak 船`、`沉屍 外層`、`小鸡`、`牛犊`。空搜索仍按原分类和变体展开状态浏览。未收录名称回退英文，不保证完整翻译所有新增模板或上游说明。

基础译名只读使用 `mineprep/i18n_entities.json`，词缀模板在本模组的 `i18n.json`；没有共享词典时基础名称回退英文。目录构建及搜索只处理普通 Python 数据，名称和搜索词在构建目录时预计算。UE Text 在主线程批量注册，不由下载线程注册，也不在搜索时读取词典。

`Entry.name` 和资产元数据 `VanillaMobLoader.Name` 保留来源英文；`Entry.translations` 提供四语字符串。`names.text(entry.name)` 在主线程取得本地化 Text，组合名称也可直接传入；`names.description(entry)` 将上游说明的 `{0}` 替换为本地化名称。保存名称、资产路径、目录 key 和配方身份始终不受显示语言影响。放置缓存模型时根据英文名称重新查译名，不需要重新导入；不迁移旧资产。

# Python 调用

在 UE 主线程中加载目录、构建资产，不必打开模组面板。最简方式是用 `api.spawn()` 按英文 ID 一行提交（内部自动加载目录、查找、构建并放置，按编辑器帧推进并复用相同任务句柄）：

```python
from mods.VanillaMobLoader import api
spawn_job = api.spawn('player', name='ShotSteve', try_split_head=True)
# 完成后从 spawn_job.result['actor'] 取已放置的 Actor，其余构建字段与 build_entity 相同
```

传入 `catalog=` 时会同步校验参数与 ID（无效或歧义 ID 立即抛错）；未传入 `catalog` 时，目录加载与 ID 解析在任务内部异步执行，失败通过 `spawn_job.state == 'failed'` 与 `spawn_job.error` 获取。若需要搜索交互或先看变体，可分步调用：

```python
from mods.VanillaMobLoader import api, importer, names
catalog_job = api.load_catalog()  # 优先缓存；refresh=True 强制重新下载目录
```

每步任务均按编辑器帧推进。在后续 Python 调用中检查状态，再开始依赖它的下一步；不要在 UE 主线程循环等待：

```python
assert catalog_job.state == 'completed', catalog_job.status()
catalog = catalog_job.result['catalog']
names.register(catalog)  # 主线程批量注册显示名称；搜索本身不需要这一步
choices = [(e.key, str(names.text(e.name))) for e in catalog.search(query='猪')]
key = choices[0][0]  # 按实际目录选择；组合时传多个 key，顺序决定主模型
job = api.build_entity(catalog, [key], name='MyPig', try_split_head=True)
```

```python
assert job.state == 'completed', job.status()
mesh = job.result['mesh']
actor = importer.place(mesh, scale=1.0, head_mesh=job.result['head_mesh'])
# 显式位置：importer.place(mesh, target=(unreal.Vector(0, 0, 100), False))
```

`job.status()` 返回 `state/result/error`，终态为 `completed/failed/cancelled`。构建结果含 `mesh/full_mesh/head_mesh/physics_asset/head_physics_asset/path/name/reused/warnings/source/rig_profile/face_mode/bend_mode/bevel/extrude_mode`，其中 `name` 是本次构建的本地化显示名称。拆分成功时，`mesh` 为身体，`head_mesh` 为独立头部，`full_mesh` 始终为一体模型，`physics_asset` 由完整与身体共用，`head_physics_asset` 为独立头部物理资产。未拆分时 `head_mesh=None` 且 `head_physics_asset=None`。`importer.place(full_mesh)` 和 `importer.place(head_mesh)` 可分别独立放置，普通骨骼模型使用基础生物模型蓝图，传入 `head_mesh=` 时使用头身分离绑定基础生物模型蓝图。

传 `prefer_java=False` 强制使用 CEM，传 `edit_rig=False` 跳过编辑骨架改用原始扁平骨架，传 `bevel=0.10`（面板「微倒角」项，单位 MC 模型像素，`0` 为关闭）可为实心主体盒生成平滑法线微倒角（自动跳过 `DEFAULT_OVERLAY_BONES` 外层壳与透明壳，兼容 `2d`/`3d` 表情、`sharp`/`smooth` 弯曲、`extrude` 外层挤出与头身分离，未指定保存名时自动追加 `_Bevel` 后缀，并写入 `Mineprep.BevelWidth` 元数据用于缓存复用校验），传 `extrude='all' | 'head' | 'body'` 可启用通用 3D 外层挤出（默认 `'none'`）。`source` 返回 `java_glb` 或 `cem`，`rig_profile` 返回 `'biped'`、`'quadruped_edit'` 或 `None`。`reload=True` 重新导入，默认复用匹配的已有资产；`rebuild_physics=True` 显式重建物理资产。依赖缺失和导入失败详情见 `error`。

骨骼冲突默认失败，明确传 `conflict_policy='keep_first'` 才采用主模型骨骼；也可用 `on_conflict(conflicts)` 返回 True 接受。`load_catalog` 和 `build_entity` 都支持 `cache=目录`、`stall_timeout=10`、`on_progress(text)`、`on_stall()`、`on_done(job)`。停滞默认失败，`on_stall` 返回 True 可继续等待；所有回调在主线程调用。构建参数在提交时读取，不跟随面板选择改变。

`job.cancel()` 关闭本任务的资源并阻止后续导入；已完成的同步 UE 导入和资产写入不会回滚。下载/几何在 worker 上进行，UE 导入留在主线程。不要同时构建到同一目标。模组卸载会取消活动任务。

面板支持多选组合、自动命名、骨骼冲突确认、模型缩放及双向可拖动分隔栏（网格区↔右侧栏、右侧预览区↔下方可滚动导入选项区，比例自动保存到 `settings.json`，底部操作按钮常驻）；“放置生物”在构建完成后放置到场景，“重新导入生物”只更新资产。“刷新资源”会下载目录并补齐全部缩略图；脚本调用 `load_catalog` 则只加载目录，不预下载全部缩略图。本模组不解析执行 CEM 动画表达式。

面板刷新使用现有后台线程池下载，主线程逐帧检查完成状态，不弹出阻塞式进度对话框。进度显示在面板状态栏，每帧最多导入一张缩略图；等待下载时编辑器可继续操作。关闭面板会停止刷新调度并取消尚未启动的下载，正在执行的网络请求结束后不会继续更新面板。
