# 点击上方的 ▶️ 按钮开始安装
# Click the ▶️ button above to start installation

把等号右边的数改为1可以强制显示简体中文 = 0

import bpy
import os
from os.path import join
import re
import shutil
import zipfile
import json
import subprocess
from sys import platform
from pathlib import Path

def resource_pack_default(install_path):
    if not install_path.strip():
        return ''
    return os.path.abspath(join(get_abs_path(install_path), 'Plugins', 'Mineprep', 'mc_default'))

def update_resource_pack_default(self, context):
    previous = self.get('_resource_pack_default', '')
    target = resource_pack_default(self.install_path)
    if not self.resource_pack_path or self.resource_pack_path == previous:
        self.resource_pack_path = target
    self['_resource_pack_default'] = target

def reset_resource_pack_default():
    target = resource_pack_default(mc.install_path)
    mc.resource_pack_path = target
    mc['_resource_pack_default'] = target

class MineprepProperties(bpy.types.PropertyGroup):
    install_path: bpy.props.StringProperty(subtype='DIR_PATH', update=update_resource_pack_default)
    ffmpeg_path: bpy.props.StringProperty(subtype='FILE_PATH')
    ini_resource_pack: bpy.props.BoolProperty(default=True)
    resource_pack_path: bpy.props.StringProperty(subtype='DIR_PATH')
    project_name: bpy.props.StringProperty(default="MC_Startup")
    page: bpy.props.IntProperty()
    exp_basic: bpy.props.BoolProperty(default=True)
    exp_material: bpy.props.BoolProperty(default=True)
    exp_vr3d: bpy.props.BoolProperty()
    exp_legacy: bpy.props.BoolProperty()
    ini_ffmpeg: bpy.props.BoolProperty()
    ini_memory: bpy.props.BoolProperty(default=False)
    blendable_gbuffer: bpy.props.BoolProperty()
    install_mode: bpy.props.IntProperty()
    lite_version: bpy.props.BoolProperty()
    core_only: bpy.props.BoolProperty()
    skip_other_platform: bpy.props.BoolProperty(default=True)
    optimize_default: bpy.props.BoolProperty()

bpy.utils.register_class(MineprepProperties)
bpy.types.Scene.mineprep = bpy.props.PointerProperty(type=MineprepProperties)

mc = bpy.context.scene.mineprep
lang = bpy.context.preferences.view.language
system = {'win32': 'Win64', 'darwin': 'Mac', 'linux': 'Linux'}.get(platform)
lite_only = "Lite" in bpy.path.basename(bpy.data.filepath)

file_dir = os.path.dirname(bpy.data.filepath)
outer_dir = os.path.dirname(file_dir)
ffmpeg_zipfile = join(file_dir, 'Mineprep', 'Render', 'ffmpeg.zip')
ffmpeg_default = {'Win64': join(file_dir, 'Mineprep', 'Render', 'ffmpeg', 'Win64', 'ffmpeg.exe'),
                  'Mac': join(file_dir, 'Mineprep', 'Render', 'ffmpeg', 'Mac', 'ffmpeg'),
                  'Linux': join(file_dir, 'Mineprep', 'Render', 'ffmpeg', 'Linux', 'ffmpeg')}.get(system)
startup_dir = join(file_dir, 'MC_Startup')
startup_plugin = join(file_dir, 'MC_Startup', 'Plugins', 'Mineprep')
mineprep_dir = join(file_dir, 'Mineprep')
exp_dir = join(file_dir, '实验性功能(C++)', 'Mineprep')
material_dir = join(file_dir, '实验性功能(C++)', 'InlineMaterialInstance')
vr3d_dir = join(file_dir, '实验性功能(C++)', 'MoviePipelineMaskRenderPass')
legacy_dir = join(file_dir, '实验性功能(C++)', 'LegacyMobs')
blender_path = bpy.app.binary_path
resource_pack_path = join(file_dir, 'Blender扩展资源', 'mc_default')

