# -*- mode: python ; coding: utf-8 -*-

import os
import sys

from PyInstaller.utils.hooks import collect_all

# conda 环境把 libffi / 压缩库等运行库放在 Library\bin，PyInstaller 不会自动收集
_conda_binaries = []
_conda_bin = os.path.join(sys.prefix, 'Library', 'bin')
for _name in (
    'ffi-8.dll', 'ffi-7.dll', 'ffi.dll',
    'libbz2.dll', 'libexpat.dll', 'liblzma.dll',
    'tcl86t.dll', 'tk86t.dll',
):
    _path = os.path.join(_conda_bin, _name)
    if os.path.exists(_path):
        _conda_binaries.append((_path, '.'))

liquid_datas, liquid_binaries, liquid_hidden = collect_all('liquid_glass')
rapid_datas, rapid_binaries, rapid_hidden = collect_all('rapidocr_onnxruntime')
onnx_datas, onnx_binaries, onnx_hidden = collect_all('onnxruntime')

a = Analysis(
    ['proto2.py'],
    pathex=[],
    binaries=_conda_binaries + liquid_binaries + rapid_binaries + onnx_binaries,
    datas=[
        ('assets/icon.ico', 'assets'),
        ('modules/welfare/assets', 'modules/welfare/assets'),
        ('modules/outer_road/assets', 'modules/outer_road/assets'),
    ] + liquid_datas + rapid_datas + onnx_datas,
    hiddenimports=liquid_hidden + rapid_hidden + onnx_hidden + [
        'PySide6.QtOpenGL',
        'PySide6.QtOpenGLWidgets',
        'PySide6.sip',
        'win32api',
        'win32clipboard',
        'win32con',
        'win32gui',
        'win32process',
        'winreg',
        'psutil',
        'pyautogui',
        'pywintypes',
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
    [],
    exclude_binaries=True,
    name='Aether',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['assets/icon.ico'],
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='Aether',
)
