# MC动画转换器

从本地库或外部 JSON 选择片段，将动作写入可编辑的 FK Replace 轨，并可将序列烘焙为 AnimSequence。

要在 UE 里从零放置生物并添加动作，见 [制作速查](QUICKSTART.md)。

- **界面与选片**。面板分为「动作导入」、「表情预设」与「控制绑定」三标签页，右上角共享「跟随视口选中角色 (`FollowSelection`)」自动切换目标，骨架不匹配时直接在屏幕 `warn` 提示：
  - **动作导入**：支持按来源（全部 / 自制 / 原版 / 外部文件）、骨架分类与关键词搜索浏览本地化短名称列表，并在右侧查看完整片段键、骨架类型与循环属性；支持勾选「分层绑定 (`UseLayeredRig`)」叠加写入，「显示高级选项」下暴露「跳过缺失骨骼」「骨架模式」与「直出采样帧率」，支持直接点击「直出动画资产」无头导出 `AnimSequence`。
  - **表情预设 & 自动眨眼**：内置 21 个跨物种 15 曲线预设（`Anim/custom/Face/presets.json`，涵盖 10 情绪 / 7 视线 / 4 眨眼，含独立 `face_pupil_scale` 与 `face_eye_wide`），情绪预设默认采用 `reset_scope="emotion"` 非破坏性写入（只重置情绪曲线，保留预设未显式指定的视线与自动眨眼），支持「点击预设自动应用 (`AutoApply`)」以及单帧姿势或淡入/保持/淡出过渡；并提供稀疏关键帧、双眼同步、支持闭眼停留（`hold_closed`）的一键程序化自然眨眼生成器（`ops.apply_face_preset` / `ops.apply_auto_blink`）。
  - **控制绑定**：左栏集中提供 **身体绑定**（挂载、区间烘焙、肢体 FK/IK 切换）、**表情绑定**（快捷挂载与烘焙）与 **物理绑定**（核心参数与碰撞模式）；右栏提供 **物理效果与碰撞**（重力倍率、默认 `0.35s` 倒地平滑起身、击飞冲量与当前帧施加按钮、场景碰撞/自碰撞挂载解耦开关）以及 **物理烘焙与自动落轨**。
- **Java**。每个 `.clip.json` 自带 `clip`、`bones`（名称和父级索引）、`bind`、`fps` 与 `frames`。普通片段沿用列主序 ModelPart 矩阵，可用于对应 Java 模型或 VanillaMobLoader 的编辑骨架（`biped` 与 `quadruped_edit`）。带 `space="local_trs"` 的片段保存局部位移、四元数和三轴缩放，要求目标层级和绑定姿势与源一致。青蛙鼓腮和吐舌使用此格式（暂不开启 `skeleton_mode` 与 `ignore_missing_bones`，但支持 `bones` 写入遮罩）。
- **Bedrock（多模式与共有骨骼）**。支持数值常量、线性（`linear`）、Catmull-Rom 平滑曲线（`catmullrom`）及数值 `pre/post` 跳变（含纯数字字符串）。跳变写在序列的相邻 tick 上，烘焙资产按序列显示帧率采样；MoLang 表达式、时间轴事件和游戏控制器超出当前范围。`apply_animation(..., bones=None, ignore_missing_bones=False, skeleton_mode=None)` 提供三条显式语义路径：
  - `skeleton_mode='biped'`（默认，含 `bedrock_player` 索引条目）：使用已知玩家参考骨架重定向至 VanillaMobLoader 人形骨架（兼容 `left_arm` / `left_leg` 等 snake_case，并支持仅含抱臂 `arms` 的村民系人形；复用含双臂的动作时传入 `ignore_missing_bones=True` 可跳过缺失双臂）；校验失败直接报错，不静默回退为 `local`。
  - `skeleton_mode='quadruped'`（索引 `skeleton="quadruped"` 自动选用，或显式覆盖）：将平级 MC 基岩四足动画经组件空间重定向至原始四足或 `quadruped_edit` 编辑骨架（兼容 `head -> body`、`head_parts -> head`、`neck -> head`、`hump` 与尾部父链；走／跑循环下 `body` 不会错误连带前腿和头，而源片段直接包含 `head_parts`/`neck` 时会跟随其带动 `head`；不允许源片段直接包含 `pelvis`）。
  - `skeleton_mode='local'`（显式传入或索引覆盖，如针对 `quadruped_edit` 的 `pelvis` 分层表演动画及非四足通用骨架）：将动画视为目标自身绑定姿势上的局部偏移，要求目标为 `EulerTransform` 控件且具有零绑定旋转（`<= 0.1°`）与单位绑定缩放；支持精确、大小写、camelCase/snake_case 及显式别名匹配。
  - **共享骨骼与写入遮罩**：`bones` 在建轨或打开序列前预检并限定本次写入的目标控件（`biped` 会先按完整父链解算再过滤写入，适合叠加局部上身动作）；`ignore_missing_bones=True` 跳过目标骨架缺失的源骨骼并汇总到 `skipped_bones`（若目标本身不满足前置校验，例如用 `pig` 导入 `biped` 片段，仍直接报错）。
