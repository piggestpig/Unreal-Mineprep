import json
import os
import shutil
import stat
import sys
from pathlib import Path

# 为 True 时自动删除 Mineprep-Lite 同步目录里多余的旧文件（并清理空目录）；
# 为 False 时仅打印列表。也可通过命令行参数 --clean-lite-extras / --no-clean-lite-extras 覆盖。
CLEAN_LITE_EXTRAS = False

self_dir = Path(__file__).resolve().parent
plugin_dir = self_dir.parent


def should_clean_lite_extras():
    args = sys.argv[1:]
    if "--clean-lite-extras" in args:
        return True
    if "--no-clean-lite-extras" in args:
        return False
    return CLEAN_LITE_EXTRAS


def is_under_git(path, root):
    return ".git" in path.relative_to(root).parts


def rmtree_force(path):
    """删除目录，自动清除 Windows 下只读标记（例如子目录 .git 中的 pack 文件）。"""
    path = Path(path)
    for item in path.rglob("*"):
        try:
            os.chmod(item, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass
    shutil.rmtree(path)


uplugin_src = plugin_dir / "实验性功能(C++)" / "Mineprep" / "Mineprep.uplugin"
uplugin_dst = plugin_dir / "MC_Startup" / "Plugins" / "Mineprep" / "Mineprep.uplugin"

with open(uplugin_src, "r", encoding="utf-8") as f:
    src_obj = json.load(f)

plugins = src_obj.get("Plugins")
if uplugin_dst.exists():
    with open(uplugin_dst, "r", encoding="utf-8") as f:
        dst_obj = json.load(f)
    if dst_obj.get("Plugins") != plugins:
        dst_obj["Plugins"] = plugins
        with open(uplugin_dst, "w", encoding="utf-8") as f:
            json.dump(dst_obj, f, ensure_ascii=False, indent=4)
        print("已将 'Plugins' 从源复制到目标：", uplugin_dst)
else:
    print("跳过（目标 .uplugin 不存在）：", uplugin_dst)

############################################################

ffmpeg_dir = plugin_dir / "Mineprep" / "Render" / "ffmpeg"
if ffmpeg_dir.exists():
    shutil.rmtree(ffmpeg_dir)
    print("已删除 ffmpeg 文件夹：", ffmpeg_dir)

ffmpeg_zip = plugin_dir / "Mineprep" / "Render" / "ffmpeg.zip"
if ffmpeg_zip.exists():
    ffmpeg_zip.unlink()
    print("已删除 ffmpeg.zip：", ffmpeg_zip)

ffmpeg_multipart = plugin_dir / "Mineprep" / "Render" / "ffmpeg.zip.001"
assert ffmpeg_multipart.exists(), "ffmpeg.zip.001 分卷压缩文件不存在"

############################################################

# 清理调试符号、热重载补丁、DebugGame 构建产物与临时目录（跳过根 .git）
CLEAN_FILE_PATTERNS = (
    "*.pdb",
    "*.debug",
    "*.sym",
    "*.patch_*.exe",
    "*.patch_*.exp",
    "*.patch_*.lib",
    "*-DebugGame.*",
)
for pattern in CLEAN_FILE_PATTERNS:
    for file_path in plugin_dir.rglob(pattern):
        if file_path.is_file() and not is_under_git(file_path, plugin_dir):
            file_path.unlink()
            print(f"已删除 {pattern} 文件：", file_path)

CLEAN_DIR_NAMES = ("Intermediate", "__pycache__", "cache", ".vscode")
for dir_name in CLEAN_DIR_NAMES:
    for dir_path in list(plugin_dir.rglob(dir_name)):
        if dir_path.is_dir() and not is_under_git(dir_path, plugin_dir):
            rmtree_force(dir_path)
            print(f"已删除 {dir_name} 文件夹：", dir_path)

def remove_empty_dirs(root):
    """删除不含任何文件的文件夹，并删除子目录中的 .git。保留 root 自己的 .git。"""
    root_git = root / ".git"
    nested_gits = [p for p in root.rglob(".git") if p.is_dir() and p != root_git]
    for path in sorted(nested_gits, key=lambda p: len(p.parts)):
        if path.is_dir():
            rmtree_force(path)
            print("已删除子目录 .git：", path)
    dirs = [p for p in root.rglob("*") if p.is_dir() and p != root_git and root_git not in p.parents]
    for path in sorted(dirs, key=lambda p: len(p.parts), reverse=True):
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
            print("已删除空文件夹：", path)

remove_empty_dirs(plugin_dir)

#############################################################
# 创建 Mineprep-Lite

# Lite 保留 ffmpeg.zip.001/.002 分卷（受 GitHub 单文件 100 MB 限制），仅跳过解压目录、合并后的完整包与旧版生物
LITE_SKIP_NAMES = {"Mover", "音效", "whisper", "Source", "ffmpeg", "LegacyMobs"}

def lite_ignore(src, names):
    ignored = {n for n in names if n in LITE_SKIP_NAMES}
    for n in ignored:
        print(f"[lite] 跳过: {src}\\{n}")
    return ignored

def files_under(root, skip_names=None):
    if not root.exists():
        return set()
    result = set()
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        parts = p.relative_to(root).parts
        if ".git" in parts:
            continue
        if skip_names and any(part in skip_names for part in parts):
            continue
        result.add(p.relative_to(root).as_posix())
    return result

def handle_lite_extras(clean=False):
    """检查（并在 clean=True 时删除）精简版里有、完整包对应位置已经没有或已列入跳过名单的文件。"""
    pairs = [
        (plugin_dir / "Mineprep", lite_dir / "Mineprep", LITE_SKIP_NAMES),
        (plugin_dir / "MC_Startup", lite_dir / "MC_Startup", LITE_SKIP_NAMES),
        (plugin_dir / "实验性功能(C++)", lite_dir / "实验性功能(C++)", LITE_SKIP_NAMES),
        (plugin_dir / "Blender扩展资源" / "mc_default", lite_dir / "Blender扩展资源" / "mc_default", None),
        (self_dir / "ResourceLicenses", lite_dir / "Readme素材" / "ResourceLicenses", None),
    ]
    extras = []
    for src, dst, skip_names in pairs:
        extras.extend(dst / rel for rel in sorted(files_under(dst) - files_under(src, skip_names)))
    if not clean:
        print(f"Lite 多余文件：{len(extras)}（可将 CLEAN_LITE_EXTRAS 设为 True 或传 --clean-lite-extras 自动清理）")
        for path in extras:
            print(" ", path)
        return
    for path in extras:
        if path.is_file():
            try:
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
            path.unlink()
            print("已删除 Lite 多余文件：", path)
    print(f"已清理 Lite 多余文件：{len(extras)}")

lite_dir = plugin_dir.parent / "Mineprep-Lite"
lite_dir.mkdir(exist_ok=True)

copy_targets = ["Mineprep", "MC_Startup", "实验性功能(C++)"]
for target in copy_targets:
    src = plugin_dir / target
    dst = lite_dir / target
    if src.exists():
        shutil.copytree(src, dst, dirs_exist_ok=True, ignore=lite_ignore)
        print(f"已复制: {src} -> {dst}")
    else:
        print(f"跳过（不存在）: {src}")

installer_blend = plugin_dir / "Mineprep_installer.blend"
if installer_blend.exists():
    dst_blend = lite_dir / "Mineprep_Lite_installer.blend"
    dst_blend.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(installer_blend, dst_blend)
    print(f"已复制: {installer_blend} -> {dst_blend}")
else:
    print(f"跳过（不存在）: {installer_blend}")

installer_py = plugin_dir / "Mineprep_installer.py"
if installer_py.exists():
    dst_py = lite_dir / "Mineprep_Lite_installer.py"
    dst_py.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(installer_py, dst_py)
    print(f"已复制: {installer_py} -> {dst_py}")
else:
    print(f"跳过（不存在）: {installer_py}")

mc_default_src = plugin_dir / "Blender扩展资源" / "mc_default"
mc_default_dst = lite_dir / "Blender扩展资源" / "mc_default"
if mc_default_src.exists():
    shutil.copytree(mc_default_src, mc_default_dst, dirs_exist_ok=True)
    print(f"已复制: {mc_default_src} -> {mc_default_dst}")
else:
    print(f"跳过（不存在）: {mc_default_src}")

licenses_src = self_dir / "ResourceLicenses"
licenses_dst = lite_dir / "Readme素材" / "ResourceLicenses"
if licenses_src.exists():
    shutil.copytree(licenses_src, licenses_dst, dirs_exist_ok=True)
    print(f"已复制: {licenses_src} -> {licenses_dst}")
else:
    print(f"跳过（不存在）: {licenses_src}")

lite_ffmpeg_dir = lite_dir / "Mineprep" / "Render" / "ffmpeg"
if lite_ffmpeg_dir.exists():
    rmtree_force(lite_ffmpeg_dir)
    print("已删除 ffmpeg 文件夹：", lite_ffmpeg_dir)

lite_ffmpeg_zip = lite_dir / "Mineprep" / "Render" / "ffmpeg.zip"
if lite_ffmpeg_zip.exists():
    lite_ffmpeg_zip.unlink()
    print("已删除 ffmpeg.zip：", lite_ffmpeg_zip)

lite_legacy_dir = lite_dir / "实验性功能(C++)" / "LegacyMobs"
if lite_legacy_dir.exists():
    rmtree_force(lite_legacy_dir)
    print("已删除 LegacyMobs 文件夹：", lite_legacy_dir)

handle_lite_extras(should_clean_lite_extras())
remove_empty_dirs(lite_dir)

print("Mineprep-Lite 创建完成：", lite_dir)




