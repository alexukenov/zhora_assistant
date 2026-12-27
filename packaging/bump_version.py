#!/usr/bin/env python3
"""Bump unified app version/version_code across version.json, desktop/package.json, and zhora_config.py."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = ROOT / "version.json"
PACKAGE_JSON = ROOT / "desktop" / "package.json"
CONFIG_PY = ROOT / "zhora_config.py"


def load_version_meta() -> dict:
    if VERSION_FILE.is_file():
        return json.loads(VERSION_FILE.read_text(encoding="utf-8"))
    return {"version": "1.0.0-beta.1", "version_code": 10001, "channel": "beta"}


def main() -> int:
    parser = argparse.ArgumentParser(description="Update Station Zhora version metadata")
    parser.add_argument("--version", dest="version", help="Semantic version string (e.g. 1.0.0-beta.2 or 1.0.0)")
    parser.add_argument("--code", dest="code", type=int, help="Explicit integer version_code")
    parser.add_argument("--bump-code", action="store_true", help="Increment version_code by 1")
    parser.add_argument("--channel", dest="channel", choices=("beta", "stable"), help="Release channel")
    args = parser.parse_args()

    meta = load_version_meta()
    version = str(args.version or meta.get("version") or "1.0.0-beta.1").strip()
    if not re.match(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$", version):
        raise SystemExit(f"Invalid version format: {version}")

    cur_code = int(meta.get("version_code") or 10001)
    if args.code is not None:
        code = int(args.code)
    elif args.bump_code:
        code = cur_code + 1
    else:
        code = cur_code
    if code <= 0:
        raise SystemExit(f"version_code must be > 0, got: {code}")

    channel = str(args.channel or meta.get("channel") or "beta").strip().lower()
    if channel not in ("beta", "stable"):
        channel = "beta"

    new_meta = {"version": version, "version_code": code, "channel": channel}
    VERSION_FILE.write_text(json.dumps(new_meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    pkg = json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))
    pkg["version"] = version
    zhora_meta = pkg.get("zhora") if isinstance(pkg.get("zhora"), dict) else {}
    zhora_meta["versionCode"] = code
    zhora_meta["channel"] = channel
    pkg["zhora"] = zhora_meta
    PACKAGE_JSON.write_text(json.dumps(pkg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    cfg_text = CONFIG_PY.read_text(encoding="utf-8")
    cfg_text = re.sub(
        r'^_DEFAULT_APP_VERSION\s*=\s*"[^"]*"',
        f'_DEFAULT_APP_VERSION = "{version}"',
        cfg_text,
        count=1,
        flags=re.MULTILINE,
    )
    cfg_text = re.sub(
        r"^_DEFAULT_APP_VERSION_CODE\s*=\s*\d+",
        f"_DEFAULT_APP_VERSION_CODE = {code}",
        cfg_text,
        count=1,
        flags=re.MULTILINE,
    )
    cfg_text = re.sub(
        r'^_DEFAULT_APP_CHANNEL\s*=\s*"[^"]*"',
        f'_DEFAULT_APP_CHANNEL = "{channel}"',
        cfg_text,
        count=1,
        flags=re.MULTILINE,
    )
    CONFIG_PY.write_text(cfg_text, encoding="utf-8")

    print(f"Updated version: {version}+{code} (channel={channel})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
