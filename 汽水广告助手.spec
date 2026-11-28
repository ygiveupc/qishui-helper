# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置。

可选：把 adb / hdc 打进 exe。设置环境变量 ADB_PATH / HDC_PATH 指向可执行文件，
未设置则跳过（程序运行时会自行查找系统 PATH 或 SDK 目录中的 adb）。
"""
import os

ROOT = os.path.dirname(os.path.abspath(SPEC))

binaries = []
for var in ("ADB_PATH", "HDC_PATH"):
    p = os.environ.get(var, "")
    if p and os.path.isfile(p):
        binaries.append((p, "."))

a = Analysis(
    [os.path.join(ROOT, "qishui_gui.py")],
    pathex=[ROOT],
    binaries=binaries,
    datas=[(os.path.join(ROOT, "app_icon.ico"), ".")],
    hiddenimports=[],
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
    name="汽水广告助手",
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
    icon=[os.path.join(ROOT, "app_icon.ico")],
)
