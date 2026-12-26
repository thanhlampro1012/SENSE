# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec file for SENSE v5.1.0 (Windows End-User Edition — hỗ trợ cả bản Lite & Full AI)."""

import importlib.util
from pathlib import Path

try:
    from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_dynamic_libs
except Exception:
    collect_all = None
    collect_data_files = None
    collect_dynamic_libs = None

ROOT = Path(SPECPATH).resolve().parent
SRC = ROOT / "src"

block_cipher = None

extra_binaries = []
extra_datas = [
    (str(SRC / "sense" / "data" / "default_profile.json"), "sense/data"),
    (str(SRC / "sense" / "data" / "sense.ico"), "sense/data"),
]
extra_hiddenimports = [
    "sense.target_snap",
    "sense.system_tray",
    "sense.device_manager",
    "sense.model_manager",
    "sense.model_manager_ui",
    "sense.onboarding",
    "sense.switch_scanner",
    "sense.voice_eval",
    "sense.steering_benchmark",
    "sense.telemetry_replay",
    "sense.runtime_engine",
    "sense.app_profiles",
    "sense.wellness_log",
]


def _collect_optional_package(pkg_name: str, *, full: bool = True) -> None:
    """Thu thập an toàn binary/data cho các gói AI tùy chọn nếu đã cài (không lỗi trên bản Lite)."""
    try:
        if importlib.util.find_spec(pkg_name) is None:
            return
        if full and collect_all is not None:
            datas, binaries, hidden = collect_all(pkg_name)
            extra_datas.extend(datas)
            extra_binaries.extend(binaries)
            extra_hiddenimports.extend(hidden)
        else:
            if collect_dynamic_libs is not None:
                extra_binaries.extend(collect_dynamic_libs(pkg_name))
            if collect_data_files is not None:
                extra_datas.extend(collect_data_files(pkg_name))
            extra_hiddenimports.append(pkg_name)
    except Exception:
        pass


for _opt_pkg in (
    "mediapipe",
    "vosk",
    "sounddevice",
    "_sounddevice_data",
    "faster_whisper",
    "ctranslate2",
    "onnxruntime",
):
    _collect_optional_package(_opt_pkg, full=True)

a = Analysis(
    [str(SRC / "sense" / "__main__.py")],
    pathex=[str(SRC)],
    binaries=extra_binaries,
    datas=extra_datas,
    hiddenimports=sorted(set(extra_hiddenimports)),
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
    upx=False,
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
    upx=False,
    upx_exclude=[],
    name="SENSE",
)