localization = {
    'zh_CN': {
        1: "\n\n⚠ ⚠ ⚠ ⚠ ⚠\n\n安装路径为空！\n\n⚠ ⚠ ⚠ ⚠ ⚠",
        2: "---Mineprep v0.8-pre1 安装向导---".replace("Mineprep", "Mineprep Lite" if lite_only else "Mineprep"),
        3: "欢迎使用Mineprep！",
        4: "· 实验性功能适用于 Windows UE5.8",
        5: "· 非实验性功能也许能兼容其他平台和高版本引擎",
        6: "· 重复安装会直接覆盖原文件",
        7: "· 安装前需要关闭虚幻引擎",
        8: "请点击下方按钮选择安装模式，并根据提示执行操作",
        9: "新建UE工程文件",
        10: "安装至现有工程",
        11: "选择安装路径",
        12: "警告: 文件夹路径包含中文或非ASCII字符！可能会导致部分功能失效",
        13: "实验性功能 (支持Windows + UE5.8):",
        14: "Mineprep C++ 拓展模块",
        15: "解锁双目立体全景渲染",
        16: "扩展模板序列以支持双精度浮点和向量属性乘数",
        17: "插件设置:",
        18: "手动指定FFmpeg路径 (如ffmpeg.exe)",
        19: "路径",
        20: "内存预加载",
        21: "     · 启动时在后台异步加载所有资源，减少运行时卡顿",
        22: "选择工程目录 (包含.uproject的文件夹)",
        23: "警告: 未找到.uproject文件！请确认当前文件夹为UE工程根目录",
        24: "安装完成！",
        25: "Mineprep已经可以使用了",
        26: "打开工程文件",
        27: "另外，我们推荐您安装超分辨率插件",
        28: "它可以提升画质和帧率，甚至节约显存",
        29: "您需要手动下载安装，一个虚幻引擎版本只需要安装一次：",
        30: "不建议移动或删除安装包，插件可能会引用其中资源",
        31: "为材质参数面板添加关键帧按钮和本地化翻译",
        32: "安装精简版 (无源代码/运动匹配/音效/不常用功能)",
        33: "当前所需空间：",
        34: "跳过为其他平台编译的文件",
        35: "使用兼容性更好的有限Blendable GBuffer材质",
        36: "工程文件名称 (.uproject):",
        37: "优化性能，降低默认画质",
        38: "仅安装核心功能（跳过90%预设素材）",
        39: "自定义资源包",
        40: "旧版生物（将在1.0版本前移除）",
        41: "目录不存在或为空，将复制默认资源包",
        42: "目录已有内容，直接使用",
        43: "资源包路径需要是文件夹"
    },
    'en_US': {
        1: "\n\n⚠ ⚠ ⚠ ⚠ ⚠\n\nInstall path is empty!\n\n⚠ ⚠ ⚠ ⚠ ⚠",
        2: "---Mineprep v0.8-pre1 Installer---".replace("Mineprep", "Mineprep Lite" if lite_only else "Mineprep"),
        3: "Welcome to Mineprep!",
        4: "· The experimental features are exclusive to Windows UE5.8",
        5: "· Non-experimental features may be compatible with Mac and higher engine version",
        6: "· Reinstalling will overwrite the original files",
        7: "· Please close Unreal Engine before installation",
        8: "Click one button below to select an installation mode",
        9: "Create a new UE project",
        10: "Install to an existing project",
        11: "Installation directory",
        12: "The path contains non-ASCII characters! Some functions may be broken",
        13: "Experimental features (for Windows + UE5.8):",
        14: "Mineprep C++ extensions",
        15: "Unlock VR stereoscopic rendering",
        16: "Extend Template Sequence with float64 & vector property multiplier",
        17: "Plugin settings:",
        18: "Manually specify FFmpeg path (such as ffmpeg.exe)",
        19: "Path",
        20: "Memory preload",
        21: "     · Async load all assets at start, reducing runtime stut",
        22: "Select project directory (folder containing .uproject)",
        23: ".uproject file not found! Please make sure it's the correct directory",
        24: "Installation completed!",
        25: "Mineprep is ready to use",
        26: "Open project file",
        27: "By the way, we recommend installing upscaling plugins",
        28: "It can improve image quality and frame rate, even saving VRAM",
        29: "You need to download it manually, only once for each UE version:",
        30: "You may not move or delete the installer, resources may be referenced.",
        31: "Add keyframe buttons and localization for material parameter panel",
        32: "Lite version (No source code / motion matching / sound / rare assets)",
        33: "Estimated size: ",
        34: "Skip files compiled for other platforms",
        35: "Use limited Blendable GBuffer material for better compatibility",
        36: "Project name (.uproject):",
        37: "Optimize performance, reduce default image quality",
        38: "Install core features only (skip 90% of preset assets)",
        39: "Custom resource pack",
        40: "Legacy mobs (removed before 1.0)",
        41: "Folder is missing or empty; the default pack will be copied",
        42: "Folder contains files; use it without copying",
        43: "Resource pack path must be a folder"
    },
    'zh_TW': {
        1: "\n\n⚠ ⚠ ⚠ ⚠ ⚠\n\n安裝路徑為空！\n\n⚠ ⚠ ⚠ ⚠ ⚠",
        2: "---Mineprep v0.8-pre1 安裝嚮導---".replace("Mineprep", "Mineprep Lite" if lite_only else "Mineprep"),
        3: "歡迎使用Mineprep！",
        4: "· 實驗性功能適用於 Windows UE5.8 (Windows)",
        5: "· 非實驗性功能也許能兼容其他平台和高版本引擎",
        6: "· 重複安裝會直接覆蓋原文件",
        7: "· 安裝前需要關閉虛幻引擎",
        8: "請點擊下方按鈕選擇安裝模式，並根據提示執行操作",
        9: "新建UE工程文件",
        10: "安裝至現有工程",
        11: "選擇安裝路徑",
        12: "警告: 文件夾路徑包含中文或非ASCII字符！可能會導致部分功能失效",
        13: "實驗性功能 (支持Windows + UE5.8):",
        14: "Mineprep C++ 擴展模組",
        15: "解鎖雙目立體全景渲染",
        16: "擴展模板序列以支援雙精度浮點與向量屬性乘數",
        17: "插件設置:",
        18: "手動指定FFmpeg路徑 (如ffmpeg.exe)",
        19: "路徑",
        20: "內存預加載",
        21: "     · 啓動時在後臺異步加載所有資源，減少運行時卡頓",
        22: "選擇工程目錄 (包含.uproject的文件夾)",
        23: "警告: 未找到.uproject文件！請確認當前文件夾為UE工程根目錄",
        24: "安裝完成！",
        25: "Mineprep已經可以使用了",
        26: "打開工程文件",
        27: "另外，我們推薦您安裝超分辨率插件",
        28: "它可以提升畫質和幀率，甚至節約顯存",
        29: "您需要手動下載安裝，一個虛幻引擎版本只需要安裝一次：",
        30: "不建議移動或刪除安裝包，插件可能會引用其中資源",
        31: "為材質參數面板添加關鍵幀按鈕和本地化翻譯",
        32: "安裝精簡版 (無源代碼/運動匹配/音效/不常用功能)",
        33: "當前所需空間：",
        34: "跳過為其他平台編譯的文件",
        35: "使用兼容性更好的有限Blendable GBuffer材賊",
        36: "工程文件名稱 (.uproject):",
        37: "優化性能，降低默認畫質",
        38: "僅安裝核心功能（跳過90%預設素材）",
        39: "自訂資源包",
        40: "舊版生物（將在1.0版本前移除）",
        41: "目錄不存在或為空，將複製預設資源包",
        42: "目錄已有內容，直接使用",
        43: "資源包路徑需要是資料夾"
    },
}

localization['zh_HANS'] = localization['zh_CN']
localization['zh_HANT'] = localization['zh_TW']

def loc(index=0, preview="-------本地化文本-------"):
    if 把等号右边的数改为1可以强制显示简体中文 and index in localization['zh_CN'] :
        return localization['zh_CN'][index]
    elif lang in localization and index in localization[lang]:
        return localization[lang][index]
    elif index in localization['en_US'] :
        return localization['en_US'][index]
    else:
        return preview