- **Blockbench（`.bbmodel`）**。当前支持 `meta.format_version="5.0"`、`meta.model_format="free"`（通用模型），可导入单段或多动画工程中的指定片段（单动画工程可省略 `clip`，多动画工程须指定 `clip`）。支持 `step`、`linear`、`catmullrom` 与加权 `bezier` 曲线（含混合插值优先级、`pre/post` 不连续跳变及显式中性通道复位）：位移、缩放及单轴旋转优先保持稀疏/加权 UE 曲线，多轴耦合旋转自动拟合为高精度三维 Hermite 曲线。支持 `bones` 遮罩；目标骨骼须为 `EulerTransform` 控件，且名称、父级与绑定局部姿势（位置容差 `1.0 cm`、旋转零值容差 `0.1°`、缩放 `1.0`）须与导出源一致；MoLang 表达式、时间轴特效脚本、全局旋转/四元数插值开关及非正缩放过冲会明确报错。
- **头身分离与面部表情**。支持一体表情模型及 VanillaMobLoader 生成的身体与 `Head` 组件：动画定义除 `bones` 外还支持可选浮点 `curves` 字典（如 17 条标准 `face_*` 表情曲线，甚至可传入仅含 `curves` 的跨物种通用表情字典）；默认 `register_missing_curves=False`，自动跳过目标角色未声明的表情曲线并汇总到 `unsupported_curves`，不污染无关骨架；一体模型直接写入主骨骼轨/主动画序列，头身分离模型自动将 `curves` 及 `Head` 专属面部子骨骼（`nose`、`ear_l/r`、`brow_l/r`、`pupil_l/r` 等，兼容 Fresh Animations 别名）路由至 `Head` 组件与 `_Head` 动画资产。`bake_animation` 与 `export_anim_sequence` 均自动导出并保留全部 Morph Target 与材质浮点曲线。

`.bbmodel` 的 Catmull-Rom 区间端点暂不支持双值 `data_points`（包括相等的 `pre/post`）：Blockbench 会为它裁剪样条邻点，普通四点公式无法等价还原。预检会明确拒绝；可将该区间改为 Linear / Bezier，或先烘焙为采样动画。Linear / Bezier 的首、末及单键双值跳变正常支持。

### 自制宣传片风循环动作（`Anim/custom/Bedrock/`）

随模组分发的 `Anim/custom/` 提供 5 段自制循环动作（4 段参考 Mojang 宣传片风格的原地走跑循环 + 1 段狼邀玩循环）。下表速度是当前模型的调试起点，需结合腿长和实际支撑阶段调整；匀速移动本身不保证消除滑步。

