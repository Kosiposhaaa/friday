# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onedir build specification for Friday AI Assistant."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
ICO_PATH = ROOT / "release_models" / "friday.ico"

datas = [
    (str(ROOT / "friday" / "ui" / "static"), "friday/ui/static"),
    (str(ROOT / "friday" / "i18n"), "friday/i18n"),
    (str(ROOT / "browser_extension"), "browser_extension"),
    (str(ROOT / "spicetify_extension"), "spicetify_extension"),
    (str(ROOT / ".env.example"), "."),
]
binaries = []
hiddenimports = list(
    dict.fromkeys(
        collect_submodules("friday")
        + [
            "friday.main",
            "friday.config",
            "friday.core",
            "friday.tools",
            "friday.voice",
            "friday.ui",
            "edge_tts",
            "vosk",
            "sherpa_onnx",
            "onnxruntime",
            "pystray",
            "PIL",
            "httpx2",
            "socksio",
            "aiohttp_socks",
            "python_socks",
            "socks",
            "websockets",
            "sounddevice",
            "pedalboard",
            "pycaw",
            "comtypes",
        ]
    )
)

for pkg_name in (
    "vosk",
    "sherpa_onnx",
    "onnxruntime",
    "_sounddevice_data",
    "pedalboard",
    "certifi",
    "edge_tts",
    "aiohttp_socks",
    "python_socks",
    "openwakeword",
    "pytgcalls",
    "ntgcalls",
    "telethon",
    "google.genai",
    "cryptography",
    "pystray",
    "PIL",
    "rich",
):
    try:
        pkg_datas, pkg_bins, pkg_hidden = collect_all(pkg_name)
        datas.extend(pkg_datas)
        binaries.extend(pkg_bins)
        hiddenimports.extend(pkg_hidden)
    except Exception:
        pass

hiddenimports = sorted(set(hiddenimports))

a = Analysis(
    [str(ROOT / "launch_friday.pyw")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "ruff", "matplotlib", "tkinter.test"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Friday",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(ICO_PATH) if ICO_PATH.is_file() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Friday",
)