def gather_loctext():
    matches_array = []
    for text in bpy.data.texts:
        pattern = r'loc\((\d+)\s*,\s*"([^"]*)"'
        matches = re.finditer(pattern, text.as_string())
        for i in matches:
            matches_array.append(f"{i.group(1)}: \"{i.group(2)}\"")
    
    text_nums = {}
    for item in matches_array:
        num, text = item.split(':', 1)
        if text not in text_nums:
            text_nums[text] = set()
        text_nums[text].add(num.strip())
    
    # 重复编号
    result = []
    for item in sorted(matches_array, key=lambda x: int(x.split(':')[0])):
        num, text = item.split(':', 1)
        nums = text_nums[text]
        if len(nums) > 1:
            other_nums = sorted([n for n in nums if n != num.strip()])
            item = f"{item.rstrip()} 【{','.join(other_nums)}】"
        result.append(item)
    
    return ',\n'.join(result) + '\n'

print(f"\n{lang}\n{gather_loctext()}\n")

#############################################################################

# UE ini：按行改标量，保留 +/- 数组和其它原文（对齐 FSinglePropertyConfigHelper）
_UE_INI_COMMANDS = '+-!.@*^'
_UE_INI_SECTION = re.compile(r'^\s*\[(.+)\]\s*$')
_UE_INI_KV = re.compile(rf'^(\s*)([{re.escape(_UE_INI_COMMANDS)}])?(.+?)(\s*=\s*)(.*)$')

def _ue_ini_map(sections):
    out = {}
    for section, opts in (sections or {}).items():
        bucket = out.setdefault(section.casefold(), {'name': section, 'keys': {}})
        items = opts.items() if isinstance(opts, dict) else ((key, None) for key in opts)
        for key, value in items:
            bucket['keys'][key.casefold()] = (key, value)
    return out

def _ue_ini_array_values(text, section, key):
    """Read the local array in file order, including clear/remove commands."""
    values, current = [], ''
    for line in text.splitlines():
        header = _UE_INI_SECTION.match(line)
        if header:
            current = header.group(1)
            continue
        if current.casefold() != section.casefold() or line.lstrip().startswith(';'):
            continue
        parsed = _UE_INI_KV.match(line)
        if not parsed:
            continue
        _, command, name, _, value = parsed.groups()
        if name.strip().casefold() != key.casefold():
            continue
        value = value.strip()
        if command == '!':
            values.clear()
        elif command == '-':
            values = [item for item in values if item != value]
        elif command == '.':
            values.append(value)
        elif command == '+':
            if value not in values:
                values.append(value)
        else:
            values = [value]
    return values


def _ue_ini_struct_field(value, field):
    match = re.search(r'(?:^|[,(])\s*' + re.escape(field) +
                      r'\s*=\s*(?:"([^"]*)"|([^,)]*))', value, re.IGNORECASE)
    return (match.group(1) if match.group(1) is not None else match.group(2).strip()) if match else ''


def merge_ue_ini_arrays_text(text, arrays):
    """Append missing named structs without replacing the project's entries."""
    nl = '\r\n' if '\r\n' in text else '\n'
    for section, keys in (arrays or {}).items():
        additions = []
        for key, (identity_field, entries) in keys.items():
            existing = {
                _ue_ini_struct_field(value, identity_field).casefold(): value
                for value in _ue_ini_array_values(text, section, key)
            }
            conflict_field = {'cvarsarray': 'Type', 'gameplaytagredirects': 'NewTagName'}.get(key.casefold())
            for value in entries:
                identity = _ue_ini_struct_field(value, identity_field)
                if not identity:
                    raise ValueError(f'[{section}] {key}: missing {identity_field}: {value}')
                old = existing.get(identity.casefold())
                if old is not None:
                    if conflict_field:
                        old_field = _ue_ini_struct_field(old, conflict_field)
                        new_field = _ue_ini_struct_field(value, conflict_field)
                        if old_field.casefold() != new_field.casefold():
                            print(f'Warning: {identity}: keeping existing {conflict_field}={old_field}; '
                                  f'Mineprep template has {conflict_field}={new_field}')
                    continue
                additions.append(f'+{key}={value}')
                existing[identity.casefold()] = value
        if not additions:
            continue
        lines, current, insertion = text.splitlines(), '', None
        for index, line in enumerate(lines):
            header = _UE_INI_SECTION.match(line)
            if header:
                if current.casefold() == section.casefold():
                    insertion = index
                current = header.group(1)
        if current.casefold() == section.casefold():
            insertion = len(lines)
        if insertion is None:
            if lines and lines[-1].strip():
                lines.append('')
            lines.append(f'[{section}]')
            insertion = len(lines)
        lines[insertion:insertion] = additions
        text = nl.join(lines) + nl
    return text


def write_gasp_config(dest, startup_dir):
    # MC_Startup owns the declarations; installers only merge these three arrays.
    cfg, template = Path(dest) / 'Config', Path(startup_dir) / 'Config'
    sections = (
        ('DefaultEngine.ini', '/Script/Engine.DataDrivenConsoleVariableSettings',
         {'CVarsArray': 'Name'}),
        ('DefaultGameplayTags.ini', '/Script/GameplayTags.GameplayTagsSettings',
         {'GameplayTagList': 'Tag', 'GameplayTagRedirects': 'OldTagName'}),
    )
    for filename, section, keys in sections:
        source = (template / filename).read_text(encoding='utf-8-sig')
        arrays = {section: {
            key: (identity, _ue_ini_array_values(source, section, key))
            for key, identity in keys.items()
        }}
        sets = {section: {'ImportTagsFromConfig': 'True'}} if filename == 'DefaultGameplayTags.ini' else None
        patch_ue_ini(cfg / filename, sets, arrays=arrays)


