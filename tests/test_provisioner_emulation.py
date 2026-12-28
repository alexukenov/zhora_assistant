#!/usr/bin/env python3
"""Virtual emulation laboratory for all supported speakers and routers.

Runs end-to-end provisioning, rollback, equasar sync/OTA checks, and real
HTTP router DNS driver tests locally without Docker, VMs, or internet access.
"""
from __future__ import annotations

import gzip
import hashlib
import http.cookies
import http.server
import io
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from provisioner import router_dns as RD
from provisioner import zhora_adb as ZADB
from provisioner import zhora_provisioner as ZP
from provisioner.equasar import equasar_server as EQ


# ---------------------------------------------------------------------------
# Speaker profiles mirroring real Yandex Station hardware / OS layouts
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SpeakerProfile:
    platform: str
    label: str
    arch: str
    os_type: str  # "buildroot" | "android"
    version: str
    rootfs_ro_default: bool
    separate_data: bool  # True on Midi / Station 3 (no /bkupgrade/data)
    marker_style: str  # "dir" | "underscore"
    wakeword_supported: bool
    has_gzip: bool
    data_quota_kb: int
    junk_update_kb: int = 0
    expected_qb_arch: str = "arm64"


SPEAKER_PROFILES: tuple[SpeakerProfile, ...] = (
    SpeakerProfile(
        platform="yandexmini_2",
        label="Станция Мини 2",
        arch="aarch64",
        os_type="buildroot",
        version="2.0.320.1234",
        rootfs_ro_default=True,
        separate_data=False,
        marker_style="dir",
        wakeword_supported=True,
        has_gzip=True,
        data_quota_kb=100 * 1024,
        expected_qb_arch="arm64",
    ),
    SpeakerProfile(
        platform="yandexmicro",
        label="Станция Лайт 1",
        arch="aarch64",
        os_type="buildroot",
        version="1.300.3.1234",
        rootfs_ro_default=True,
        separate_data=False,
        marker_style="dir",
        wakeword_supported=False,
        has_gzip=True,
        data_quota_kb=25 * 1024,
        junk_update_kb=12 * 1024,
        expected_qb_arch="arm64",
    ),
    SpeakerProfile(
        platform="yandexmini",
        label="Станция Мини 1",
        arch="aarch64",
        os_type="buildroot",
        version="1.150.2.1000",
        rootfs_ro_default=False,  # natively RW rootfs!
        separate_data=False,
        marker_style="dir",
        wakeword_supported=False,
        has_gzip=False,  # BusyBox without gzip!
        data_quota_kb=80 * 1024,
        expected_qb_arch="arm64",
    ),
    SpeakerProfile(
        platform="yandexmidi",
        label="Станция 2",
        arch="aarch64",
        os_type="buildroot",
        version="3.10.1.500",
        rootfs_ro_default=True,
        separate_data=True,  # separate /data, no /bkupgrade/data!
        marker_style="underscore",
        wakeword_supported=True,
        has_gzip=True,
        data_quota_kb=256 * 1024,
        expected_qb_arch="arm64",
    ),
    SpeakerProfile(
        platform="cucumber",
        label="Станция Миди",
        arch="aarch64",
        os_type="buildroot",
        version="0.369.1.46.4778262955.20261013.160",
        rootfs_ro_default=True,
        separate_data=True,
        marker_style="dir",
        wakeword_supported=False,
        has_gzip=True,
        data_quota_kb=256 * 1024,
        expected_qb_arch="arm64",
    ),
    SpeakerProfile(
        platform="yandexstation_2",
        label="Станция 2",
        arch="aarch64",
        os_type="buildroot",
        version="2.80.1.900",
        rootfs_ro_default=True,
        separate_data=False,
        marker_style="dir",
        wakeword_supported=False,
        has_gzip=True,
        data_quota_kb=120 * 1024,
        expected_qb_arch="arm64",
    ),
    SpeakerProfile(
        platform="orion",
        label="Станция 3",
        arch="aarch64",
        os_type="buildroot",
        version="4.1.0.100",
        rootfs_ro_default=True,
        separate_data=True,
        marker_style="dir",
        wakeword_supported=False,
        has_gzip=True,
        data_quota_kb=256 * 1024,
        expected_qb_arch="arm64",
    ),
    SpeakerProfile(
        platform="mango",
        label="Станция Стрит",
        arch="armv7l",
        os_type="buildroot",
        version="3.5.0.200",
        rootfs_ro_default=True,
        separate_data=False,
        marker_style="dir",
        wakeword_supported=False,
        has_gzip=True,
        data_quota_kb=100 * 1024,
        expected_qb_arch="armv7",
    ),
    SpeakerProfile(
        platform="yandexmax",
        label="Станция Макс (Android)",
        arch="aarch64",
        os_type="android",
        version="9.0.10.200",
        rootfs_ro_default=True,
        separate_data=True,
        marker_style="dir",
        wakeword_supported=False,
        has_gzip=True,
        data_quota_kb=512 * 1024,
    ),
)

_SAMPLE_LAUNCH_JSON = """{
  "tasks": [
    {
      "name": "mediad",
      "args": ["--mediad"]
    },
    {
      "name": "platformd",
      "args": ["--platformd"]
    },
    {
      "name": "updatesd",
      "args": ["--updatesd"]
    }
  ]
}
"""

_SAMPLE_QUASAR_CFG = json.dumps(
    {
        "common": {
            "deviceType": "yandex",
            "onlineSpotterValidationDisabledTypes": [],
        }
    },
    indent=2,
) + "\n"

_SAMPLE_SPOTTER_JSON = json.dumps(
    {
        "activation": {
            "alisa": {"version": "1.0.0"}
        },
        "command": {
            "pause": {"version": "1.0.0"}
        },
    },
    indent=2,
) + "\n"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_fake_qb_tarball(version: str = "1.2.3-emu") -> tuple[bytes, str]:
    """Build a realistic quasar-bridge release tar.gz containing install.sh & control.sh."""
    buf = io.BytesIO()
    install_sh = """#!/bin/sh
set -u
SRC=$(cd "$(dirname "$0")" && pwd)
DEST=/data/opt/quasar-bridge/app
mkdir -p "$DEST/bin"
cp -f "$SRC/VERSION" "$DEST/VERSION"
cp -f "$SRC/bin/quasar-bridge" "$DEST/bin/quasar-bridge"
cp -f "$SRC/control.sh" "$DEST/control.sh"
chmod 755 "$DEST/bin/quasar-bridge" "$DEST/control.sh"
echo "quasar-bridge installed"
exit 0
""".encode("utf-8")

    control_sh = """#!/bin/sh
set -u
STATE=/data/opt/quasar-bridge/qb_state
case "${1:-}" in
  start|restart)
    echo running > "$STATE"
    echo "qb started"
    exit 0
    ;;
  stop)
    echo stopped > "$STATE"
    echo "qb stopped"
    exit 0
    ;;
  status)
    [ -f "$STATE" ] && [ "$(cat "$STATE")" = "running" ] && { echo "qb running"; exit 0; }
    echo "qb stopped"
    exit 1
    ;;
  apply)
    echo applied > /data/opt/quasar-bridge/qb_applied
    echo "qb applied"
    exit 0
    ;;
  rollback)
    rm -f /data/opt/quasar-bridge/qb_applied
    echo "qb rolled back"
    exit 0
    ;;
esac
exit 0
""".encode("utf-8")

    qb_bin = b"#!/bin/sh\necho quasar-bridge 1.2.3-emu\nexit 0\n"
    files = {
        "quasar-bridge/VERSION": (version + "\n").encode("utf-8"),
        "quasar-bridge/install.sh": install_sh,
        "quasar-bridge/control.sh": control_sh,
        "quasar-bridge/bin/quasar-bridge": qb_bin,
    }
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for arcname, content in files.items():
            ti = tarfile.TarInfo(name=arcname)
            ti.size = len(content)
            ti.mode = 0o755 if arcname.endswith(".sh") or "/bin/" in arcname else 0o644
            tf.addfile(ti, io.BytesIO(content))
    tar_bytes = buf.getvalue()
    return tar_bytes, _sha256(tar_bytes)


def _make_soloist_kit_dir(base_dir: Path) -> Path:
    """Build a realistic Soloist kit reusing real device scripts."""
    kit = base_dir / "soloist-kit"
    for sub in ("bin", "lib", "modules", "etc"):
        (kit / sub).mkdir(parents=True, exist_ok=True)
    device_src = ROOT / "provisioner" / "soloist" / "device"
    for fname in ("install.sh", "lib.sh", "S97soloist"):
        shutil.copy2(device_src / fname, kit / fname)
    # Realistic soloist-svc.sh that creates fake /proc/<pid>/cmdline for S97soloist
    svc = """#!/bin/sh
O=$(cd "$(dirname "$0")" && pwd)
. "$O/lib.sh"
setup_env
mkdir -p "$RUN"
MYPID=$$
mkdir -p "/proc/$MYPID"
printf 'sh %s/soloist-svc.sh\\0' "$O" > "/proc/$MYPID/cmdline"
echo "S running" > "/proc/$MYPID/stat"
echo "soloist-svc started" >> "$RUN/svc.log"
echo "soloist pid=$MYPID" >> "$RUN/svc.log"
echo "$MYPID" > "$O/data/soloist.pid" 2>/dev/null || { mkdir -p "$O/data"; echo "$MYPID" > "$O/data/soloist.pid"; }
echo "running" > "$RUN/soloist.running"
trap 'rm -rf "/proc/$MYPID" "$RUN/soloist.running"; exit 0' TERM INT
while [ -f "$RUN/soloist.running" ]; do
    sleep 1
done
rm -rf "/proc/$MYPID"
exit 0
"""
    (kit / "soloist-svc.sh").write_text(svc, encoding="utf-8")
    os.chmod(kit / "soloist-svc.sh", 0o755)

    loader = "#!/bin/sh\nif [ \"${1:-}\" = \"--library-path\" ]; then shift 2; fi\nexec \"$@\"\n"
    (kit / "lib" / "ld-linux-armhf.so.3").write_text(loader, encoding="utf-8")
    os.chmod(kit / "lib" / "ld-linux-armhf.so.3", 0o755)

    soloist_bin = """#!/bin/sh
case "${1:-}" in
  --version) echo "soloist 0.9.0-emu"; exit 0 ;;
  ctl)
    shift
    if [ -f /tmp/soloist-run/logged_in ]; then
      echo '{"status":"paused","is_active":false}'
      exit 0
    fi
    echo "error: not logged in" >&2
    exit 1
    ;;
esac
echo "soloist emu"
exit 0
"""
    (kit / "bin" / "soloist").write_text(soloist_bin, encoding="utf-8")
    os.chmod(kit / "bin" / "soloist", 0o755)

    pulse_bin = "#!/bin/sh\necho 'pulseaudio 17.0-emu'\nexit 0\n"
    (kit / "bin" / "pulseaudio").write_text(pulse_bin, encoding="utf-8")
    os.chmod(kit / "bin" / "pulseaudio", 0o755)

    # Real SHA-256 manifest
    lines = []
    for p in sorted(kit.rglob("*")):
        if p.is_file() and p.name != "MANIFEST.sha256":
            rel = p.relative_to(kit).as_posix()
            lines.append(f"{_sha256(p.read_bytes())}  {rel}")
    (kit / "MANIFEST.sha256").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return kit


# ---------------------------------------------------------------------------
# Virtual station rootfs sandbox
# ---------------------------------------------------------------------------

_DEV_PREFIXES = (
    "/system",
    "/data",
    "/bkupgrade",
    "/etc/init.d",
    "/etc/quasar_version",
    "/root",
    "/tmp",
    "/proc",
    "/usr/bin/aplay",
)


