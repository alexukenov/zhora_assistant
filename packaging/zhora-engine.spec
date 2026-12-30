# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for Station Zhora Python engine (onedir)."""
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files

ROOT = Path(SPECPATH).resolve().parent

equasar_dir = ROOT / "provisioner" / "equasar"
equasar_datas = []
for _p in sorted(equasar_dir.rglob("*")):
    if not _p.is_file():
        continue
    _rel = _p.relative_to(equasar_dir)
    if any(part in ("windivert", "__pycache__") for part in _rel.parts):
        continue
    equasar_datas.append((str(_p), str(Path("provisioner/equasar") / _rel.parent)))

datas = [
    (str(ROOT / "version.json"), "."),
    (str(ROOT / "gemini-proxy.py"), "."),
    (str(ROOT / "lan-vpn-proxy.py"), "."),
    (str(ROOT / "quasar-bridge-config.example.json"), "."),
    (str(ROOT / "provisioner" / "scripts"), "provisioner/scripts"),
    (str(ROOT / "provisioner" / "soloist"), "provisioner/soloist"),
    (str(ROOT / "provisioner" / "wakeword"), "provisioner/wakeword"),
] + equasar_datas + collect_data_files("tzdata") + collect_data_files("certifi")

standalone_dir = ROOT / "provisioner" / "standalone"
if standalone_dir.is_dir() and any(standalone_dir.iterdir()):
    datas.append((str(standalone_dir), "provisioner/standalone"))

binaries = []

hiddenimports = [
    "tzdata",
    "certifi",
    "icalendar",
    "recurring_ical_events",
    "ddgs",
    "edge_tts",
    "telethon",
    "zhora_config",
    "zhora_app_vpn",
    "zhora_diagnostics",
    "zhora_discovery",
    "zhora_platform",
    "provisioner",
    "provisioner.zhora_adb",
    "provisioner.zhora_provisioner",
    "provisioner.router_dns",
    "lzma",
    "zlib",
    "tarfile",
    "jarvis_tools",
    "jarvis_calendar",
    "calendar_watcher",
    "jarvis_gitlab",
    "morning_digest",
    "tg_voice_bot",
    "tg_reader",
    "jarvis_music",
    "jarvis_music_jobs",
    "jarvis_spotify_mix",
    "jarvis_journal",
    "jarvis_outcomes",
    "jarvis_deadline",
    "station_watchdog",
]

a = Analysis(
    [str(ROOT / "zhora_daemon.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "scipy", "pandas", "pywhispercpp", "av"],
    noarchive=False,
)

pyz = PYZ(a.pure)

win_version_file = ROOT / "packaging" / "build" / "zhora-engine-version.txt"
exe_kwargs = {}
if sys.platform == "win32" and win_version_file.is_file():
    exe_kwargs["version"] = str(win_version_file)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="zhora-engine",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    **exe_kwargs,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="zhora-engine",
)