def patch_ue_ini_text(text, sets=None, removes=None, arrays=None):
    text = merge_ue_ini_arrays_text(text, arrays)
    want, drop = _ue_ini_map(sets), _ue_ini_map(removes)
    nl = '\r\n' if '\r\n' in text else '\n'
    ended = text.endswith('\n') or text.endswith('\r\n')
    lines, out, i, seen = text.splitlines(), [], 0, set()

    def append_remaining(sec_cf):
        bucket = want.get(sec_cf)
        if not bucket:
            return
        for orig_key, value in bucket['keys'].values():
            if value is not None:
                out.append(f'{orig_key}={value}')
        bucket['keys'].clear()

    while i < len(lines):
        line = lines[i]
        header = _UE_INI_SECTION.match(line)
        if not header:
            out.append(line)
            i += 1
            continue
        name = header.group(1)
        sec_cf = name.casefold()
        seen.add(sec_cf)
        out.append(line)
        i += 1
        while i < len(lines) and not _UE_INI_SECTION.match(lines[i]):
            line = lines[i]
            parsed = None
            if line.strip() and not line.lstrip().startswith(';'):
                parsed = _UE_INI_KV.match(line)
            if parsed is None:
                out.append(line)
                i += 1
                continue
            indent, cmd, key, eq, value = parsed.groups()
            cmd, key = cmd or '', key.rstrip()
            key_cf = key.casefold()
            if key_cf in drop.get(sec_cf, {}).get('keys', {}):
                i += 1
                continue
            bucket = want.get(sec_cf)
            if bucket and not cmd and key_cf in bucket['keys']:
                _, new_value = bucket['keys'].pop(key_cf)
                out.append(f'{indent}{cmd}{key}{eq}{new_value}')
                i += 1
                continue
            out.append(line)
            i += 1
        append_remaining(sec_cf)

    missing = [want[k] for k in want if k not in seen and want[k]['keys']]
    if missing:
        if out and out[-1].strip():
            out.append('')
        for bucket in missing:
            out.append(f'[{bucket["name"]}]')
            append_remaining(bucket['name'].casefold())
    body = nl.join(out)
    if ended or text == '' or missing:
        return body + nl
    return body

def patch_ue_ini(path, sets=None, removes=None, arrays=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding='utf-8') if path.exists() else ''
    path.write_text(patch_ue_ini_text(text, sets, removes, arrays), encoding='utf-8')
    return path

def get_abs_path(path):
    #转换为绝对路径，同时处理Windows路径分隔符
    if path.startswith("//"):
        abs_path = bpy.path.abspath(path)
    else:
        abs_path = path
    return os.path.normpath(abs_path)

def resource_pack_plan():
    if not mc.ini_resource_pack:
        return os.path.abspath(resource_pack_path), False
    target = os.path.abspath(get_abs_path(mc.resource_pack_path.strip()) if mc.resource_pack_path.strip()
                             else join(get_abs_path(mc.install_path), 'Plugins', 'Mineprep', 'mc_default'))
    if os.path.exists(target) and not os.path.isdir(target):
        raise NotADirectoryError(f'{loc(43)}: {target}')
    return target, not os.path.exists(target) or not any(Path(target).iterdir())

def draw_resource_pack(layout):
    layout.prop(mc, 'ini_resource_pack', text=loc(39))
    if mc.ini_resource_pack:
        layout.prop(mc, 'resource_pack_path', text=loc(19))
        try:
            _, copy_pack = resource_pack_plan()
            layout.label(text=loc(41 if copy_pack else 42))
        except NotADirectoryError as err:
            layout.label(text=str(err), icon='ERROR')

def extract_zip(zip_path, extract_to):
    # 检查是否已解压（去掉.zip后缀的路径）
    if os.path.exists(zip_path.replace('.zip', '')):
        return
    with zipfile.ZipFile(zip_path, 'r') as zip_ref:
        zip_ref.extractall(extract_to)

def get_lite_skip():
    skip = {"ffmpeg.zip.001", "ffmpeg.zip.002"}
    if mc.skip_other_platform:
        all_platforms = {'Win64', 'Mac', 'Linux'}
        if system:
            skip.update(all_platforms - {system})
    if mc.lite_version:
        skip.update({"Mover", "音效", "ffmpeg.zip", "whisper", "Source"})
    return skip

def core_only_enabled():
    return mc.lite_version and mc.core_only

def skip_builtin_ffmpeg(path):
    if not mc.ini_ffmpeg or not ffmpeg_default:
        return False
    return os.path.normcase(os.path.normpath(path)) == os.path.normcase(os.path.normpath(ffmpeg_default))

def contains_core_folder(path):
    try:
        for entry in os.scandir(path):
            if entry.is_dir(follow_symlinks=False):
                if 'core' in entry.name.lower() or contains_core_folder(entry.path):
                    return True
    except (PermissionError, FileNotFoundError):
        pass
    return False

CORE_LIST = ['插件贴图', 'Render']

def get_mineprep_copy_policy(path):
    rel_path = os.path.relpath(path, mineprep_dir)
    if rel_path == '.':
        return 'root'

    parts = rel_path.split(os.sep)
    if parts[0] in CORE_LIST:
        return 'keep'
    if any('core' in part.lower() for part in parts):
        return 'keep'
    if contains_core_folder(path):
        return 'traverse'
    return 'skip'

def get_dir_size(path, skip):
    total = 0
    try:
        for entry in os.scandir(path):
            if entry.name in skip:
                print(f"[lite] 跳过: {entry.path}")
                continue
            if entry.is_dir(follow_symlinks=False):
                total += get_dir_size(entry.path, skip)
            else:
                total += entry.stat(follow_symlinks=False).st_size
    except (PermissionError, FileNotFoundError):
        pass
    return total

def get_mineprep_dir_size(path, skip):
    total = 0
    policy = get_mineprep_copy_policy(path) if core_only_enabled() else 'keep'
    try:
        for entry in os.scandir(path):
            if entry.name in skip:
                print(f"[lite] 跳过: {entry.path}")
                continue
            if skip_builtin_ffmpeg(entry.path):
                print(f"[ffmpeg] 跳过: {entry.path}")
                continue
            if policy == 'root':
                keep_entry = entry.is_file(follow_symlinks=False) or entry.name in CORE_LIST
                if not keep_entry and entry.is_dir(follow_symlinks=False):
                    keep_entry = contains_core_folder(entry.path)
                if not keep_entry:
                    print(f"[core_only] 跳过: {entry.path}")
                    continue
            elif policy == 'traverse':
                if entry.is_file(follow_symlinks=False):
                    print(f"[core_only] 跳过: {entry.path}")
                    continue
                entry_policy = get_mineprep_copy_policy(entry.path)
                if entry_policy == 'skip':
                    print(f"[core_only] 跳过: {entry.path}")
                    continue

            if entry.is_dir(follow_symlinks=False):
                total += get_mineprep_dir_size(entry.path, skip)
            else:
                total += entry.stat(follow_symlinks=False).st_size
    except (PermissionError, FileNotFoundError):
        pass
    return total

