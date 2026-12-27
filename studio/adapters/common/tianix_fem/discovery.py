"""Bounded Windows discovery. No disk-wide traversal or AI shell commands."""
import hashlib
import os
from pathlib import Path
import re
import shutil
from tianix_adapter_sdk import Installation

def discover(adapter, paths):
    candidates=[]
    names=['abaqus', 'abq2024', 'abq2025', 'abq2026'] if adapter=='abaqus' else ['ansys192','ansys242','ansys251','ansys252','ansys261']
    for name in names:
        if found:=shutil.which(name): candidates.append(Path(found))
    roots=[Path(d+':/') for d in 'CDE' if Path(d+':/').is_dir()] if os.name=='nt' else []
    patterns=['SIMULIA*/Commands/abq20*.bat','Program Files/SIMULIA/Commands/abq20*.bat'] if adapter=='abaqus' else ['Program Files/ANSYS Inc/v*/ansys/bin/winx64/ANSYS*.exe','ANSYS/ANSYS Inc/v*/ansys/bin/winx64/ANSYS*.exe','ANSYS Inc/v*/ansys/bin/winx64/ANSYS*.exe']
    if os.name=='nt':
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE,winreg.HKEY_CURRENT_USER):
            for subkey in (r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall',r'SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall'):
                try:
                    with winreg.OpenKey(hive,subkey) as key:
                        for i in range(min(winreg.QueryInfoKey(key)[0],2000)):
                            try:
                                with winreg.OpenKey(key,winreg.EnumKey(key,i)) as child:
                                    name=winreg.QueryValueEx(child,'DisplayName')[0]
                                    if re.search('abaqus|simulia' if adapter=='abaqus' else 'ansys',str(name),re.I):
                                        location=Path(winreg.QueryValueEx(child,'InstallLocation')[0])
                                        if location.is_dir(): roots.append(location)
                            except OSError: pass
                except OSError: pass
    for path in paths:
        p=Path(path)
        if p.is_file(): candidates.append(p)
        elif p.is_dir(): roots.append(p)
    extra=['Commands/abq20*.bat','abq20*.bat'] if adapter=='abaqus' else ['v*/ansys/bin/winx64/ANSYS*.exe','ansys/bin/winx64/ANSYS*.exe','ANSYS*.exe']
    for root in set(roots):
        for pattern in patterns+extra:
            try: candidates.extend(list(root.glob(pattern))[:20])
            except OSError: pass
    result={}
    for file in candidates:
        pattern = r'(?:abq)(20\d{2})\.bat' if adapter=='abaqus' else r'ansys(\d{3})\.exe'
        match=re.fullmatch(pattern,file.name,re.I)
        if not match: continue
        file=file.resolve(); identity=adapter+'-'+hashlib.sha256(str(file).lower().encode()).hexdigest()[:12]
        result[identity]=Installation(identity,adapter,str(file),match[1],('Abaqus ' if adapter=='abaqus' else 'Ansys MAPDL ')+match[1])
    return sorted(result.values(),key=lambda x:(x.version,x.executable),reverse=True)

