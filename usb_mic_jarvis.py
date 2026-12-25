#!/usr/bin/env python3
"""Parallel wake-word & voice command listener on Mac's USB microphone.
- Captures 16kHz mono PCM from "USB PnP Audio Device" via ffmpeg (avfoundation).
- Runs streaming TFLite wake-word ("Джарвис", fine-tuned run_jarvis_alex ep11) on <2% CPU.
- Keeps local whisper-server (ggml-small.bin) warm on :8791 for ~250ms Russian ASR.
- On wake word: ducks Spotify, plays short chime on station, records until pause,
  transcribes, sends to local gemini-proxy (:8787), speaks reply via offline Piper TTS
  on the station, and restores Spotify volume.
"""
import argparse
import collections
import io
import json
import math
import os
import re
import signal
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
import wave
from pathlib import Path

import numpy as np

BASE_DIR = Path(__file__).resolve().parent
WW_DIR = BASE_DIR / "station-custom-wake-word"
MODEL_PATH = WW_DIR / "deploy" / "model-dir" / "model.tflite"
# Also keep direct fallback to ep11 float model if deploy model wasn't exported
ALT_MODEL_PATH = WW_DIR / "work" / "sonet" / "run_jarvis_alex" / "ep11.tflite"
WHISPER_MODEL = Path("")
WHISPER_SERVER_BIN = "whisper-server"
WHISPER_PORT = 8791
FFMPEG_BIN = "ffmpeg"
GEMINI_PROXY_URL = "http://127.0.0.1:8787/v1/chat/completions"
GEMINI_KEY_FILE = BASE_DIR / "gemini.key"
STATION_IP = ""
SSH_CTL = ""

sys.path.insert(0, str(WW_DIR / "tools"))
sys.path.insert(0, str(BASE_DIR))
from sonet_train import fbank, SR, FRAME, SHIFT, CHUNK  # noqa: E402
from sonet_eval import Spotter  # noqa: E402
import jarvis_journal as journal  # noqa: E402
import jarvis_tools as JT  # noqa: E402

PIPER_PYTHON = BASE_DIR / "station-custom-wake-word" / "work" / "venv_tts" / "bin" / "python"
PIPER_MODEL = BASE_DIR / "station-custom-wake-word" / "work" / "tts" / "ru_RU-dmitri-medium.onnx"

WAKE_CLS = 2              # 0=filler, 1=алиса, 2=джарвис
WAKE_THRESHOLD = 0.45     # Lowered for noisy/music room pickup on USB mic
TARGET_RMS = 2600.0     # Match training int16 scale so log-mel fbank matches ep11
MAX_AGC_GAIN = 22.0
TARGET_MIC_NAME = "USB PnP Audio Device"
CONTEXT_TTL = 600.0
MAX_CONTEXT_TURNS = 8


def find_avfoundation_mic_index(preferred: str = TARGET_MIC_NAME) -> str:
    try:
        out = subprocess.check_output(
            [FFMPEG_BIN, "-f", "avfoundation", "-list_devices", "true", "-i", ""],
            stderr=subprocess.STDOUT,
            text=True,
            timeout=5,
        )
    except subprocess.CalledProcessError as e:
        out = e.output or ""
    in_audio = False
    fallback = None
    for line in out.splitlines():
        if "AVFoundation audio devices:" in line:
            in_audio = True
            continue
        if in_audio:
            m = re.search(r"\[(\d+)\]\s+(.+)$", line)
            if not m:
                continue
            idx, name = m.group(1), m.group(2).strip()
            if preferred.lower() in name.lower():
                return idx
            if fallback is None and "usb" in name.lower():
                fallback = idx
    return fallback or "3"