_size_cache = {}

def est_size():
    try:
        pack_target, copy_pack = resource_pack_plan()
    except NotADirectoryError:
        return loc(43)
    cache_key = (mc.lite_version, mc.core_only, mc.ini_ffmpeg, mc.skip_other_platform, mc.install_mode,
                 mc.exp_basic, mc.exp_material, mc.exp_vr3d, mc.exp_legacy, pack_target, copy_pack)
    if cache_key in _size_cache:
        return _size_cache[cache_key]

    skip = get_lite_skip()
    total = 0
    if mc.install_mode == 1:
        total += get_dir_size(startup_dir, skip)
    else:
        total += get_dir_size(startup_plugin, skip)
    total += get_mineprep_dir_size(mineprep_dir, skip)
    if mc.exp_basic:
        total += get_dir_size(exp_dir, skip)
    else:
        # Content（含 Python）无论是否安装 C++ 模块都会复制
        total += get_dir_size(join(exp_dir, 'Content'), skip)
    if mc.exp_material:
        total += get_dir_size(material_dir, skip)
    if mc.exp_vr3d:
        total += get_dir_size(vr3d_dir, skip)
    if mc.exp_legacy:
        total += get_dir_size(legacy_dir, skip)
    if copy_pack:
        total += get_dir_size(resource_pack_path, set())


    if total >= 1024 ** 3:
        result = f"{total / 1024 ** 3:.2f} GB"
    elif total >= 1024 ** 2:
        result = f"{total / 1024 ** 2:.0f} MB"
    else:
        result = f"{total / 1024:.0f} KB"

    _size_cache[cache_key] = result
    return result

def ignored_files(dir, contents):
    skip = get_lite_skip()
    # 暂时在非Windows平台跳过物理交互绑定
    if system and system != 'Win64':
        skip.add("MC_物理交互绑定.uasset")
    ignored = {item for item in contents if item in skip}
    for item in ignored:
        print(f"[lite] 跳过: {os.path.join(dir, item)}")
    return ignored

def ignored_mineprep_files(dir, contents):
    ignored = set(ignored_files(dir, contents))
    for item in contents:
        item_path = os.path.join(dir, item)
        if skip_builtin_ffmpeg(item_path):
            ignored.add(item)
            print(f"[ffmpeg] 跳过: {item_path}")
    if not core_only_enabled():
        return ignored

    policy = get_mineprep_copy_policy(dir)
    for item in contents:
        if item in ignored:
            continue
        item_path = os.path.join(dir, item)
        if policy == 'root':
            keep_item = os.path.isfile(item_path) or item in CORE_LIST
            if not keep_item and os.path.isdir(item_path):
                keep_item = contains_core_folder(item_path)
        elif policy == 'keep':
            keep_item = True
        elif policy == 'traverse':
            if os.path.isfile(item_path):
                keep_item = False
            else:
                keep_item = get_mineprep_copy_policy(item_path) != 'skip'
        else:
            keep_item = False

        if not keep_item:
            ignored.add(item)
            print(f"[core_only] 跳过: {item_path}")
    return ignored

###############################################################################

