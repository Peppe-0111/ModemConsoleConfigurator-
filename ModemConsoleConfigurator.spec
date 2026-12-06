# -*- mode: python ; coding: utf-8 -*-
"""Spec PyInstaller per compilare ModemConsoleConfigurator.exe su Windows (file unico)."""

from pathlib import Path

project_root = Path(SPECPATH)

bundle_datas = [
    ('config/profiles', 'config/profiles'),
    ('config/minime', 'config/minime'),
    ('config/minime_unificate.json', 'config'),
    ('cloud_example', 'cloud_example'),
]
if (project_root / 'config' / 'credentials.json').exists():
    bundle_datas.append(('config/credentials.json', 'config'))

a = Analysis(
    ['main.py'],
    pathex=[str(project_root)],
    binaries=[],
    datas=bundle_datas,
    hiddenimports=[
        'serial',
        'serial.tools.list_ports',
        'serial.tools.list_ports_windows',
        'paramiko',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='ModemConsoleConfigurator',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
