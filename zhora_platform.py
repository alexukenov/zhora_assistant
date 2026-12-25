#!/usr/bin/env python3
"""Cross-platform PC control & native TTS fallback helpers for macOS, Windows, and Linux."""
from __future__ import annotations

import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import webbrowser


_APP_ALIASES: dict[str, dict[str, str]] = {
    "telegram": {"darwin": "Telegram", "win32": "tg://", "linux": "telegram-desktop"},
    "телеграм": {"darwin": "Telegram", "win32": "tg://", "linux": "telegram-desktop"},
    "телега": {"darwin": "Telegram", "win32": "tg://", "linux": "telegram-desktop"},
    "spotify": {"darwin": "Spotify", "win32": "spotify:", "linux": "spotify"},
    "спотифай": {"darwin": "Spotify", "win32": "spotify:", "linux": "spotify"},
    "chrome": {"darwin": "Google Chrome", "win32": "chrome", "linux": "google-chrome"},
    "хром": {"darwin": "Google Chrome", "win32": "chrome", "linux": "google-chrome"},
    "yandex": {"darwin": "Yandex", "win32": "browser", "linux": "yandex-browser"},
    "яндекс": {"darwin": "Yandex", "win32": "browser", "linux": "yandex-browser"},
    "браузер": {"darwin": "Yandex", "win32": "http://", "linux": "xdg-open"},
    "firefox": {"darwin": "Firefox", "win32": "firefox", "linux": "firefox"},
    "фаерфокс": {"darwin": "Firefox", "win32": "firefox", "linux": "firefox"},
    "safari": {"darwin": "Safari", "win32": "msedge", "linux": "firefox"},
    "сафари": {"darwin": "Safari", "win32": "msedge", "linux": "firefox"},
    "discord": {"darwin": "Discord", "win32": "discord://", "linux": "discord"},
    "дискорд": {"darwin": "Discord", "win32": "discord://", "linux": "discord"},
    "vscode": {"darwin": "Visual Studio Code", "win32": "code", "linux": "code"},
    "vs code": {"darwin": "Visual Studio Code", "win32": "code", "linux": "code"},
    "терминал": {"darwin": "Terminal", "win32": "wt", "linux": "x-terminal-emulator"},
    "terminal": {"darwin": "Terminal", "win32": "wt", "linux": "x-terminal-emulator"},
    "заметки": {"darwin": "Notes", "win32": "notepad", "linux": "gedit"},
    "notes": {"darwin": "Notes", "win32": "notepad", "linux": "gedit"},
    "блокнот": {"darwin": "TextEdit", "win32": "notepad", "linux": "gedit"},
    "калькулятор": {"darwin": "Calculator", "win32": "calc", "linux": "gnome-calculator"},
    "calculator": {"darwin": "Calculator", "win32": "calc", "linux": "gnome-calculator"},
    "календарь": {"darwin": "Calendar", "win32": "outlookcal:", "linux": "gnome-calendar"},
    "xcode": {"darwin": "Xcode", "win32": "code", "linux": "code"},
}


def open_url(url: str) -> dict:
    """Open an http/https URL in the user's default browser on any OS."""
    u = (url or "").strip()
    if not u:
        return {"error": "Пустой URL"}
    if not re.match(r"^https?://", u, re.I):
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", u):
            return {"error": f"Недопустимая схема ссылки: {u}"}
        u = "https://" + u
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", u])
        else:
            webbrowser.open(u)
        return {"ok": True, "opened": u}
    except Exception as e:
        return {"error": f"Не удалось открыть ссылку: {e}"}