def install():
    install_path = get_abs_path(mc.install_path)
    if mc.install_path == "":
        raise FileNotFoundError(loc(1, "⚠ ⚠ ⚠ ⚠ ⚠\n\n安装路径为空！\n\n⚠ ⚠ ⚠ ⚠ ⚠"))
    pack_target, copy_pack = resource_pack_plan()
    if not os.path.exists(install_path):
        os.makedirs(install_path)
    
    #创建工程
    if mc.install_mode == 1:
        for item in os.listdir(startup_dir):
            files = join(startup_dir, item)
            if os.path.isdir(files):
                shutil.copytree(files, join(install_path, item), dirs_exist_ok=True, ignore=ignored_files)
            elif os.path.isfile(files):
                shutil.copy(files, join(install_path, item))
        
        # 重命名 .uproject 文件
        if mc.project_name and mc.project_name != "MC_Startup":
            for file in os.listdir(install_path):
                if file.endswith('.uproject'):
                    old_path = join(install_path, file)
                    new_path = join(install_path, f"{mc.project_name}.uproject")
                    os.rename(old_path, new_path)
                    break
    elif mc.install_mode == 2:
        shutil.copytree(startup_plugin, join(install_path, 'Plugins', 'Mineprep'), dirs_exist_ok=True, ignore=ignored_files)

    shutil.copytree(mineprep_dir, join(install_path, 'Content', 'Mineprep'), dirs_exist_ok=True, ignore=ignored_mineprep_files)
    exe_files_dir = join(install_path, 'Content', 'Mineprep', 'Render', 'ffmpeg')
    # 为 Mac 和 Linux 系统下的可执行文件赋予执行权限
    if system in ['Mac', 'Linux'] and os.path.exists(exe_files_dir):
        for root, dirs, files in os.walk(exe_files_dir):
            for f in files:
                os.chmod(join(root, f), 0o777)

    #实验性功能
    if mc.exp_basic:
        shutil.copytree(exp_dir, join(install_path, 'Plugins', 'Mineprep'), dirs_exist_ok=True, ignore=ignored_files)
    else:
        #只复制其中的Content文件夹,无C++模块
        shutil.copytree(join(exp_dir, 'Content'), join(install_path, 'Plugins', 'Mineprep', 'Content'), dirs_exist_ok=True, ignore=ignored_files)
    if mc.exp_material:
        shutil.copytree(material_dir, join(install_path, 'Plugins', 'InlineMaterialInstance'), dirs_exist_ok=True, ignore=ignored_files)
    if mc.exp_vr3d:
        shutil.copytree(vr3d_dir, join(install_path, 'Plugins', 'MoviePipelineMaskRenderPass'), dirs_exist_ok=True, ignore=ignored_files)
    if mc.exp_legacy:
        shutil.copytree(legacy_dir, join(install_path, 'Plugins', 'LegacyMobs'), dirs_exist_ok=True, ignore=ignored_files)

    #修改插件配置文件
    mineprep_ini = join(install_path, 'Content', 'Mineprep', 'Mineprep_config.txt')
    with open(mineprep_ini, 'r', encoding='utf-8') as file:
        config = json.load(file)
    
    config['Settings']['memory_preload'] = mc.ini_memory
    config['Settings']['installer_dir'] = os.path.normpath(file_dir)
    config['Settings']['blender_path'] = os.path.normpath(blender_path)
    print(f'{loc(39)}: {pack_target} ({loc(41 if copy_pack else 42)})')
    if copy_pack:
        shutil.copytree(resource_pack_path, pack_target, dirs_exist_ok=True)
    config['Settings']['default_resource_pack'] = os.path.normpath(pack_target)
    config['Settings']['init'] = "true"
    config['Settings']['optimize_default'] = mc.optimize_default
    if mc.ini_ffmpeg:
        config['Settings']['ffmpeg_path'] = os.path.normpath(mc.ffmpeg_path)

    with open(mineprep_ini, 'w', encoding='utf-8') as file:
        json.dump(config, file, ensure_ascii=False, indent=4)

    #修改项目配置文件
    write_gasp_config(install_path, startup_dir)
    cfg = join(install_path, 'Config')
    ExecutablePath = f'"{os.path.normpath(mc.ffmpeg_path)}"' if mc.ini_ffmpeg else f'"{ffmpeg_default}"'
    patch_ue_ini(join(cfg, 'DefaultEngine.ini'), {
        '/Script/MovieRenderPipelineCore.MoviePipelineCommandLineEncoderSettings': {
            'ExecutablePath': ExecutablePath,
            'VideoCodec': 'libx265',
            'AudioCodec': 'aac',
            'OutputFileExtension': 'mp4',
            'CommandLineFormat': r'"-hide_banner -y -loglevel error {AdditionalLocalArgs}"',
        },
        '/Script/Engine.RendererSettings': {
            'r.DefaultFeature.AutoExposure': 'False',
            'r.RayTracing': 'True',
            'r.RayTracing.Shadows': 'True',
            'r.Lumen.HardwareRayTracing': 'True',
            'r.AllowStaticLighting': 'False',
            'r.CustomDepth': '3',
            'r.PostProcessing.PropagateAlpha': 'True',
            'r.Deferred.SupportPrimitiveAlphaHoldout': 'True',
            'r.Translucency.HeterogeneousVolumes': 'True',
            'r.Substrate': 'True',
            'r.Substrate.ProjectGBufferFormat': '0' if mc.blendable_gbuffer else '1',
            'r.Substrate.OpaqueMaterialRoughRefraction': 'True',
            'r.GenerateMeshDistanceFields': 'True',
            'r.Velocity.TemporalResponsiveness.Supported': '1',
        },
        '/Script/Engine.GarbageCollectionSettings': {
            'gc.AssetClustreringEnabled': 'True',
            'gc.ActorClusteringEnabled': 'True',
        },
        '/Script/Engine.Engine': {
            'GenerateDefaultTimecodeFrameRate': '(Numerator=60,Denominator=1)',
        },
        '/Script/WaterAdvanced.ShallowWaterSettings': {
            'UseDefaultShallowWaterSubsystem': 'True',
            'ShallowWaterSimParameters': '(WorldGridSize=5000,ResolutionMaxAxis=768)',
        },
        '/Script/DLSS.DLSSSettings': {
            'bEnableDLSSInEditorViewports': 'True',
            'bEnableDLSSInPlayInEditorViewports': 'True',
        },
        '/Script/PythonScriptPlugin.PythonScriptPluginSettings': {
            'bRemoteExecution': 'True',
        },
    }, removes={
        '/Script/DLSS.DLSSSettings': ['bEnableDLSSInEditorViewport'],
    })
    patch_ue_ini(join(cfg, 'DefaultInput.ini'), {
        '/Script/EnhancedInput.EnhancedInputDeveloperSettings': {
            'bEnableUserSettings': 'True',
        },
    })
    patch_ue_ini(join(cfg, 'DefaultEditor.ini'), {
        '/Script/UnrealEd.BlueprintEditorProjectSettings': {
            'bAllowImpureToPureNodeConversion': 'True',
        },
    })
    patch_ue_ini(join(cfg, 'DefaultEditorSettings.ini'), {
        '/Script/UnrealEd.EditorPerformanceSettings': {
            'bShowFrameRateAndMemory': 'True',
            'bThrottleCPUWhenNotForeground': 'False',
        },
    })
    # MCP「自动开启服务器」。Saved 里的用户配置会盖过 Default，已有文件时两处都写。
    mcp_autostart = {
        '/Script/ModelContextProtocolEngine.ModelContextProtocolSettings': {
            'bAutoStartServer': 'True',
        },
    }
    patch_ue_ini(join(cfg, 'DefaultEditorPerProjectUserSettings.ini'), {
        '/Script/UnrealEd.EditorLoadingSavingSettings': {
            'LoadLevelAtStartup': 'LastOpened',
        },
        '/Script/AvalancheEditor.AvaEditorSettings': {
            'bAutoActivateMotionDesignViewport': 'False',
        },
        **mcp_autostart,
    })
    editor_saved = {'Win64': 'WindowsEditor', 'Mac': 'MacEditor', 'Linux': 'LinuxEditor'}.get(system)
    if editor_saved:
        user_ini = join(install_path, 'Saved', 'Config', editor_saved, 'EditorPerProjectUserSettings.ini')
        if os.path.isfile(user_ini):
            patch_ue_ini(user_ini, mcp_autostart)
    #启用无绑定渲染
    patch_ue_ini(join(cfg, 'Windows', 'WindowsEngine.ini'), {
        'ShaderPlatformConfig PCD3D_SM6': {
            'BindlessConfiguration': 'Minimal',
        },
    })


class CustomButton(bpy.types.Operator):
    bl_idname = "custom.button"
    bl_label = "Custom Button"
    
    press: bpy.props.StringProperty(default="")
    
    def execute(self, context):
        if self.press:
            exec(self.press)
        return {'FINISHED'}

