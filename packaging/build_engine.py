#!/usr/bin/env python3
"""Build the Station Zhora Python engine via PyInstaller and copy it into desktop/engine/."""
from __future__ import annotations

import json
import os
import re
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
        go_cmd = [
            go_bin,
            "build",
            "-trimpath",
            "-tags",
            "with_utls",
        ]
        # Avoid stripping debug/symbol tables on the Windows host binary to reduce AV false positives.
        if name != "zhora-standalone-host.exe":
            go_cmd.append("-ldflags=-s -w")
        go_cmd.extend(["-o", str(dest), "./cmd/zhora-standalone"])
        subprocess.run(
            go_cmd,
            cwd=ROOT / "standalone",
            env=env,
            check=True,
        )
        print(f"Built {dest.name} ({dest.stat().st_size / (1024 * 1024):.1f} MB)", flush=True)


def write_windows_version_file(out_path: Path, version_json: Path | None = None) -> Path:
    """Generate a PyInstaller VSVersionInfo file for zhora-engine.exe on Windows."""
    meta_path = version_json or (ROOT / "version.json")
    meta: dict = {}
    if meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    ver_str = str(meta.get("version") or "1.0.0").strip().lstrip("v")
    code = int(meta.get("version_code") or 10001)
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)", ver_str)
    major, minor, patch = (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else (1, 0, 0)
    build_num = max(0, code) & 0xFFFF
    ver_tuple = (major, minor, patch, build_num)
    dotted_ver = f"{major}.{minor}.{patch}.{build_num}"

    content = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={ver_tuple},
    prodvers={ver_tuple},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(
        '040904B0',
        [
          StringStruct('CompanyName', 'Station Zhora Community'),
          StringStruct('FileDescription', 'Station Zhora Local Engine'),
          StringStruct('FileVersion', '{dotted_ver}'),
          StringStruct('InternalName', 'zhora-engine'),
          StringStruct('LegalCopyright', 'MIT License - Station Zhora Community'),
          StringStruct('OriginalFilename', 'zhora-engine.exe'),
          StringStruct('ProductName', 'Станция Жора'),
          StringStruct('ProductVersion', '{ver_str}')
        ]
      )
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(content, encoding="utf-8")
    return out


def main() -> int:
    ensure_standalone_binaries()
    if os.name == "nt":
        ver_file = write_windows_version_file(BUILD_DIR / "zhora-engine-version.txt")
        print(f"Generated Windows version info: {ver_file}", flush=True)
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