| Clip 键 | 骨架语义 | 周期 | 建议移动速度 | 说明 |
| --- | --- | --- | --- | --- |
| `animation.mineprep.player.walk_mojang` | `bedrock_player` | `1.00s` | `~1.7 blocks/s` | 舒缓步频玩家行走 |
| `animation.mineprep.player.run_mojang` | `bedrock_player` | `0.60s` | `~4.8 blocks/s` | 参考 Blender 手 K 的前倾摆臂、腾空与后踢；腿根跟随躯干下缘 |
| `animation.mineprep.quadruped.walk_mojang` | `quadruped` | `0.90s` | `~0.7 blocks/s`（猪）/ `~0.8 blocks/s`（狼） | 四拍接地弹性漫步 |
| `animation.mineprep.quadruped.run_mojang` | `quadruped` | `0.60s` | `~1.4 blocks/s`（猪）/ `~1.7 blocks/s`（狼） | 明显左右交错四足奔跑（wolf 等额外骨骼设 `ignore_missing_bones=True`） |
| `animation.mineprep.wolf.play_bow` | `quadruped`（`skeleton_mode="local"`） | `1.60s` | 原地 | 适配 `wolf` `quadruped_edit` 层级（联动 `pelvis`/`body`/`upper_body`/`head`/`tail`/`real_tail`/四腿）的前扑邀玩摇尾循环 |

`animation.mineprep.wolf.play_bow` 的程序化生成源码保留在 `Anim/custom/authors/`，可用 `python Plugins/Mineprep/Content/Python/mods/MCAnimConverter/Anim/custom/authors/generate.py --check` 校验一致（另外 4 段 Mojang 风格走跑循环以精调后的 `Anim/custom/Bedrock/*.animation.json` 为准，不由 `generate` 覆盖）；需要离线预检脚底接触高度、支撑滑步或髋/肩关节错位时，可显式调用纯 Python 的 `mods.MCAnimConverter.contact.analyze_contacts()`（支持 `compensate_stance_root_z()` 与 `compensate_limb_attachment()` 作图前辅助）。

```python
from mods.MCAnimConverter import library, ops

# 查询本地库元数据（source / skeleton / loop / source_version）
meta = library.info('animation.mineprep.player.walk_mojang')
matches = library.catalog(skeleton='quadruped', loop=True)

# 局部写入示例：仅更新走姿的头和右臂，不覆盖其他骨骼
job = ops.apply_animation(
    'animation.mineprep.player.walk_mojang', actor,
    sequence=seq.target, start_time=0.0, bones=['head', 'right_arm'],
)

# 跨四足生物复用 quadruped 动作；若源/目标存在多余骨骼可加 ignore_missing_bones=True
qjob = ops.apply_animation(
    'animation.mineprep.quadruped.run_mojang', pig_actor,
    sequence='/Game/mc/anim/LS_Pig', resize_playback=True,
)

# 查询外部 .json / .bbmodel 文件包含的动画名称
clips = list(library.clips('path/to/Mineprep_Biped_Curves.bbmodel'))

# 也可直接导入 .bbmodel（单动画可省略 clip，多动画须指定 clip=...）
job = ops.apply_animation(
    'path/to/Mineprep_Biped_Curves.bbmodel', actor,
    clip='animation.mineprep.demo.04_bezier_single', sequence=seq.target,
    start_time=0, resize_playback=True,
)

# 直接传单个动画体字典时，需显式提供 clip 名称
custom_clip = {
    'animation_length': 1.0,
    'bones': {
        'rightArm': {
            'rotation': {
                '0.0': [0, 0, 0],
                '0.5': {'lerp_mode': 'catmullrom', 'post': [-90, 0, 0]},
                '1.0': [0, 0, 0],
            },
        },
    },
}
ops.apply_animation(custom_clip, actor, sequence=seq.target, clip='agent_wave')
```

### Bedrock 玩家源骨架与空间约定（Agent 编写动作字典参考）

- **源骨骼层级**（大小写不敏感，`hip` 会映射为 `waist`，也接受 `left_arm` / `left_leg` 等 snake_case）：`root` → `waist` → `body` → `head` / `leftArm` / `rightArm`，以及 `root` → `leftLeg` / `rightLeg`。
- **单位与坐标**：`position` 为 MC 像素单位（`1 px = 6.25 cm`，`UE (cm) = (-pz, -px, py) * 6.25`）；`rotation` 为度制欧拉角 XYZ（ZYX 顺序，如 `rightArm: [-70, 0, 0]` 向前抬臂，`head: [0, -30, 0]` 转头）；`scale` 为 `[sx, sy, sz]`（`biped` 目标要求正等比缩放）。目标 UE Control Rig 控件名与局部轴向可用 `rig.describe()` 查询；人物动作创作与通用节奏技巧见 [人物动画制作指南](../../mineprep-skills/anim-biped.md)。

