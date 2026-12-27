#!/usr/bin/env python3
"""Pull-collector: fetches sanitized diagnostic reports from zhora.pro/api/export
and pushes them to Loki with structured labels for Grafana dashboards.

Resilient to VPN server switches and changing client IP addresses because it pulls
strictly over outbound HTTPS using a bearer token and persists its cursor locally.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

_LABEL_SAFE_RE = re.compile(r"[^a-zA-Z0-9_.\-]")


def _clean_label(value: Any, fallback: str = "unknown") -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return fallback
    cleaned = _LABEL_SAFE_RE.sub("_", raw)[:48].strip("_")
    return cleaned or fallback


def load_cursor(state_file: Path) -> int:
    try:
        if state_file.is_file():
            data = json.loads(state_file.read_text(encoding="utf-8"))
            return max(0, int(data.get("last_id") or 0))
    except Exception:
        pass
    return 0


def save_cursor(state_file: Path, last_id: int) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_file.with_suffix(".tmp")
    tmp.write_text(json.dumps({"last_id": int(last_id)}), encoding="utf-8")
    os.replace(tmp, state_file)


def build_loki_streams(reports: list[dict[str, Any]]) -> dict[str, Any]:
    """Convert exported report records into Loki /loki/api/v1/push JSON format."""
    streams: list[dict[str, Any]] = []
    for item in reports:
        payload = item.get("payload") if isinstance(item.get("payload"), dict) else item
        ts_sec = item.get("created_at")
        if not isinstance(ts_sec, (int, float)) or ts_sec <= 0:
            ts_sec = time.time()
        ts_ns = str(int(ts_sec * 1_000_000_000))

        labels = {
            "app": "station-zhora",
            "trigger": _clean_label(item.get("trigger") or payload.get("trigger"), "manual"),
            "os": _clean_label(item.get("os") or (payload.get("app") or {}).get("os"), "unknown"),
            "speaker_platform": _clean_label(
                item.get("speaker_platform") or (payload.get("speaker") or {}).get("platform"),
                "unknown",
            ),
            "router_brand": _clean_label(
                item.get("router_brand") or (payload.get("network") or {}).get("router_brand"),
                "unknown",
            ),
            "provision_state": _clean_label(
                item.get("provision_state") or (payload.get("provisioning") or {}).get("state"),
                "idle",
            ),
            "failed_step": _clean_label(
                item.get("failed_step") or (payload.get("provisioning") or {}).get("failed_step"),
                "none",
            ),
            "tls_rejected": "true" if (
                item.get("tls_rejected")
                or (payload.get("stand") or {}).get("tls_cert_rejected")
            ) else "false",
        }
        speaker_obj = payload.get("speaker") if isinstance(payload.get("speaker"), dict) else {}
        fw_timeline = speaker_obj.get("firmware_timeline") if isinstance(speaker_obj.get("firmware_timeline"), dict) else {}
        structured_meta = {
            "report_id": str(item.get("report_id") or payload.get("report_id") or "ZH-LOCAL"),
            "firmware": str(
                item.get("firmware")
                or speaker_obj.get("firmware_before")
                or ""
            ),
            "post_reset_firmware": str(
                speaker_obj.get("post_reset_firmware")
                or fw_timeline.get("post_reset_firmware")
                or ""
            ),
            "ota_target": str(
                speaker_obj.get("target_ota_version")
                or fw_timeline.get("served_ota_version")
                or fw_timeline.get("upstream_ota_version")
                or ""
            ),
            "has_conversations": "true" if (
                payload.get("includes_conversations") or payload.get("conversations")
            ) else "false",
            "app_version": str(item.get("app_version") or (payload.get("app") or {}).get("version") or ""),
        }
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        streams.append({
            "stream": labels,
            "values": [[ts_ns, line, structured_meta]],
        })
    return {"streams": streams}


def push_to_loki(loki_push_url: str, reports: list[dict[str, Any]], timeout: float = 10.0) -> None:
    if not reports:
        return
    body = json.dumps(build_loki_streams(reports), ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        loki_push_url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"Loki push HTTP {resp.status}")


def fetch_batch(export_url: str, token: str, since_id: int, limit: int = 100, timeout: float = 15.0) -> tuple[list[dict[str, Any]], int]:
    sep = "&" if "?" in export_url else "?"
    url = f"{export_url}{sep}since_id={int(since_id)}&limit={int(limit)}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "zhora-grafana-collector/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    if not isinstance(data, dict) or not data.get("ok"):
        raise RuntimeError(f"Unexpected export response: {data!r}")
    reports = data.get("reports") or []
    last_id = int(data.get("last_id") or since_id)
    return reports, last_id


def run_poll_loop() -> int:
    export_url = os.environ.get("ZHORA_EXPORT_URL", "https://zhora.pro/api/export").strip()
    token = os.environ.get("ZHORA_EXPORT_TOKEN", "").strip()
    loki_push_url = os.environ.get("LOKI_PUSH_URL", "http://loki:3100/loki/api/v1/push").strip()
    interval = max(5.0, float(os.environ.get("POLL_INTERVAL_SEC", "30") or "30"))
    state_file = Path(os.environ.get("STATE_FILE", "/state/cursor.json"))

    if not token:
        print("[collector] ZHORA_EXPORT_TOKEN is empty — waiting until configured in .env", flush=True)
        while True:
            time.sleep(60)

    print(f"[collector] polling {export_url} -> {loki_push_url} every {int(interval)}s", flush=True)
    while True:
        since_id = load_cursor(state_file)
        try:
            reports, last_id = fetch_batch(export_url, token, since_id=since_id)
            if reports:
                push_to_loki(loki_push_url, reports)
                save_cursor(state_file, last_id)
                print(f"[collector] pushed {len(reports)} report(s), cursor={last_id}", flush=True)
            elif last_id > since_id:
                save_cursor(state_file, last_id)
        except urllib.error.HTTPError as exc:
            print(f"[collector] HTTP {exc.code} from upstream/Loki", flush=True)
        except Exception as exc:
            print(f"[collector] poll error: {type(exc).__name__}: {exc}", flush=True)
        time.sleep(interval)


def main() -> int:
    parser = argparse.ArgumentParser(description="Station Zhora diagnostic report collector for Loki")
    parser.add_argument("--import-file", default="", help="Import a single local JSON report file into Loki and exit")
    parser.add_argument("--loki-url", default="", help="Override Loki push URL for --import-file")
    args = parser.parse_args()

    if args.import_file:
        loki_url = args.loki_url or os.environ.get("LOKI_PUSH_URL", "http://127.0.0.1:3100/loki/api/v1/push")
        raw = json.loads(Path(args.import_file).read_text(encoding="utf-8"))
        items = raw if isinstance(raw, list) else [raw]
        push_to_loki(loki_url, items)
        print(f"[collector] imported {len(items)} report(s) into {loki_url}")
        return 0

    return run_poll_loop()


if __name__ == "__main__":
    raise SystemExit(main())
