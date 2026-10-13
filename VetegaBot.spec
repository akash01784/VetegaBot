# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller specification file for compiling VetegaBot into a standalone Windows .exe
Includes CustomTkinter assets, data configurations, and execution modules.
"""

import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

block_cipher = None

# Collect all CustomTkinter theme assets
customtkinter_datas = collect_data_files('customtkinter')

# Datas: include default configurations and assets
datas = [
    ('config', 'config'),
] + customtkinter_datas

# Hidden imports
hidden_imports = [
    'customtkinter',
    'darkdetect',
    'PIL',
    'pandas',
    'numpy',
    'websockets',
    'aiohttp',
    'requests',
    'pydantic',
    'dotenv',
] + collect_submodules('data') + collect_submodules('algorithms') + collect_submodules('execution') + collect_submodules('risk') + collect_submodules('gui')

# Conditionally add MetaTrader5 if on Windows
if sys.platform == 'win32':
    hidden_imports.append('MetaTrader5')

a = Analysis(
    ['run.py'],
    pathex=['.'],
    binaries=[],
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'torch', 'torchvision', 'torchaudio', 'scipy', 'sympy', 
        'IPython', 'jupyter', 'jupyterlab', 'matplotlib', 'seaborn', 
        'bokeh', 'tkinter.test', 'unittest', 'pytest'
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='VetegaBot_Terminal',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,  # Set to True if terminal window is desired for debugging
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,
)