def open_app(app_name: str) -> dict:
    """Launch an application cross-platform."""
    raw = (app_name or "").strip()
    if not raw:
        return {"error": "Не указано название приложения"}
    low = raw.lower()
    plat = "win32" if os.name == "nt" else ("darwin" if sys.platform == "darwin" else "linux")
    target = (_APP_ALIASES.get(low) or {}).get(plat, raw)

    try:
        if plat == "darwin":
            r = subprocess.run(["open", "-a", target], capture_output=True, text=True, timeout=4)
            if r.returncode != 0:
                return {"error": f"Не удалось открыть {target}: {r.stderr.strip()}"}
            return {"ok": True, "app": target}

        if plat == "win32":
            if target.endswith(":") or "://" in target:
                os.startfile(target)  # type: ignore[attr-defined]
            else:
                exe = shutil.which(target)
                if exe:
                    subprocess.Popen([exe])
                else:
                    subprocess.Popen(["cmd", "/c", "start", "", target], shell=False)
            return {"ok": True, "app": target}

        # Linux
        exe = shutil.which(target) or shutil.which(low)
        if exe:
            subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {"ok": True, "app": target}
        r = subprocess.run(["xdg-open", target], capture_output=True, text=True, timeout=4)
        if r.returncode != 0:
            return {"error": f"Приложение «{target}» не найдено"}
        return {"ok": True, "app": target}
    except Exception as e:
        return {"error": f"Не удалось открыть {target}: {e}"}


def pc_volume(action: str, level: int | None = None) -> dict:
    """Control system audio volume on macOS, Windows, and Linux."""
    a = (action or "get").strip().lower()
    try:
        if sys.platform == "darwin":
            cur_raw = subprocess.check_output(["osascript", "-e", "get volume settings"], text=True, timeout=3).strip()
            m = re.search(r"output volume:(\d+)", cur_raw)
            cur = int(m.group(1)) if m else 50
            if a == "get":
                return {"volume": cur, "raw": cur_raw}
            if a == "mute":
                subprocess.check_call(["osascript", "-e", "set volume with output muted"], timeout=3)
                return {"ok": True, "muted": True}
            if a == "unmute":
                subprocess.check_call(["osascript", "-e", "set volume without output muted"], timeout=3)
                return {"ok": True, "muted": False}
            if a == "up":
                nxt = min(100, cur + 15)
            elif a == "down":
                nxt = max(0, cur - 15)
            elif a == "set" and level is not None:
                nxt = max(0, min(100, int(level)))
            else:
                return {"volume": cur}
            subprocess.check_call(["osascript", "-e", f"set volume output volume {nxt}"], timeout=3)
            return {"ok": True, "volume": nxt}

        if os.name == "nt":
            return _windows_volume(a, level)

        return _linux_volume(a, level)
    except Exception as e:
        return {"error": str(e)}


def _windows_volume(action: str, level: int | None) -> dict:
    import ctypes

    if action == "set" and level is not None:
        pct = max(0, min(100, int(level)))
        ps = (
            "try { "
            f"Set-AudioDevice -PlaybackVolume {pct} -ErrorAction Stop | Out-Null; 'OK' "
            "} catch { 'NO_MODULE' }"
        )
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps], text=True, timeout=5
        ).strip()
        if out == "OK":
            return {"ok": True, "volume": pct}
        return {"error": "Для точной громкости на Windows установи модуль PowerShell AudioDeviceCmdlets"}

    # Media app commands via Win32 WM_APPCOMMAND
    WM_APPCOMMAND = 0x0319
    APPCOMMAND_VOLUME_MUTE = 0x80000
    APPCOMMAND_VOLUME_DOWN = 0x90000
    APPCOMMAND_VOLUME_UP = 0xA0000
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    hwnd = user32.GetForegroundWindow() or 0xFFFF
    if action in ("mute", "unmute"):
        user32.SendMessageW(hwnd, WM_APPCOMMAND, 0, APPCOMMAND_VOLUME_MUTE)
        return {"ok": True, "muted": action == "mute"}
    if action == "up":
        for _ in range(5):
            user32.SendMessageW(hwnd, WM_APPCOMMAND, 0, APPCOMMAND_VOLUME_UP)
        return {"ok": True, "action": "up"}
    if action == "down":
        for _ in range(5):
            user32.SendMessageW(hwnd, WM_APPCOMMAND, 0, APPCOMMAND_VOLUME_DOWN)
        return {"ok": True, "action": "down"}
    return {"error": "Не удалось прочитать уровень громкости на Windows"}


