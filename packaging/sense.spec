# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec file for SENSE v5.1.0 (Windows End-User Edition)."""

from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / "src"

block_cipher = None

a = Analysis(
    [str(SRC / "sense" / "__main__.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=[
        (str(SRC / "sense" / "data" / "default_profile.json"), "sense/data"),
        (str(SRC / "sense" / "data" / "sense.ico"), "sense/data"),
    ],
    hiddenimports=[
        "sense.target_snap",
        "sense.system_tray",
        "sense.device_manager",
        "sense.model_manager",
        "sense.onboarding",
        "sense.switch_scanner",
        "sense.voice_eval",
        "sense.steering_benchmark",
        "sense.telemetry_replay",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SENSE",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    icon=str(SRC / "sense" / "data" / "sense.ico"),
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="SENSE",
)
