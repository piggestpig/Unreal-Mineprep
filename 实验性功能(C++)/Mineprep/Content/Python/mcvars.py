SafeBroadcast = True
DebugMode = False
PythonTooltips = False
PyUseDialogDefaults = False
# Scoped to a new editor world. Never persist a map creation request in config.
NewMapPostProcess = None
ModsInitialized = False
EnabledMods = set()
RegisteredMods = {}
WidgetModMap = {}
Props = {}
Languages = ['zh', 'en', 'zh-Hant', 'zh-Hant-HK']

ActorCache = None
SpawnIDCache = None
SpawnNameCache = None
LocalizationCache = None
InventoryComboCache = {}

def help():
    """打印所有cvars"""
    import unreal
    import mcvars
    text = '\n'.join(f'{key} = {value}'
                     for key, value in mcvars.__dict__.items()
                     if not (key.startswith('__') or callable(value)))
    unreal.SystemLibrary.print_string(None, text, duration=5)

def reload():
    """重新加载mcvars"""
    import importlib
    import mcvars
    importlib.reload(mcvars)
