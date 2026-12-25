#!/usr/bin/env python3
"""Cross-platform LAN IP sync watchdog for Station Zhora."""
from __future__ import annotations

import subprocess
import sys
import threading

import zhora_config as ZC

SYNCED_IP_FILE = ZC.get_data_dir() / ".station_synced_ip"
STATION_CONFIGS = (
    "/data/opt/quasar-bridge/config.json",
    "/data/opt/quasar-bridge/runtime.env",
    "/bkupgrade/data/local/opt/soloist/etc/soloist.conf",
    "/data/local/opt/soloist/etc/soloist.conf",
)
_LAN_IP_RE = r"(?:192\.168|10\.[0-9]+|172\.(?:1[6-9]|2[0-9]|3[01]))\.[0-9]+\.[0-9]+"


def sync_station_ip(host_ip: str = "", force: bool = False) -> bool:
    """Update this computer's LAN IP in Station configs and restart bridge/soloist if changed."""
    cfg = ZC.load_config()
    station_ip = str(((cfg.get("station") or {}).get("ip")) or "").strip()
    if not station_ip:
        return False
    lan_ip = host_ip or ZC.detect_lan_ip(station_ip)
    if not lan_ip:
        return False

    prev = SYNCED_IP_FILE.read_text(encoding="utf-8").strip() if SYNCED_IP_FILE.exists() else ""
    if prev == lan_ip and not force:
        return True

    remote_script = f"""
set -e
NEW_IP="{lan_ip}"
CHANGED=0
for f in {' '.join(STATION_CONFIGS)}; do
  [ -f "$f" ] || continue
  if grep -qE '{_LAN_IP_RE}' "$f"; then
    OLD_TMP="$(cat "$f")"
    NEW_TMP="$(sed -E "s#(http://|socks5h://|localhost,){_LAN_IP_RE}#\\1$NEW_IP#g" "$f")"
    if [ "$OLD_TMP" != "$NEW_TMP" ]; then
      printf '%s\\n' "$NEW_TMP" > "$f"
      CHANGED=1
    fi
  fi
done
if [ "$CHANGED" = "1" ]; then
  /etc/init.d/S96quasar-bridge restart >/dev/null 2>&1 || true
  /etc/init.d/S97soloist restart >/dev/null 2>&1 || true
  echo "UPDATED"
else
  echo "UNCHANGED"
fi
"""
    cmd = ZC.build_ssh_cmd(remote_script, cfg=cfg, connect_timeout=4, use_control_master=False)
    try:
        out = subprocess.check_output(cmd, text=True, stderr=subprocess.STDOUT, timeout=20).strip()
    except (OSError, subprocess.SubprocessError) as e:
        print(f"[watchdog] station sync failed: {type(e).__name__}", flush=True)
        return False

    SYNCED_IP_FILE.write_text(lan_ip + "\n", encoding="utf-8")
    print(f"[watchdog] station IP synced to {lan_ip} ({out})", flush=True)
    return True


def run_loop(stop_event: threading.Event, interval_sec: int = 120):
    print(f"[watchdog] started (interval={interval_sec}s)", flush=True)
    while not stop_event.is_set():
        try:
            sync_station_ip()
        except Exception as e:
            print(f"[watchdog] error: {type(e).__name__}", flush=True)
        stop_event.wait(interval_sec)


def main() -> int:
    force = "--force" in sys.argv[1:]
    sync_station_ip(force=force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