传入外部路径或内存字典时：Java 片段和单片段 `animations` 容器可省略 `clip`；多片段 `animations` 字典须指定 `clip=...`；直接传入单个动画体字典（含 `bones`、不含 `animations`）时必须显式提供 `clip=...`。传入本地库完整 `clip` 键（或 `json_path=None, clip=...`）时自动按索引定位文件。`start_time` 支持整数（目标序列显示帧）或浮点数（秒）；`time_scale` 为时长倍率（`2.0` 表示时长翻倍 / 0.5x 速度，Java 与 Bedrock 采样时间及 `pre/post` 阶跃均按 `source_times * time_scale` 写入 `TICK_RESOLUTION` 并对齐周期 `loop` 结束帧）。传入新建序列路径时，通过解析与匹配后创建 60 fps 序列并设置为精确的 `[start_frame, end_frame)` 范围；已有序列沿用自身帧率，仅在 `resize_playback=True` 时按需延长、不自动缩短。导入只替换目标控件在片段区间内的键，包括子帧键。

确认 `job.done` 且 `job.error` 为空后，`job.result` 包含 `start_frame`、`end_frame`（半开区间 `[start_frame, end_frame)`，目标序列显示帧，结束帧不包含）、`keys`、`channel_keys`、`matched_bones`、`skipped_bones`、`matched_curves`、`unsupported_curves`、`written_curves`、`target_components` 与 `rig_modes`。可用 `ops.bake_animation(actor, job.result['sequence'], '/Game/mc/anim/Example', start=job.result['start_frame'], end=job.result['end_frame'])` 烘焙：

`bake_animation(..., start=None, end=None)` 统一采用半开区间 `[start, end)`（`int` 为帧、`float` 为秒，省略边界沿用原播放范围），身体与 Head 使用相同范围烘焙为从零开始播放的 `AnimSequence`，并在 `try/finally` 中恢复序列原播放范围。返回值仍为 `{'body': AnimSequence, 'head': AnimSequence或None}`，拆分头部追加 `_Head`。

复用时在新的 Level Sequence 中可直接把 `bake_animation` 返回的字典（或 `head=`）交给现有 Actor 句柄成对播放：`mineprep.actor(actor).play_anim(assets, start=0, end=...)`（`assets['head']` 为 `None` 时自动只播身体）；支持 `rate` / `reverse` / `clip_start` / `clip_end` / `clip_offset` 与 `fade_in` / `fade_out` / `crossfade` / `ease`（写入前预检并对称同步邻接交叉过渡曲线；独立空轨淡入/淡出保持原有 `animation_mode` 不变并在未激活 `AnimationBlueprint` 时打印提示），也可用 `mineprep.sections(sec).set_clip(...)` / `.fade(1.0, 1.0)` 调整已有片段，或传 `target='Head'` 单独上轨。完整示例见制作速查。

### 身体精修与物理绑定

「控制绑定」页签集中提供身体 Rig 的挂载、区间烘焙和当前帧 FK/IK 切换，表情 Rig 的快捷挂载与烘焙，以及物理绑定的挂载、重置、参数打键、当前帧按部位施加冲量、原位起身、场景/自碰撞解耦和同步瞬间烘焙（默认勾选「烘焙后自动落轨并停用物理绑定」，未拉选区时自动烘焙整段播放范围；亦支持一键「烘焙到 FK 绑定」继续手修骨骼）。
物理参数先在面板中编辑，再点击「当前帧打键」写入轨道；已有绑定再次挂载时保留参数键。

