#!/usr/bin/env python3
"""Collect desktop installers with clean versioned ASCII names and compute size_mb/sha256 metadata."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = ROOT / "version.json"


def load_version_meta() -> dict:
    if VERSION_FILE.is_file():
        return json.loads(VERSION_FILE.read_text(encoding="utf-8"))
    return {"version": "1.0.0-beta.1", "version_code": 10001, "channel": "beta"}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def collect_artifacts(platform_id: str, dist_dir: Path, out_dir: Path, meta: dict | None = None) -> dict:
    vm = meta or load_version_meta()
    version = str(vm.get("version") or "1.0.0-beta.1").strip()
    code = int(vm.get("version_code") or 10001)

    if not dist_dir.is_dir():
        raise FileNotFoundError(f"dist directory not found: {dist_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)

    picked: list[tuple[str, Path, str]] = []
    if platform_id == "mac_arm64":
        dmgs = sorted(p for p in dist_dir.glob("*.dmg") if p.is_file())
        if dmgs:
            picked.append(("mac_arm64", dmgs[0], f"StationZhora-{version}-b{code}-arm64.dmg"))
    elif platform_id == "mac_x64":
        dmgs = sorted(p for p in dist_dir.glob("*.dmg") if p.is_file())
        if dmgs:
            picked.append(("mac_x64", dmgs[0], f"StationZhora-{version}-b{code}-x64.dmg"))
    elif platform_id == "win_x64":
        exes = sorted(
            p for p in dist_dir.glob("*.exe")
            if p.is_file() and not p.name.lower().startswith("uninstall")
        )
        setup_exes = [p for p in exes if "setup" in p.name.lower()]
        chosen = setup_exes[0] if setup_exes else (exes[0] if exes else None)
        if chosen is not None:
            picked.append(("win_x64", chosen, f"StationZhora-Setup-{version}-b{code}-x64.exe"))
    elif platform_id == "linux":
        appimages = sorted(p for p in dist_dir.glob("*.AppImage") if p.is_file())
        if appimages:
            picked.append(("linux_appimage", appimages[0], f"StationZhora-{version}-b{code}-x64.AppImage"))
        debs = sorted(p for p in dist_dir.glob("*.deb") if p.is_file())
        if debs:
            picked.append(("linux_deb", debs[0], f"StationZhora-{version}-b{code}-amd64.deb"))
    else:
        raise ValueError(f"Unsupported platform: {platform_id}")

    if not picked:
        raise FileNotFoundError(f"No installer artifacts found for {platform_id} in {dist_dir}")

    downloads: dict[str, dict] = {}
    for key, src, dst_name in picked:
        dst = out_dir / dst_name
        shutil.copy2(src, dst)
        size_bytes = dst.stat().st_size
        downloads[key] = {
            "filename": dst_name,
            "size_bytes": size_bytes,
            "size_mb": round(size_bytes / (1024 * 1024), 1),
            "sha256": sha256_file(dst),
        }
        print(f"Collected {key}: {dst_name} ({downloads[key]['size_mb']} MB, sha256={downloads[key]['sha256']})")

    meta_out = {
        "platform": platform_id,
        "version": version,
        "version_code": code,
        "channel": str(vm.get("channel") or "beta").strip().lower(),
        "downloads": downloads,
    }
    meta_path = out_dir / f"meta-{platform_id}.json"
    meta_path.write_text(json.dumps(meta_out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return meta_out


def main() -> int:
    parser = argparse.ArgumentParser(description="Collect and hash desktop release artifacts")
    parser.add_argument("--platform", required=True, choices=("mac_arm64", "mac_x64", "win_x64", "linux"))
    parser.add_argument("--dist-dir", default=str(ROOT / "desktop" / "dist"))
    parser.add_argument("--out-dir", default=str(ROOT / "release-out"))
    args = parser.parse_args()
    collect_artifacts(args.platform, Path(args.dist_dir), Path(args.out_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
