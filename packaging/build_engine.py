#!/usr/bin/env python3
"""Build the Station Zhora Python engine via PyInstaller and copy it into desktop/engine/."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "packaging" / "zhora-engine.spec"
DIST_OUT = ROOT / "packaging" / "dist" / "zhora-engine"
BUILD_DIR = ROOT / "packaging" / "build"
TARGET_DIR = ROOT / "desktop" / "engine"


def ensure_standalone_binaries() -> None:
    """Cross-compile Go zhora-standalone binaries into provisioner/standalone/ when Go is installed."""
    go_mod = ROOT / "standalone" / "go.mod"
    if not go_mod.is_file():
        print("Standalone Go module not found — skipping standalone binaries.", flush=True)
        return
    go_bin = shutil.which("go")
    if not go_bin:
        candidates: list[Path] = []
        if os.name == "nt":
            pf = os.environ.get("ProgramFiles", "")
            if pf:
                candidates.append(Path(pf) / "Go" / "bin" / "go.exe")
            candidates.extend([
                Path(r"C:\Program Files\Go\bin\go.exe"),
                Path.home() / "go" / "bin" / "go.exe",
            ])
        else:
            candidates.extend([Path("/opt/homebrew/bin/go"), Path("/usr/local/bin/go")])
        for cand in candidates:
            if cand.is_file():
                go_bin = str(cand)
                break
    if not go_bin:
        print("Go toolchain not found — skipping standalone binaries.", flush=True)
        return

    out_dir = ROOT / "provisioner" / "standalone"
    out_dir.mkdir(parents=True, exist_ok=True)
    host_name = "zhora-standalone-host.exe" if os.name == "nt" else "zhora-standalone-host"

    src_files = list((ROOT / "standalone").rglob("*.go")) + [go_mod]
    newest_src = max((f.stat().st_mtime for f in src_files if f.is_file()), default=0.0)

    targets = [
        ("zhora-standalone-linux-arm64", {"CGO_ENABLED": "0", "GOOS": "linux", "GOARCH": "arm64"}),
        ("zhora-standalone-linux-armv7", {"CGO_ENABLED": "0", "GOOS": "linux", "GOARCH": "arm", "GOARM": "7"}),
        (host_name, {"CGO_ENABLED": "0"}),
    ]
    for name, extra_env in targets:
        dest = out_dir / name
        if dest.is_file() and dest.stat().st_mtime >= newest_src and dest.stat().st_size > 1_000_000:
            print(f"Standalone binary up to date: {dest.name}", flush=True)
            continue
        env = os.environ.copy()
        env.update(extra_env)
        print(f"Building standalone binary: {name}...", flush=True)
        subprocess.run(
            [
                go_bin,
                "build",
                "-trimpath",
                "-tags",
                "with_utls",
                "-ldflags=-s -w",
                "-o",
                str(dest),
                "./cmd/zhora-standalone",
            ],
            cwd=ROOT / "standalone",
            env=env,
            check=True,
        )
        print(f"Built {dest.name} ({dest.stat().st_size / (1024 * 1024):.1f} MB)", flush=True)


def ensure_windivert_binaries() -> None:
    """Download official signed WinDivert 2.2.2 (LGPLv3) x64 files into provisioner/equasar/windivert/ if missing."""
    dest_dir = ROOT / "provisioner" / "equasar" / "windivert"
    dll_path = dest_dir / "WinDivert.dll"
    sys_path = dest_dir / "WinDivert64.sys"
    lic_path = dest_dir / "LICENSE.txt"
    if dll_path.is_file() and sys_path.is_file() and lic_path.is_file():
        print("WinDivert binaries up to date.", flush=True)
        return
    if os.name != "nt":
        print("Skipping WinDivert download on non-Windows host.", flush=True)
        return

    import urllib.request
    import zipfile

    url = "https://github.com/basil00/WinDivert/releases/download/v2.2.2/WinDivert-2.2.2-A.zip"
    tmp_zip = ROOT / "packaging" / "_windivert_tmp.zip"
    try:
        print("Downloading WinDivert 2.2.2 (LGPLv3)...", flush=True)
        urllib.request.urlretrieve(url, tmp_zip)
        dest_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(tmp_zip, "r") as zf:
            names = zf.namelist()
            dll_member = next((n for n in names if n.endswith("/x64/WinDivert.dll")), "")
            sys_member = next((n for n in names if n.endswith("/x64/WinDivert64.sys")), "")
            lic_member = next((n for n in names if n.endswith("/LICENSE")), "")
            if not dll_member or not sys_member:
                raise RuntimeError("WinDivert archive missing x64/WinDivert.dll or x64/WinDivert64.sys")
            dll_bytes = zf.read(dll_member)
            sys_bytes = zf.read(sys_member)
            if dll_bytes[:2] != b"MZ" or sys_bytes[:2] != b"MZ":
                raise RuntimeError("WinDivert binaries failed MZ header check")
            dll_path.write_bytes(dll_bytes)
            sys_path.write_bytes(sys_bytes)
            header = (
                "WinDivert 2.2.2 (LGPLv3) - Unmodified binaries from official release\r\n"
                "Source: https://github.com/basil00/WinDivert\r\n"
                "Release: https://github.com/basil00/WinDivert/releases/tag/v2.2.2\r\n\r\n"
            )
            lic_body = zf.read(lic_member).decode("utf-8", errors="replace") if lic_member else ""
            lic_path.write_text(header + lic_body, encoding="utf-8")
        print(f"Bundled WinDivert 2.2.2 into {dest_dir}", flush=True)
    finally:
        if tmp_zip.exists():
            tmp_zip.unlink(missing_ok=True)


def main() -> int:
    ensure_standalone_binaries()
    ensure_windivert_binaries()
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--distpath",
        str(ROOT / "packaging" / "dist"),
        "--workpath",
        str(BUILD_DIR),
        str(SPEC),
    ]
    print("Running:", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=ROOT, check=True)

    if TARGET_DIR.exists():
        shutil.rmtree(TARGET_DIR)
    shutil.copytree(DIST_OUT, TARGET_DIR)
    print(f"Engine copied to {TARGET_DIR}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
