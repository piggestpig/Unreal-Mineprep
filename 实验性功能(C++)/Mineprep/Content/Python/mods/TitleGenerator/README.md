# MC 像素标题生成器 v3

用 [Minecraft Title Generator](https://github.com/ewanhowell5195/MinecraftTitleGenerator) 的字体和纹理，在 UE 中制作可编辑的三维标题。主标题、副标题、标语和装饰形状可以一起生成。每行可单独排版，每个词可单独选材。

## 快速上手

1. 在模组管理器启用像素标题生成器。第一次打开时点击 **刷新资源**，下载后可离线使用。再次刷新会先检查更新，取消时会回滚本次写入。
2. 从左上角下拉框直接选择预设（`Minecraft Java版`、`Unreal Mineprep 封面` 或用户自定义预设），选中即切换；有未保存改动时会弹出确认。点击 **导出** 默认保存到 `Saved/Mineprep/TitleGenerator/presets/` 并自动加入预设下拉框，也可另存他处或手动 **导入** `.mctitle`。模组内置预设文件位于 `Plugins/Mineprep/Content/Python/mods/TitleGenerator/presets/*.mctitle`。
3. 点击预览中的文字选行，或在左侧选择 **① 主标题**、**② 副标题** 等。点击行下方的词编辑样式；词语后的绿色 **+** / **−** 在该行末尾增删词，选中行右侧的蓝底 **拆词** / **删词** 对当前选中词生效，**应用到整行** 复制当前词的样式。面板编辑支持 `Ctrl+Z` 撤销、`Ctrl+Shift+Z` / `Ctrl+Y` 恢复（也可点右上角撤销/恢复按钮，仅作用于面板草稿，不影响关卡 Actor）。预览是二维投影，光照、原色和相机效果以 UE 渲染为准。
4. **新建标题** 会在关卡中生成一套标题并关联面板。继续编辑已有标题时，选中根物体或任意子物体，点击 **读取选中**。底部更新按钮显示目标名称，改变关卡选择不会切换目标。套用预设、导入文件会解除关联。
5. 点击 **更新** 保留根物体的变换和父级挂载。程序根据各行内容和对齐宽度决定哪些网格需要重建。重建会替换该行输出 Actor，若要长期绑定动画，请优先绑定根物体或行空物体。挂在旧输出下的其他对象会移到行空物体下，删除或隐藏整行时移到标题根下。

## 文件交换

导出使用 `minecraft-title` 格式版本 11。标准字段保存文字、贴图、渐变、叠加、描边、多行弧形留白、行级复合旋转/局部位移与逐词三维变换（`wordScale` / `wordRotation` / `wordTranslate`），导入和导出时自动转换标题坐标系与网页局部坐标系。导出的旋转角和行位移最多保留九位小数。文档和行下的 `mineprep` 扩展保存标语、投影、光照、原色、字高、输出模式等设置。网页重新保存可能丢弃扩展。请保留 Mineprep 导出的原件。本地图片仅保存路径，换电脑时要另外复制图片。

导入其他版本时按当前格式读取并提示。网页相机、扭转、分层样式、内嵌图片和自定义字体等功能未完全支持。检查导入提示及预览后再生成。

## 标语、中文支持与原色模式

- **原版大小写标语与全局中文回退**：标语（`splash`）默认使用工程内置 `Content/Mineprep/插件贴图/字体/Minecraft-Seven.uasset` 原生 8px Mojangles 点阵（完整保留大小写与下伸部），在同一静态网格内自动生成 1 像素偏移暗色投影层（无需拆成两个 Actor；像素投影控件也可复用到任意行样式）。任意字体遇到缺失的中文或 Unicode 字符时，自动回退至 `Content/Mineprep/插件贴图/字体/unifont.uasset`（16px 点阵，文件更新时自动刷新缓存）。
- **准确原色双模式**：在「光照与场景」支持按全局或单行选择：
  - **原色材质（抵消 Filmic，标语默认）**：使用 `M_TitleUnlitTrueColor`（逆 UE 5.8 完整前向 Tonemap + `EyeAdaptationInverse`），在普通 3D 渲染管线内保持原生 TSR / MRQ 抗锯齿、零额外组件依赖，材质实例暴露 `TrueColorBoost` 微调亮度。同时接入全局共享参数集 `/Game/Mineprep/材质/Core/MPC_色彩空间转换`（含 `ColorMode`、`ToneCurveEnabled`、`IsHDR`、`PaperWhiteNits`、`PeakNits`），由 `RenderPanel` 在 MRQ 提交与 MRG 分支级（含 SDR/HDR 双分支增益图）自动同步全部 5 种色彩 / HDR 模式。
  - **绕过后期（Holdout · 仅 sRGB）**：在网格体 Actor 上自动挂载 `HoldoutCompositeComponent` 并开启会话级 `CompositeCore.ApplyFXAA 1`，适合普通 sRGB 封面。HDR、全景、PCG 和 Niagara 请使用原色材质。

## 场景层级与 6 种输出模式

生成层级固定为 `根空物体 → 每行一个行空物体（承载行偏移/倾斜/缩放）→ 输出对象`，支持 6 种输出模式：

| 模式 | `output_mode` | 说明 |
| --- | --- | --- |
| 按词合并（默认） | `words` | 每个词生成一个网格 Actor，大纲整洁且便于按词做动画 |
| 逐字 Actor | `actors` | 每字一个 Actor，底部中心枢轴，适合逐字跳动动画 |
| 按行合并 | `merged` | 整行合并为一个多材质槽静态网格，Actor 数量最少 |
| 实例（CPU） | `ism` | 相同字形共享实例化静态网格体 |
| PCG（GPU） | `pcg` | 通过 PCG 蓝图与结构纹理批量生成 |
| 粒子（GPU） | `niagara` | 通过 Niagara 结构粒子生成 |

全局默认可切「无光照 / 受光」，同时支持单词覆写光照与受光自发光倍率（`Emissive`）；描边外壳与封闭孔洞填充始终无光照且不投影。母材质位于 `/Game/mc/titles/_Materials`。

## Python 调用

脚本直接导入模组，无需打开面板。先检查素材，首次下载在 UE 游戏线程发起，等任务完成后再继续。

```python
from mods.TitleGenerator import document, ops

catalog = ops.catalog_summary()
if not catalog['ready']:
    refresh = ops.refresh_catalog()
else:
    print(list(catalog['fonts']), list(catalog['strips']))
```

### 离线设计与预览

使用工程 Python 环境，从 `Plugins/Mineprep/Content/Python` 导入。预览无需启动 UE。内置预设有 `minecraft_java_edition` 和 `unreal_mineprep`。

```python
from pathlib import Path
from mods.TitleGenerator import document, ops

doc = document.starter_preset('unreal_mineprep')
doc.lines[0].words[0].text = 'MINEPREP'
doc.lines[1].words[0].text = 'FROST'
doc.lines[1].words[2].text = 'FIRE'
doc.lines[2].words[0].text = 'Coming Soon!'
doc.output_mode = 'words'

folder = Path.home() / 'Documents' / 'Titles'
path = folder / 'Cover.mctitle'
ops.save_mctitle(doc, path)
loaded, notes = ops.load_mctitle(path)
print(notes)
png = ops.preview(loaded, folder / 'Cover.png')
```

`ops.preview(doc)` 返回 RGBA 数组，也可以传入文件路径或网页格式字典。默认尺寸为 1200 × 420。面板会在后台计算预览。脚本中的 `ops.preview` 是同步调用，大批量预览请离线执行。

### 在 UE 中生成与更新

以下任选一种方式，每次提交一个任务。字符串中的换行产生新行，第二行默认与首行等宽。

```python
from mods.TitleGenerator import ops

job = ops.generate('MINEPREP\nFROST & FIRE', options={'height_cm': 100, 'location': (0, 0, 200)})
# job = ops.generate(path)  # 传入 .mctitle 文件路径
# job = ops.build(loaded)   # 传入上一步检查过的 TitleDocument
```

稍后在另一次调用中检查任务。不要在游戏线程循环等待。刷新、生成、更新任务均有 `done`、`error` 和 `result`。

```python
if not job.done:
    print('生成中')
elif job.error:
    print(job.error)
else:
    root, doc, state = ops.read_from_actor(job.result['root'])
    doc.lines[0].words[0].text = 'MINEPREP STUDIO'
    update_job = ops.update(root, doc)
```

更新完成后检查 `update_job.result['rebuilt_lines']` 和 `update_job.result['reused_lines']`。从场景读回的文档保留行 ID，重新导入交换文件会分配新 ID。PCG 和 Niagara 返回 `render_state='pending'` 时还需等待 GPU 完成显示。

## 来源

字体位图、图集、长条、平铺、形状与 `.mctitle` 格式来自 Ewan Howell 的 [Minecraft Title Generator](https://github.com/ewanhowell5195/MinecraftTitleGenerator)（[mctitlegenerator.com](https://mctitlegenerator.com)）。下载仅读取 JSON／PNG 与许可证文件，不执行远程脚本。