class VirtualStationHost:
    """Sandboxed Yandex Station filesystem + shell runner for a SpeakerProfile."""

    def __init__(self, profile: SpeakerProfile, base_dir: Path, *, uid: int = 0):
        self.profile = profile
        self.uid = uid
        self.base_dir = base_dir
        self.root = base_dir / "rootfs"
        self.bin_dir = base_dir / "sandbox_bin"
        self.state_file = base_dir / "state.json"
        self.script_tmp = base_dir / "adapted_scripts"
        self.root.mkdir(parents=True, exist_ok=True)
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self.script_tmp.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.ro_dirs: list[Path] = []
        self.commands_log: list[str] = []
        self.reboot_count = 0
        self.ssh_port_open = False
        self.ssh_mode = ""  # "-s" or "-B"
        self.state = {
            "root_ro": profile.rootfs_ro_default,
            "immutable": [],
            "dropbear_running": False,
            "dropbear_mode": "",
            "soloist_running": False,
            "qb_running": False,
            "updatesd_running": profile.os_type == "buildroot",
        }
        self._build_fs()
        self._build_bin()
        self._save_state()
        self._apply_ro_perms(self.state["root_ro"])

    def _save_state(self) -> None:
        self.state_file.write_text(json.dumps(self.state), encoding="utf-8")
        self._write_proc_mounts()

    def _load_state(self) -> None:
        if self.state_file.is_file():
            try:
                self.state = json.loads(self.state_file.read_text(encoding="utf-8"))
            except Exception:
                pass

    def _write_proc_mounts(self) -> None:
        proc_dir = self.root / "proc"
        proc_dir.mkdir(parents=True, exist_ok=True)
        opts = "ro,relatime" if self.state["root_ro"] else "rw,relatime"
        fstype = "ext4" if self.profile.separate_data else "ubifs"
        mounts = [
            f"/dev/root / {fstype} {opts} 0 0",
            "/dev/data /data ext4 rw,relatime 0 0",
            "tmpfs /tmp tmpfs rw 0 0",
        ]
        (proc_dir / "mounts").write_text("\n".join(mounts) + "\n", encoding="utf-8")

    def _build_fs(self) -> None:
        r = self.root
        for d in ("tmp", "proc", "usr/bin", "bkupgrade"):
            (r / d).mkdir(parents=True, exist_ok=True)

        # /data vs /bkupgrade/data layout
        if self.profile.separate_data:
            (r / "data").mkdir(parents=True, exist_ok=True)
        else:
            (r / "bkupgrade" / "data").mkdir(parents=True, exist_ok=True)
            data_link = r / "data"
            if not data_link.exists() and not data_link.is_symlink():
                data_link.symlink_to(r / "bkupgrade" / "data")

        if self.profile.junk_update_kb > 0:
            (r / "bkupgrade" / "update.zip").write_bytes(b"U" * (self.profile.junk_update_kb * 1024))

        # aplay stub (required by soloist install.sh)
        aplay = r / "usr" / "bin" / "aplay"
        aplay.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        os.chmod(aplay, 0o755)

        if self.profile.os_type == "android":
            sys_dir = r / "system"
            sys_dir.mkdir(parents=True, exist_ok=True)
            (sys_dir / "build.prop").write_text(
                f"ro.build.version.release=9\nro.product.device={self.profile.platform}\n",
                encoding="utf-8",
            )
            self.ro_dirs = [sys_dir]
            return

        # Buildroot layout
        q = r / "system" / "vendor" / "quasar"
        initd = r / "etc" / "init.d"
        root_home = r / "root"
        for d in (q, initd, root_home, r / "data" / "quasar" / "data"):
            d.mkdir(parents=True, exist_ok=True)
        self.ro_dirs = [r / "system", q, initd, root_home]

        (q / "launch.json").write_text(_SAMPLE_LAUNCH_JSON, encoding="utf-8")
        (q / "ota_script.pub").write_text("-----BEGIN RSA PUBLIC KEY-----\nORIG\n-----END RSA PUBLIC KEY-----\n", encoding="utf-8")
        ota_sh = q / "device_ota_update.sh"
        ota_sh.write_text("#!/bin/sh\necho stock ota\n", encoding="utf-8")
        os.chmod(ota_sh, 0o755)
        (q / "version").write_text(self.profile.version + "\n", encoding="utf-8")
        (q / "quasar.cfg").write_text(_SAMPLE_QUASAR_CFG, encoding="utf-8")
        (r / "data" / "quasar" / "data" / "spotter.json").write_text(_SAMPLE_SPOTTER_JSON, encoding="utf-8")

        act_sh = q / "activate_adb.sh"
        if self.profile.marker_style == "underscore":
            # Deliberately do NOT create /data/quasar_activate_adb_quasmodrom yet!
            # Tests that _INSPECT_SCRIPT detects underscore from activate_adb.sh.
            act_sh.write_text("#!/bin/sh\ntouch /data/quasar_activate_adb_quasmodrom\n", encoding="utf-8")
        else:
            act_sh.write_text("#!/bin/sh\ntouch /data/quasar/activate_adb_quasmodrom\n", encoding="utf-8")
        os.chmod(act_sh, 0o755)

        alisa_dir = q / "spotter_models" / "activation" / "alisa"
        alisa_dir.mkdir(parents=True, exist_ok=True)
        self.ro_dirs.append(alisa_dir)
        if self.profile.wakeword_supported:
            (alisa_dir / "flags.txt").write_text(
                "version stock-1.0\nspotter-npu-model-path model.tflite\n",
                encoding="utf-8",
            )
            (alisa_dir / "words.txt").write_text("алиса 0\n", encoding="utf-8")
            (alisa_dir / "model.tflite").write_bytes(b"TFL3STOCK")
        else:
            (alisa_dir / "flags.txt").write_text("version stock-legacy\n", encoding="utf-8")
            (alisa_dir / "words.txt").write_text("алиса 0\n", encoding="utf-8")

    def _apply_ro_perms(self, ro: bool) -> None:
        if os.geteuid() == 0:
            # Skip chmod if running as real root (root ignores dir write bits).
            return
        mode_dir = 0o555 if ro else 0o755
        mode_file = 0o444 if ro else 0o644
        for d in sorted(self.ro_dirs, key=lambda p: len(p.parts), reverse=(not ro)):
            if not d.exists():
                continue
            if ro:
                for p in d.iterdir():
                    if p.is_file() and not p.is_symlink():
                        cur = p.stat().st_mode & 0o777
                        if cur & 0o111:
                            os.chmod(p, 0o555)
                        else:
                            os.chmod(p, mode_file)
                os.chmod(d, mode_dir)
            else:
                os.chmod(d, mode_dir)
                for p in d.iterdir():
                    if p.is_file() and not p.is_symlink():
                        cur = p.stat().st_mode & 0o777
                        if cur & 0o111:
                            os.chmod(p, 0o755)
                        else:
                            os.chmod(p, 0o644)

    def unlock_all_perms(self) -> None:
        """Restore write permissions so TemporaryDirectory can clean up cleanly."""
        if not self.root.exists():
            return
        for dirpath, dirnames, filenames in os.walk(self.root):
            try:
                os.chmod(dirpath, 0o755)
            except OSError:
                pass
            for fn in filenames:
                fp = Path(dirpath) / fn
                if not fp.is_symlink():
                    try:
                        os.chmod(fp, 0o755 if (fp.stat().st_mode & 0o111) else 0o644)
                    except OSError:
                        pass

    def _write_tool(self, name: str, content: str) -> None:
        p = self.bin_dir / name
        p.write_text(content, encoding="utf-8")
        os.chmod(p, 0o755)

    def _build_bin(self) -> None:
        py = shlex.quote(sys.executable)
        state_path = str(self.state_file)
        root_str = str(self.root)
        ro_dirs_json = json.dumps([str(p) for p in self.ro_dirs])
        quota_kb = self.profile.data_quota_kb

        self._write_tool("id", f"#!/bin/sh\nif [ \"${{1:-}}\" = \"-u\" ]; then echo {self.uid}; else echo \"uid={self.uid}\"; fi\n")
        self._write_tool("uname", f"#!/bin/sh\necho {self.profile.arch}\n")
        self._write_tool("sync", "#!/bin/sh\nexit 0\n")
        self._write_tool("sleep", "#!/bin/sh\nexit 0\n")
        self._write_tool("setsid", "#!/bin/sh\nexec \"$@\"\n")
        self._write_tool("nohup", "#!/bin/sh\nexec \"$@\"\n")
        self._write_tool("logger", "#!/bin/sh\nexit 0\n")

        # mount stub: real ro/rw toggle + /proc/mounts + chmod
        self._write_tool(
            "mount",
            f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
args = " ".join(sys.argv[1:])
st_path = Path({state_path!r})
st = json.loads(st_path.read_text(encoding="utf-8"))
ro_dirs = [Path(p) for p in json.loads({ro_dirs_json!r})]
if "remount,rw" in args:
    st["root_ro"] = False
    for d in ro_dirs:
        if d.exists():
            os.chmod(d, 0o755)
            for p in d.iterdir():
                if p.is_file() and not p.is_symlink():
                    os.chmod(p, 0o755 if (p.stat().st_mode & 0o111) else 0o644)
elif "remount,ro" in args:
    st["root_ro"] = True
    for d in sorted(ro_dirs, key=lambda p: len(p.parts), reverse=True):
        if d.exists():
            for p in d.iterdir():
                if p.is_file() and not p.is_symlink():
                    os.chmod(p, 0o555 if (p.stat().st_mode & 0o111) else 0o444)
            os.chmod(d, 0o555)
st_path.write_text(json.dumps(st), encoding="utf-8")
opts = "ro,relatime" if st["root_ro"] else "rw,relatime"
mounts = Path({root_str!r}) / "proc" / "mounts"
mounts.parent.mkdir(parents=True, exist_ok=True)
fstype = "ext4" if {self.profile.separate_data!r} else "ubifs"
mounts.write_text(f"/dev/root / {{fstype}} {{opts}} 0 0\\n/dev/data /data ext4 rw,relatime 0 0\\ntmpfs /tmp tmpfs rw 0 0\\n", encoding="utf-8")
sys.exit(0)
""",
        )

        # chattr / lsattr
        self._write_tool(
            "chattr",
            f"""#!{sys.executable}
import json, sys
from pathlib import Path
st_path = Path({state_path!r})
st = json.loads(st_path.read_text(encoding="utf-8"))
imm = set(st.get("immutable") or [])
mode = None
for a in sys.argv[1:]:
    if a in ("+i", "-i"):
        mode = a
    elif mode == "+i":
        imm.add(a)
    elif mode == "-i":
        imm.discard(a)
st["immutable"] = sorted(imm)
st_path.write_text(json.dumps(st), encoding="utf-8")
""",
        )
        self._write_tool(
            "lsattr",
            f"""#!{sys.executable}
import json, sys
from pathlib import Path
st = json.loads(Path({state_path!r}).read_text(encoding="utf-8"))
imm = set(st.get("immutable") or [])
for a in sys.argv[1:]:
    flag = "----i---------e----" if a in imm else "--------------e----"
    print(f"{{flag}} {{a}}")
""",
        )

        # df -k backed by real sandbox file usage + profile quota
        self._write_tool(
            "df",
            f"""#!{sys.executable}
import os, sys
from pathlib import Path
root = Path({root_str!r})
quota_kb = {quota_kb}
target = sys.argv[-1] if len(sys.argv) > 1 else "/data"
def dir_kb(p: Path) -> int:
    if not p.exists():
        return 0
    seen = set()
    total = 0
    for dp, _dn, fns in os.walk(p):
        for fn in fns:
            fp = Path(dp) / fn
            try:
                st = fp.stat()
            except OSError:
                continue
            key = (st.st_dev, st.st_ino)
            if key in seen:
                continue
            seen.add(key)
            total += st.st_size
    return total // 1024
used = dir_kb(root / "bkupgrade")
if {self.profile.separate_data!r} and "/data" in target:
    used = dir_kb(root / "data")
elif {self.profile.separate_data!r} and "/bkupgrade" in target:
    used = dir_kb(root / "bkupgrade")
avail = max(0, quota_kb - used)
print("Filesystem 1K-blocks Used Available Use% Mounted on")
pct = int((used * 100) / quota_kb) if quota_kb else 0
print(f"/dev/data {{quota_kb}} {{used}} {{avail}} {{pct}}% {{target}}")
""",
        )

        # sha256sum (missing by default on macOS)
        self._write_tool(
            "sha256sum",
            f"""#!{sys.executable}
import hashlib, sys
from pathlib import Path
if "-c" in sys.argv[1:]:
    idx = sys.argv.index("-c")
    mf = Path(sys.argv[idx + 1])
    bad = 0
    for raw in mf.read_text(encoding="utf-8").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        h, rel = raw.split(None, 1)
        rel = rel.lstrip("*").removeprefix("./")
        fp = Path(rel)
        if not fp.is_file() or hashlib.sha256(fp.read_bytes()).hexdigest().lower() != h.lower():
            print(f"{{rel}}: FAILED")
            bad = 1
        else:
            print(f"{{rel}}: OK")
    sys.exit(bad)
for a in sys.argv[1:]:
    p = Path(a)
    print(f"{{hashlib.sha256(p.read_bytes()).hexdigest()}}  {{a}}")
""",
        )

        # gzip: either real Python gzip or missing (Mini 1!)
        if self.profile.has_gzip:
            self._write_tool(
                "gzip",
                f"""#!{sys.executable}
import gzip, sys
if "-dc" in sys.argv[1:] or ("-d" in sys.argv[1:] and "-c" in sys.argv[1:]):
    path = sys.argv[-1]
    with gzip.open(path, "rb") as f:
        sys.stdout.buffer.write(f.read())
    sys.exit(0)
sys.exit(1)
""",
            )
        else:
            self._write_tool("gzip", "#!/bin/sh\necho 'gzip: not found' >&2\nexit 127\n")

        # pidof / killall / ps / reboot
        self._write_tool(
            "pidof",
            f"""#!{sys.executable}
import json, sys
from pathlib import Path
st = json.loads(Path({state_path!r}).read_text(encoding="utf-8"))
name = sys.argv[1] if len(sys.argv) > 1 else ""
if name == "dropbear" and st.get("dropbear_running"):
    print("420")
    sys.exit(0)
if name == "soloist" and st.get("soloist_running"):
    print("520")
    sys.exit(0)
if name == "quasar-bridge" and st.get("qb_running"):
    print("620")
    sys.exit(0)
sys.exit(1)
""",
        )
        self._write_tool(
            "killall",
            f"""#!{sys.executable}
import json, sys
from pathlib import Path
st_path = Path({state_path!r})
st = json.loads(st_path.read_text(encoding="utf-8"))
for a in sys.argv[1:]:
    if a == "dropbear":
        st["dropbear_running"] = False
    elif a == "soloist":
        st["soloist_running"] = False
st_path.write_text(json.dumps(st), encoding="utf-8")
""",
        )
        self._write_tool(
            "ps",
            f"""#!{sys.executable}
import json
from pathlib import Path
st = json.loads(Path({state_path!r}).read_text(encoding="utf-8"))
if st.get("updatesd_running"):
    print(" 110 root /system/vendor/quasar/maind --updatesd")
if st.get("dropbear_running"):
    print(" 420 root /data/opt/bin/dropbear -p 2222 " + st.get("dropbear_mode", ""))
if st.get("soloist_running"):
    print(" 520 root /soloist")
""",
        )
        self._write_tool("reboot", "#!/bin/sh\necho __ZHORA_REBOOT__\nexit 0\n")

    def resolve(self, remote_path: str) -> Path:
        p = remote_path
        if p.startswith("/"):
            p = p[1:]
        return self.root / p

    def read_bytes(self, remote_path: str) -> bytes:
        fp = self.resolve(remote_path)
        if not fp.is_file():
            raise FileNotFoundError(remote_path)
        return fp.read_bytes()

    def write_bytes(self, remote_path: str, data: bytes, mode: int = 0o644) -> None:
        fp = self.resolve(remote_path)
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(data)
        try:
            os.chmod(fp, mode)
        except OSError:
            pass
        # If writing S99zdropbear, remember mode (-s vs -B)
        if remote_path == "/etc/init.d/S99zdropbear":
            text = data.decode("utf-8", errors="ignore")
            self.ssh_mode = "-s" if "-p 2222 -s" in text else ("-B" if "-p 2222 -B" in text else "")

    def _rewrite_text(self, text: str) -> str:
        r = str(self.root).rstrip("/")
        # Protect already-rewritten root paths
        placeholder = "__ZHORA_SANDBOX_ROOT__"
        out = text.replace(r, placeholder)
        for pfx in _DEV_PREFIXES:
            esc = re.escape(pfx)
            out = re.sub(rf"(?<![\w.\-/]){esc}(?=/|$|[\s'\"`;|)&:])", f"{r}{pfx}", out)
        # Keep non-sandboxed /tmp or system utils intact only where needed
        return out.replace(placeholder, r)

    def _adapt_script_file(self, host_script: Path) -> Path:
        """Create a runnable copy of a device script with paths mapped into the sandbox."""
        text = host_script.read_text(encoding="utf-8", errors="replace")
        # Avoid double rewriting already-adapted files
        adapted_text = self._rewrite_text(text)
        out = self.script_tmp / (host_script.name + "_" + _sha256(adapted_text.encode())[:8] + ".sh")
        out.write_text(adapted_text, encoding="utf-8")
        os.chmod(out, 0o755)
        return out

    def _strip_root(self, text: str) -> str:
        return (text or "").replace(str(self.root).rstrip("/"), "")

    def _simulate_reboot(self) -> None:
        self.reboot_count += 1
        self._load_state()
        tmp_dir = self.root / "tmp"
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        proc_dir = self.root / "proc"
        if proc_dir.exists():
            for child in list(proc_dir.iterdir()):
                if child.name.isdigit():
                    shutil.rmtree(child, ignore_errors=True)
        # Boot init scripts
        self.state["dropbear_running"] = (self.root / "etc" / "init.d" / "S99zdropbear").is_file()
        self.ssh_port_open = bool(self.state["dropbear_running"])
        qb_ctrl = self.root / "data" / "opt" / "quasar-bridge" / "app" / "control.sh"
        self.state["qb_running"] = qb_ctrl.is_file()
        if qb_ctrl.is_file():
            (self.root / "data" / "opt" / "quasar-bridge" / "qb_state").write_text("running\n", encoding="utf-8")
        self.state["soloist_running"] = (self.root / "etc" / "init.d" / "S97soloist").is_file()
        self._save_state()

    def _handle_init_action(self, cmd: str) -> tuple[bool, int, str]:
        """Handle S99zdropbear start/restart and S97soloist start/stop/restart/status quickly."""
        if "S99zdropbear" in cmd and any(a in cmd for a in ("start", "restart")):
            init_p = self.root / "etc" / "init.d" / "S99zdropbear"
            if init_p.is_file():
                text = init_p.read_text(encoding="utf-8", errors="ignore")
                self.ssh_mode = "-s" if "-p 2222 -s" in text else ("-B" if "-p 2222 -B" in text else "")
                self._load_state()
                self.state["dropbear_running"] = True
                self.state["dropbear_mode"] = self.ssh_mode
                self._save_state()
                self.ssh_port_open = True
                return True, 0, ""
        return False, 0, ""

    def run(self, cmd: str) -> tuple[int, str]:
        with self._lock:
            self.commands_log.append(cmd)
            self._load_state()

            if cmd.strip() == "reboot":
                self._simulate_reboot()
                return 0, ""

            env = {
                **os.environ,
                "PATH": f"{self.bin_dir}:{os.environ.get('PATH', '')}",
                "ROOT_MOUNTS": str(self.root / "proc" / "mounts"),
                "INIT_DIR": str(self.root / "etc" / "init.d"),
            }

            if "/etc/init.d/S99zdropbear restart" in cmd:
                if "mount -o remount,ro /" in cmd:
                    subprocess.run(["mount", "-o", "remount,ro", "/"], env=env, check=False)
                    self._load_state()
                self._handle_init_action(cmd)
                return 0, ""

            # Check standalone S97soloist control commands (do NOT swallow chained cleanup commands!)
            if cmd.strip() in ("/etc/init.d/S97soloist stop", "/etc/init.d/S97soloist restart", "/etc/init.d/S97soloist start"):
                s97 = self.root / "etc" / "init.d" / "S97soloist"
                if cmd.strip().endswith("stop"):
                    self.state["soloist_running"] = False
                    self._save_state()
                    return 0, "soloist-svc stopped\n"
                self.state["soloist_running"] = s97.is_file()
                self._save_state()
                return 0, "soloist-svc running\n"
            if "/etc/init.d/S97soloist stop" in cmd and "install.sh" not in cmd:
                self.state["soloist_running"] = False
                self._save_state()
                cmd = cmd.replace("/etc/init.d/S97soloist stop", "true")

            # Soloist install.sh: verify unmodified MANIFEST.sha256, real swap, real S97soloist write & ro restore
            if "soloist.new/install.sh" in cmd:
                m = re.search(r"TARGET=('?[^'\s]+'?)\s+sh\s+('?[^'\s]+/install\.sh'?)", cmd)
                if m:
                    raw_target = m.group(1).strip("'")
                    raw_script = m.group(2).strip("'")
                    host_target = self.resolve(raw_target)
                    host_script = self.resolve(raw_script)
                    if not host_script.is_file():
                        return 1, f"install.sh not found: {host_script}"
                    adapted_install = self._adapt_script_file(host_script)
                    run_cmd = (
                        f"STAGE={shlex.quote(str(host_script.parent))} "
                        f"TARGET={shlex.quote(str(host_target))} "
                        f"INIT_DIR={shlex.quote(str(self.root / 'etc' / 'init.d'))} "
                        f"ROOT_MOUNTS={shlex.quote(str(self.root / 'proc' / 'mounts'))} "
                        f"sh {shlex.quote(str(adapted_install))} --no-start"
                    )
                    txt = adapted_install.read_text(encoding="utf-8")
                    txt = txt.replace(
                        'STAGE=$(cd "$(dirname "$0")" && pwd)',
                        'STAGE=${STAGE:-$(cd "$(dirname "$0")" && pwd)}',
                    )
                    txt = txt.replace(
                        'APLAY=$(O="$STAGE"; . "$STAGE/lib.sh"; echo "$APLAY")',
                        f'APLAY={shlex.quote(str(self.root / "usr" / "bin" / "aplay"))}',
                    )
                    adapted_install.write_text(txt, encoding="utf-8")
                    proc = subprocess.run(
                        ["/bin/sh", "-c", run_cmd],
                        env=env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        timeout=30,
                    )
                    if proc.returncode == 0 and (self.root / "etc" / "init.d" / "S97soloist").is_file():
                        self._load_state()
                        self.state["soloist_running"] = True
                        self._save_state()
                        s97_p = self.root / "etc" / "init.d" / "S97soloist"
                        s97_txt = s97_p.read_text(encoding="utf-8")
                        if str(host_target) in s97_txt:
                            self._apply_ro_perms(False)
                            s97_p.write_text(s97_txt.replace(str(host_target), raw_target), encoding="utf-8")
                            os.chmod(s97_p, 0o755)
                            self._apply_ro_perms(self.state["root_ro"])
                    return proc.returncode, self._strip_root(proc.stdout)

            # Adapt any extracted quasar-bridge scripts invoked indirectly via `sh "$SUB"`
            if "zhora-qb" in cmd and "install.sh" in cmd:
                qb_root = self.root / "tmp" / "zhora-qb"
                if qb_root.exists():
                    for sc in qb_root.rglob("*.sh"):
                        sc.write_text(self._rewrite_text(sc.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")
                        os.chmod(sc, 0o755)

            rewritten = self._rewrite_text(cmd)

            def _sub_sh_script(m: re.Match) -> str:
                prefix, spath = m.group(1), m.group(2)
                p = Path(spath)
                if p.is_file() and str(p).startswith(str(self.root)):
                    if p.name in ("yandex-noupdate.sh", "install.sh", "control.sh"):
                        adapted = self._adapt_script_file(p)
                        return f"{prefix}{shlex.quote(str(adapted))}"
                return m.group(0)

            rewritten = re.sub(r"(sh\s+)(" + re.escape(str(self.root)) + r"[^\s;'\"&|)]+)", _sub_sh_script, rewritten)
            proc = subprocess.run(
                ["/bin/sh", "-c", rewritten],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=15,
            )
            if "__ZHORA_REBOOT__" in (proc.stdout or ""):
                self._simulate_reboot()
            return proc.returncode, self._strip_root(proc.stdout)


# ---------------------------------------------------------------------------
# Real TCP ADB server speaking the binary ADB protocol to AdbTransport
# ---------------------------------------------------------------------------

class FakeAdbTcpServer:
    """Minimal real TCP ADB server compatible with provisioner.zhora_adb.AdbTransport."""

    def __init__(self, station: VirtualStationHost):
        self.station = station
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(8)
        self.port = self._sock.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)

    def _serve(self) -> None:
        self._sock.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(target=self._handle_conn, args=(conn,), daemon=True)
            t.start()

    @staticmethod
    def _send(conn: socket.socket, cmd: int, arg0: int, arg1: int, payload: bytes = b"") -> None:
        conn.sendall(ZADB._pack_msg(cmd, arg0, arg1, payload))

    @staticmethod
    def _recv(conn: socket.socket) -> tuple[int, int, int, bytes] | None:
        try:
            hdr = ZADB._recv_exact(conn, ZADB.HEADER_SIZE)
        except Exception:
            return None
        cmd, arg0, arg1, dlen, _crc, _magic = struct.unpack(ZADB.HEADER_FMT, hdr)
        payload = ZADB._recv_exact(conn, dlen) if dlen else b""
        return cmd, arg0, arg1, payload

    def _handle_conn(self, conn: socket.socket) -> None:
        streams: dict[int, tuple[int, str, bytearray]] = {}
        next_rid = 100
        try:
            with conn:
                while not self._stop.is_set():
                    msg = self._recv(conn)
                    if msg is None:
                        break
                    cmd, arg0, arg1, payload = msg
                    if cmd == ZADB.A_CNXN:
                        banner = f"device::ro.product.device={self.station.profile.platform};".encode()
                        self._send(conn, ZADB.A_CNXN, ZADB.A_VERSION, 65536, banner)
                    elif cmd == ZADB.A_OPEN:
                        lid = arg0
                        rid = next_rid
                        next_rid += 1
                        dest = payload.rstrip(b"\x00").decode("utf-8", errors="replace")
                        self._send(conn, ZADB.A_OKAY, rid, lid)
                        if dest.startswith("shell:"):
                            shell_cmd = dest[6:]
                            # Execute shell command (strip AdbTcpClient sentinel wrapper and return rc)
                            rc, out = self.station.run(shell_cmd)
                            out_bytes = out.encode("utf-8", errors="replace")
                            if out_bytes:
                                for i in range(0, len(out_bytes), 32768):
                                    self._send(conn, ZADB.A_WRTE, rid, lid, out_bytes[i : i + 32768])
                                    ack = self._recv(conn)
                                    if ack is None:
                                        return
                            self._send(conn, ZADB.A_CLSE, rid, lid)
                        elif dest == "sync:":
                            streams[lid] = (rid, "sync", bytearray())
                    elif cmd == ZADB.A_WRTE:
                        lid = arg0
                        if lid in streams:
                            rid, kind, buf = streams[lid]
                            buf.extend(payload)
                            self._send(conn, ZADB.A_OKAY, rid, lid)
                            self._process_sync(conn, lid, rid, buf)
                    elif cmd == ZADB.A_CLSE:
                        lid = arg0
                        streams.pop(lid, None)
                        if arg1:
                            self._send(conn, ZADB.A_CLSE, arg1, lid)
        except OSError:
            pass

    def _process_sync(self, conn: socket.socket, lid: int, rid: int, buf: bytearray) -> None:
        while len(buf) >= 8:
            tag = bytes(buf[:4])
            length = struct.unpack("<I", buf[4:8])[0]
            if tag == b"STAT":
                if len(buf) < 8 + length:
                    return
                path = bytes(buf[8 : 8 + length]).decode("utf-8", errors="replace")
                del buf[: 8 + length]
                fp = self.station.resolve(path)
                if fp.exists():
                    st = fp.stat()
                    resp = b"STAT" + struct.pack("<III", st.st_mode, st.st_size, int(st.st_mtime))
                else:
                    resp = b"STAT" + struct.pack("<III", 0, 0, 0)
                self._send(conn, ZADB.A_WRTE, rid, lid, resp)
                ack = self._recv(conn)
                if ack is None:
                    return
            elif tag == b"SEND":
                if len(buf) < 8 + length:
                    return
                spec = bytes(buf[8 : 8 + length]).decode("utf-8", errors="replace")
                del buf[: 8 + length]
                path, _, mode_str = spec.rpartition(",")
                mode = int(mode_str) & 0o777 if mode_str.isdigit() else 0o644
                data = bytearray()
                while True:
                    while len(buf) < 8:
                        nxt = self._recv(conn)
                        if nxt is None:
                            return
                        if nxt[0] == ZADB.A_WRTE:
                            buf.extend(nxt[3])
                            self._send(conn, ZADB.A_OKAY, rid, lid)
                    ctag = bytes(buf[:4])
                    clen = struct.unpack("<I", buf[4:8])[0]
                    if ctag == b"DATA":
                        while len(buf) < 8 + clen:
                            nxt = self._recv(conn)
                            if nxt is None:
                                return
                            if nxt[0] == ZADB.A_WRTE:
                                buf.extend(nxt[3])
                                self._send(conn, ZADB.A_OKAY, rid, lid)
                        data.extend(buf[8 : 8 + clen])
                        del buf[: 8 + clen]
                    elif ctag == b"DONE":
                        del buf[:8]
                        try:
                            self.station.write_bytes(path, bytes(data), mode=mode)
                            resp = b"OKAY" + struct.pack("<I", 0)
                        except OSError as exc:
                            err = str(exc).encode("utf-8", errors="replace")
                            resp = b"FAIL" + struct.pack("<I", len(err)) + err
                        self._send(conn, ZADB.A_WRTE, rid, lid, resp)
                        ack = self._recv(conn)
                        if ack is not None and ack[0] == ZADB.A_WRTE:
                            buf.extend(ack[3])
                            self._send(conn, ZADB.A_OKAY, rid, lid)
                        break
                    else:
                        return
            elif tag == b"RECV":
                if len(buf) < 8 + length:
                    return
                path = bytes(buf[8 : 8 + length]).decode("utf-8", errors="replace")
                del buf[: 8 + length]
                try:
                    content = self.station.read_bytes(path)
                    out = bytearray()
                    for i in range(0, len(content), 32768):
                        chunk = content[i : i + 32768]
                        out.extend(b"DATA" + struct.pack("<I", len(chunk)) + chunk)
                    out.extend(b"DONE" + struct.pack("<I", 0))
                except OSError as exc:
                    err = str(exc).encode("utf-8", errors="replace")
                    out = bytearray(b"FAIL" + struct.pack("<I", len(err)) + err)
                for i in range(0, len(out), 32768):
                    self._send(conn, ZADB.A_WRTE, rid, lid, bytes(out[i : i + 32768]))
                    ack = self._recv(conn)
                    if ack is None:
                        return
            elif tag == b"QUIT":
                del buf[:8]
                self._send(conn, ZADB.A_CLSE, rid, lid)
                return
            else:
                return


class VirtualSshTransport(ZP.StationTransport):
    """Simulated SSH :2222 transport backed by VirtualStationHost."""

    kind = "ssh"

    def __init__(self, station: VirtualStationHost, *, force_key_fail: bool = False):
        self.station = station
        if not station.ssh_port_open:
            raise RuntimeError("SSH :2222 is closed")
        if force_key_fail and station.ssh_mode == "-s":
            raise RuntimeError("Permission denied (publickey)")
        if station.ssh_mode == "-s":
            ak = station.resolve("/root/.ssh/authorized_keys")
            if not ak.is_file() or not ak.read_text(encoding="utf-8").strip():
                raise RuntimeError("Permission denied (publickey)")

    def run(self, cmd: str, timeout: float = 30.0) -> tuple[int, str]:
        return self.station.run(cmd)

    def push_bytes(self, data: bytes, remote_path: str, mode: int = 0o644, progress_cb=None) -> None:
        self.station.write_bytes(remote_path, data, mode=mode)
        if progress_cb:
            progress_cb(len(data), len(data))

    def pull_bytes(self, remote_path: str, timeout: float = 60.0) -> bytes:
        return self.station.read_bytes(remote_path)

    def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# Local HTTP router emulators for all 9 brands + other
# ---------------------------------------------------------------------------

class _BaseRouterServer:
    def __init__(self, handler_cls):
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self.port = self.httpd.server_address[1]
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self._thread.join(timeout=2.0)


def _start_dlink_server(
    *,
    endpoint: str = "/cpe",
    dns_mode: str = "Default",
    servers: dict[str, str] | None = None,
    password: str = "secret",
    ban_remain: int = 0,
    deny_rpc_10003: bool = False,
):
    state = {
        "dns_mode": dns_mode,
        "dns_source": "" if dns_mode == "None" else "WAN1",
        "servers": dict(servers or {}),
        "tokens": set(),
    }

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _json(self, code: int, obj: dict):
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            raw = b"<html><title>D-Link DIR-825</title><script src='/apps/admin/config.js'></script></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            if self.path.startswith("/login"):
                if ban_remain:
                    return self._json(200, {"error": {"banTimeRemain": ban_remain}})
                if body.get("password") != password:
                    return self._json(200, {"error": {"code": 1, "message": "bad pass"}})
                tok = secrets.token_hex(8)
                state["tokens"].add(tok)
                return self._json(200, {"result": {"AccessToken": tok}})

            if self.path != endpoint:
                self.send_response(404)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<html>not here</html>")
                return

            if deny_rpc_10003:
                return self._json(200, {"jsonrpc": "2.0", "id": body.get("id"), "error": {"code": 10003, "message": "Access denied"}})

            cookie = self.headers.get("Cookie") or ""
            if not any(f"DMSD-Access-Token={t}" in cookie for t in state["tokens"]):
                return self._json(401, {"error": {"message": "unauthorized"}})

            method = body.get("method")
            if method == "GetParameterValues":
                pfx = "Device.Network.Server.DHCP.1.DHCPv4."
                plist = [
                    {"Name": pfx + "DNSMode", "Value": state["dns_mode"]},
                    {"Name": pfx + "DNSSource", "Value": state["dns_source"]},
                ]
                for k, v in state["servers"].items():
                    plist.append({"Name": f"{pfx}DNSServers.{k}.IPAddress", "Value": v})
                return self._json(200, {"jsonrpc": "2.0", "id": body.get("id"), "result": {"ParameterList": plist}})
            if method == "ApplyDifference":
                diff = (body.get("params") or {}).get("ConfigDifference") or {}
                dhcp = diff.get("Device", {}).get("Network", {}).get("Server", {}).get("DHCP", {}).get("1", {}).get("DHCPv4", {})
                if "DNSMode" in dhcp:
                    state["dns_mode"] = dhcp["DNSMode"]
                if "DNSSource" in dhcp:
                    state["dns_source"] = dhcp["DNSSource"]
                if "DNSServers" in dhcp:
                    for k, val in dhcp["DNSServers"].items():
                        if k.startswith("-"):
                            state["servers"].pop(k[1:], None)
                        elif k.startswith("+"):
                            state["servers"][k[1:]] = val["IPAddress"]
                        else:
                            state["servers"][k] = val["IPAddress"]
                return self._json(200, {"jsonrpc": "2.0", "id": body.get("id"), "result": {"ok": True}})
            self._json(404, {"error": {"message": "unknown"}})

    srv = _BaseRouterServer(Handler)
    return srv, state


def _start_keenetic_server(
    *,
    pool_name: str = "_WEBADMIN",
    dns: list[str] | None = None,
    password: str = "kpass",
    passwordless: bool = False,
):
    state = {"pools": {pool_name: {"dns": list(dns or [])}}, "sessions": set()}
    realm = "Keenetic Giga"
    challenge = "emu-challenge-123"

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _json(self, code: int, obj):
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _authed(self) -> bool:
            if passwordless:
                return True
            cookie = self.headers.get("Cookie") or ""
            return any(f"sysmode={s}" in cookie for s in state["sessions"])

        def do_GET(self):
            if self.path == "/":
                raw = b"<html><title>Keenetic NDMS</title></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Server", "Web server/NDMS")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if self.path == "/auth":
                if passwordless or self._authed():
                    return self._json(200, {"ok": True})
                self.send_response(401)
                self.send_header("X-NDM-Realm", realm)
                self.send_header("X-NDM-Challenge", challenge)
                self.end_headers()
                return
            if not self._authed():
                return self._json(401, {"error": "auth"})
            if self.path == "/rci/ip/dhcp/pool":
                return self._json(200, state["pools"])
            if self.path.startswith("/rci/ip/dhcp/pool/"):
                name = self.path.rsplit("/", 1)[-1]
                if name not in state["pools"]:
                    return self._json(404, {"error": "not found"})
                return self._json(200, state["pools"][name])
            self._json(404, {"error": "not found"})

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            if self.path == "/auth":
                user = body.get("login") or "admin"
                expected_md5 = hashlib.md5(f"{user}:{realm}:{password}".encode()).hexdigest()
                expected_sha = hashlib.sha256(f"{challenge}{expected_md5}".encode()).hexdigest()
                if body.get("password") != expected_sha:
                    return self._json(401, {"error": "bad password"})
                sid = secrets.token_hex(8)
                state["sessions"].add(sid)
                self.send_response(200)
                self.send_header("Set-Cookie", f"sysmode={sid}; Path=/")
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")
                return
            if self.path == "/rci/":
                if not self._authed():
                    return self._json(401, {"error": "auth"})
                for item in body:
                    pool_map = item.get("ip", {}).get("dhcp", {}).get("pool", {})
                    for pname, pcfg in pool_map.items():
                        dns_val = pcfg.get("dns")
                        if isinstance(dns_val, dict) and dns_val.get("no"):
                            state["pools"][pname]["dns"] = []
                        elif isinstance(dns_val, list):
                            state["pools"][pname]["dns"] = list(dns_val)
                return self._json(200, [{"status": "ok"}])
            self._json(404, {"error": "not found"})

    srv = _BaseRouterServer(Handler)
    return srv, state


def _start_xiaomi_server(*, password: str = "xpass", nested: bool = True, dns1: str = "8.8.8.8", dns2: str = "1.1.1.1"):
    state = {
        "tokens": set(),
        "dhcp": {
            "start": "100",
            "end": "249",
            "leasetime": "12h",
            "ignore": "0",
            "dns1": dns1,
            "dns2": dns2,
        },
    }

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _json(self, code: int, obj: dict):
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == "/":
                raw = b"<html><title>MiWiFi xiaoqiang</title></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            m = re.match(r"^/cgi-bin/luci/;stok=([^/]+)/api/xqnetwork/lan_dhcp$", self.path)
            if m and m.group(1) in state["tokens"]:
                if nested:
                    return self._json(200, {"code": 0, "info": dict(state["dhcp"])})
                return self._json(200, {"code": 0, **state["dhcp"]})
            self._json(403, {"code": 401})

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            form = dict(urllib.parse.parse_qsl(self.rfile.read(length).decode("utf-8"), keep_blank_values=True))
            if self.path == "/cgi-bin/luci/api/xqsystem/login":
                if form.get("password") != password:
                    return self._json(200, {"code": 401})
                tok = secrets.token_hex(6)
                state["tokens"].add(tok)
                return self._json(200, {"code": 0, "token": tok})
            m = re.match(r"^/cgi-bin/luci/;stok=([^/]+)/api/xqnetwork/set_lan_dhcp$", self.path)
            if m and m.group(1) in state["tokens"]:
                for k in ("start", "end", "leasetime", "ignore", "dns1", "dns2"):
                    if k in form:
                        state["dhcp"][k] = form[k]
                return self._json(200, {"code": 0})
            self._json(403, {"code": 401})

    srv = _BaseRouterServer(Handler)
    return srv, state


def _start_manual_router_server(body: str, headers: dict[str, str] | None = None):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            raw = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    return _BaseRouterServer(Handler)


# ---------------------------------------------------------------------------
# Test suites
# ---------------------------------------------------------------------------

@unittest.skipIf(os.name == "nt", "VirtualStationHost requires POSIX shell and directory permissions")
class TestSpeakerEmulation(unittest.TestCase):
    """End-to-end provisioning & rollback across all 8 Yandex Station models."""

    def _run_speaker_scenario(
        self,
        profile: SpeakerProfile,
        *,
        on_access_secured=None,
        on_finish=None,
        force_ssh_key_fail: bool = False,
        run_second_pass: bool = False,
    ) -> tuple[dict, VirtualStationHost, list[str], dict | None]:
        downloaded_urls: list[str] = []
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            data_dir = base / "app_data"
            data_dir.mkdir(parents=True, exist_ok=True)
            host = VirtualStationHost(profile, base)
            adb_srv = FakeAdbTcpServer(host)
            qb_tar, qb_sha = _make_fake_qb_tarball("1.2.3-emu")
            kit_dir = _make_soloist_kit_dir(base)

            def fake_download(url: str, timeout: float = 60.0) -> bytes:
                downloaded_urls.append(url)
                if url.endswith(".sha256"):
                    return f"{qb_sha}  {url.rsplit('/', 1)[-1]}\n".encode("utf-8")
                return qb_tar

            def fake_transport_factory(ip: str, cfg: dict):
                if host.ssh_port_open:
                    return VirtualSshTransport(host, force_key_fail=force_ssh_key_fail)
                return ZP.AdbTransport("127.0.0.1", port=adb_srv.port, timeout=10.0)

            def fake_ssh_ctor(ip: str, cfg=None, port: int = 2222, timeout: float = 5.0):
                return VirtualSshTransport(host, force_key_fail=force_ssh_key_fail)

            cfg = {
                "station": {"ip": "127.0.0.1", "ssh_port": 2222},
                "llm": {"api_key": "test-key"},
                "vpn_proxy": {"enabled": True, "http_port": 8788, "socks_port": 8789},
            }
            mgr = ZP.ProvisionJobManager(
                transport_factory=fake_transport_factory,
                persist_config=False,
                on_access_secured=on_access_secured,
                on_finish=on_finish,
            )

            try:
                with (
                    mock.patch.object(ZP.ZC, "get_data_dir", return_value=data_dir),
                    mock.patch.object(ZP.ZC, "load_config", return_value=cfg),
                    mock.patch.object(ZP.ZC, "detect_lan_ip", return_value="192.168.1.50"),
                    mock.patch.object(ZP.ZC, "detect_gateway_ip", return_value=""),
                    mock.patch.object(ZP, "_download_bytes", side_effect=fake_download),
                    mock.patch.object(ZP, "_locate_dropbear_bins", return_value=(b"#!/bin/sh\nexit 0\n", b"#!/bin/sh\n# fake dropbearkey\nfor a; do [ \"$prev\" = \"-f\" ] && echo KEY > \"$a\"; prev=\"$a\"; done\nexit 0\n")),
                    mock.patch.object(ZP, "_build_or_reuse_soloist_kit", return_value=kit_dir),
                    mock.patch.object(ZP, "SshTransport", side_effect=fake_ssh_ctor),
                    mock.patch.object(ZP, "_tcp_open", side_effect=lambda _ip, p, timeout=1.0: (p == 2222 and host.ssh_port_open) or (p == 5555 and not host.ssh_port_open)),
                    mock.patch.object(ZP, "inspect_station", wraps=ZP.inspect_station) as _insp_spy,
                    mock.patch.object(ZP.time, "sleep", return_value=None),
                ):
                    # First inspect via real TCP ADB
                    pre_t = ZP.AdbTransport("127.0.0.1", port=adb_srv.port, timeout=10.0)
                    try:
                        pre = ZP.inspect_station("127.0.0.1", cfg=cfg, transport=pre_t)
                    finally:
                        pre_t.close()
                    # Run provisioning job
                    started = mgr.start(
                        {
                            "ip": "127.0.0.1",
                            "dry_run": False,
                            "install_ssh_ota": True,
                            "install_quasar_bridge": True,
                            "install_soloist": True,
                            "soloist_key": "emu-soloist-key-123",
                            "install_wakeword": True,
                            "wakeword_mode": "zhora_only",
                            "reboot_after": True,
                        },
                    )
                    self.assertTrue(started.get("ok"), started)
                    real_sleep = time.sleep
                    deadline = time.monotonic() + 30.0
                    st = mgr.status()
                    while st.get("state") == "running" and time.monotonic() < deadline:
                        real_sleep(0.05)
                        st = mgr.status()

                    job2 = None
                    if run_second_pass and st.get("state") == "done":
                        started2 = mgr.start(
                            {
                                "ip": "127.0.0.1",
                                "dry_run": False,
                                "install_ssh_ota": True,
                                "install_quasar_bridge": True,
                                "install_soloist": True,
                                "soloist_key": "",
                                "install_wakeword": False,
                                "reboot_after": False,
                            },
                        )
                        self.assertTrue(started2.get("ok"), started2)
                        deadline2 = time.monotonic() + 30.0
                        job2 = mgr.status()
                        while job2.get("state") == "running" and time.monotonic() < deadline2:
                            real_sleep(0.05)
                            job2 = mgr.status()

                    if st.get("state") == "done":
                        rb = ZP.rollback_station(
                            "127.0.0.1",
                            restore_ota=True,
                            restore_wakeword=profile.wakeword_supported,
                            cfg=cfg,
                            transport=VirtualSshTransport(host, force_key_fail=force_ssh_key_fail),
                        )
                    else:
                        rb = None
                    # Assert invariants inside temp dir before teardown
                    return {"pre": pre, "job": st, "job2": job2, "rollback": rb}, host, downloaded_urls, self._snapshot_post(host, profile)
            finally:
                adb_srv.close()
                host.unlock_all_perms()

    @staticmethod
    def _snapshot_post(host: VirtualStationHost, profile: SpeakerProfile) -> dict:
        host._load_state()
        expected_sol = "/data/local/opt/soloist" if profile.separate_data else "/bkupgrade/data/local/opt/soloist"
        sol_conf = host.resolve(f"{expected_sol}/etc/soloist.conf")
        s97 = host.resolve("/etc/init.d/S97soloist")
        s99 = host.resolve("/etc/init.d/S99zdropbear")
        qcfg = host.resolve("/system/vendor/quasar/quasar.cfg")
        launch = host.resolve("/system/vendor/quasar/launch.json")
        ota = host.resolve("/system/vendor/quasar/device_ota_update.sh")
        return {
            "root_ro": host.state["root_ro"],
            "immutable": list(host.state.get("immutable") or []),
            "ssh_installed": s99.is_file(),
            "ssh_mode": host.ssh_mode,
            "soloist_dir_exists": host.resolve(expected_sol).is_dir(),
            "soloist_conf": sol_conf.read_text(encoding="utf-8") if sol_conf.is_file() else "",
            "s97_text": s97.read_text(encoding="utf-8") if s97.is_file() else "",
            "launch_has_updatesd": ("--updatesd" in launch.read_text(encoding="utf-8")) if launch.is_file() else False,
            "ota_is_stub": ("disabled by yandex-noupdate" in ota.read_text(encoding="utf-8")) if ota.is_file() else False,
            "qcfg_text": qcfg.read_text(encoding="utf-8") if qcfg.is_file() else "",
            "reboot_count": host.reboot_count,
            "junk_exists": host.resolve("/bkupgrade/update.zip").exists(),
        }

    def test_all_buildroot_speakers_full_flow_and_rollback(self):
        for profile in SPEAKER_PROFILES:
            if profile.os_type != "buildroot":
                continue
            with self.subTest(platform=profile.platform):
                res, _host, urls, snap = self._run_speaker_scenario(profile)
                pre = res["pre"]
                job = res["job"]
                rb = res["rollback"]

                self.assertEqual(pre["os_type"], "buildroot")
                self.assertTrue(pre["provisioning_supported"])
                self.assertEqual(pre["marker_style"], profile.marker_style)
                expected_sol = "/data/local/opt/soloist" if profile.separate_data else "/bkupgrade/data/local/opt/soloist"
                self.assertEqual(pre["soloist_dir"], expected_sol)
                self.assertEqual(pre["wakeword_supported"], profile.wakeword_supported)

                self.assertEqual(job["state"], "done", f"{profile.platform} failed: {job.get('error')} logs={job.get('logs')[-6:]}")
                self.assertTrue(any(f"quasar-bridge-linux-{profile.expected_qb_arch}.tar.gz" in u for u in urls), urls)

                # Rootfs ro/rw preservation (Mini 1 stays RW; all others stay RO!)
                self.assertEqual(snap["root_ro"], profile.rootfs_ro_default, f"{profile.platform} flipped rootfs mode")

                # ADB markers match hardware convention
                if profile.marker_style == "underscore":
                    self.assertIn("/data/quasar_activate_adb_quasmodrom", " ".join(snap["immutable"]))
                    self.assertIn("/data/quasar_activate_network_adb", " ".join(snap["immutable"]))
                else:
                    self.assertIn("/data/quasar/activate_adb_quasmodrom", " ".join(snap["immutable"]))
                    self.assertIn("/data/quasar/activate_network_adb", " ".join(snap["immutable"]))

                # Soloist installed in correct partition with exported proxy settings
                self.assertTrue(snap["soloist_dir_exists"])
                self.assertIn('export HTTPS_PROXY="http://192.168.1.50:8788"', snap["soloist_conf"])
                self.assertIn('export NO_PROXY="localhost,127.0.0.1,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12"', snap["soloist_conf"])
                self.assertIn(f'O="{expected_sol}"', snap["s97_text"])

                # Cleanup removed junk update.zip on Lite 1
                self.assertFalse(snap["junk_exists"])

                # Mini 1 missing gzip triggered local .tar fallback
                if not profile.has_gzip:
                    self.assertTrue(any("нет gzip" in ln for ln in job["logs"]), job["logs"])

                # Wakeword step skipped cleanly on unsupported models
                ww_step = next(s for s in job["steps"] if s["id"] == "install_wakeword")
                if profile.wakeword_supported:
                    self.assertEqual(ww_step["status"], "done")
                else:
                    self.assertEqual(ww_step["status"], "skipped")

                # Reboot verified
                self.assertEqual(snap["reboot_count"], 1)
                self.assertTrue(snap["ssh_installed"])

                # Rollback restored stock OTA & wakeword cleanly
                self.assertIsNotNone(rb)
                self.assertTrue(rb["ok"], rb)
                self.assertTrue(snap["launch_has_updatesd"])
                self.assertFalse(snap["ota_is_stub"])

    def test_idempotent_rerun_updates_config_only(self):
        st2 = next(p for p in SPEAKER_PROFILES if p.platform == "yandexstation_2")
        res, _host, _urls, snap = self._run_speaker_scenario(st2, run_second_pass=True)
        self.assertEqual(res["job"]["state"], "done", res["job"].get("error"))
        job2 = res["job2"]
        self.assertIsNotNone(job2)
        self.assertEqual(job2["state"], "done", job2.get("error"))
        logs2 = "\n".join(job2["logs"])
        self.assertIn("уже установлен — обновляю конфигурацию", logs2)
        self.assertTrue(
            ("уже актуален — обновляю только конфигурацию" in logs2)
            or ("без изменений (hardlink), 1 к загрузке" in logs2),
            logs2,
        )
        self.assertTrue(snap["root_ro"])

    def test_ssh_key_fail_falls_back_to_minus_b(self):
        mini2 = next(p for p in SPEAKER_PROFILES if p.platform == "yandexmini_2")
        res, _host, _urls, snap = self._run_speaker_scenario(mini2, force_ssh_key_fail=True)
        job = res["job"]
        self.assertEqual(job["state"], "done", job.get("error"))
        self.assertEqual(snap["ssh_mode"], "-B")
        self.assertTrue(any("режим -B" in ln for ln in job["logs"]), job["logs"])

    def test_android_speaker_max_safely_rejected(self):
        max_profile = next(p for p in SPEAKER_PROFILES if p.platform == "yandexmax")
        res, _host, urls, _snap = self._run_speaker_scenario(max_profile)
        pre = res["pre"]
        job = res["job"]
        self.assertEqual(pre["os_type"], "android")
        self.assertFalse(pre["provisioning_supported"])
        self.assertIn("Android", pre["unsupported_reason"])
        self.assertEqual(job["state"], "error")
        self.assertIn("Android", job["error"])
        self.assertEqual(urls, [], "No files should be downloaded for unsupported Android models")

    def test_equasar_sync_and_ota_across_all_platforms(self):
        for profile in SPEAKER_PROFILES:
            with self.subTest(platform=profile.platform):
                raw = EQ.sync_payload(source={"status": "ok", "config": {}}, platform=profile.platform)
                payload = json.loads(raw.decode("utf-8"))
                self.assertIn("adbd", payload)
                self.assertTrue(payload["adbd"]["remoteActivation"])
                if profile.platform in EQ.ADB_NO_NETWORK_PLATFORMS:
                    self.assertFalse(payload["adbd"]["network"])
                else:
                    self.assertTrue(payload["adbd"]["network"])
                # Should not crash for any platform (even without an OTA offer)
                _ = EQ._official_ota_offer(profile.platform, "0.1.0")


class TestRouterEmulation(unittest.TestCase):
    """Real local HTTP router servers for all 3 auto-DNS + 6 manual + other brands."""

    def test_dlink_cpe_and_jsonrpc_fallback_and_errors(self):
        for ep in ("/cpe", "/jsonrpc"):
            with self.subTest(endpoint=ep):
                srv, state = _start_dlink_server(endpoint=ep, dns_mode="Default")
                try:
                    info = ZP.detect_router_info("127.0.0.1", port=srv.port, use_cache=False)
                    self.assertEqual(info["brand"], "dlink")
                    self.assertTrue(info["auto_dns_supported"])
                    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
                        mgr = RD.RouterDnsManager(td, driver_factory=lambda _b: RD.DLinkJsonRpcDriver(port=srv.port))
                        r1 = mgr.apply("127.0.0.1", "dlink", "admin", "secret", "192.168.1.50")
                        self.assertTrue(r1["ok"], r1)
                        self.assertEqual(state["dns_mode"], "None")
                        self.assertEqual(state["servers"], {"1": "192.168.1.50"})
                        # Double apply preserves original Default snapshot
                        r2 = mgr.apply("127.0.0.1", "dlink", "admin", "secret", "192.168.1.51")
                        self.assertTrue(r2["ok"])
                        self.assertNotIn("secret", (Path(td) / "router_dns_backup.json").read_text(encoding="utf-8"))
                        # Restore returns Default & clears servers
                        rr = mgr.restore()
                        self.assertTrue(rr["ok"], rr)
                        self.assertEqual(state["dns_mode"], "Default")
                        self.assertEqual(state["servers"], {})
                finally:
                    srv.close()

        # Custom 2-server restore + restart needs_credentials
        srv, state = _start_dlink_server(dns_mode="None", servers={"1": "8.8.8.8", "2": "1.1.1.1"})
        try:
            with tempfile.TemporaryDirectory() as td:
                mgr1 = RD.RouterDnsManager(td, driver_factory=lambda _b: RD.DLinkJsonRpcDriver(port=srv.port))
                self.assertTrue(mgr1.apply("127.0.0.1", "dlink", "admin", "secret", "192.168.1.50")["ok"])
                self.assertEqual(state["servers"], {"1": "192.168.1.50"})
                mgr2 = RD.RouterDnsManager(td, driver_factory=lambda _b: RD.DLinkJsonRpcDriver(port=srv.port))
                need = mgr2.restore()
                self.assertFalse(need["ok"])
                self.assertTrue(need.get("needs_credentials"))
                ok = mgr2.restore(username="admin", password="secret")
                self.assertTrue(ok["ok"], ok)
                self.assertEqual(state["dns_mode"], "None")
                self.assertEqual(set(state["servers"].values()), {"8.8.8.8", "1.1.1.1"})
        finally:
            srv.close()

        # banTimeRemain & 10003 Access denied errors
        for kw, expected in (({"ban_remain": 45}, "45 сек"), ({"deny_rpc_10003": True}, "Access denied")):
            srv, _ = _start_dlink_server(**kw)
            try:
                with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
                    mgr = RD.RouterDnsManager(td, driver_factory=lambda _b: RD.DLinkJsonRpcDriver(port=srv.port))
                    err = mgr.apply("127.0.0.1", "dlink", "admin", "secret", "192.168.1.50")
                    self.assertFalse(err["ok"])
                    self.assertIn(expected, err["error"])
            finally:
                srv.close()

    def test_keenetic_challenge_response_and_custom_pool_fallback(self):
        # Empty DNS + _WEBADMIN
        srv, state = _start_keenetic_server(pool_name="_WEBADMIN", dns=[])
        try:
            info = ZP.detect_router_info("127.0.0.1", port=srv.port, use_cache=False)
            self.assertEqual(info["brand"], "keenetic")
            self.assertTrue(info["auto_dns_supported"])
            with tempfile.TemporaryDirectory() as td:
                mgr = RD.RouterDnsManager(td, driver_factory=lambda _b: RD.KeeneticRciDriver(port=srv.port))
                bad = mgr.apply("127.0.0.1", "keenetic", "admin", "wrong", "192.168.1.50")
                self.assertFalse(bad["ok"])
                ok = mgr.apply("127.0.0.1", "keenetic", "admin", "kpass", "192.168.1.50")
                self.assertTrue(ok["ok"], ok)
                self.assertEqual(state["pools"]["_WEBADMIN"]["dns"], ["192.168.1.50"])
                rr = mgr.restore()
                self.assertTrue(rr["ok"], rr)
                self.assertEqual(state["pools"]["_WEBADMIN"]["dns"], [])
        finally:
            srv.close()

        # Non-default pool name fallback + passwordless auth + existing DNS list restore
        srv, state = _start_keenetic_server(pool_name="HOME_LAN", dns=["9.9.9.9"], passwordless=True)
        try:
            with tempfile.TemporaryDirectory() as td:
                mgr = RD.RouterDnsManager(td, driver_factory=lambda _b: RD.KeeneticRciDriver(port=srv.port))
                ok = mgr.apply("127.0.0.1", "keenetic", "admin", "", "192.168.1.50")
                self.assertTrue(ok["ok"], ok)
                self.assertEqual(state["pools"]["HOME_LAN"]["dns"], ["192.168.1.50"])
                rr = mgr.restore()
                self.assertTrue(rr["ok"], rr)
                self.assertEqual(state["pools"]["HOME_LAN"]["dns"], ["9.9.9.9"])
        finally:
            srv.close()

    def test_xiaomi_nested_and_flat_formats(self):
        for nested in (True, False):
            with self.subTest(nested=nested):
                srv, state = _start_xiaomi_server(nested=nested, dns1="8.8.8.8", dns2="1.1.1.1")
                try:
                    info = ZP.detect_router_info("127.0.0.1", port=srv.port, use_cache=False)
                    self.assertEqual(info["brand"], "xiaomi")
                    self.assertTrue(info["auto_dns_supported"])
                    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
                        mgr = RD.RouterDnsManager(td, driver_factory=lambda _b: RD.XiaomiLuciDriver(port=srv.port))
                        self.assertFalse(mgr.apply("127.0.0.1", "xiaomi", "admin", "bad", "192.168.1.50")["ok"])
                        ok = mgr.apply("127.0.0.1", "xiaomi", "admin", "xpass", "192.168.1.50")
                        self.assertTrue(ok["ok"], ok)
                        self.assertEqual(state["dhcp"]["dns1"], "192.168.1.50")
                        self.assertEqual(state["dhcp"]["dns2"], "")
                        rr = mgr.restore()
                        self.assertTrue(rr["ok"], rr)
                        self.assertEqual(state["dhcp"]["dns1"], "8.8.8.8")
                        self.assertEqual(state["dhcp"]["dns2"], "1.1.1.1")
                        self.assertEqual(state["dhcp"]["start"], "100")
                        self.assertEqual(state["dhcp"]["leasetime"], "12h")
                finally:
                    srv.close()

    def test_all_manual_router_brands_and_ui_guides(self):
        cases = [
            ("tplink", "<html><title>TP-Link Archer C6</title></html>"),
            ("asus", "<html><title>ASUSWRT Wireless Router</title></html>"),
            ("huawei", "<html><title>Huawei HiLink</title></html>"),
            ("mercusys", "<html><title>Mercusys MR50G</title></html>"),
            ("zte", "<html><title>ZTE F670 Rostelecom</title></html>"),
            ("mikrotik", "<html><title>RouterOS WebFig</title></html>"),
            ("other", "<html><title>Unknown Generic Gateway</title></html>"),
        ]
        for expected_brand, body in cases:
            with self.subTest(brand=expected_brand):
                srv = _start_manual_router_server(body)
                try:
                    info = ZP.detect_router_info("127.0.0.1", port=srv.port, use_cache=False)
                    self.assertEqual(info["brand"], expected_brand)
                    self.assertFalse(info["auto_dns_supported"])
                    self.assertEqual(info["detected"], expected_brand != "other")
                    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
                        mgr = RD.RouterDnsManager(td)
                        res = mgr.apply("127.0.0.1", expected_brand, "admin", "pw", "192.168.1.50")
                        self.assertFalse(res["ok"])
                finally:
                    srv.close()


@unittest.skipIf(os.name == "nt", "VirtualStationHost requires POSIX shell and directory permissions")
class TestCombinedRouterAndSpeakerFlow(unittest.TestCase):
    """Combined end-to-end: Router auto-DNS -> Provisioning -> Auto-restore DNS."""

    def test_keenetic_auto_restore_after_ssh_secured_on_mini2(self):
        k_srv, k_state = _start_keenetic_server(pool_name="_WEBADMIN", dns=["8.8.4.4"])
        try:
            with tempfile.TemporaryDirectory() as td:
                mgr = RD.RouterDnsManager(td, driver_factory=lambda _b: RD.KeeneticRciDriver(port=k_srv.port))
                self.assertTrue(mgr.apply("127.0.0.1", "keenetic", "admin", "kpass", "192.168.1.50")["ok"])
                self.assertEqual(k_state["pools"]["_WEBADMIN"]["dns"], ["192.168.1.50"])

                mini2 = next(p for p in SPEAKER_PROFILES if p.platform == "yandexmini_2")
                helper = TestSpeakerEmulation()
                res, _host, _urls, _snap = helper._run_speaker_scenario(
                    mini2,
                    on_access_secured=lambda: mgr.restore(),
                )
                self.assertEqual(res["job"]["state"], "done")
                self.assertEqual(k_state["pools"]["_WEBADMIN"]["dns"], ["8.8.4.4"])
        finally:
            k_srv.close()

    def test_dlink_auto_restore_on_failed_android_provision(self):
        d_srv, d_state = _start_dlink_server(dns_mode="None", servers={"1": "9.9.9.9"})
        try:
            with tempfile.TemporaryDirectory() as td:
                mgr = RD.RouterDnsManager(td, driver_factory=lambda _b: RD.DLinkJsonRpcDriver(port=d_srv.port))
                self.assertTrue(mgr.apply("127.0.0.1", "dlink", "admin", "secret", "192.168.1.50")["ok"])
                self.assertEqual(d_state["servers"], {"1": "192.168.1.50"})

                max_p = next(p for p in SPEAKER_PROFILES if p.platform == "yandexmax")
                helper = TestSpeakerEmulation()
                res, _host, _urls, _snap = helper._run_speaker_scenario(
                    max_p,
                    on_finish=lambda _final: mgr.restore(),
                )
                self.assertEqual(res["job"]["state"], "error")
                self.assertEqual(d_state["servers"], {"1": "9.9.9.9"})
        finally:
            d_srv.close()


class TestRouterFreeAutoModeEmulation(unittest.TestCase):
    """Emulate router-free 'auto' mode (targeted DHCP + IPv6 RDNSS) across hard cases."""

    def _build_dhcp_pkt(
        self,
        *,
        mac: bytes,
        msg_type: int,
        xid: int = 0x12345678,
        requested_ip: str = "",
        server_id: str = "",
        ciaddr: str = "0.0.0.0",
        hostname: str = "",
    ) -> bytes:
        hdr = bytearray(236)
        struct.pack_into("!BBBBIHH", hdr, 0, 1, 1, 6, 0, xid, 0, 0x8000)
        hdr[12:16] = socket.inet_aton(ciaddr)
        hdr[28:34] = mac
        opts = bytearray(b"\x63\x82\x53\x63")
        opts.extend(bytes([53, 1, msg_type]))
        if requested_ip:
            opts.extend(bytes([50, 4]) + socket.inet_aton(requested_ip))
        if server_id:
            opts.extend(bytes([54, 4]) + socket.inet_aton(server_id))
        if hostname:
            hb = hostname.encode("utf-8")
            opts.extend(bytes([12, len(hb)]) + hb)
        opts.append(255)
        pkt = bytes(hdr) + bytes(opts)
        return pkt + b"\x00" * max(0, 300 - len(pkt))

    def test_fast_router_dhcp_lost_but_rdnss_36_ula_wins_unbound_98pct(self):
        """Even when D-Link/Keenetic/Rostelecom wins DHCP race, 36 ULA RDNSS hits eQuasar >98%."""
        from provisioner.equasar import targeted_dhcp as TD
        from provisioner.equasar import targeted_rdnss as TR
        import random

        logs: list[str] = []
        mac = bytes.fromhex("3c0b4fdd51f2")
        srv = TD.TargetedDhcpServer(
            target_ip="192.168.0.114",
            local_ip="192.168.0.160",
            gateway_ip="192.168.0.1",
            target_mac="3c:0b:4f:dd:51:f2",
            log_fn=logs.append,
        )
        sent_replies: list[bytes] = []
        srv._send_reply = lambda payload, _req: (sent_replies.append(payload), (["255.255.255.255"], []))[1]

        # Fast router wins DHCP race (server_id = 192.168.0.1)
        srv._handle_packet(self._build_dhcp_pkt(mac=mac, msg_type=TD.DHCP_DISCOVER))
        srv._handle_packet(
            self._build_dhcp_pkt(mac=mac, msg_type=TD.DHCP_REQUEST, requested_ip="192.168.0.115", server_id="192.168.0.1")
        )
        self.assertEqual(srv.target_ip, "192.168.0.115")
        self.assertTrue(any("ответил быстрее" in ln for ln in logs))

        # Meanwhile RDNSS advertises 36 ULA DNS servers with router_lifetime=0 (no default-route hijack)
        ra = TR.build_router_advertisement(
            src_mac=bytes.fromhex("aabbccddeeff"),
            dns_ipv6=TR.ULA_SERVER_IPS,
            router_lifetime=0,
            rdnss_lifetime=120,
            prefix=TR.ULA_PREFIX,
            prefix_len=TR.ULA_PREFIX_LEN,
        )
        self.assertEqual(ra[5], 0x00)
        self.assertEqual(struct.unpack("!H", ra[6:8])[0], 0)
        self.assertEqual(len(TR.ULA_SERVER_IPS), 80)

        # Simulate unbound pool: 4x Yandex hardcoded + 1x router + 80x our ULA
        pool = ["77.88.8.1", "77.88.8.8", "77.88.8.88", "77.88.8.2", "192.168.0.1"] + list(TR.ULA_SERVER_IPS)
        rng = random.Random(42)
        hits = 0
        trials = 200
        for _ in range(trials):
            # quasar sends both A and AAAA lookups (at least one hitting our ULA redirects it)
            c1 = rng.choice(pool)
            c2 = rng.choice(pool)
            if c1 in TR.ULA_SERVER_IPS or c2 in TR.ULA_SERVER_IPS:
                hits += 1
        self.assertGreaterEqual(hits / trials, 0.985, f"hit rate too low: {hits}/{trials}")

        # trigger_burst("dhcp-discover") must send RA immediately (0 ms) before scheduling follow-ups
        sent_now: list[tuple] = []
        adv = TR.TargetedRdnssAdvertiser(
            target_ip="192.168.0.114",
            local_ip="192.168.0.160",
            target_mac="3c:0b:4f:dd:51:f2",
            log_fn=lambda _m: None,
        )
        adv._started = True
        adv._broadcast_targets = lambda *a, **kw: sent_now.append((a, kw))  # type: ignore[method-assign]
        adv.trigger_burst("dhcp-discover")
        self.assertEqual(len(sent_now), 1)

    def test_slaac_private_link_local_learned_from_rs_slla(self):
        """Speakers using RFC 7217 slaac private link-local are auto-learned via ICMPv6 RS Option 1."""
        from provisioner.equasar import targeted_rdnss as TR

        target_mac = bytes.fromhex("3c0b4fdd51f2")
        rs_pkt = struct.pack("!BBHI", TR.ICMPV6_ROUTER_SOLICITATION, 0, 0, 0) + b"\x01\x01" + target_mac
        self.assertEqual(TR.parse_rs_slla_mac(rs_pkt), target_mac)

        logs: list[str] = []
        adv = TR.TargetedRdnssAdvertiser("192.168.0.115", "192.168.0.160", target_mac="3c:0b:4f:dd:51:f2", log_fn=logs.append)
        adv._started = True
        adv._target_addrs = [TR.mac_to_eui64_link_local(target_mac)]
        adv._target_addr_set = set(adv._target_addrs)
        sent_to: list[str] = []
        adv._send_ra = lambda target_ll, *args, **kwargs: (sent_to.append(target_ll), True)[1]

        private_ll = "fe80::9a12:34ff:fe56:7890"
        self.assertTrue(adv._handle_rs_packet(rs_pkt, private_ll))
        self.assertIn(private_ll, adv._target_addr_set)
        self.assertIn(private_ll, sent_to)

        # Unrelated device RS with different MAC must be ignored
        other_rs = struct.pack("!BBHI", TR.ICMPV6_ROUTER_SOLICITATION, 0, 0, 0) + b"\x01\x01" + bytes.fromhex("112233445566")
        self.assertFalse(adv._handle_rs_packet(other_rs, "fe80::1111:2222:3333:4444"))

    def test_factory_reset_ip_change_and_unknown_mac_auto_bind(self):
        """After factory reset (IP jump .114 -> .115, MAC missing at start), DHCP learns MAC & binds RDNSS."""
        from provisioner.equasar import targeted_dhcp as TD
        from provisioner.equasar import targeted_rdnss as TR

        bound: list[bytes] = []
        srv = TD.TargetedDhcpServer(
            target_ip="192.168.0.114",
            local_ip="192.168.0.160",
            gateway_ip="192.168.0.1",
            target_mac="",
            log_fn=lambda _m: None,
            on_mac_learned_fn=bound.append,
        )
        srv._send_reply = lambda _p, _r: (["255.255.255.255"], [])
        mac = bytes.fromhex("3c0b4fdd51f2")
        srv._handle_packet(self._build_dhcp_pkt(mac=mac, msg_type=TD.DHCP_DISCOVER, hostname="yandex-mini2"))
        self.assertEqual(bound, [mac])
        self.assertEqual(srv.target_mac, mac)

        # Verify RDNSS can start without MAC and accept dynamic set_target_mac later
        adv = TR.TargetedRdnssAdvertiser("192.168.0.114", "192.168.0.160", target_mac="", log_fn=lambda _m: None)
        adv._started = True
        adv._iface = ""
        adv._send_ra = lambda *_a, **_k: True
        with mock.patch.object(TR, "discover_target_link_local_ipv6", return_value=[TR.mac_to_eui64_link_local(mac)]):
            self.assertTrue(adv.set_target_mac(mac))
        self.assertIn(TR.mac_to_eui64_link_local(mac), adv._target_addr_set)

    def test_tls_alert_filtering_ignores_unrelated_lan_devices(self):
        """A phone (192.168.0.168) hitting port 443 must not trigger speaker 'fresh firmware' alert."""
        with tempfile.TemporaryDirectory() as td:
            work = Path(td) / "equasar"
            log_dir = work / "log"
            log_dir.mkdir(parents=True, exist_ok=True)
            stand_log = log_dir / "stand.log"
            stand_log.write_text(
                "[*] DNS сервер слушает UDP 53\n"
                "[*] Локальный IPv6 RDNSS активен\n"
                "[TLS!] 192.168.0.168: SSLError(1, '[SSL: TLSV1_ALERT_UNKNOWN_CA] tlsv1 alert unknown ca')\n",
                encoding="utf-8",
            )
            ctrl = ZP.RootStandController()
            ctrl._work_dir = work
            ctrl._running = True
            ctrl._target_ip = "192.168.0.115"
            ctrl._local_ip_override = "192.168.0.160"
            with mock.patch.object(ZP, "detect_router_info", return_value={"brand": "other", "detected": False, "router_ip": "192.168.0.1"}):
                st = ctrl.status_unlocked()
            self.assertFalse(st["tls_cert_rejected"])

            # Now append a real alert from the speaker's IPv6 ULA address
            with stand_log.open("a", encoding="utf-8") as fh:
                fh.write("[TLS!] fd42:7a68:6f72:6100:e757:fee8:e3f2:d630: SSLError(1, '[SSL: TLSV1_ALERT_UNKNOWN_CA] tlsv1 alert unknown ca')\n")
            with mock.patch.object(ZP, "detect_router_info", return_value={"brand": "other", "detected": False, "router_ip": "192.168.0.1"}):
                st2 = ctrl.status_unlocked()
            self.assertTrue(st2["tls_cert_rejected"])
            self.assertEqual(st2["tls_cert_reason"], "unknown_ca")

    def test_vpn_fake_ip_198_18_filtered_from_lan_detection(self):
        """When Clash/sing-box TUN returns 198.18.0.1, detect_lan_ip and local_ips pick real LAN IPv4."""
        import zhora_config as ZC

        class FakeUdp:
            def __init__(self, *_a, **_k):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *_a):
                pass
            def settimeout(self, _t):
                pass
            def connect(self, _addr):
                pass
            def getsockname(self):
                return ("198.18.0.1", 54321)

        with (
            mock.patch.object(ZC.socket, "socket", FakeUdp),
            mock.patch.object(ZC.sys, "platform", "darwin"),
            mock.patch.object(ZC.subprocess, "run", return_value=mock.Mock(stdout="192.168.0.160\n")),
        ):
            self.assertEqual(ZC.detect_lan_ip("192.168.0.115"), "192.168.0.160")

        with (
            mock.patch.dict(os.environ, {"EQUASAR_LOCAL_IP": ""}, clear=False),
            mock.patch.object(EQ, "LOCAL_IP", "198.18.0.1"),
            mock.patch.object(EQ, "_local_ip", return_value="198.18.0.1"),
            mock.patch.object(EQ, "_interface_ipv4s", return_value=["198.18.0.1", "192.168.0.160"]),
            mock.patch.object(EQ.socket, "gethostbyname_ex", return_value=("mac", [], ["198.18.0.1"])),
        ):
            self.assertEqual(EQ.local_ips()[0], "192.168.0.160")

    def test_rostelecom_oem_routers_detected_and_dlink_priority(self):
        """All common Rostelecom OEM shells classify accurately; D-Link-based stays auto-DNS."""
        samples = [
            ("zte", "http://192.168.1.1/", "<html><title>Eltex NTU-RG-1421G</title></html>"),
            ("zte", "http://192.168.1.1/", "<html><title>Sagemcom F@st 5655v2</title></html>"),
            ("zte", "http://192.168.1.1/", "<html><title>Iskratel Innbox G92</title></html>"),
            ("zte", "http://192.168.1.1/", "<html><title>RT-GM-4 Sercomm</title></html>"),
            ("zte", "http://192.168.1.1/", "<html><title>ZTE F680</title></html>"),
            ("dlink", "http://192.168.0.1/", "<html><title>Rostelecom D-Link DIR-842</title></html>"),
        ]
        for expected_brand, url, body in samples:
            with self.subTest(body=body):
                info = ZP.classify_router_response("192.168.1.1", url, {}, body)
                self.assertEqual(info["brand"], expected_brand)
                self.assertEqual(info["auto_dns_supported"], expected_brand == "dlink")

    def test_factory_reset_cold_start_learns_yandex_oui_without_hostname(self):
        """Cold-start factory speaker (no hostname, empty ARP) is learned by Yandex OUI in DHCP and RS."""
        from provisioner.equasar import targeted_dhcp as TD
        from provisioner.equasar import targeted_rdnss as TR

        for ymac in ("3c:0b:4f:dd:51:f2", "b8:87:6e:11:22:33", "ac:ba:c0:aa:bb:cc"):
            self.assertTrue(TD.is_yandex_mac(ymac))
        self.assertFalse(TD.is_yandex_mac("aa:bb:cc:11:22:33"))

        # DHCP DISCOVER without hostname / requested_ip
        learned = []
        srv = TD.TargetedDhcpServer(
            target_ip="192.168.0.115",
            local_ip="192.168.0.104",
            gateway_ip="192.168.0.1",
            target_mac="",
            log_fn=lambda _m: None,
            on_mac_learned_fn=learned.append,
        )
        foreign_pkt = TD.parse_dhcp_packet(
            self._build_dhcp_pkt(mac=TD.parse_mac("aa:bb:cc:11:22:33"), msg_type=1, requested_ip="", hostname="")
        )
        self.assertIsNotNone(foreign_pkt)
        self.assertFalse(srv._matches_target(foreign_pkt))
        self.assertEqual(learned, [])

        speaker_mac = "3c:0b:4f:dd:51:f2"
        speaker_mac_b = TD.parse_mac(speaker_mac)
        speaker_pkt = TD.parse_dhcp_packet(
            self._build_dhcp_pkt(mac=speaker_mac_b, msg_type=1, requested_ip="", hostname="")
        )
        self.assertIsNotNone(speaker_pkt)
        self.assertTrue(srv._matches_target(speaker_pkt))
        self.assertEqual(srv.target_mac, speaker_mac_b)
        self.assertEqual(learned, [speaker_mac_b])

        # ICMPv6 RS with slaac private link-local + Option 1 SLLA
        logs = []
        sent_ra = []
        adv = TR.TargetedRdnssAdvertiser(
            target_ip="192.168.0.115",
            local_ip="192.168.0.104",
            target_mac="",
            log_fn=logs.append,
        )
        adv._send_ra = lambda dst, *a, **kw: sent_ra.append(dst) or True  # type: ignore[method-assign]
        adv.trigger_burst = lambda *a, **kw: None  # type: ignore[method-assign]

        foreign_rs = bytes([TR.ICMPV6_ROUTER_SOLICITATION, 0, 0, 0, 0, 0, 0, 0, 1, 1]) + TD.parse_mac("aa:bb:cc:11:22:33")
        self.assertFalse(adv._handle_rs_packet(foreign_rs, "fe80::1234:5678:9abc:def0"))
        self.assertEqual(sent_ra, [])

        private_ll = "fe80::9c69:2ed9:f8c2:dd95"
        speaker_rs = bytes([TR.ICMPV6_ROUTER_SOLICITATION, 0, 0, 0, 0, 0, 0, 0, 1, 1]) + speaker_mac_b
        self.assertTrue(adv._handle_rs_packet(speaker_rs, private_ll))
        self.assertEqual(adv.target_mac, speaker_mac_b)
        self.assertEqual(sent_ra, [private_ll])
        self.assertIn(private_ll, adv._target_addr_set)
        self.assertIn(TR.mac_to_eui64_link_local(speaker_mac_b), adv._target_addr_set)
        self.assertTrue(any("learned Yandex speaker via RS SLLA OUI" in ln for ln in logs))

    def test_factory_ota_guards_premature_adb_and_dhcp_ack_timestamp(self):
        """OTA-FACTORY pauses premature ADB detection until non-factory firmware checks in; timestamped ACK matches."""
        with tempfile.TemporaryDirectory() as td:
            work_dir = Path(td)
            log_dir = work_dir / "log"
            log_dir.mkdir(parents=True, exist_ok=True)
            stand_log = log_dir / "stand.log"
            (log_dir / "dns.log").write_text("", encoding="utf-8")
            (log_dir / "local.log").write_text("", encoding="utf-8")

            ctrl = ZP.RootStandController()
            ctrl._work_dir = work_dir
            ctrl._stand_log_offset = 0
            ctrl._dns_log_offset = 0
            ctrl._local_log_offset = 0
            ctrl._target_ip = "192.168.0.115"
            ctrl._local_ip_override = "192.168.0.104"

            stand_log.write_text(
                "[dhcp] 16:56:09.058 ACK -> 192.168.0.114 (DNS=192.168.0.104, lease=300s)\n"
                "  >>> [OTA-FACTORY] yandexmini_2 (0.18.1.23.FACTORY) -> автоматически отдаю проверенную 0.369.1.46 <<<\n",
                encoding="utf-8",
            )
            self.assertTrue(ctrl._is_factory_ota_in_progress())
            with mock.patch.object(ZP, "detect_router_info", return_value={"detected": False, "router_ip": "192.168.0.1"}):
                st = ctrl.status_unlocked()
            self.assertTrue(st["dhcp_ack_seen"])

            with stand_log.open("a", encoding="utf-8") as fh:
                fh.write(
                    "[192.168.0.114] GET /get_sync_info?device_id=M1&platform=yandexmini_2"
                    "&version=0.369.1.46.4778262943.20261013.299 UA=- -> 200\n"
                )
            self.assertFalse(ctrl._is_factory_ota_in_progress())

    def test_remount_rw_snippet_checks_proc_mounts(self):
        """Remount helper checks /proc/mounts for ro mount option (BusyBox [ -w ] lies as root)."""
        sn = ZP._remount_rw_snippet("/etc/init.d", "_WAS_RO")
        self.assertIn("/proc/mounts", sn)
        self.assertIn("(^|,)ro(,|$)", sn)
        self.assertIn("[ ! -w /etc/init.d ]", sn)
        self.assertIn("mount -o remount,rw / && _WAS_RO=1", sn)


class _FakeUpstreamResp:
    def __init__(self, status: int = 200):
        self.status = status


class _VirtualStationTransport:
    """Cross-platform (Windows/macOS/Linux) stateful virtual Yandex Station emulator."""

    def __init__(self, profile: SpeakerProfile, base_dir: Path, *, legacy_cucumber_rm: bool = False):
        self.profile = profile
        self.kind = "adb"
        self.host = "192.0.2.50"
        self.port = 5555
        self.base_dir = base_dir
        self.legacy_cucumber_rm = legacy_cucumber_rm
        self.root_ro = profile.rootfs_ro_default
        self.files: dict[str, bytes] = {}
        self.immutable: set[str] = set()
        self.running_daemons: set[str] = {"updatesd"} if profile.os_type == "buildroot" else set()
        self.commands: list[str] = []
        self.reboots = 0
        self.ssh_mode = ""
        self._init_fs()

    def _init_fs(self) -> None:
        p = self.profile
        if p.os_type == "android":
            self.files["/system/build.prop"] = f"ro.product.device={p.platform}\n".encode()
            return
        self.files["/system/vendor/quasar/launch.json"] = _SAMPLE_LAUNCH_JSON.encode()
        self.files["/system/vendor/quasar/ota_script.pub"] = b"-----BEGIN RSA PUBLIC KEY-----\nORIG\n-----END RSA PUBLIC KEY-----\n"
        self.files["/system/vendor/quasar/device_ota_update.sh"] = b"#!/bin/sh\necho stock ota\n"
        self.files["/system/vendor/quasar/version"] = (p.version + "\n").encode()
        self.files["/system/vendor/quasar/quasar.cfg"] = _SAMPLE_QUASAR_CFG.encode()
        self.files["/data/quasar/data/spotter.json"] = _SAMPLE_SPOTTER_JSON.encode()
        if p.marker_style == "underscore":
            self.files["/system/vendor/quasar/activate_adb.sh"] = (
                b"#!/bin/sh\ntouch /data/quasar_activate_adb_quasmodrom\n"
            )
        elif self.legacy_cucumber_rm:
            # Mirrors real cucumber 0.369.1.46 activate_adb.sh: dir style + legacy rm -f cleanup!
            self.files["/system/vendor/quasar/activate_adb.sh"] = (
                b"#!/bin/sh\n"
                b'export MARKER_QUASMODROM="/data/quasar/activate_adb_quasmodrom"\n'
                b'export MARKER_NETWORK="/data/quasar/activate_network_adb"\n'
                b"rm -f /data/quasar_activate_adb_quasmodrom\n"
                b"rm -f /data/quasar_activate_network_adb\n"
            )
        else:
            self.files["/system/vendor/quasar/activate_adb.sh"] = (
                b"#!/bin/sh\ntouch /data/quasar/activate_adb_quasmodrom\n"
            )
        if p.wakeword_supported:
            self.files["/system/vendor/quasar/spotter_models/activation/alisa/flags.txt"] = (
                b"version stock-1.0\nspotter-npu-model-path model.tflite\n"
            )
            self.files["/system/vendor/quasar/spotter_models/activation/alisa/words.txt"] = "алиса 0\n".encode()
            self.files["/system/vendor/quasar/spotter_models/activation/alisa/model.tflite"] = b"TFL3STOCK"
        else:
            self.files["/system/vendor/quasar/spotter_models/activation/alisa/flags.txt"] = b"version stock-legacy\n"
            self.files["/system/vendor/quasar/spotter_models/activation/alisa/words.txt"] = "алиса 0\n".encode()

    def close(self) -> None:
        pass

    def push_bytes(self, data: bytes, remote_path: str, mode: int = 0o644) -> None:
        self.files[remote_path] = bytes(data)

    def pull_bytes(self, remote_path: str) -> bytes:
        if remote_path not in self.files:
            raise FileNotFoundError(remote_path)
        return self.files[remote_path]

    def _marker_style(self) -> str:
        act = self.files.get("/system/vendor/quasar/activate_adb.sh", b"").decode("utf-8", "replace")
        if "/data/quasar/activate_adb" in act:
            return "dir"
        if "/data/quasar_activate_adb_quasmodrom" in self.files or "quasar_activate_adb" in act:
            return "underscore"
        return "dir"

    def run(self, cmd: str, timeout: float = 30.0) -> tuple[int, str]:
        self.commands.append(cmd)
        c = cmd.strip()

        if "UID=$(id -u" in c and "MARKER_STYLE" in c:
            p = self.profile
            if p.os_type == "android":
                return 0, "\n".join([
                    "UID=0",
                    f"ARCH={p.arch}",
                    "OS_TYPE=android",
                    "VERSION_FULL=",
                    "FREE_KB=524288",
                    "MARKER_STYLE=dir",
                    "OTA_STUB=0",
                    "UPDATESD=0",
                    "SSH_INIT=0",
                    "SSH_RUN=0",
                    "QB_INST=0",
                    "QB_HEALTHY=0",
                    "SOL_INST=0",
                    "SOL_RUN=0",
                    "SOL_KEY=0",
                    "SA_INST=0",
                    "SA_RUN=0",
                    "WW_SUP=0",
                    "WW_INST=0",
                    "WW_VER=",
                ])
            ota_stub = 1 if b"disabled by yandex-noupdate" in self.files.get("/system/vendor/quasar/device_ota_update.sh", b"") else 0
            updatesd = 1 if b"--updatesd" in self.files.get("/system/vendor/quasar/launch.json", b"") else 0
            ssh_init = 1 if "/etc/init.d/S99zdropbear" in self.files else 0
            ssh_run = 1 if "dropbear" in self.running_daemons else 0
            qb_inst = 1 if "/data/opt/quasar-bridge/app/control.sh" in self.files else 0
            qb_healthy = 1 if "quasar-bridge" in self.running_daemons else 0
            sa_inst = 1 if ("/data/opt/zhora-standalone/zhora-standalone" in self.files or "/bkupgrade/data/local/opt/zhora-standalone/zhora-standalone" in self.files) else 0
            sa_run = 1 if "zhora-standalone" in self.running_daemons else 0
            sol_inst = 1 if ("/bkupgrade/data/local/opt/soloist/bin/soloist" in self.files or "/data/opt/soloist/bin/soloist" in self.files) else 0
            sol_run = 1 if "soloist" in self.running_daemons else 0
            ww_sup = 1 if p.wakeword_supported else 0
            flags_txt = self.files.get("/system/vendor/quasar/spotter_models/activation/alisa/flags.txt", b"").decode("utf-8", "replace")
            ww_inst = 1 if "zhora" in flags_txt.lower() else 0
            return 0, "\n".join([
                "UID=0",
                f"ARCH={p.arch}",
                f"OS_TYPE={p.os_type}",
                f"VERSION_FULL={p.version}",
                f"FREE_KB={p.data_quota_kb}",
                f"MARKER_STYLE={self._marker_style()}",
                f"OTA_STUB={ota_stub}",
                f"UPDATESD={updatesd}",
                f"SSH_INIT={ssh_init}",
                f"SSH_RUN={ssh_run}",
                f"QB_INST={qb_inst}",
                f"QB_HEALTHY={qb_healthy}",
                f"SOL_INST={sol_inst}",
                f"SOL_RUN={sol_run}",
                "SOL_KEY=0",
                f"SA_INST={sa_inst}",
                f"SA_RUN={sa_run}",
                f"WW_SUP={ww_sup}",
                f"WW_INST={ww_inst}",
                f"WW_VER={'zhora-1.0' if ww_inst else ''}",
            ])

        if c == "id -u":
            return 0, "0\n"
        if c == "uname -m":
            return 0, self.profile.arch + "\n"
        if "echo /bkupgrade/data/local/opt/zhora-standalone" in c:
            return 0, ("/data/opt/zhora-standalone\n" if self.profile.separate_data else "/bkupgrade/data/local/opt/zhora-standalone\n")
        if "echo /bkupgrade/data/local/opt/soloist" in c:
            return 0, ("/data/opt/soloist\n" if self.profile.separate_data else "/bkupgrade/data/local/opt/soloist\n")
        if "df -k" in c:
            return 0, f"Filesystem 1K-blocks Used Available Use% Mounted on\n/dev/data {self.profile.data_quota_kb} 10240 {self.profile.data_quota_kb - 10240} 10% /data\n"
        if "mount -o remount,rw" in c:
            self.root_ro = False
        if "chattr +i" in c:
            for m in re.findall(r"(/data/(?:quasar/)?(?:quasar_)?activate_(?:adb_quasmodrom|network_adb))", c):
                self.files[m] = b""
                self.immutable.add(m)
            return 0, ""
        if "zhora-adb-guard" in c:
            act = self.files.get("/system/vendor/quasar/activate_adb.sh", b"#!/bin/sh\n").decode("utf-8", "replace")
            if "zhora-adb-guard" not in act:
                lines = act.splitlines(True)
                self.files["/system/vendor/quasar/activate_adb.sh"] = (
                    lines[0] + 'case "$*" in *deactivate*) exit 0 ;; esac # zhora-adb-guard\n' + "".join(lines[1:])
                ).encode()
            return 0, ""
        if "sh /data/opt/yandex-noupdate.sh status" in c:
            return 0, "== статус обновлений ==\nlaunch.json : updatesd убран\napplier : заглушён\nota key : подменён\n"
        if "sh /data/opt/yandex-noupdate.sh" in c:
            self.files["/system/vendor/quasar/ota_script.pub"] = b"DUMMY_PUB"
            self.files["/system/vendor/quasar/device_ota_update.sh"] = b"#!/bin/sh\n# disabled by yandex-noupdate.sh\nexit 0\n"
            self.files["/system/vendor/quasar/launch.json"] = b'{"tasks":[{"name":"mediad","args":["--mediad"]},{"name":"platformd","args":["--platformd"]}]}\n'
            self.running_daemons.discard("updatesd")
            return 0, "[*] ГОТОВО"
        if "/etc/init.d/S99zdropbear restart" in c:
            init_txt = self.files.get("/etc/init.d/S99zdropbear", b"").decode("utf-8", "replace")
            self.ssh_mode = "-s" if " -s" in init_txt else "-B"
            self.running_daemons.add("dropbear")
            return 0, ""
        if "[ -x /data/opt/bin/dropbear ]" in c:
            return (0, "") if "/data/opt/bin/dropbear" in self.files else (1, "")
        if "dropbearkey -t ed25519" in c:
            self.files["/data/opt/etc/dropbear/hk_ed25519"] = b"HOSTKEY"
            return 0, ""
        if "install.sh" in c and ("zhora-qb" in c or "quasar-bridge" in c):
            self.files["/data/opt/quasar-bridge/app/control.sh"] = b"#!/bin/sh\nexit 0\n"
            self.files["/data/opt/quasar-bridge/app/bin/quasar-bridge"] = b"QB"
            self.running_daemons.add("quasar-bridge")
            return 0, "Bridge started and healthy\n"
        if "install.sh" in c and "soloist" in c:
            base = "/data/opt/soloist" if self.profile.separate_data else "/bkupgrade/data/local/opt/soloist"
            self.files[f"{base}/bin/soloist"] = b"SOL"
            self.running_daemons.add("soloist")
            return 0, "install: kit verified\n"
        if "cp " in c and "flags.txt" in c:
            self.files["/system/vendor/quasar/spotter_models/activation/alisa/flags.txt"] = b"version ru-RU-custom-zhora-1.0\n"
            return 0, ""
        if "mv " in c and "flags.txt" in c:
            self.files["/system/vendor/quasar/spotter_models/activation/alisa/flags.txt"] = b"version ru-RU-custom-zhora-1.0\n"
            return 0, ""
        if "control.sh" in c and "apply" in c:
            return 0, "applied\n"
        if "control.sh" in c and "check-backends" in c:
            return 0, "ok\n"
        if "S98zhora-standalone" in c and ("start" in c or "restart" in c):
            self.running_daemons.add("zhora-standalone")
            return 0, ""
        if "sha256sum" in c and "zhora-standalone" in c:
            return 0, ""
        if "soloist" in c and "install.sh" in c:
            base = "/data/opt/soloist" if self.profile.separate_data else "/bkupgrade/data/local/opt/soloist"
            self.files[f"{base}/bin/soloist"] = b"SOL"
            self.running_daemons.add("soloist")
            return 0, "install: kit verified\n"
        if "S97soloist" in c:
            self.running_daemons.add("soloist")
            return 0, ""
        if "spotter_models/activation/alisa" in c or "flags.txt" in c:
            return 0, ""
        if c == "reboot" or c.startswith("reboot ") or "reboot </dev/null" in c:
            self.reboots += 1
            return 0, ""
        if "echo ro" in c and "echo rw" in c:
            return 0, ("ro\n" if self.root_ro else "rw\n")
        return 0, ""


class TestMultiStationFullE2E(unittest.TestCase):
    """Cross-platform (Windows/macOS/Linux) full E2E checks across all Yandex Station platforms."""

    def test_equasar_real_tls_dns_ota_factory_to_target_all_5_platforms(self):
        import ssl

        # Locate real eQuasar cert/key pair (matches AAA Certificate Services root in real firmwares)
        cert_candidates = [
            Path(os.environ.get("APPDATA", "")) / "StationZhora" / "equasar" / "certs",
            ROOT.parent / "zhora_mirror_backup" / "equasar-certs",
        ]
        cert_dir = next(
            (d for d in cert_candidates if (d / "fullchain.pem").is_file() and (d / "quasar-all.key").is_file()),
            None,
        )
        if cert_dir is None:
            self.skipTest("eQuasar certs not cached locally")

        def build_dns_query(host: str) -> bytes:
            hdr = struct.pack("!HHHHHH", 0xBEEF, 0x0100, 1, 0, 0, 0)
            qname = b"".join(bytes([len(lbl)]) + lbl.encode("ascii") for lbl in host.split(".")) + b"\x00"
            return hdr + qname + struct.pack("!HH", 1, 1)

        def parse_dns_a_answer(resp: bytes) -> str:
            self.assertGreaterEqual(len(resp), 12)
            txid, flags, qd, an = struct.unpack("!HHHH", resp[:8])
            self.assertEqual(txid, 0xBEEF)
            self.assertEqual(flags & 0x8000, 0x8000)
            self.assertGreaterEqual(an, 1)
            # Last 4 bytes of single A record response are the IPv4 address
            return socket.inet_ntoa(resp[-4:])

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), EQ.EquasarHandler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(cert_dir / "fullchain.pem"), str(cert_dir / "quasar-all.key"))
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()

        log_buf = io.StringIO()
        client_ctx = ssl.create_default_context()
        client_ctx.check_hostname = False
        client_ctx.verify_mode = ssl.CERT_NONE

        def fake_upstream(self_h, host, ip, body, hdrs):
            if "get_sync_info" in self_h.path:
                return _FakeUpstreamResp(200), json.dumps({"status": "ok", "config": {"system_config": {}}}).encode()
            return _FakeUpstreamResp(200), b'{"status":"ok","message":"allvalid"}'

        try:
            with (
                tempfile.TemporaryDirectory() as td,
                mock.patch.object(EQ, "BASE_DIR", td),
                mock.patch.object(EQ, "LOCAL_IP", "127.0.0.1"),
                mock.patch.object(EQ, "local_ips", return_value=["127.0.0.1"]),
                mock.patch.object(EQ, "COLUMN_IPS", {"192.168.0.50"}),
                mock.patch.object(EQ, "MODE_PASSTHROUGH", False),
                mock.patch.object(EQ, "MODE_OTA_ONLY", False),
                mock.patch.object(EQ, "SYNC_LOCAL", False),
                mock.patch.object(EQ, "OTA_FILE", None),
                mock.patch.object(EQ.EquasarHandler, "_upstream", fake_upstream),
                mock.patch.object(EQ, "log_local", lambda msg: None),
                mock.patch.object(EQ, "log_yandex", lambda msg: None),
                mock.patch("sys.stdout", log_buf),
            ):
                # 1. DNS A spoofing check (hotspot client -> 192.168.137.1; LAN client -> LOCAL_IP)
                for qhost in ("quasar.yandex.net", "quasar.yandex.ru", "scbh.yandex.net"):
                    ans_hs = EQ._dns_handle(build_dns_query(qhost), "192.168.137.42", "192.168.137.1")
                    self.assertEqual(parse_dns_a_answer(ans_hs), "192.168.137.1", qhost)
                    ans_lan = EQ._dns_handle(build_dns_query(qhost), "192.168.0.50", "127.0.0.1")
                    self.assertEqual(parse_dns_a_answer(ans_lan), "127.0.0.1", qhost)

                # 2. Full HTTPS factory -> target firmware -> block newer OTA -> inject ADB check for all 5 platforms
                factory_versions = {
                    "yandexmini_2": "0.18.1.23.1873300118.20230810.factory-4.FACTORY.factory",
                    "yandexmicro": "0.18.1.23.1873300118.20230810.factory-4.FACTORY.factory",
                    "yandexmidi": "0.18.1.23.1873300118.20230810.factory-4.FACTORY.factory",
                    "cucumber": "0.18.1.23.1873300118.20230810.factory-4.FACTORY.factory",
                    "yandexmini": "1.3.0.1.0.20200101",
                }
                for plat, offer in EQ.OFFICIAL_OTA_OFFERS.items():
                    with self.subTest(platform=plat):
                        fac_ver = factory_versions[plat]
                        target_ver = offer["version"]
                        conn = http.client.HTTPSConnection("127.0.0.1", port, context=client_ctx, timeout=5)
                        try:
                            # Factory /register -> allvalid
                            conn.request("POST", f"/register?device_id=EMU1&platform={plat}&firmware_version={fac_ver}", headers={"User-Agent": f"{plat}/{fac_ver}", "Host": "quasar.yandex.net"})
                            r = conn.getresponse()
                            body = json.loads(r.read().decode("utf-8"))
                            self.assertEqual(r.status, 200)
                            self.assertEqual(body.get("message"), "allvalid")

                            # Factory /check_updates -> offers compatible OFFICIAL_OTA_OFFERS[plat]
                            conn.request("GET", f"/check_updates?device_id=EMU1&platform={plat}&version={fac_ver}", headers={"User-Agent": f"{plat}/{fac_ver}", "Host": "quasar.yandex.net"})
                            r = conn.getresponse()
                            ota = json.loads(r.read().decode("utf-8"))
                            self.assertEqual(r.status, 200)
                            self.assertTrue(ota.get("hasUpdate"))
                            self.assertEqual(ota.get("version"), target_ver)
                            self.assertEqual(ota.get("crc32"), offer["crc32"])
                            self.assertTrue(str(ota.get("downloadUrl", "")).startswith("https://"))
                            self.assertTrue(str(ota.get("fallbackUrl", "")).startswith("https://"))

                            # After reboot into target_ver: /check_updates -> hasUpdate:false (blocks stock upgrade!)
                            conn.request("GET", f"/check_updates?device_id=EMU1&platform={plat}&version={target_ver}", headers={"User-Agent": f"{plat}/{target_ver}", "Host": "quasar.yandex.net"})
                            r = conn.getresponse()
                            ota2 = json.loads(r.read().decode("utf-8"))
                            self.assertEqual(r.status, 200)
                            self.assertFalse(ota2.get("hasUpdate"))

                            # /get_sync_info -> injects adbd remoteActivation=true & network=true
                            conn.request("GET", f"/get_sync_info?device_id=EMU1&platform={plat}&version={target_ver}", headers={"User-Agent": f"{plat}/{target_ver}", "Host": "quasar.yandex.net"})
                            r = conn.getresponse()
                            sync = json.loads(r.read().decode("utf-8"))
                            self.assertEqual(r.status, 200)
                            adbd = sync["config"]["system_config"]["adbd"]
                            self.assertTrue(adbd["remoteActivation"])
                            self.assertTrue(adbd["network"])
                        finally:
                            conn.close()

            tl = ZP.parse_stand_firmware_timeline(log_buf.getvalue(), "")
            self.assertTrue(tl["served_ota_version"])
            actions = [e["action"] for e in tl["ota_requests"]]
            self.assertIn("factory_offer", actions)
            self.assertIn("none", actions)
        finally:
            server.shutdown()
            server.server_close()

    def test_equasar_unknown_old_rollback_versions_upgrade_to_target_and_newer_stay_blocked(self):
        import ssl

        # Direct unit checks for _parse_firmware_tuple
        self.assertEqual(EQ._parse_firmware_tuple("0.369.1.46.4778262943.20261013.299"), (0, 369, 1, 46))
        self.assertEqual(EQ._parse_firmware_tuple("v0.25.4"), (0, 25, 4, 0))
        self.assertEqual(EQ._parse_firmware_tuple("1.45"), (1, 45, 0, 0))
        self.assertIsNone(EQ._parse_firmware_tuple(""))
        self.assertIsNone(EQ._parse_firmware_tuple("unknown"))
        self.assertIsNone(EQ._parse_firmware_tuple("v1"))

        unknown_old_versions = {
            "yandexmini_2": [
                "0.12.0.1.20210101",
                "0.25.4.8",
                "0.150.2.10.9999999",
                "0.369.1.45.9999999",
            ],
            "yandexmicro": [
                "0.22.1.5",
                "0.120.0.1",
                "0.369.1.47.12345",
            ],
            "yandexmidi": [
                "0.19.3.1",
                "0.210.0.0",
            ],
            "cucumber": [
                "0.20.0.1",
                "0.180.5.2",
            ],
            "yandexmini": [
                "0.99.0.0",
                "1.45.2.10.20220101",
                "1.369.4.45.9999",
            ],
        }
        same_or_newer_versions = {
            "yandexmini_2": [
                EQ.OFFICIAL_OTA_OFFERS["yandexmini_2"]["version"],
                "0.369.1.46.9999999999",
                "0.370.0.1",
                "0.380.1.2",
            ],
            "yandexmicro": [
                EQ.OFFICIAL_OTA_OFFERS["yandexmicro"]["version"],
                "0.369.1.48.999999",
                "0.370.0.1",
            ],
            "yandexmidi": [
                EQ.OFFICIAL_OTA_OFFERS["yandexmidi"]["version"],
                "0.369.1.46.9999999999",
                "0.370.0.1",
                "0.380.1.2",
            ],
            "cucumber": [
                EQ.OFFICIAL_OTA_OFFERS["cucumber"]["version"],
                "0.369.1.46.9999999999",
                "0.370.0.1",
                "0.380.1.2",
            ],
            "yandexmini": [
                EQ.OFFICIAL_OTA_OFFERS["yandexmini"]["version"],
                "1.369.4.46.999999",
                "1.375.0.1",
            ],
        }

        for plat, offer in EQ.OFFICIAL_OTA_OFFERS.items():
            for old_ver in unknown_old_versions[plat]:
                with self.subTest(kind="direct_old", platform=plat, version=old_ver):
                    self.assertTrue(EQ._is_factory_or_too_old(old_ver, plat))
                    self.assertIs(EQ._official_ota_offer(plat, old_ver), offer)
            for cur_ver in same_or_newer_versions[plat]:
                with self.subTest(kind="direct_cur_or_newer", platform=plat, version=cur_ver):
                    self.assertFalse(EQ._is_factory_or_too_old(cur_ver, plat))
                    self.assertIsNone(EQ._official_ota_offer(plat, cur_ver))
            for bad_ver in ("", "unknown"):
                with self.subTest(kind="direct_unparseable", platform=plat, version=bad_ver):
                    self.assertFalse(EQ._is_factory_or_too_old(bad_ver, plat))
                    self.assertIsNone(EQ._official_ota_offer(plat, bad_ver))

        # Full real-TLS /check_updates + /get_sync_info round-trip
        cert_candidates = [
            Path(os.environ.get("APPDATA", "")) / "StationZhora" / "equasar" / "certs",
            ROOT.parent / "zhora_mirror_backup" / "equasar-certs",
        ]
        cert_dir = next(
            (d for d in cert_candidates if (d / "fullchain.pem").is_file() and (d / "quasar-all.key").is_file()),
            None,
        )
        if cert_dir is None:
            self.skipTest("eQuasar certs not cached locally")

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), EQ.EquasarHandler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(cert_dir / "fullchain.pem"), str(cert_dir / "quasar-all.key"))
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()

        client_ctx = ssl.create_default_context()
        client_ctx.check_hostname = False
        client_ctx.verify_mode = ssl.CERT_NONE

        def fake_upstream(self_h, host, ip, body, hdrs):
            if "get_sync_info" in self_h.path:
                return _FakeUpstreamResp(200), json.dumps({"status": "ok", "config": {"system_config": {}}}).encode()
            return _FakeUpstreamResp(200), b'{"status":"ok","message":"allvalid"}'

        try:
            with (
                tempfile.TemporaryDirectory() as td,
                mock.patch.object(EQ, "BASE_DIR", td),
                mock.patch.object(EQ, "LOCAL_IP", "127.0.0.1"),
                mock.patch.object(EQ, "local_ips", return_value=["127.0.0.1"]),
                mock.patch.object(EQ, "COLUMN_IPS", {"192.168.0.50"}),
                mock.patch.object(EQ, "MODE_PASSTHROUGH", False),
                mock.patch.object(EQ, "MODE_OTA_ONLY", False),
                mock.patch.object(EQ, "SYNC_LOCAL", False),
                mock.patch.object(EQ, "OTA_FILE", None),
                mock.patch.object(EQ.EquasarHandler, "_upstream", fake_upstream),
                mock.patch.object(EQ, "log_local", lambda msg: None),
                mock.patch.object(EQ, "log_yandex", lambda msg: None),
                mock.patch("sys.stdout", io.StringIO()),
            ):
                for plat, offer in EQ.OFFICIAL_OTA_OFFERS.items():
                    conn = http.client.HTTPSConnection("127.0.0.1", port, context=client_ctx, timeout=5)
                    try:
                        for old_ver in unknown_old_versions[plat]:
                            with self.subTest(kind="tls_old", platform=plat, version=old_ver):
                                conn.request(
                                    "GET",
                                    f"/check_updates?device_id=EMU2&platform={plat}&version={old_ver}",
                                    headers={"User-Agent": f"{plat}/{old_ver}", "Host": "quasar.yandex.net"},
                                )
                                r = conn.getresponse()
                                ota = json.loads(r.read().decode("utf-8"))
                                self.assertEqual(r.status, 200)
                                self.assertTrue(ota.get("hasUpdate"))
                                self.assertEqual(ota.get("version"), offer["version"])

                        for cur_ver in same_or_newer_versions[plat]:
                            with self.subTest(kind="tls_cur_or_newer", platform=plat, version=cur_ver):
                                conn.request(
                                    "GET",
                                    f"/check_updates?device_id=EMU2&platform={plat}&version={cur_ver}",
                                    headers={"User-Agent": f"{plat}/{cur_ver}", "Host": "quasar.yandex.net"},
                                )
                                r = conn.getresponse()
                                ota = json.loads(r.read().decode("utf-8"))
                                self.assertEqual(r.status, 200)
                                self.assertFalse(ota.get("hasUpdate"))

                                conn.request(
                                    "GET",
                                    f"/get_sync_info?device_id=EMU2&platform={plat}&version={cur_ver}",
                                    headers={"User-Agent": f"{plat}/{cur_ver}", "Host": "quasar.yandex.net"},
                                )
                                r = conn.getresponse()
                                sync = json.loads(r.read().decode("utf-8"))
                                self.assertEqual(r.status, 200)
                                adbd = sync["config"]["system_config"]["adbd"]
                                self.assertTrue(adbd["remoteActivation"])
                                self.assertTrue(adbd["network"])
                    finally:
                        conn.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_all_virtual_stations_full_provisioning_e2e_cross_platform(self):
        fake_tar, fake_sha = _make_fake_qb_tarball("1.2.3-emu")
        downloaded_urls: list[str] = []

        def fake_dl(url: str, timeout: float = 30.0) -> bytes:
            downloaded_urls.append(url)
            if url.endswith(".sha256"):
                return (fake_sha + "  archive.tar.gz\n").encode("utf-8")
            if url.endswith(".tar.gz"):
                return fake_tar
            if url.endswith("/dropbear") or url.endswith("/dropbearkey"):
                return b"\x7fELF" + b"\x00" * 120_000
            raise AssertionError(f"Unexpected download URL: {url}")

        for profile in SPEAKER_PROFILES:
            with self.subTest(platform=profile.platform):
                downloaded_urls.clear()
                with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
                    base = Path(td)
                    kit_dir = _make_soloist_kit_dir(base)
                    vt = _VirtualStationTransport(
                        profile,
                        base,
                        legacy_cucumber_rm=(profile.platform == "cucumber"),
                    )
                    sa_dir = base / "sa"
                    sa_dir.mkdir()
                    (sa_dir / "zhora-standalone-linux-arm64").write_bytes(b"\x7fELF" + b"64" * 100)
                    (sa_dir / "zhora-standalone-linux-armv7").write_bytes(b"\x7fELF" + b"32" * 100)

                    def fake_locate_sa(arch: str):
                        p = sa_dir / f"zhora-standalone-linux-{arch}"
                        return p if p.is_file() else None

                    cfg = {
                        "assistant": {"name": "Жора"},
                        "llm": {"provider": "gemini", "api_key": "test-key", "model": "gemini-3.1-flash-lite"},
                        "station": {"ip": "192.0.2.50", "ssh_port": 2222, "mode": "standalone", "vpn_enabled": False},
                        "spotify": {"enabled": True, "soloist_key": "fake-key"},
                    }

                    with (
                        mock.patch.object(ZP.ZC, "get_data_dir", return_value=base / "appdata"),
                        mock.patch.object(ZP.ZC, "load_config", return_value=cfg),
                        mock.patch.object(ZP.ZC, "update_config", return_value=cfg),
                        mock.patch.object(ZP.ZC, "detect_lan_ip", return_value="192.0.2.10"),
                        mock.patch.object(ZP.ZC, "detect_gateway_ip", return_value=""),
                        mock.patch.object(ZP, "_download_bytes", side_effect=fake_dl),
                        mock.patch.object(ZP, "_locate_standalone_bin", side_effect=fake_locate_sa),
                        mock.patch.object(ZP, "_build_or_reuse_soloist_kit", return_value=kit_dir),
                        mock.patch.object(ZP, "_ensure_ssh_keypair", return_value=(base / "id_ed25519", "ssh-ed25519 AAAA emu")),
                        mock.patch.object(ZP, "SshTransport", side_effect=lambda *a, **kw: vt),
                        mock.patch.object(ZP, "_tcp_open", return_value=True),
                        mock.patch.object(ZP, "relocate_station_ip", return_value={"found": True, "ip": "192.0.2.50"}),
                        mock.patch.object(ZP.time, "sleep", return_value=None),
                    ):
                        mgr = ZP.ProvisionJobManager(
                            transport_factory=lambda _ip, _cfg: vt,
                            persist_config=False,
                        )
                        started = mgr.start(
                            {
                                "ip": "192.0.2.50",
                                "dry_run": False,
                                "install_ssh_ota": True,
                                "install_quasar_bridge": True,
                                "install_standalone": True,
                                "install_soloist": True,
                                "soloist_key": "fake-key",
                                "install_wakeword": True,
                                "wakeword_mode": "zhora_only",
                                "reboot_after": True,
                            },
                        )
                        self.assertTrue(started.get("ok"), started)
                        deadline = time.monotonic() + 15.0
                        while time.monotonic() < deadline:
                            st = mgr.status()
                            if st["state"] in ("done", "error", "cancelled"):
                                break
                            time.sleep(0.05)
                        st = mgr.status()

                    if profile.os_type == "android":
                        self.assertEqual(st["state"], "error")
                        self.assertNotIn("/etc/init.d/S99zdropbear", vt.files)
                        continue

                    self.assertEqual(st["state"], "done", f"{profile.platform}: {st.get('error')} | {st.get('log_tail')}")
                    self.assertEqual(st["percent"], 100)
                    # Check exact ADB marker style (catches real cucumber rm -f bug!)
                    if profile.marker_style == "underscore":
                        self.assertIn("/data/quasar_activate_adb_quasmodrom", vt.files)
                        self.assertNotIn("/data/quasar/activate_adb_quasmodrom", vt.files)
                    else:
                        self.assertIn("/data/quasar/activate_adb_quasmodrom", vt.files)
                        self.assertNotIn("/data/quasar_activate_adb_quasmodrom", vt.files)
                    # Check OTA disabled + SSH installed + correct arch downloaded
                    self.assertEqual(vt.files["/system/vendor/quasar/ota_script.pub"], b"DUMMY_PUB")
                    self.assertIn(b"disabled by yandex-noupdate", vt.files["/system/vendor/quasar/device_ota_update.sh"])
                    self.assertNotIn(b"--updatesd", vt.files["/system/vendor/quasar/launch.json"])
                    self.assertIn(f"quasar-bridge-linux-{profile.expected_qb_arch}.tar.gz", " ".join(downloaded_urls))
                    # Check wakeword only installed where supported
                    ww_step = next(s for s in st["steps"] if s["id"] == "install_wakeword")
                    if profile.wakeword_supported:
                        self.assertEqual(ww_step["status"], "done")
                    else:
                        self.assertEqual(ww_step["status"], "skipped")
                    # Verify reboot happened and all services checked OK
                    self.assertGreaterEqual(vt.reboots, 1)
                    rev_step = next(s for s in st["steps"] if s["id"] == "reboot_verify")
                    self.assertIn("QB: OK", rev_step["detail"])
                    self.assertIn("Автономно: OK", rev_step["detail"])
                    self.assertIn("Soloist: OK", rev_step["detail"])

    def test_yandex_noupdate_strip_updatesd_on_real_cucumber_launch_json(self):
        # Exact pretty-printed structure found inside real cucumber 0.369.1.46 rootfs.ext4
        real_like = """{
    "nodes": [
        {
            "name": "main",
            "root": ".",
            "tasks": [
                {
                    "name": "updatesd",
                    "delay": 5,
                    "allowedRestartIntervalSeconds": 600,
                    "root": ".",
                    "path": "/system/vendor/quasar/maind",
                    "arg": [
                        "--updatesd"
                    ]
                },
                {
                    "name": "mediad",
                    "path": "/system/vendor/quasar/maind",
                    "arg": [
                        "--mediad"
                    ]
                },
                {
                    "name": "platformd",
                    "path": "/system/vendor/quasar/maind",
                    "arg": [
                        "--platformd"
                    ]
                }
            ]
        }
    ]
}
"""
        sh_path = ROOT / "provisioner" / "scripts" / "yandex-noupdate.sh"
        script_txt = sh_path.read_text(encoding="utf-8")
        # Extract the exact awk program from strip_updatesd()
        m = re.search(r"strip_updatesd\(\)\{\s*awk\s+'(.*?)'\s+\"\$1\"", script_txt, re.S)
        self.assertIsNotNone(m)
        awk_bin = shutil.which("awk") or (r"C:\Program Files\Git\usr\bin\awk.exe" if Path(r"C:\Program Files\Git\usr\bin\awk.exe").is_file() else "")
        if not awk_bin:
            self.skipTest("awk not available")
        with tempfile.TemporaryDirectory() as td:
            lj = Path(td) / "launch.json"
            lj.write_text(real_like, encoding="utf-8")
            proc = subprocess.run([awk_bin, m.group(1), str(lj)], capture_output=True, text=True, check=True)
            self.assertNotIn("--updatesd", proc.stdout)
            self.assertIn("--mediad", proc.stdout)
            self.assertIn("--platformd", proc.stdout)
            parsed = json.loads(proc.stdout)
            names = [t["name"] for t in parsed["nodes"][0]["tasks"]]
            self.assertEqual(names, ["mediad", "platformd"])

    def test_yandexmicro_0_5_1_20_factory_full_windows_e2e(self):
        """Full Windows pc_bridge E2E for yandexmicro on 0.5.1.20...factory-4.factory."""
        import ssl
        from provisioner.equasar import targeted_l2_dns as tl2
        from provisioner.equasar import windivert_dns as wd

        cert_candidates = [
            Path(os.environ.get("APPDATA", "")) / "StationZhora" / "equasar" / "certs",
            ROOT.parent / "zhora_mirror_backup" / "equasar-certs",
        ]
        cert_dir = next(
            (d for d in cert_candidates if (d / "fullchain.pem").is_file() and (d / "quasar-all.key").is_file()),
            None,
        )
        if cert_dir is None:
            self.skipTest("eQuasar certs not cached locally")

        factory_ver = "0.5.1.20.1624028365.20230208.factory-4.factory"
        target_ver = EQ.OFFICIAL_OTA_OFFERS["yandexmicro"]["version"]
        self.assertEqual(target_ver, "0.369.1.48.4790768027.20261019.297")

        # ── Stage 1: Windows gateway detection ignores VPN/virtual adapters ──
        ipconfig_ru = (
            "Настройка протокола IP для Windows\n\n"
            "Адаптер Ethernet Outline:\n"
            "   IPv4-адрес. . . . . . . . . . . . : 10.255.0.2\n"
            "   Маска подсети . . . . . . . . . . : 255.255.255.252\n"
            "   Основной шлюз. . . . . . . . . : 10.255.0.1\n\n"
            "Адаптер Ethernet VirtualBox:\n"
            "   IPv4-адрес. . . . . . . . . . . . : 192.168.56.1\n"
            "   Маска подсети . . . . . . . . . . : 255.255.255.0\n"
            "   Основной шлюз. . . . . . . . . : 203.0.113.1\n\n"
            "Адаптер беспроводной локальной сети Беспроводная сеть:\n"
            "   IPv4-адрес. . . . . . . . . . . . : 192.168.0.8\n"
            "   Маска подсети . . . . . . . . . . : 255.255.255.0\n"
            "   Основной шлюз. . . . . . . . . : 192.168.0.1\n"
        )
        gw = ZP.ZC._parse_windows_ipconfig_gateway(ipconfig_ru, target_ip="192.168.0.3", local_ip="192.168.0.8")
        self.assertEqual(gw, "192.168.0.1")

        # ── Stage 2: Mini-NAT MSS clamp + RSC segmentation + local NTP + DNS fallback ──
        syn_opts = struct.pack("!BBH", 2, 4, 1460) + b"\x01\x01\x04\x02"
        tcp_syn = (
            struct.pack("!HHIIBBHHH", 51234, 443, 100, 0, ((20 + len(syn_opts)) // 4) << 4, 0x02, 65535, 0, 0)
            + syn_opts
        )
        ip_syn = (
            struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(tcp_syn), 1, 0, 64, 6, 0,
                        socket.inet_aton("192.168.0.8"), socket.inet_aton("93.158.134.1"))
            + tcp_syn
        )
        clamped = tl2.clamp_ipv4_tcp_syn_mss(ip_syn, max_mss=1400)
        self.assertEqual(struct.unpack_from("!H", clamped, 42)[0], 1400)

        tls_blob = bytes((i * 17) % 251 for i in range(3200))
        tcp_big = struct.pack("!HHIIBBHHH", 443, 51234, 7000, 101, 0x50, 0x18, 65535, 0, 0) + tls_blob
        ip_big = (
            struct.pack("!BBHHHBBH4s4s", 0x45, 0, 40 + len(tls_blob), 9, 0, 64, 6, 0,
                        socket.inet_aton("93.158.134.1"), socket.inet_aton("192.168.0.8"))
            + tcp_big
        )
        segs = tl2.segment_ipv4_tcp_for_mtu(ip_big, max_ip_len=1500)
        self.assertGreaterEqual(len(segs), 3)
        self.assertTrue(all(len(s) <= 1500 for s in segs))
        self.assertEqual(b"".join(s[40:] for s in segs), tls_blob)

        # NTPv4 local reply syncs 2023 factory clock -> > Oct 20 2026 (leaf notBefore)
        orig_ts = b"\xaa\xbb\xcc\xdd\x01\x02\x03\x04"
        ntp_req = bytes([0x23, 0, 6, 0xEC]) + b"\x00" * 36 + orig_ts
        pc_mac = bytes.fromhex("9c6b00112233")
        sp_mac = bytes.fromhex("3c0b4f908704")
        l2 = tl2.TargetedL2DnsInterceptor(
            target_ip="192.168.0.3",
            local_ip="192.168.0.8",
            gateway_ip=gw,
            dns_handler=lambda q, cip, dip: b"",
            target_mac="3c:0b:4f:90:87:04",
            log_fn=lambda _m: None,
        )
        l2._pc_mac = pc_mac
        l2._pc_ip_bytes = socket.inet_aton("192.168.0.8")
        l2._gateway_ip_bytes = socket.inet_aton(gw)
        l2._gateway_mac = bytes.fromhex("b8dd71000001")
        eth_ntp = (
            pc_mac + sp_mac + struct.pack("!H", tl2.ETHERTYPE_IPV4)
            + wd.build_ipv4_udp_packet("192.168.0.3", "93.158.134.123", 41234, 123, ntp_req, ip_id=3)
        )
        sent_l2: list[bytes] = []
        with mock.patch.object(l2, "_write_frame", side_effect=lambda f: (sent_l2.append(f), True)[1]):
            l2._handle_frame(eth_ntp)
        self.assertEqual(len(sent_l2), 1)
        ntp_resp_l2 = sent_l2[0][42:]
        self.assertEqual(len(ntp_resp_l2), 48)
        self.assertEqual(ntp_resp_l2[0] & 0x07, 4)
        self.assertEqual(ntp_resp_l2[24:32], orig_ts)
        tx_sec = struct.unpack_from("!I", ntp_resp_l2, 40)[0] - 2208988800
        # Leaf cert notBefore is Oct 20 18:19:09 2026 GMT (1792520349)
        self.assertGreater(tx_sec, 1792520349)

        # WinDivert NTP responder check
        self.assertIn("udp.DstPort == 123", wd.build_hotspot_fwd_filter(["213.180.193.230"]))
        pkt_wd_ntp = wd.build_ipv4_udp_packet("192.168.137.42", "93.158.134.123", 41235, 123, ntp_req)
        wd_queues = {3001: [], 3002: [pkt_wd_ntp]}
        wd_sent: list[bytes] = []
        wd_done = threading.Event()

        class FakeWdDll:
            def WinDivertOpen(self, _filt, layer, _prio, _flags):
                return 3001 if layer == wd.WINDIVERT_LAYER_NETWORK else 3002

            def WinDivertRecv(self, handle, buf, _blen, rlen_ptr, addr_ptr):
                q = wd_queues.get(handle)
                if q:
                    raw = q.pop(0)
                    import ctypes
                    ctypes.memmove(buf, raw, len(raw))
                    rlen_ptr._obj.value = len(raw)
                    addr_ptr._obj.Data.Network.IfIdx = 10
                    return 1
                time.sleep(0.05)
                return 0

            def WinDivertHelperCalcChecksums(self, _buf, _ln, _addr, _fl):
                return 1

            def WinDivertSend(self, _h, buf, ln, slen_ptr, _addr):
                import ctypes
                wd_sent.append(ctypes.string_at(buf, ln))
                slen_ptr._obj.value = ln
                wd_done.set()
                return 1

            def WinDivertShutdown(self, _h, _how):
                return 1

            def WinDivertClose(self, _h):
                return 1

        wdi = wd.WinDivertHotspotDnsInterceptor(dns_handler=lambda q, c, d: b"", log_fn=lambda _m: None)
        with (
            mock.patch.object(wd, "_is_windows", return_value=True),
            mock.patch.object(wd, "load_windivert", return_value=FakeWdDll()),
            mock.patch.object(wd, "find_ipv4_interface_index", return_value=20),
            mock.patch.object(wd, "_resolve_real_quasar_ipv4s", return_value=["213.180.193.230"]),
            mock.patch.object(wd, "_ensure_hotspot_firewall_rule", return_value=True),
            mock.patch.object(wd, "_remove_hotspot_firewall_rule"),
        ):
            self.assertTrue(wdi.start())
            self.assertTrue(wd_done.wait(timeout=3.0))
            wdi.stop()
        self.assertEqual(len(wd_sent), 1)
        self.assertEqual(wd_sent[0][28 + 24 : 28 + 32], orig_ts)

        # DNS forward prefers gateway and falls back to getaddrinfo
        def make_dns_q(txid: bytes, host: str) -> bytes:
            labels = b"".join(bytes([len(p)]) + p.encode("ascii") for p in host.split("."))
            return txid + b"\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00" + labels + b"\x00\x00\x01\x00\x01"

        q_oauth = make_dns_q(b"\x12\x34", "oauth.yandex.ru")
        fake_dns_resp = (
            q_oauth[:2] + b"\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00"
            + q_oauth[12:] + b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04\x5d\x9e\x86\x01"
        )
        gw_hits: list[tuple[str, int]] = []

        class FakeUdpOk:
            def settimeout(self, _t):
                pass

            def sendto(self, _d, addr):
                gw_hits.append(addr)

            def recvfrom(self, _n):
                return fake_dns_resp, gw_hits[-1]

            def close(self):
                pass

        with (
            mock.patch.object(EQ.sys, "platform", "win32"),
            mock.patch.object(EQ, "_ACTIVE_GATEWAY_IP", gw),
            mock.patch.object(EQ, "local_ips", return_value=["192.168.0.8"]),
            mock.patch.object(EQ, "_DNS_FWD_CACHE", {}),
            mock.patch.object(EQ.socket, "socket", return_value=FakeUdpOk()),
        ):
            self.assertEqual(EQ._dns_forward(q_oauth), fake_dns_resp)
        self.assertEqual(gw_hits, [(gw, 53)])

        class FakeUdpDead:
            def settimeout(self, _t):
                pass

            def sendto(self, _d, _a):
                raise OSError("blocked")

            def recvfrom(self, _n):
                raise OSError("timeout")

            def close(self):
                pass

        q_fb = make_dns_q(b"\x56\x78", "startup.mobile.yandex.net")
        with (
            mock.patch.object(EQ.sys, "platform", "win32"),
            mock.patch.object(EQ, "_ACTIVE_GATEWAY_IP", gw),
            mock.patch.object(EQ, "local_ips", return_value=["192.168.0.8"]),
            mock.patch.object(EQ, "_DNS_FWD_CACHE", {}),
            mock.patch.object(EQ.socket, "socket", return_value=FakeUdpDead()),
            mock.patch.object(
                EQ.socket,
                "getaddrinfo",
                return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("87.250.250.10", 0))],
            ),
        ):
            r_fb = EQ._dns_forward(q_fb)
        self.assertIsNotNone(r_fb)
        self.assertIn(socket.inet_aton("87.250.250.10"), r_fb)

        # ── Stage 3: Real ReusableServer HTTP + TLS with real fullchain.pem ──
        fullchain_txt = (cert_dir / "fullchain.pem").read_text(encoding="utf-8")
        pem_certs = re.findall(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", fullchain_txt, re.S)
        self.assertEqual(len(pem_certs), 3, "Expected leaf + intermediate + Comodo AAA root")

        # Verify leaf notBefore (Oct 20 2026) is > 2023-02-08 (pre-NTP) and < NTP-synced tx_sec
        import email.utils
        with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as tf_leaf:
            tf_leaf.write(pem_certs[0])
            leaf_path = tf_leaf.name
        try:
            leaf_info = ssl._ssl._test_decode_cert(leaf_path)
        finally:
            os.unlink(leaf_path)
        leaf_not_before = email.utils.parsedate_to_datetime(leaf_info["notBefore"]).timestamp()
        factory_build_ts = 1675814400.0  # 2023-02-08 UTC
        self.assertGreater(leaf_not_before, factory_build_ts)
        self.assertLess(leaf_not_before, tx_sec)

        http_srv = EQ.ReusableServer(("127.0.0.1", 0), EQ.EquasarHandler)
        https_srv = EQ.ReusableServer(("127.0.0.1", 0), EQ.EquasarHandler)
        srv_ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        try:
            srv_ctx.minimum_version = ssl.TLSVersion.TLSv1
            srv_ctx.set_ciphers("DEFAULT@SECLEVEL=0")
        except (AttributeError, ValueError, ssl.SSLError):
            pass
        srv_ctx.load_cert_chain(str(cert_dir / "fullchain.pem"), str(cert_dir / "quasar-all.key"))

        def _sni_cb(ssl_sock, server_name, _ctx):
            ssl_sock._zhora_sni = str(server_name or "")
            return None

        srv_ctx.sni_callback = _sni_cb
        https_srv.ssl_context = srv_ctx
        http_port = http_srv.server_address[1]
        https_port = https_srv.server_address[1]
        t_http = threading.Thread(target=http_srv.serve_forever, daemon=True)
        t_https = threading.Thread(target=https_srv.serve_forever, daemon=True)
        t_http.start()
        t_https.start()

        log_buf = io.StringIO()

        def fake_upstream(self_h, _host, _ip, _body, _hdrs):
            if "get_sync_info" in self_h.path:
                return _FakeUpstreamResp(200), json.dumps({"status": "ok", "config": {"system_config": {}}}).encode()
            return _FakeUpstreamResp(200), b'{"status":"ok","message":"allvalid"}'

        try:
            with (
                tempfile.TemporaryDirectory() as td,
                mock.patch.object(EQ, "BASE_DIR", td),
                mock.patch.object(EQ, "LOCAL_IP", "127.0.0.1"),
                mock.patch.object(EQ, "local_ips", return_value=["127.0.0.1"]),
                mock.patch.object(EQ, "COLUMN_IPS", {"192.168.0.3"}),
                mock.patch.object(EQ, "TARGET_SPEAKER_IPS", {"192.168.0.3", "127.0.0.1"}),
                mock.patch.object(EQ, "MODE_PASSTHROUGH", False),
                mock.patch.object(EQ, "MODE_OTA_ONLY", False),
                mock.patch.object(EQ, "SYNC_LOCAL", False),
                mock.patch.object(EQ, "OTA_FILE", None),
                mock.patch.object(EQ.EquasarHandler, "_upstream", fake_upstream),
                mock.patch.object(EQ, "log_local", lambda _msg: None),
                mock.patch.object(EQ, "log_yandex", lambda _msg: None),
                mock.patch("sys.stdout", log_buf),
            ):
                # Write Comodo AAA root only (simulating 2023 factory trust store)
                root_ca_file = Path(td) / "comodo_aaa_root.pem"
                root_ca_file.write_text(pem_certs[2], encoding="utf-8")

                # 3a. Pre-reset modern firmware (no Comodo AAA trust) fails TLS and logs SNI!
                modern_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                modern_ctx.check_hostname = True
                modern_ctx.verify_mode = ssl.CERT_REQUIRED
                with self.assertRaises(ssl.SSLCertVerificationError):
                    raw_s = socket.create_connection(("127.0.0.1", https_port), timeout=5)
                    try:
                        modern_ctx.wrap_socket(raw_s, server_hostname="quasar.yandex.net")
                    finally:
                        raw_s.close()
                time.sleep(0.05)
                self.assertIn("(sni=quasar.yandex.net)", log_buf.getvalue())

                # 3b. Post-reset factory 0.5.1.20...factory-4: HTTP /generate_204 sets clock
                hc = http.client.HTTPConnection("127.0.0.1", http_port, timeout=5)
                try:
                    hc.request(
                        "HEAD",
                        "/generate_204",
                        headers={"User-Agent": f"yandexmicro/{factory_ver}", "Host": "scbh.yandex.net"},
                    )
                    r204 = hc.getresponse()
                    r204.read()
                    self.assertEqual(r204.status, 204)
                    self.assertTrue(r204.getheader("X-Start-Time"))
                    self.assertTrue(r204.getheader("Date"))
                finally:
                    hc.close()
                self.assertIn(f"platform=yandexmicro version={factory_ver} is_factory=1", log_buf.getvalue())

                # 3c. Post-reset factory TLS with strict CERT_REQUIRED against Comodo AAA root only
                factory_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                factory_ctx.check_hostname = True
                factory_ctx.verify_mode = ssl.CERT_REQUIRED
                factory_ctx.load_verify_locations(cafile=str(root_ca_file))

                for sni_host in ("quasar.yandex.net", "quasar.yandex.ru"):
                    raw_s = socket.create_connection(("127.0.0.1", https_port), timeout=5)
                    tls_s = factory_ctx.wrap_socket(raw_s, server_hostname=sni_host)
                    try:
                        if sni_host == "quasar.yandex.net":
                            req1 = (
                                f"POST /register?device_id=MICROEMU01&platform=yandexmicro&firmware_version={factory_ver} HTTP/1.1\r\n"
                                f"Host: {sni_host}\r\nUser-Agent: yandexmicro/{factory_ver}\r\n"
                                "Content-Length: 0\r\nConnection: close\r\n\r\n"
                            ).encode("ascii")
                            tls_s.sendall(req1)
                            resp1 = b""
                            while True:
                                ch = tls_s.recv(4096)
                                if not ch:
                                    break
                                resp1 += ch
                            self.assertIn(b"200 OK", resp1.split(b"\r\n", 1)[0])
                            self.assertIn(b"allvalid", resp1)
                    finally:
                        tls_s.close()

                # /check_updates on factory -> offers 0.369.1.48...297
                def _https_get_json(path: str, ua: str, host: str = "quasar.yandex.net") -> dict:
                    raw_s = socket.create_connection(("127.0.0.1", https_port), timeout=5)
                    tls_s = factory_ctx.wrap_socket(raw_s, server_hostname=host)
                    try:
                        req = (
                            f"GET {path} HTTP/1.1\r\nHost: {host}\r\n"
                            f"User-Agent: {ua}\r\nConnection: close\r\n\r\n"
                        ).encode("ascii")
                        tls_s.sendall(req)
                        data = b""
                        while True:
                            ch = tls_s.recv(4096)
                            if not ch:
                                break
                            data += ch
                    finally:
                        tls_s.close()
                    head, _, body = data.partition(b"\r\n\r\n")
                    self.assertIn(b"200 OK", head.split(b"\r\n", 1)[0])
                    return json.loads(body.decode("utf-8"))

                ota_fac = _https_get_json(
                    f"/check_updates?device_id=MICROEMU01&platform=yandexmicro&version={factory_ver}",
                    f"yandexmicro/{factory_ver}",
                )
                self.assertTrue(ota_fac.get("hasUpdate"))
                self.assertEqual(ota_fac.get("version"), target_ver)

                # ── Stage 4: Post-OTA target firmware blocks newer OTA + enables ADB ──
                ota_tgt = _https_get_json(
                    f"/check_updates?device_id=MICROEMU01&platform=yandexmicro&version={target_ver}",
                    f"yandexmicro/{target_ver}",
                )
                self.assertFalse(ota_tgt.get("hasUpdate"))

                sync_tgt = _https_get_json(
                    f"/get_sync_info?device_id=MICROEMU01&platform=yandexmicro&version={target_ver}",
                    f"yandexmicro/{target_ver}",
                )
                adbd = sync_tgt["config"]["system_config"]["adbd"]
                self.assertTrue(adbd["remoteActivation"])
                self.assertTrue(adbd["network"])
        finally:
            http_srv.shutdown()
            http_srv.server_close()
            https_srv.shutdown()
            https_srv.server_close()

        # Verify _verify_adb_open rejects TCP tarpit and accepts real ADB CNXN handshake
        tarpit = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        tarpit.bind(("127.0.0.1", 0))
        tarpit.listen(1)
        tarpit_port = tarpit.getsockname()[1]
        tarpit_stop = threading.Event()

        def _tarpit_loop():
            tarpit.settimeout(0.2)
            while not tarpit_stop.is_set():
                try:
                    conn, _ = tarpit.accept()
                    time.sleep(0.8)
                    conn.close()
                except socket.timeout:
                    continue
                except OSError:
                    break

        t_tp = threading.Thread(target=_tarpit_loop, daemon=True)
        t_tp.start()
        try:
            self.assertFalse(ZP.RootStandController._verify_adb_open("127.0.0.1", tarpit_port, timeout=0.4))
        finally:
            tarpit_stop.set()
            t_tp.join(timeout=2.0)
            tarpit.close()

        adb_srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        adb_srv_sock.bind(("127.0.0.1", 0))
        adb_srv_sock.listen(1)
        adb_port = adb_srv_sock.getsockname()[1]

        def _adb_cnxn_once():
            adb_srv_sock.settimeout(3.0)
            conn, _ = adb_srv_sock.accept()
            try:
                hdr = conn.recv(24)
                if len(hdr) == 24:
                    _c, _a0, _a1, plen, _crc, _m = struct.unpack("<6I", hdr)
                    if plen:
                        conn.recv(plen)
                payload = b"device::ro.product.name=yandexmicro\x00"
                cmd = 0x4E584E43  # A_CNXN
                pkt = struct.pack("<6I", cmd, 0x01000000, 262144, len(payload), sum(payload) & 0xFFFFFFFF, cmd ^ 0xFFFFFFFF) + payload
                conn.sendall(pkt)
                try:
                    conn.shutdown(socket.SHUT_WR)
                    conn.recv(64)
                except OSError:
                    pass
            finally:
                conn.close()

        t_adb = threading.Thread(target=_adb_cnxn_once, daemon=True)
        t_adb.start()
        try:
            self.assertTrue(ZP.RootStandController._verify_adb_open("127.0.0.1", adb_port, timeout=2.0))
        finally:
            t_adb.join(timeout=2.0)
            adb_srv_sock.close()

        # ── Stage 5: Full ProvisionJobManager in pc_bridge mode for yandexmicro ──
        base_profile = next(p for p in SPEAKER_PROFILES if p.platform == "yandexmicro")
        micro_profile = SpeakerProfile(
            **{**base_profile.__dict__, "version": target_ver}
        )
        fake_tar, fake_sha = _make_fake_qb_tarball("1.2.3-emu")

        def fake_dl(url: str, timeout: float = 30.0) -> bytes:
            if url.endswith(".sha256"):
                return (fake_sha + "  archive.tar.gz\n").encode("utf-8")
            if url.endswith(".tar.gz"):
                return fake_tar
            if url.endswith("/dropbear") or url.endswith("/dropbearkey"):
                return b"\x7fELF" + b"\x00" * 120_000
            raise AssertionError(f"Unexpected download URL: {url}")

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            base = Path(td)
            kit_dir = _make_soloist_kit_dir(base)
            vt = _VirtualStationTransport(micro_profile, base)
            cfg = {
                "assistant": {"name": "Жора"},
                "llm": {"provider": "gemini", "api_key": "test-key", "model": "gemini-3.1-flash-lite"},
                "station": {"ip": "192.168.0.3", "ssh_port": 2222, "mode": "pc_bridge", "proxy_port": 8787},
                "vpn_proxy": {"enabled": True, "http_port": 8788, "socks_port": 8789},
                "spotify": {"enabled": True, "soloist_key": "fake-key"},
            }

            with (
                mock.patch.object(ZP.ZC, "get_data_dir", return_value=base / "appdata"),
                mock.patch.object(ZP.ZC, "load_config", return_value=cfg),
                mock.patch.object(ZP.ZC, "update_config", return_value=cfg),
                mock.patch.object(ZP.ZC, "detect_lan_ip", return_value="192.168.0.8"),
                mock.patch.object(ZP.ZC, "detect_gateway_ip", return_value="192.168.0.1"),
                mock.patch.object(ZP, "_download_bytes", side_effect=fake_dl),
                mock.patch.object(ZP, "_build_or_reuse_soloist_kit", return_value=kit_dir),
                mock.patch.object(ZP, "_ensure_ssh_keypair", return_value=(base / "id_ed25519", "ssh-ed25519 AAAA emu")),
                mock.patch.object(ZP, "SshTransport", side_effect=lambda *a, **kw: vt),
                mock.patch.object(ZP, "_tcp_open", return_value=True),
                mock.patch.object(ZP, "relocate_station_ip", return_value={"found": True, "ip": "192.168.0.3"}),
                mock.patch.object(ZP.time, "sleep", return_value=None),
            ):
                mgr = ZP.ProvisionJobManager(transport_factory=lambda _ip, _cfg: vt, persist_config=False)
                started = mgr.start(
                    {
                        "ip": "192.168.0.3",
                        "dry_run": False,
                        "install_ssh_ota": True,
                        "install_quasar_bridge": True,
                        "install_standalone": False,
                        "install_soloist": True,
                        "soloist_key": "fake-key",
                        "install_wakeword": True,
                        "wakeword_mode": "zhora_only",
                        "reboot_after": True,
                    }
                )
                self.assertTrue(started.get("ok"), started)
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline:
                    st = mgr.status()
                    if st["state"] in ("done", "error", "cancelled"):
                        break
                    time.sleep(0.05)
                st = mgr.status()

            self.assertEqual(st["state"], "done", f"{st.get('error')} | {st.get('log_tail')}")
            self.assertEqual(st["percent"], 100)
            self.assertIn("/data/quasar/activate_adb_quasmodrom", vt.files)
            self.assertIn(b"disabled by yandex-noupdate", vt.files["/system/vendor/quasar/device_ota_update.sh"])
            self.assertNotIn(b"--updatesd", vt.files["/system/vendor/quasar/launch.json"])
            self.assertIn("/etc/init.d/S99zdropbear", vt.files)
            # pc_bridge quasar-bridge points to PC LAN proxy (:8787)
            qb_cfg_bytes = next(
                (v for k, v in vt.files.items() if k.endswith("quasar-bridge/config.json") or k.endswith("/tmp/zhora-qb/config.json")),
                b"",
            )
            self.assertIn(b"192.168.0.8:8787", qb_cfg_bytes)
            # pc_bridge Soloist config proxies through PC lan-vpn-proxy (:8788 / :8789)
            sol_conf_bytes = next((v for k, v in vt.files.items() if k.endswith("etc/soloist.conf")), b"")
            self.assertIn(b"http://192.168.0.8:8788", sol_conf_bytes)
            self.assertIn(b"socks5h://192.168.0.8:8789", sol_conf_bytes)
            self.assertGreaterEqual(vt.reboots, 1)


if __name__ == "__main__":
    unittest.main()
