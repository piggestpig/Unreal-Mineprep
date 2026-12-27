# Optional localization

Read this when adding multilingual support, translating a tool or maintaining
existing localized text. Personal panels and mods can use ordinary strings and
`DisplayName` metadata without a catalog or `localize()` call.

## Localization workflow

**During development**, keep Chinese and English current for the strings you
touch in localized tools. Match the terminology in the target UE editor.
For example, MRQ uses `暖场` for “Warm-up”. Reuse existing translations and
inspect only the affected keys. If one Chinese label needs different English
wording in two contexts, give the contexts distinct keys.

Normal editor runs may add entries to `i18n.json`. Keep those additions and
existing translations. When revising a label, check the stored Chinese and
English values because changing an inline translation alone cannot override
the catalog. Flag translations whose meaning may have changed for later review.

**Once the wording settles or before release**, use the
[offline tools](#offline-localization-tools) on the affected mod. Resolve
conflicting keys, review dynamic references and merge missing entries. Then
check the supported languages, account for parent-language fallback, and
translate the remaining gaps together. Verify placeholders and inspect the
rendered UI for clipping. Confirm callers before retiring any unused key.
Report outstanding language gaps at handoff. Do this earlier if requested.

## Ordinary text

Use `i18n` for Chinese-native text and `I18N` for English-native text. Ordinary
`bilingual('中文', 'English')` calls can become `i18n('中文', 'English')`.

```python
from mineprep import i18n, I18N

title = i18n('开始')                            # source text is sufficient
cancel = i18n('取消', 'Cancel')                 # optional initial translation
message = i18n('已完成 {count} 项').format(count=3)
english_source = I18N('Start')
```

Executed calls collect texts into the mod root's `i18n.json`. Maintain translations
in JSON afterward; existing JSON values take priority. A source-only call preserves
translations already in JSON. Missing translations fall back to parent-language
or native text. Reload through the normal flow after editing JSON.

Use `i18n.queue.start('开始')` for a stable dotted key and
`i18n['Shared'].cancel('取消')` to select a namespace. Chinese resources use `zh`
as the common fallback; `zh-Hant` is Taiwan Traditional Chinese, and `zh-Hant-HK`
needs only Hong Kong wording differences. Records use `_native` for their source
language (omitted means `zh`); `I18N` creates English-native records.

Manifest arrays and language dictionaries use the same catalog; see
[manifest text syntax](../mods/ModManager/MANIFEST.md#文本写法).
`bilingual`, `localize` and `loctext` remain available for existing callers.
See the [Internationalization docstring](../mineprep/localization.py) for other options.

## Key selection

For new mods and newly added strings, keep keys clean without over-engineering short labels:

- **Inline source as key**: use plain `i18n('取消', 'Cancel')` for short, stable buttons, labels and options so identical labels naturally share one record and code stays readable.
- **Explicit semantic dotted key**: use lowercase `snake_case` attribute chains (`i18n.tip.fov(...)`, `i18n.status.exported(...)`, `i18n.error.no_ffmpeg(...)`, `i18n.dialog.confirm_delete(...)`) — naturally distinct from PascalCase `PropertyGroup` keys — for:
  1. Full sentences, tooltips, help text, and multi-line (`\n`) strings (copy edits will not create new keys or orphan existing translations).
  2. Formatted templates with `{placeholders}`.
  3. Context-sensitive labels where one Chinese term needs different English wording (e.g. compact `Image Seq` vs status `Image sequence`).
  4. Programmatic or manifest IDs (`presets.<id>.name`, `mod_info.*`). Use `key='...'` only when the key needs characters invalid as Python attributes or dynamic composition.

## Terminology and Traditional Chinese

Keep Chinese, English, Taiwan Traditional (`zh-Hant`), and Hong Kong Traditional (`zh-Hant-HK`) natural and consistent across the plugin:

- Use corner brackets `「...」` / `『...』` (not `“...”`) in Traditional Chinese.
- Write `zh-Hant-HK` **only** when Hong Kong wording genuinely differs from `zh-Hant`; omit identical entries so UE falls back `zh-Hant-HK → zh-Hant → zh`.
- Match official Minecraft mob, block, and item names against [mineprep/i18n_entities.json](../mineprep/i18n_entities.json) and [mineprep/i18n_inventory.json](../mineprep/i18n_inventory.json) (e.g. `监守者` → TW `伏守者` / HK `沉靈守衞`, `美西螈` → TW `六角恐龍` / HK `墨西哥蠑螈`, `嘎枝` → TW `嘎枝` / HK `異響樹妖`).

| `zh` | `en` | `zh-Hant` (TW) | `zh-Hant-HK` (when different) |
|---|---|---|---|
| 渲染 | Render | 渲染 *(fallback)* | *(fallback)* |
| 模组 / 插件 | Mod / Plugin | 模組 / 外掛 | 模組 / 插件 |
| 绑定 | Rig / Bind | 綁定 *(avoid 繫結)* | *(fallback)* |
| 帧 / 帧率 / 关键帧 / 静帧 | Frame / FPS / Keyframe / Still | 影格 / 影格率 / 關鍵影格 / 靜圖*(或靜態影格)* | 幀 / 幀率 / 關鍵幀 / 靜幀 |
| 分辨率 / 超分辨率 | Resolution / Super Resolution | 解析度 / 超解析度 | 解像度 / 超解像度 |
| 队列 | Queue | 佇列 | 隊列 |
| 刷新 / 打开 | Refresh / Open | 重新整理 / 開啟 | 刷新 / 打開 |
| 文件 / 文件名 / 文件夹 | File / File Name / Folder | 檔案 / 檔案名稱 / 資料夾 | 檔案 / 文件名 / 資料夾 |
| 默认 / 预设 / 自定义 | Default / Preset / Custom | 預設 / 預設 / 自訂 | *(fallback)* |
| 高级 / 批量 / 列表 / 缓存 | Advanced / Batch / List / Cache | 進階 / 批次 / 清單 / 快取 | 高級 / 批量 / 清單 / 快取 |
| 数据 / 数据资产 | Data / Data Asset | 資料 / 資料資產 | 數據 / 數據資產 |
| 函数 / 回调 | Function / Callback | 函式 / 回呼 | 函數 / 回調 |
| 代码 / 脚本 / 快捷键 | Code / Script / Shortcut | 程式碼 / 指令碼 / 快速鍵 | 代碼 / 腳本 / 快捷鍵 |
| 内置 / 调试 / 日志 | Built-in / Debug / Log | 內建 / 除錯 / 記錄 | 內置 / 調試 / 日誌 |
| 硬件 / 软件 / 内存 | Hardware / Software / RAM | 硬體 / 軟體 / 記憶體 | 硬件 / 軟件 / 記憶體 |
| 视频 / 音频 | Video / Audio | 影片 / 音訊 | *(fallback)* |
| 视口 / 光标 | Viewport / Cursor | 視埠 / 游標 | 視口 / 光標 |
| 导入 / 导出 / 粘贴 / 重命名 | Import / Export / Paste / Rename | 匯入 / 匯出 / 貼上 / 重新命名 | *(fallback)* |
| 采样 / 裁剪 / 跳过 | Sample / Crop / Skip | 取樣 / 裁切 / 略過 | 採樣 / 裁剪 / 跳過 |
| 抠图 / 烟花 | Cutout / Firework | 去背 / 煙火 | 去背 / 煙花 |

## Read-only calls

Use `read_only=True` to look up a text without collecting entries or translations:

```python
text = i18n.start('开始', 'Start', read_only=True)
english = I18N.start('Start', read_only=True)
existing = loc.start(read_only=True)
```

For one string, `|` is equivalent to a `read_only=True` call:

```python
text = i18n | '开始'
english = I18N | 'Start'
keyed = i18n.start | '备用文本'
custom = i18n['Shared'] @ path | '开始'
formatted = (i18n | '已完成 {count} 项').format(count=3)
```

Only a string is accepted; other types raise `TypeError`. The string is the source
and missing-key fallback, not a reverse search across translations. A node's key
takes precedence. Keep parentheses around `|` when formatting its returned Text.

A hit returns the catalog's cached Text. A miss returns `unreal.Text(source or key)`;
additional translations are ignored, and the fallback is not registered or added
to catalog/search caches. An empty call returns empty Text. `check` is ignored.
The normal initial catalog load and registration still occur when needed.

The flag applies to one call and works with namespace/key overrides and `@` files.
Default `read_only=False` collects as usual, including after a read-only miss.
It never makes a `from_data()` catalog writable. This is separate from
`check=False`, which only changes source-difference checks.

## Formatting

Pass `unreal.Text` directly to widgets. Compose labels with `unreal.Text('{0} · {1}').format(title, detail)`
or a localized template. Converting translated parts to strings with `str()`, f-strings
or string joins freezes the current language. Keep `i18n(...)` keys stable across values.

`unreal.Text.format` uses UE formatting, not Python's `{x:.1f}` syntax. Pre-format
values when fixed decimal precision is needed:

```python
x = 12.345
position = i18n('位置 {x}').format(x=f'{x:.1f}')
```

Keep the same placeholders in every translation. See
[UE text formatting](https://dev.epicgames.com/documentation/en-us/unreal-engine/text-localization-in-unreal-engine)
for advanced syntax.

## Property groups

For multilingual property sets, call the `localize` **class method** after the
declaration, before or after instantiation. It collects field display names and
categories into `i18n.json`, using English as the default source language.
`localize` is not a metadata key.

```python
Settings.localize()                              # labels and categories
# Choose one alternative when needed:
# Settings.localize(tooltip=True)                # also collect English tips
# Settings.localize(tooltip='zh')                # English labels, Chinese tips
# Settings.localize(i18n)                        # Chinese-native labels
# Settings.localize(I18N['Shared'].options)      # namespace and key prefix
```

`ToolTip` / `ShortTooltip` are skipped by default; `tooltip` chooses their source
language independently of the labels. Existing JSON remains authoritative.
UE categories share translations globally by name.

When migrating old explicit `localize('Field', ...)` calls, run them before the
automatic call to retain their translations. For additional options, see the
[localize docstring](../mineprep/widgets.py).

## Explicit catalog files

Use `file=` to collect into a specific JSON file, including from UE's Python
console or a Blueprint Execute Python Script node:

```python
from mineprep import Internationalization

loc = Internationalization(namespace='MyTool', file=r'E:\Translations\tool.json')
title = loc.start('开始', 'Start')
```

Alternatively, use `@` on `i18n`, `I18N` or an existing node:

```python
loc = i18n @ r'E:\Translations\tool.json'
settings = I18N['MyTool'].settings @ r'E:\Translations\settings.json'
speed = settings.Speed('Speed', '速度')
```

`@` returns a copy, retaining languages, namespace and key without changing the
original node. Use parentheses for an immediate call: `(i18n @ path).start('开始')`.
On a memory catalog node, `@ path` switches to file collection without exporting
the memory catalog; conversely, `i18n['MyTool'] @ entries` loads a read-only
memory catalog (see [Read-only memory catalogs](#read-only-memory-catalogs)).

`file` accepts a string or Path and means a JSON file, not a Python source file.
Relative paths resolve against the working directory at construction or when `@`
is used. The first collected entry creates the file and missing parent directories; construction or
an empty call creates nothing. Chained nodes, namespace/key overrides and
`Settings.localize(loc.params)` retain the path. Without `file`, mod-root discovery
is automatic; non-file scripts remain memory-only.

The default namespace is the file's parent folder (`Core` for the plugin Python
directory). Prefer an explicit, stable namespace: paths control storage, while
namespace and key identify UE texts. Resource inheritance and derived display
entries should use `from_data()` rather than being collected into a child catalog.

## Read-only memory catalogs

For resource data loaded by your own code or inline script dictionaries, supply a
flat `{key: record}` mapping via `i18n['Namespace'] @ entries` or
`Internationalization.from_data(entries, namespace=...)`:

```python
from mineprep import i18n, I18N, Internationalization

entries = {'biomes.badlands.name': {'_native': 'en', 'en': 'Badlands', 'zh': '恶地'}}
loc = i18n['MyMod.pack.example'] @ entries
name = loc.biomes.badlands.name('badlands')
# Equivalent classmethod constructor:
# loc = Internationalization.from_data(entries, namespace='MyMod.pack.example')
```

Use a stable, unique non-empty namespace — `@ mapping` requires a namespace on
the node (bare `i18n @ entries` raises `ValueError` to prevent overwriting global
or mod namespaces). Loading copies the mapping (supporting `dict` and read-only
`Mapping` types) and batch-registers texts without file access, retaining any
`langs` and `key` prefix already on the node. Bind the loaded node once and reuse
it rather than repeating `@ entries` inside hot loops. Existing keys return cached
Text; the first argument only provides a missing-key fallback. Without a fallback,
a missing key displays the key itself. Lookups do not collect texts or register
fallbacks.

Calling `from_data()` or `@ new_entries` again with the same namespace replaces
its snapshot; old instances and chained nodes see updates. Unchanged records keep
their cached Text. Invalid mapping contents warn and preserve the old snapshot.
Removing a key affects future lookups, not Text objects already held elsewhere.

For properties, pass `Settings.localize(loc.params, tooltip='en')` (or
`Settings.localize(I18N['MyMod'].params @ entries, tooltip='en')`); after
refreshing the snapshot, call `localize()` again to update bindings. Missing
property records use metadata as fallback without changing the catalog. File
loading, inheritance and binding aliases remain the caller's responsibility.

## Iteration and translation search

Iteration and membership inspect the current catalog's **current namespace**:

```python
import re
from mineprep import i18n

loc = i18n['MyMod'] @ 'translations/i18n.json'
for key, translations in loc:
    print(key, translations)              # 'start', {'zh': '开始', 'en': 'Start'}
for language, text in loc.start:
    print(language, text)                 # 'zh', '开始'; 'en', 'Start'

exact = 'Start' in loc                    # full, case-sensitive text equality
partial = re.compile('start', re.IGNORECASE) in loc
entry_only = 'Start' in loc.start
```

A key selects only its exact record, even when dotted child keys exist. Missing
keys or namespaces give empty iteration and no matches. Order follows the catalog;
underscore metadata is excluded. Returned language dictionaries are copies.
Iterators retain the snapshot from their creation; subsequent iterations see updates.
For a dictionary, use `dict(iter(loc))`: `dict(loc)` can invoke the dynamic `keys`
attribute. Methods such as `keys` and `items` remain available as localization keys.

Search examines stored source and translation values, including explicitly empty
strings. It does not match keys, metadata, language fallback or formatted output.
Compiled text regexes use `search()` with their flags; other types, including bytes
regexes, raise `TypeError`.

Queries do not collect or write entries or check source differences. File catalogs
use the normal initial load and registration; later queries read cached data.
Namespace-wide exact searches lazily share a text index, invalidated when that
namespace changes. A selected key scans only its languages; regex searches stop at
the first match without building an index. JSON edits still need the normal reload.

## Offline localization tools

Inspect a mod folder or Python file without importing or running it:

```python
from mineprep.localization import collect_i18n, check_i18n

preview = collect_i18n('mods/MyMod')             # read only
report = check_i18n('mods/MyMod')               # read only
audit = check_i18n('mods/MyMod', languages='all', fallback=True, strict=True)
# collect_i18n('mods/MyMod', write=True)         # explicitly merge additions
```

Outside UE, put the plugin Python directory on `sys.path` and import
`mineprep.localization` directly for a standard-library-only process. Both helpers are
also exported by `mineprep`.

The offline [scanner](../mineprep/i18n_scanner.py) parses Python and manifests without
importing the scanned modules. `check_i18n` defaults to explicit `zh` and `en` entries.
Use `languages='all'` for the configured languages or pass a list. With `fallback=True`,
regional variants may inherit parent text, e.g. `zh-Hant-HK` → `zh-Hant` → `zh`.
Missing Chinese translations still count as missing even when English is available.

| Report list | What to review |
|---|---|
| `added` | Proposed additions, including when writing fails. Check `errors` before assuming a save succeeded. |
| `untranslated`, `fallback`, `redundant` | Missing, inherited and identical-to-parent translations after merging proposed additions. |
| `mismatched` | Explicit source text differs from the stored native text. Dictionary values win. |
| `placeholders` | Missing or extra brace arguments, empty fields or unmatched braces. This is a structural check, not full UE format evaluation. |
| `dynamic` | Expressions that need manual inspection, including mounted catalogs. |
| `unverified` | Keys covered by dynamic prefixes, external namespaces or incomplete scans. |
| `unused` | No recognized reference in this scope. Check other files and runtime consumers before removing any key. |
| `errors` | Parse, conflict and write errors. Strict mode also lists mismatches, placeholder issues and missing translations here. |

Read-only calls and `|` count as references without collecting text. Existing translations
are preserved. Duplicate keys, source parse failures and placeholder errors block writes
to the affected catalog. A conflicting key is skipped. The scanner checks for concurrent
edits before replacing each file. Reload after writing.

### Common pitfalls

- **`PropertyGroup` native language**: `PropertyGroup.localize()` defaults to `I18N` (English native). When editing `ClassName.Field` records in JSON directly, keep `"_native": "en"` unless the class explicitly passed `localize(i18n)`.
- **Manifest entries**: when a mod uses `mod_manifest.toml`, remember to translate `mod_info.Name` and `mod_info.Description` in `i18n.json` so Mod Manager does not fall back to Simplified Chinese.
- **Indirect references**: simple imports and assignments such as `tr = mineprep.i18n` work. Wrappers, conditional bindings and runtime data may still be missed. Declare module-level `I18N_DYNAMIC_PREFIXES = ('names.',)` for runtime keys in the default namespace. The scanner never deletes keys.
- **JSON hygiene**: keep `i18n.json` UTF-8 with LF line endings, no duplicate keys, and identical `{placeholders}` across every language. Keep VanillaMobLoader's dynamic `names.*` templates even when reported as unused. Its name resolver falls back from `zh-Hant-HK` through `zh-Hant`, `zh` and `en`.