# 延迟打开安装界面，避免继承欢迎页弹窗的上下文（Blender 5.3）。
def open_installer(mode):
    mc.install_mode = mode

    def callback():
        if mode == 1:
            bpy.ops.dialog.installer1('INVOKE_DEFAULT')
        else:
            bpy.ops.dialog.installer2('INVOKE_DEFAULT')
        return None

    bpy.app.timers.register(callback, first_interval=0.01)


class Welcome(bpy.types.Operator):
    bl_idname = "dialog.welcome"
    bl_label = "Mineprep Installer"

    def execute(self, context):
        return {"FINISHED"}

    def invoke(self, context, event):
        return context.window_manager.invoke_popup(self, width=444)

    def draw(self, context):
        box = self.layout.box()
        layout = box.column(align=True)

        layout.label(text=loc(2,"---Mineprep v0.4 安装向导---"))
        layout.label(text=loc(3,"欢迎使用Mineprep！"))
        layout.label(text=loc(4,"· 此安装包适用于 Windows + UE5.4"))
        layout.label(text=loc(5,"· 非实验性功能也许能兼容Mac和高版本UE"))
        layout.label(text=loc(6,"· 重复安装会直接覆盖原文件"))
        layout.label(text=loc(7,"· 安装前建议关闭虚幻引擎"))
        layout.separator(factor=3, type='LINE')
        layout.label(text=loc(8,"请点击下方按钮选择安装模式，并根据提示执行操作"))
        layout.separator()

        row = layout.row(align=True)
        row.scale_y = 1.5

        # 修改按钮动作以打开新对话框
        button = row.operator(CustomButton.bl_idname, text=loc(9,"新建UE工程文件"))
        button.press = "open_installer(1)"

        button = row.operator(CustomButton.bl_idname, text=loc(10,"安装至现有工程"))
        button.press = "open_installer(2)"


class Installer1(bpy.types.Operator):
    bl_idname = "dialog.installer1"
    bl_label = loc(9,"新建UE工程文件")
    
    def execute(self, context):
        mc.install_mode = 1
        install()
        bpy.ops.dialog.finish('INVOKE_DEFAULT')
        return {'FINISHED'}
    
    def invoke(self, context, event):
        mc.install_path = join(outer_dir, "MC_Startup")
        mc.project_name = "MC_Startup"
        reset_resource_pack_default()
        extract_zip(ffmpeg_zipfile, join(file_dir, 'Mineprep', 'Render'))
        return context.window_manager.invoke_props_dialog(self, width=420)
    
    def draw(self, context):
        layout = self.layout.column(align=True)
        layout.label(text=loc(11,"选择安装路径"))

        # 选择文件夹
        layout.prop(mc, "install_path", text="")

        if mc.install_path and not all(ord(char) < 128 for char in mc.install_path):
            box = layout.box()
            box.alert = True
            box.label(text=loc(12,"警告: 文件夹路径包含中文或非ASCII字符！可能会导致部分功能失效"), icon='ERROR')

        #选择文件名
        layout.separator(factor=0.3)
        layout.label(text=loc(36, "工程文件名称 (.uproject):"))
        layout.prop(mc, "project_name", text="")

        layout.separator(type='LINE')
        layout.label(text=loc(33,"当前所需空间") + est_size())
        if lite_only:
            layout.label(text=loc(32,"安装精简版"))
            layout.prop(mc, "core_only", text=loc(38,"仅安装核心功能（跳过90%预设素材）"))
        else:
            layout.prop(mc, "lite_version", text=loc(32,"安装精简版"))
            if mc.lite_version:
                layout.prop(mc, "core_only", text=loc(38,"仅安装核心功能（跳过90%预设素材）"))
        layout.prop(mc, "skip_other_platform", text=loc(34,"跳过为其他平台编译的文件"))
        layout.separator(type='LINE')
        layout.label(text=loc(13,"实验性功能:"))
        layout.prop(mc, "exp_basic", text=loc(14,"Mineprep C++ 拓展模块"))
        layout.prop(mc, "exp_material", text=loc(31,"为材质参数面板添加关键帧按钮和本地化翻译"))
        layout.prop(mc, "exp_vr3d", text=loc(15,"解锁双目立体全景渲染"))
        layout.prop(mc, "exp_legacy", text=loc(40,"旧版生物（将在1.0版本前移除）"))


        layout.separator(type='LINE')
        layout.label(text=loc(17,"插件设置:"))
        layout.prop(mc, "ini_ffmpeg", text=loc(18,"手动指定FFmpeg路径 (如ffmpeg.exe)"))
        if mc.ini_ffmpeg:
            layout.prop(mc, "ffmpeg_path", text=loc(19,"路径"))
        draw_resource_pack(layout)
        layout.prop(mc, "blendable_gbuffer", text=loc(35,"使用兼容性更好的有限Blendable GBuffer材质"))
        layout.prop(mc, "optimize_default", text=loc(37,"优化性能，降低默认画质"))
        layout.prop(mc, "ini_memory", text=loc(20,"内存预加载"))
        layout.label(text=loc(21,"     · 打开插件时加载所有资源，启动速度较慢，但运行更流畅"))




