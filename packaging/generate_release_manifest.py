#!/usr/bin/env python3
"""Generate website/api/release.local.json and SHA256SUMS.txt from collected meta-*.json files."""
from __future__ import annotations

import argparse
import datetime as _dt
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = ROOT / "version.json"
PLATFORM_KEYS = ("mac_arm64", "mac_x64", "win_x64", "linux_appimage", "linux_deb")


def load_version_meta() -> dict:
    if VERSION_FILE.is_file():
        return json.loads(VERSION_FILE.read_text(encoding="utf-8"))
    return {"version": "1.0.0-beta.1", "version_code": 10001, "channel": "beta"}


def parse_notes(raw: str) -> list[str]:
    if not raw or not raw.strip():
        return []
    parts: list[str] = []
    for chunk in raw.replace("\r\n", "\n").replace("\n", ";").split(";"):
        t = chunk.strip()
        if t:
            parts.append(t[:240])
    return parts[:12]


def generate_manifest(
    artifacts_dir: Path,
    base_url: str,
    out_dir: Path,
    notes_raw: str = "",
    meta: dict | None = None,
    released_at: str = "",
) -> dict:
    vm = meta or load_version_meta()
    version = str(vm.get("version") or "1.0.0-beta.1").strip()
    code = int(vm.get("version_code") or 10001)
    channel = str(vm.get("channel") or "beta").strip().lower() or "beta"
    rel_date = released_at.strip() or _dt.date.today().isoformat()
    base = base_url.strip().rstrip("/")

    downloads: dict[str, dict] = {
        k: {"url": "", "filename": "", "size_mb": 0, "sha256": ""}
        for k in PLATFORM_KEYS
    }
    sums: list[str] = []
    seen_files: set[str] = set()

    for meta_file in sorted(artifacts_dir.rglob("meta-*.json")):
        data = json.loads(meta_file.read_text(encoding="utf-8"))
        dl_map = data.get("downloads") if isinstance(data.get("downloads"), dict) else {}
        for key, item in dl_map.items():
            if key not in downloads or not isinstance(item, dict):
                continue
            fname = str(item.get("filename") or "").strip()
            sha = str(item.get("sha256") or "").strip().lower()
            size_mb = round(max(0.0, float(item.get("size_mb") or 0)), 1)
            if not fname:
                continue
            url = f"{base}/{fname}" if base else ""
            downloads[key] = {
                "url": url,
                "filename": fname,
                "size_mb": size_mb,
                "sha256": sha,
            }
            if sha and fname not in seen_files:
                seen_files.add(fname)
                sums.append(f"{sha}  {fname}")

    notes = parse_notes(notes_raw)
    if not notes:
        notes = [f"Обновление {version} (сборка #{code})."]

    manifest = {
        "version": version,
        "version_code": code,
        "channel": channel,
        "released_at": rel_date,
        "notes": notes,
        "downloads": downloads,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "release.local.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    sums_path = out_dir / "SHA256SUMS.txt"
    sums_path.write_text(("\n".join(sorted(sums)) + "\n") if sums else "", encoding="utf-8")

    print(f"Wrote {manifest_path} and {sums_path} ({len(sums)} checksums)")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate release.local.json and SHA256SUMS.txt")
    parser.add_argument("--artifacts-dir", required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--notes", default="")
    parser.add_argument("--released-at", default="")
    parser.add_argument("--out-dir", default=str(ROOT / "manifest"))
    args = parser.parse_args()
    generate_manifest(
        Path(args.artifacts_dir),
        args.base_url,
        Path(args.out_dir),
        notes_raw=args.notes,
        released_at=args.released_at,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