```python
rig = mineprep.add_physics_rig(actor, follow_legs=False, scene_collision=True, self_collision=True)
rig.key('Ragdoll', False, time=0)
rig.key('Ragdoll', True, time=60)
mineprep.apply_physics_impulse(actor, (-450, 0, 260), time=60, part='head')
rig.key('Ragdoll', False, time=130)  # 默认 Recovery_Time=0.35s + Recover_In_Place=True 原位平滑起身
result = mineprep.bake_physics(actor, '/Game/Animations/AN_Fall', start=0, end=180, apply_to_track=True)
# 同步瞬间返回 {'body', 'head', 'sections', ...}；亦可 mineprep.bake_physics_to_fk(actor)
```

跟随默认轻度混合、不接触场景；Ragdoll 使用原生 PhysicsAsset 关节并开启自动场景碰撞；退出 Ragdoll 默认在落地点原位平滑拉回动画姿势（`Recover_In_Place=False` 回到动画原点，`Recovery_Time=0` 切回即时硬复位）。
实时物理依赖顺播历史；倒拖与稳定交付使用烘焙动画。烘焙严格遵循半开区间 `[start, end)`（不把 `end` 帧姿势混入尾键）；开启 `apply_to_track=True` 时，全段/尾段烘焙会自动落轨并停用或裁边冲突 Control Rig（保留 Absolute `CR_MC_Face`），而中段/前段子区间为避免破坏区间外物理连续性会仅导出资产并保留原轨。「烘焙到 FK 绑定」同样基于预热采样写入组件级独立 FK Section，绝不删除原有身体、物理或表情轨。
场景网格必须具有有效物理碰撞。参数、区间与分离头约定见 [物理绑定文档](../../mineprep-skills/physics.md)。

共享同一片段的模型变种可在索引中用 `compatible_skeletons` 列出已验证的骨架 ID。`library.catalog(skeleton=...)`、面板骨架筛选和搜索会同时匹配这些变种，动作数据只保存一份。该字段用于检索，实际导入仍会检查目标骨架层级及参考姿势。

### 无 UI 直写 AnimSequence

不需要编辑器关卡 Actor 或打开 Sequencer 时，可直接调用同步函数 `ops.export_anim_sequence(json_path, target, output_path, *, clip=None, fps=60, time_scale=1.0, save=True, bones=None, ignore_missing_bones=False, skeleton_mode=None, register_missing_curves=False)` 编译全部既有格式（`.bbmodel`、Java `.clip.json`、Bedrock `biped` / `quadruped` / `local`）并直接写入目标骨架的全骨骼局部 TRS 轨道（未动画骨骼保持绑定姿势，采样帧率与 `PlatformTargetFrameRate` 保持一致）。`target` 支持 `SkeletalMesh`、`SkeletalMeshComponent`、带 PreviewMesh 的 `Skeleton`、资产路径、`Actor`/句柄，以及拆分头 `(body, head)` 或 `{'body', 'head'}`；返回值 `{'body', 'head', 'clip', 'fps', 'frames', 'keys', 'duration', 'matched_bones', 'skipped_bones', 'saved'}` 可直接传给 `mineprep.actor(actor).play_anim(...)`。写入前先校验身体和头部两个目标：已有资产骨架或采样帧率不匹配时会直接报错提示更换输出路径、不强删重建旧资产（`save=False` 仅控制是否保存本次写入）；读取参考骨架在缺少实验性 C++ `get_bone_local_bounds` 时自动回退到引擎 `AnimPoseExtensions`。

动作库拆分为两处索引：`Anim/custom/` 存放可随模组打包分发的自制动画与 `Anim/custom/index.json`；`Anim/vanilla/` 存放本地参考原版解包动画（`Java/`、`Bedrock/` 与 `vanilla/index.json`），由 `mod_manifest.toml` 与 `.gitignore` 排除。缺少 `vanilla/` 时仍可正常工作；两份索引若存在重复 `clip` 键会明确报错。`library.catalog(skeleton=..., loop=...)` 与 `library.info(clip)` 采用统一规则查询 `source`、`skeleton`、`loop`、`source_version`、`clip`、`file` 与 `path`（索引未注明时按需回读片段 JSON，仍无法确定的保持 `None`）。同一文件可登记多个片段。用 VersionControl 更新安装包时启用 `UseModManifest`。