class Installer2(bpy.types.Operator):
    bl_idname = "dialog.installer2"
    bl_label = loc(10,"安装至现有工程")

    def execute(self, context):
        mc.install_mode = 2
        install()
        bpy.ops.dialog.finish('INVOKE_DEFAULT')
        return {'FINISHED'}
    
    def invoke(self, context, event):
        mc.install_path = ""
        reset_resource_pack_default()
        extract_zip(ffmpeg_zipfile, join(file_dir, 'Mineprep', 'Render'))
        return context.window_manager.invoke_props_dialog(self, width=420)
    
    def draw(self, context):
        layout = self.layout.column(align=True)
        layout.label(text=loc(22,"选择工程目录 (包含.uproject的文件夹)"))
        
        # 选择文件夹
        layout.prop(mc, "install_path", text="")
        
        # 获取绝对路径进行检查
        if mc.install_path:
            abs_path = get_abs_path(mc.install_path)
            
            # 警告信息
            if not all(ord(char) < 128 for char in abs_path):
                box = layout.box()
                box.alert = True
                box.label(text=loc(12,"警告: 文件夹路径包含中文或非ASCII字符！可能会导致部分功能失效"), icon='ERROR')
            if not os.path.exists(abs_path) or not any(file.endswith('.uproject') for file in os.listdir(abs_path)):
                box = layout.box()
                box.alert = True
                box.label(text=loc(23,"警告: 未找到.uproject文件！请确认当前文件夹为UE工程根目录"), icon='ERROR')

        layout.separator(type='LINE')
        layout.label(text=loc(33,"当前所需空间") + est_size())
        if lite_only:
            layout.label(text=loc(32,"安装精简版"))
            layout.prop(mc, "core_only", text=loc(38,"仅安装核心功能（跳过90%预设素材）"))
        else:
            layout.prop(mc, "lite_version", text=loc(32,"安装精简版"))
            if mc.lite_version:
                layout.prop(mc, "core_only", text=loc(38,"仅安装核心功能（跳过90%预设素材）"))
        layout.prop(mc, "skip_other_platform", text=loc(34,"跳过为其他平台编译的文件"))
        layout.separator(type='LINE')
        layout.label(text=loc(13,"实验性功能(仅适用于Windows+UE5.8):"))
        layout.prop(mc, "exp_basic", text=loc(14,"Mineprep C++ 拓展模块"))
        layout.prop(mc, "exp_material", text=loc(31,"为材质参数面板添加关键帧按钮和本地化翻译"))
        layout.prop(mc, "exp_vr3d", text=loc(15,"解锁双目立体全景渲染"))
        layout.prop(mc, "exp_legacy", text=loc(40,"旧版生物（将在1.0版本前移除）"))


        layout.separator(type='LINE')
        layout.label(text=loc(17,"插件设置:"))
        layout.prop(mc, "ini_ffmpeg", text=loc(18,"手动指定FFmpeg路径 (如ffmpeg.exe)"))
        if mc.ini_ffmpeg:
            layout.prop(mc, "ffmpeg_path", text=loc(19,"路径"))
        draw_resource_pack(layout)
        layout.prop(mc, "blendable_gbuffer", text=loc(35,"使用兼容性更好的有限Blendable GBuffer材质"))
        layout.prop(mc, "optimize_default", text=loc(37,"优化性能，降低默认画质"))
        layout.prop(mc, "ini_memory", text=loc(20,"内存预加载"))
        layout.label(text=loc(21,"     · 打开插件时加载所有资源，启动速度较慢，但运行更流畅"))


class Finish(bpy.types.Operator):
    bl_idname = "dialog.finish"
    bl_label = loc(24,"安装完成！")

    def execute(self, context):
        return {"FINISHED"}

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=420)

    def draw(self, context):

        box = self.layout.box()
        box.label(text=loc(25,"Mineprep已经可以使用了"))
        box.label(text=loc(30,"请勿移动或删除安装包，插件可能会引用其中资源"))
        button = box.operator(CustomButton.bl_idname, text=loc(26,"打开工程文件"))
        abs_path = get_abs_path(mc.install_path)
        uproject_files = [f for f in os.listdir(abs_path) if f.endswith('.uproject')]
        newproj_path = join(abs_path, uproject_files[0]) if uproject_files else ""
        #只有Windows有os.startfile，Mac和Linux用命令行
        button.press = {'Win64' : f"os.startfile(r\"{newproj_path}\")",
                        'Mac': f"subprocess.Popen(['open', r\"{newproj_path}\"])",
                        'Linux': f"subprocess.Popen(['xdg-open', r\"{abs_path}\"])"}.get(system,"")

        box.separator(type='LINE')

        layout = box.column(align=True)
        layout.label(text=loc(27,"另外，我们推荐您安装超分辨率插件"))
        layout.label(text=loc(28,"它可以提升画质和帧率，甚至节约显存"))
        layout.label(text=loc(29,"您需要手动下载安装，一个虚幻引擎版本只需要安装一次："))
        row = box.row(align=True)
        button_dlss = row.operator(CustomButton.bl_idname, text="DLSS")
        button_dlss.press = "bpy.ops.wm.url_open(url='https://developer.nvidia.com/rtx/dlss#getstarted')"
        button_fsr = row.operator(CustomButton.bl_idname, text="FSR")
        button_fsr.press = "bpy.ops.wm.url_open(url='https://gpuopen.com/learn/ue-fsr/')"
        button_xess = row.operator(CustomButton.bl_idname, text="XeSS")
        button_xess.press = "bpy.ops.wm.url_open(url='https://github.com/GameTechDev/XeSSUnrealPlugin/releases')"


# 启动时将分卷压缩合并为完整 ffmpeg.zip
def merge_ffmpeg_zip():
    part1 = ffmpeg_zipfile + '.001'
    if not os.path.exists(part1) or os.path.exists(ffmpeg_zipfile):
        return
    print("正在合并 ffmpeg 分卷压缩文件...")
    with open(ffmpeg_zipfile, 'wb') as output:
        i = 1
        while os.path.exists(f"{ffmpeg_zipfile}.{i:03d}"):
            with open(f"{ffmpeg_zipfile}.{i:03d}", 'rb') as part:
                output.write(part.read())
            i += 1
    print("合并完成：", ffmpeg_zipfile)

def register():
    bpy.utils.register_class(CustomButton)
    bpy.utils.register_class(Welcome)
    bpy.utils.register_class(Installer1)
    bpy.utils.register_class(Installer2)
    bpy.utils.register_class(Finish)

def unregister():
    bpy.utils.unregister_class(CustomButton)
    bpy.utils.unregister_class(Welcome)
    bpy.utils.unregister_class(Installer1)
    bpy.utils.unregister_class(Installer2)
    bpy.utils.unregister_class(Finish)
    del bpy.types.Scene.mineprep

if __name__ == "__main__":
    register()
    merge_ffmpeg_zip()
    mc.ffmpeg_path = ffmpeg_default
    if hasattr(bpy.context.scene, "mineprep"):
        mc.page = 0
    if lite_only:
        mc.lite_version = True
    bpy.ops.dialog.welcome('INVOKE_DEFAULT')