def ensure_whisper_server():
    """Ensure whisper-server is running locally on WHISPER_PORT."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{WHISPER_PORT}/", timeout=1.0):
            return None
    except Exception:
        pass
    if not WHISPER_MODEL.exists():
        raise RuntimeError(f"Whisper model not found: {WHISPER_MODEL}")
    cmd = [
        WHISPER_SERVER_BIN,
        "-m", str(WHISPER_MODEL),
        "-l", "ru",
        "--host", "127.0.0.1",
        "--port", str(WHISPER_PORT),
        "-t", "6",
        "--prompt", "Жора, Spotify, Telegram, календарь, напоминание, заметка, погода.",
    ]
    logf = open(BASE_DIR / "whisper-server.log", "ab")
    proc = subprocess.Popen(cmd, stdout=logf, stderr=logf)
    for _ in range(100):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{WHISPER_PORT}/", timeout=1.0):
                print(f"[usb-mic] whisper-server ready on :{WHISPER_PORT} (pid={proc.pid})", flush=True)
                return proc
        except Exception:
            if proc.poll() is not None:
                raise RuntimeError("whisper-server exited early")
            time.sleep(0.25)
    raise RuntimeError("whisper-server startup timeout")


def play_chime_on_station():
    """Play a soft, short two-tone ready chime on the station."""
    sr = 48000
    dur1, dur2 = 0.065, 0.095
    buf = bytearray()
    for freq, dur in ((587.33, dur1), (880.0, dur2)):
        n = int(sr * dur)
        for i in range(n):
            env = min(1.0, i / 200.0) * min(1.0, (n - i) / 400.0)
            val = int(4200 * env * math.sin(2.0 * math.pi * freq * i / sr))
            buf.extend(struct.pack("<hh", val, val))
    try:
        os.makedirs(os.path.dirname(SSH_CTL), exist_ok=True)
        cmd = [
            "ssh",
            "-o", "ControlMaster=auto",
            "-o", f"ControlPath={SSH_CTL}",
            "-o", "ControlPersist=10m",
            "-o", "ConnectTimeout=3",
            "-o", "BatchMode=yes",
            "-p", "2222",
            f"root@{STATION_IP}",
            "/usr/bin/aplay -q -D default -f S16_LE -c 2 -r 48000 -t raw",
        ]
        subprocess.run(cmd, input=bytes(buf), timeout=6, check=False)
    except Exception:
        pass


def pcm_to_wav_bytes(pcm_int16: bytes) -> bytes:
    bio = io.BytesIO()
    with wave.open(bio, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(pcm_int16)
    return bio.getvalue()


def whisper_transcribe(pcm_int16: bytes) -> str:
    wav_bytes = pcm_to_wav_bytes(pcm_int16)
    boundary = f"----JarvisBoundary{uuid.uuid4().hex}"
    parts = [
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="cmd.wav"\r\n'
        f"Content-Type: audio/wav\r\n\r\n".encode("utf-8"),
        wav_bytes,
        f"\r\n--{boundary}\r\n"
        f'Content-Disposition: form-data; name="response_format"\r\n\r\njson\r\n'
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="temperature"\r\n\r\n0.0\r\n'
        f"--{boundary}--\r\n".encode("utf-8"),
    ]
    body = b"".join(parts)
    req = urllib.request.Request(
        f"http://127.0.0.1:{WHISPER_PORT}/inference",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=8.0) as r:
        res = json.loads(r.read().decode("utf-8"))
    txt = (res.get("text") or "").strip()
    # Strip Whisper non-speech tags like *звук*, [музыка], (смех)
    txt = re.sub(r"\*[^*]+\*|\[[^\]]+\]|\([^)]+\)", "", txt).strip()
    # Filter common Whisper silence hallucinations
    low = txt.lower().strip(" .!?,")
    if not low or low in ("субтитры сделал dimatorzok", "продолжение следует", "спасибо за просмотр", "музыка", "звук", "аплодисменты"):
        return ""
    # Strip leading wake word if captured in trailing audio
    txt = re.sub(r"^(?:джарвис|jarvis|жарвис)[,:\s!?.-]*", "", txt, flags=re.I).strip()
    return txt


def speak_reply_on_station(text: str):
    """Synthesize reply via offline Piper TTS and play on station via ALSA dmix."""
    with tempfile.TemporaryDirectory() as td:
        wav = os.path.join(td, "say.wav")
        pcm = os.path.join(td, "say.pcm")
        src = None
        if PIPER_PYTHON.exists() and PIPER_MODEL.exists():
            try:
                subprocess.run(
                    [str(PIPER_PYTHON), "-m", "piper", "--model", str(PIPER_MODEL), "--output_file", wav],
                    input=text, text=True, timeout=15, check=True,
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                )
                if os.path.exists(wav) and os.path.getsize(wav) > 1000:
                    src = wav
            except Exception as e:
                print(f"[usb-mic] piper TTS failed, fallback to say: {e}", flush=True)
        if src is None:
            aiff = os.path.join(td, "say.aiff")
            subprocess.check_call(["/usr/bin/say", "-o", aiff, text], timeout=15)
            src = aiff
        subprocess.check_call(
            [FFMPEG_BIN, "-y", "-loglevel", "error", "-i", src,
             "-af", "volume=1.35",
             "-f", "s16le", "-acodec", "pcm_s16le", "-ar", "48000", "-ac", "2", pcm],
            timeout=15,
        )
        os.makedirs(os.path.dirname(SSH_CTL), exist_ok=True)
        cmd = [
            "ssh",
            "-o", "ControlMaster=auto",
            "-o", f"ControlPath={SSH_CTL}",
            "-o", "ControlPersist=10m",
            "-o", "ConnectTimeout=4",
            "-o", "BatchMode=yes",
            "-p", "2222",
            f"root@{STATION_IP}",
            "/usr/bin/aplay -q -D default -f S16_LE -c 2 -r 48000 -t raw",
        ]
        with open(pcm, "rb") as f:
            subprocess.run(cmd, stdin=f, timeout=45, check=True)


def ask_jarvis(user_text: str, history: list[dict], ref: str) -> str:
    key = GEMINI_KEY_FILE.read_text(encoding="utf-8").strip()
    now_m = time.monotonic()
    # Prune stale history
    history[:] = [m for m in history if (now_m - m["ts"]) < CONTEXT_TTL]
    msgs = [{"role": m["role"], "content": m["content"]} for m in history[-(MAX_CONTEXT_TURNS * 2):]]
    msgs.append({"role": "user", "content": user_text})

    req = urllib.request.Request(
        GEMINI_PROXY_URL,
        data=json.dumps({"model": "gemini-3.1-flash-lite", "messages": msgs}, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}",
                 "X-Jarvis-Source": "usb_mic", "X-Jarvis-Turn": ref},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=None) as r:
        body = json.loads(r.read().decode("utf-8"))
    reply = ((body.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    clean_reply = re.sub(r"<speaker[^>]*>", "", reply).strip()
    if clean_reply:
        history.append({"role": "user", "content": user_text, "ts": now_m})
        history.append({"role": "assistant", "content": clean_reply, "ts": now_m})
    return clean_reply


def run_listener(mic_idx: str, threshold: float):
    model_file = ALT_MODEL_PATH if ALT_MODEL_PATH.exists() else MODEL_PATH
    if not model_file.exists():
        raise RuntimeError(f"Spotter model not found: {model_file}")

    print(f"[usb-mic] loading spotter {model_file.name} (thr={threshold}, mic=:{mic_idx})", flush=True)
    sp = Spotter(str(model_file))
    st = sp.init_state()
    smooth_buf = collections.deque(maxlen=11)

    whisper_proc = ensure_whisper_server()
    history: list[dict] = []

    chunk_samples = CHUNK * SHIFT  # 960 samples = 60ms
    chunk_bytes = chunk_samples * 2
    overlap_samples = FRAME - SHIFT  # 240 samples

    def _spawn_ffmpeg():
        return subprocess.Popen(
            [FFMPEG_BIN, "-loglevel", "error", "-f", "avfoundation", "-i", f":{mic_idx}",
             "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=chunk_bytes * 4,
        )

    ff_proc = _spawn_ffmpeg()
    print(f"[usb-mic] listening on '{TARGET_MIC_NAME}' (:{mic_idx})...", flush=True)

    tail = np.zeros(overlap_samples, dtype=np.float32)
    noise_rms = collections.deque(maxlen=65)
    cooldown_until = 0.0
    last_near_log = 0.0

    def _cleanup(*_):
        for p in (ff_proc, whisper_proc):
            if p and p.poll() is None:
                p.terminate()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _cleanup)
    signal.signal(signal.SIGINT, _cleanup)

    while True:
        raw = ff_proc.stdout.read(chunk_bytes)
        if len(raw) < chunk_bytes:
            print("[usb-mic] ffmpeg stream ended, restarting...", flush=True)
            try:
                ff_proc.terminate()
            except Exception:
                pass
            time.sleep(1.0)
            ff_proc = _spawn_ffmpeg()
            tail = np.zeros(overlap_samples, dtype=np.float32)
            st = sp.init_state()
            smooth_buf.clear()
            continue

        x_raw = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
        rms_raw = float(np.sqrt(np.mean(x_raw ** 2) + 1e-6))
        now_m = time.monotonic()

        # Adaptive gain so quiet USB mics match ep11's training RMS (~2600)
        ref_rms = float(np.percentile(noise_rms, 90)) if len(noise_rms) >= 10 else max(rms_raw, 250.0)
        agc_gain = min(MAX_AGC_GAIN, max(2.0, TARGET_RMS / max(ref_rms, 220.0)))
        x = np.clip(x_raw * agc_gain, -32767.0, 32767.0)

        # Compute exact 6 frames using 240-sample overlap
        buf = np.concatenate([tail, x])
        tail = x[-overlap_samples:]
        f40 = fbank(buf)  # [6, 40]
        if len(f40) != CHUNK:
            continue
        f80 = np.concatenate([f40, f40], axis=1)

        out = sp.sig(frames=f80[None, None].astype(np.float32), **st)
        st = {k: out[k + "_new"] for k in st}
        lg = out["logits"][0, 0]
        e = np.exp(lg - lg.max(axis=1, keepdims=True))
        p = e / e.sum(axis=1, keepdims=True)

        for prob in p[:, WAKE_CLS]:
            smooth_buf.append(float(prob))
        score = sum(smooth_buf) / len(smooth_buf)

        if now_m < cooldown_until:
            continue

        noise_rms.append(rms_raw)
        if len(smooth_buf) == 11 and 0.30 <= score < threshold and (now_m - last_near_log) > 2.0:
            print(f"[usb-mic] near-wake score={score:.3f} (rms_raw={rms_raw:.0f}, gain={agc_gain:.1f}x)", flush=True)
            last_near_log = now_m
        if len(smooth_buf) == 11 and score >= threshold:
            print(f"[usb-mic] WAKE 'Джарвис' score={score:.3f} (bg_rms={np.median(noise_rms):.0f}, gain={agc_gain:.1f}x)", flush=True)

            # Duck Spotify if playing & chime on speaker
            prev_vol = None
            try:
                sp_now = JT.spotify_now_playing()
                if sp_now.get("status") == "playing" and isinstance(sp_now.get("volume"), int) and sp_now["volume"] > 22:
                    prev_vol = sp_now["volume"]
                    JT.spotify_control("volume", "18")
            except Exception:
                pass
            play_chime_on_station()

            # Record command with adaptive VAD (up to 10.5s, stop after 0.85s silence once speech started)
            bg = float(np.median(noise_rms)) if noise_rms else 120.0
            speech_thr = max(bg * 1.8, 180.0)
            cmd_pcm = bytearray()
            started = False
            silent_chunks = 0
            max_chunks = int(10.5 / 0.06)
            wait_speech_chunks = int(2.8 / 0.06)
            stop_silence_chunks = int(0.85 / 0.06)

            for idx in range(max_chunks):
                r2 = ff_proc.stdout.read(chunk_bytes)
                if len(r2) < chunk_bytes:
                    break
                cmd_pcm.extend(r2)
                x2 = np.frombuffer(r2, dtype=np.int16).astype(np.float32)
                rms2 = float(np.sqrt(np.mean(x2 ** 2) + 1e-6))
                if rms2 >= speech_thr:
                    started = True
                    silent_chunks = 0
                elif started:
                    silent_chunks += 1
                    if silent_chunks >= stop_silence_chunks:
                        break
                elif idx >= wait_speech_chunks:
                    break

            ref = uuid.uuid4().hex
            capture = {"recognized": False, "score": round(float(score), 3), "speech": started}
            voice_start = time.monotonic()
            if started and len(cmd_pcm) >= int(0.4 * SR * 2):
                # Normalize recorded audio up to clean speech level for Whisper
                arr = np.frombuffer(bytes(cmd_pcm), dtype=np.int16).astype(np.float32)
                peak = float(np.max(np.abs(arr)) or 1.0)
                norm_gain = min(28.0, 22000.0 / peak)
                arr_norm = np.clip(arr * norm_gain, -32767.0, 32767.0).astype(np.int16).tobytes()
                t_asr = time.monotonic()
                try:
                    text = whisper_transcribe(arr_norm)
                    capture["recognized"] = bool(text)
                    print(f"[usb-mic] ASR ({journal.ms(t_asr)}ms, recognized={bool(text)})", flush=True)
                except Exception as e:
                    capture.update(phase="asr", error=type(e).__name__)
                    print(f"[usb-mic] ASR error: {type(e).__name__}", flush=True)
                    text = ""
                capture["asr_ms"] = journal.ms(t_asr)

                if text:
                    t_llm = time.monotonic()
                    try:
                        capture["phase"] = "proxy"
                        reply = ask_jarvis(text, history, ref)
                        print(f"[usb-mic] JARVIS ({journal.ms(t_llm)}ms, present={bool(reply)})", flush=True)
                        capture["delivered"] = False
                        if reply:
                            capture["phase"] = "tts"
                            speak_reply_on_station(reply)
                            capture["delivered"] = True
                    except Exception as e:
                        capture["error"] = type(e).__name__
                        print(f"[usb-mic] LLM/TTS error: {type(e).__name__}", flush=True)
            journal.record("usb_mic", "voice", event_id=ref, ms=journal.ms(voice_start), **capture)

            # Restore Spotify volume unless user just paused/stopped/changed volume via voice
            if prev_vol is not None:
                try:
                    sp_after = JT.spotify_now_playing()
                    if sp_after.get("status") == "playing":
                        JT.spotify_control("volume", str(prev_vol))
                except Exception:
                    pass

            # Reset spotter state & avoid re-triggering on our own reply
            st = sp.init_state()
            smooth_buf.clear()
            tail = np.zeros(overlap_samples, dtype=np.float32)
            cooldown_until = time.monotonic() + 1.5


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mic", default="", help="AVFoundation audio device index (auto-detected if empty)")
    ap.add_argument("--thr", type=float, default=WAKE_THRESHOLD, help="Wake-word threshold")
    args = ap.parse_args()
    idx = args.mic or find_avfoundation_mic_index()
    run_listener(idx, args.thr)


if __name__ == "__main__":
    main()
