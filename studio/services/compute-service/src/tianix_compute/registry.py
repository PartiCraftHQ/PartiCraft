"""Load the packaged, developer-maintained catalog, never user project modules."""
import importlib
import json
from pathlib import Path
from tianix_adapter_sdk import PROTOCOL_VERSION

def load_adapters():
    manifest=json.loads(Path(__file__).with_name('adapters.json').read_text(encoding='utf8'))
    if manifest['protocol']!=PROTOCOL_VERSION: raise ValueError('适配器协议版本不兼容')
    adapters={}
    for entry in manifest['native']:
        cls=getattr(importlib.import_module(entry['module']),entry['class']); adapter=cls()
        if adapter.id in adapters: raise ValueError('求解器适配器标识重复')
        adapters[adapter.id]=adapter
    return adapters
