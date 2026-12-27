# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for Station Zhora Python engine (onedir)."""
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files

ROOT = Path(SPECPATH).resolve().parent

datas = [
    (str(ROOT / "version.json"), "."),
    (str(ROOT / "gemini-proxy.py"), "."),
    (str(ROOT / "lan-vpn-proxy.py"), "."),
    (str(ROOT / "quasar-bridge-config.example.json"), "."),
    (str(ROOT / "provisioner" / "equasar"), "provisioner/equasar"),
    (str(ROOT / "provisioner" / "scripts"), "provisioner/scripts"),
    (str(ROOT / "provisioner" / "soloist"), "provisioner/soloist"),
    (str(ROOT / "provisioner" / "wakeword"), "provisioner/wakeword"),
] + collect_data_files("tzdata") + collect_data_files("certifi")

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
