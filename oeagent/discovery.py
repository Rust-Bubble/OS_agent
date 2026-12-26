"""Opt-in discovery of locally INSTALLED, trusted Python plugins; no downloads."""
from collections import Counter
from importlib import metadata

def _entries(group):
    all_entries=metadata.entry_points()
    return list(all_entries.select(group=group) if hasattr(all_entries,'select') else all_entries.get(group,()))

# 只枚举已安装的入口点；列出插件无需导入其实现。
def installed(kind):
    """Report entry point names and counts without importing plugin code."""
    return sorted(Counter(entry.name for entry in _entries('oeagent.' + kind)).items())

# 实例化是独立于枚举的步骤；只在已安装插件中解析名称，并检查接口版本。
def create(kind, name, options):
    if kind not in ('tools','skills'): raise ValueError('unknown plugin kind')
    candidates=[p for p in _entries('oeagent.'+kind) if p.name==name]
    if len(candidates)!=1: raise ValueError('missing or ambiguous plugin: '+name)
    obj=candidates[0].load()(dict(options))
    if getattr(obj,'api_version',None)!=1: raise ValueError('unsupported plugin API version')
    methods=('read','close') if kind=='tools' else ('decide',)
    if not all(callable(getattr(obj,k,None)) for k in methods): raise ValueError('plugin does not implement: '+','.join(methods))
    return obj