def _linux_volume(action: str, level: int | None) -> dict:
    if shutil.which("wpctl"):
        if action == "get":
            out = subprocess.check_output(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], text=True, timeout=3).strip()
            m = re.search(r"([0-9.]+)", out)
            return {"volume": round(float(m.group(1)) * 100) if m else None, "raw": out}
        if action == "mute":
            subprocess.check_call(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1"], timeout=3)
            return {"ok": True, "muted": True}
        if action == "unmute":
            subprocess.check_call(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"], timeout=3)
            return {"ok": True, "muted": False}
        if action == "up":
            subprocess.check_call(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "10%+"], timeout=3)
            return {"ok": True, "action": "up"}
        if action == "down":
            subprocess.check_call(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "10%-"], timeout=3)
            return {"ok": True, "action": "down"}
        if action == "set" and level is not None:
            pct = max(0, min(100, int(level)))
            subprocess.check_call(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{pct}%"], timeout=3)
            return {"ok": True, "volume": pct}

    if shutil.which("pactl"):
        if action == "mute":
            subprocess.check_call(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1"], timeout=3)
            return {"ok": True, "muted": True}
        if action == "unmute":
            subprocess.check_call(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"], timeout=3)
            return {"ok": True, "muted": False}
        if action == "up":
            subprocess.check_call(["pactl", "set-sink-volume", "@DEFAULT_SINK@", "+15%"], timeout=3)
            return {"ok": True, "action": "up"}
        if action == "down":
            subprocess.check_call(["pactl", "set-sink-volume", "@DEFAULT_SINK@", "-15%"], timeout=3)
            return {"ok": True, "action": "down"}
        if action == "set" and level is not None:
            pct = max(0, min(100, int(level)))
            subprocess.check_call(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{pct}%"], timeout=3)
            return {"ok": True, "volume": pct}
        out = subprocess.check_output(["pactl", "get-sink-volume", "@DEFAULT_SINK@"], text=True, timeout=3)
        m = re.search(r"(\d+)%", out)
        return {"volume": int(m.group(1)) if m else None}

    if shutil.which("amixer"):
        if action == "mute":
            subprocess.check_call(["amixer", "-q", "sset", "Master", "mute"], timeout=3)
            return {"ok": True, "muted": True}
        if action == "unmute":
            subprocess.check_call(["amixer", "-q", "sset", "Master", "unmute"], timeout=3)
            return {"ok": True, "muted": False}
        if action == "up":
            subprocess.check_call(["amixer", "-q", "sset", "Master", "10%+"], timeout=3)
            return {"ok": True, "action": "up"}
        if action == "down":
            subprocess.check_call(["amixer", "-q", "sset", "Master", "10%-"], timeout=3)
            return {"ok": True, "action": "down"}
        if action == "set" and level is not None:
            pct = max(0, min(100, int(level)))
            subprocess.check_call(["amixer", "-q", "sset", "Master", f"{pct}%"], timeout=3)
            return {"ok": True, "volume": pct}

    return {"error": "Не найден утилиты управления громкостью (wpctl / pactl / amixer)"}


def pc_status() -> dict:
    """Return cross-platform disk, power/battery, and OS status."""
    info: dict = {"platform": f"{platform.system()} {platform.release()}"}
    try:
        root_path = Path.home().anchor or "/"
        total, used, free = shutil.disk_usage(root_path)
        info["disk_free"] = f"{free / (1024 ** 3):.1f} ГБ"
        info["disk_total"] = f"{total / (1024 ** 3):.1f} ГБ"
        info["disk_used_pct"] = f"{round(used / total * 100)}%" if total else ""
    except Exception:
        pass

    try:
        if sys.platform == "darwin":
            batt = subprocess.check_output(["pmset", "-g", "batt"], text=True, timeout=2).strip()
            info["power"] = " | ".join(l.strip() for l in batt.splitlines() if l.strip())
        elif os.name == "nt":
            import ctypes

            class SYSTEM_POWER_STATUS(ctypes.Structure):
                _fields_ = [
                    ("ACLineStatus", ctypes.c_byte),
                    ("BatteryFlag", ctypes.c_byte),
                    ("BatteryLifePercent", ctypes.c_byte),
                    ("SystemStatusFlag", ctypes.c_byte),
                    ("BatteryLifeTime", ctypes.c_ulong),
                    ("BatteryFullLifeTime", ctypes.c_ulong),
                ]

            status = SYSTEM_POWER_STATUS()
            if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):  # type: ignore[attr-defined]
                pct = int(status.BatteryLifePercent)
                ac = "от сети" if status.ACLineStatus == 1 else "от батареи"
                info["power"] = f"{pct}% ({ac})" if 0 <= pct <= 100 else ac
        else:
            bats = list(Path("/sys/class/power_supply").glob("BAT*/capacity"))
            if bats:
                cap = bats[0].read_text(encoding="utf-8").strip()
                stat_file = bats[0].parent / "status"
                st = stat_file.read_text(encoding="utf-8").strip() if stat_file.exists() else ""
                info["power"] = f"{cap}% ({st})" if st else f"{cap}%"
    except Exception:
        pass

    if os.name != "nt":
        try:
            up = subprocess.check_output(["uptime"], text=True, timeout=2).strip()
            info["uptime"] = up
        except Exception:
            pass
    return info


def pc_power(action: str) -> dict:
    """Lock screen / sleep display / suspend computer cross-platform."""
    a = (action or "").strip().lower()
    try:
        if a in ("sleep_display", "lock", "экран"):
            if sys.platform == "darwin":
                subprocess.Popen(["pmset", "displaysleepnow"])
            elif os.name == "nt":
                import ctypes
                ctypes.windll.user32.LockWorkStation()  # type: ignore[attr-defined]
            else:
                if shutil.which("loginctl"):
                    subprocess.Popen(["loginctl", "lock-session"])
                elif shutil.which("xset"):
                    subprocess.Popen(["xset", "dpms", "force", "off"])
                else:
                    return {"error": "Не найдена команда блокировки экрана"}
            return {"ok": True, "action": "экран выключен / заблокирован"}

        if a in ("sleep", "сон"):
            if sys.platform == "darwin":
                subprocess.Popen(["pmset", "sleepnow"])
            elif os.name == "nt":
                subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
            else:
                if shutil.which("systemctl"):
                    subprocess.Popen(["systemctl", "suspend"])
                else:
                    return {"error": "Не найдена команда перевода в сон"}
            return {"ok": True, "action": "компьютер переводится в сон"}

        return {"error": f"Неизвестное действие: {action}"}
    except Exception as e:
        return {"error": str(e)}


def synth_fallback_audio(text: str, tmpdir: str) -> str | None:
    """Synthesize speech using OS native TTS when Piper and edge-tts are unavailable."""
    if sys.platform == "darwin" and shutil.which("say"):
        aiff = os.path.join(tmpdir, "say.aiff")
        subprocess.run(["say", "-v", "Yuri", "-o", aiff, text], timeout=15, check=True)
        return aiff

    if os.name == "nt":
        wav = os.path.join(tmpdir, "say.wav")
        escaped_text = text.replace("'", "''")
        escaped_wav = wav.replace("'", "''")
        ps = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"$s.SetOutputToWaveFile('{escaped_wav}'); "
            f"$s.Speak('{escaped_text}'); "
            "$s.Dispose();"
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], timeout=20, check=True)
        return wav if Path(wav).exists() else None

    if shutil.which("espeak-ng"):
        wav = os.path.join(tmpdir, "say.wav")
        subprocess.run(["espeak-ng", "-v", "ru", "-w", wav, text], timeout=15, check=True)
        return wav if Path(wav).exists() else None

    return None
