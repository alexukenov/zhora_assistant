#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Speaker-independent training & export pipeline for Station Zhora wake word («Жора»).

Subcommands:
  gen-local    --out DIR   (run in venv_tts: Silero v4, Piper ONNX, macOS say)
  gen-edge     --out DIR   (run in tg_venv: Edge-TTS 6 virtual pitch/rate profiles)
  decode-music --out DIR   (decode music_*.oga from real_uploads into 16kHz mono wav)
  train        --out DIR   (run in venv312: multi-gender holdout + VTLP + SpecAugment)
  select       --out DIR --run RUN_DIR
  export       --out DIR --run RUN_DIR --weights epXX.weights.h5 --dest provisioner/wakeword
"""
from __future__ import annotations

import argparse
import array
import asyncio
import glob
import hashlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from collections import Counter
from pathlib import Path

try:
    import numpy as np
except ImportError:  # tg_venv only needs stdlib + edge_tts
    np = None  # type: ignore[assignment]

REPO_ROOT = Path(__file__).resolve().parent.parent
WW_TOOLS = REPO_ROOT / "station-custom-wake-word" / "tools"
TTS_DIR = REPO_ROOT / "station-custom-wake-word" / "work" / "tts"
REAL_UPLOADS = REPO_ROOT / "station-custom-wake-word" / "work" / "real_uploads"
DEFAULT_LONG_NEG = REPO_ROOT / "station-custom-wake-word" / "work" / "sonet" / "test_long_neg2.wav"
DEFAULT_FLAGS_TPL = REPO_ROOT / "station-custom-wake-word" / "deploy" / "model-dir" / "flags.txt"

SR = 16000
FRAME, SHIFT, NFFT, NMEL = 400, 160, 512, 40
CHUNK = 6
SEQ = 240
POS_BEFORE, POS_AFTER = 12, 4
CLASSES = ["filler", "алиса", "жора"]
KIND2CLS = {"pos_alisa": 1, "pos_zhora": 2}
SENT2CLS = {"sent_alisa": 1, "sent_zhora": 2}

ENGINE_OPS = {
    "CONCATENATION": 2,
    "CONV_2D": 3,
    "DEPTHWISE_CONV_2D": 3,
    "DEQUANTIZE": 2,
    "MUL": 2,
    "QUANTIZE": 1,
    "SOFTMAX": 2,
    "STRIDED_SLICE": 2,
    "SUM": 2,
    "TRANSPOSE": 2,
    "HARD_SWISH": 1,
}

# Speaker gender mapping for honest per-gender metrics
VOICE_GENDER = {
    "silero-aidar": "male",
    "silero-eugene": "male",
    "silero-baya": "female",
    "silero-kseniya": "female",
    "silero-xenia": "female",
    "piper-denis": "male",
    "piper-dmitri": "male",
    "piper-ruslan": "male",
    "piper-irina": "female",
    "say-Milena": "female",
    "edge-dmitry-deep": "male",
    "edge-dmitry-norm": "male",
    "edge-dmitry-high": "female",
    "edge-svetlana-deep": "male",
    "edge-svetlana-norm": "female",
    "edge-svetlana-high": "female",
    "shift-bass": "male",
    "shift-baritone": "male",
    "shift-male-mid": "male",
    "shift-male-tenor": "male",
    "shift-soprano": "female",
    "shift-child": "female",
    "shift-holdout-bass": "male",
    "shift-holdout-child": "female",
}

KEYWORDS = {
    "zhora": ["Жора", "Жора.", "Жора!", "Жо+ра", "Жора,", "Жора?"],
    "alisa": ["Алиса", "Алиса.", "Алиса!", "Али+са", "Алиса,", "Алиса?"],
}

# Hard phonetic negatives specifically chosen for «Жора» and «Алиса»
NEG_WORDS = [
    "жара", "жар", "жарко", "жаркий", "жаркое", "жарить", "жареный",
    "журавль", "журнал", "жёрнов", "жёлудь", "жёсткий",
    "жёстко", "жерар", "жираф", "жюри", "жёлтый", "жена", "жир", "жирный",
    "жертва", "жест", "гора", "горы", "город", "горло", "гордо", "горе",
    "пора", "поры", "нора", "кора", "короб", "корова", "скоро", "скорая",
    "скорость", "хор", "хором", "хорошо", "штора", "шторы", "шторм", "шорох",
    "шоу", "шорты", "шоколад", "флора", "фора", "свора", "ссора", "споры",
    "опора", "дорога", "дорого", "дорогой", "порог", "порода", "порой",
    "мороз", "море", "ворота", "ворон", "ворона", "воробей", "сорок",
    "сорока", "торт", "тормоз", "торнадо", "борода", "георгий", "григорий",
    "егор", "игорь", "фёдор", "фёдора", "артур", "тимур", "юра", "шура",
    "джордж", "джордан", "мажор", "минор", "стажёр",
    "режиссёр", "дирижёр", "тренажёр", "массажёр", "ухажёр", "дежурный",
    "абажур", "бонжур", "кожура", "мишура", "температура", "культура",
    "фигура", "природа", "здорово", "здоровье", "мотор", "дозор", "позор",
    "узор", "обзор", "разговор", "договор", "коридор", "помидор", "светофор",
    "директор", "доктор", "виктор", "аврора", "пандора", "вчера", "утра",
    "игра", "икра", "дыра", "пара", "фара", "тара", "ура",
    "Яндекс", "Лариса", "Василиса", "Мелисса", "Анфиса", "Раиса",
    "Джарвис", "Маруся", "Салют", "Сири", "Джой", "хватит", "пауза",
]

NEG_SENTENCES = [
    "Какая завтра погода за городом?", "Поставь будильник на семь утра.",
    "Включи свет на кухне.", "Выключи телевизор, пожалуйста.",
    "Сколько сейчас времени?", "Расскажи новости.",
    "Напомни позвонить другу вечером.", "Где мои ключи, ты не видела?",
    "Давай поужинаем пораньше сегодня.", "Передай соль, пожалуйста.",
    "Я сегодня очень устал на работе.", "Завтра поедем на дачу, если не будет дождя.",
    "Курс доллара вырос на два процента.", "Правительство обсуждает новый бюджет.",
    "В столице открылась выставка современного искусства.",
    "Футболисты провели тренировку перед матчем.",
    "Приготовь мне чашку кофе без сахара.", "Сделай потише, ребёнок спит.",
    "Когда приедет курьер с заказом?", "Надо купить хлеб, молоко и яйца.",
    "Ты записал показания счётчиков?", "Котёл опять мигает ошибкой.",
    "Позвони в управляющую компанию.", "Включи сериал на телевизоре.",
    "Следующий трек.", "Поставь на паузу.", "Продолжи воспроизведение.",
    "Громче на два деления.", "Тише, пожалуйста.",
    "Сколько будет двадцать семь умножить на три?", "Переведи слово дом.",
    "Какой сегодня день недели?", "Расскажи анекдот.", "Спокойной ночи.",
    "Доброе утро, как спалось?", "Во сколько закрывается магазин?",
    "Запиши в список покупок порошок.", "Какие пробки по дороге на работу?",
    "Включи радио Маяк.", "Найди рецепт борща.", "Сколько километров до вокзала?",
    "Открой шторы в спальне.", "Поставь таймер на десять минут.",
    "Выключи всё и пойдём спать.", "Соседка звонила, просила перезвонить.",
    "Опять до ночи сидишь в ноутбуке.", "Рейс вылетает в субботу утром.",
    "Сегодня по телевизору показывали фильм.", "Соседи сверху снова сверлят.",
    "На улице минус пять и гололёд.", "Собака просится гулять.",
    "Кот уронил цветок с подоконника.", "Машина не заводится, аккумулятор сел.",
    "Надо записаться к стоматологу.", "Переключи на первый канал.",
    "Что идёт сегодня вечером?", "Включи мультики для детей.",
    "Поставь песню про жирафа.", "Расскажи сказку про колобка.",
    "Сколько стоит билет на поезд?", "Закажи такси через пятнадцать минут.",
    "Сегодня на улице такая жара.", "Хорошо, договорились на завтра.",
    "Егор и Фёдор скоро приедут в город.", "Надень шорты, там очень жарко.",
    "Ворона сидит на заборе около дороги.", "Мотор работает ровно и без шума.",
    "Дежурный врач заступил на смену.", "Высокая температура держится второй день.",
    "Пора выходить из дома, уже поздно.", "В коридоре включён ночной абажур.",
    "У этого тренажёра новый режиссёр.", "Этот мажорный аккорд звучит здорово.",
    "Положи помидоры в короб на кухне.", "Шорох за дверью разбудил кота.",
    "Вчера вечером был сильный шторм.", "Передай, пожалуйста, журнал со стола.",
    "Юра и Шура пошли гулять в горах.", "Какая красивая природа за окном.",
]

PREFIXES = ["Эй,", "Слушай,", "Так,", "Ну,", "Скажи,", "Привет,", "Послушай,", "Э-э,", "Итак,"]

SENT_TEMPLATES = [
    "{KW}, включи свет на кухне.", "{KW}, какая сегодня погода?", "{KW}, сколько времени?",
    "{KW}, поставь будильник на семь.", "{KW}, напомни позвонить другу.",
    "{KW}, расскажи анекдот.", "{KW}, тише.", "{KW}, громче.", "{KW}, стоп.",
    "{KW}, продолжай.", "{KW}, что нового?", "{KW}, какой курс доллара?",
    "{KW}, сколько будет семью восемь?", "{KW}, переведи слово кошка.",
    "{KW}, включи музыку.", "{KW}, выключи телевизор.", "{KW}, где мои ключи?",
    "{KW}, закажи такси.", "{KW}, спокойной ночи.", "{KW}, доброе утро.",
    "{KW}!", "{KW}?", "{KW}.", "{KW}, ты здесь?", "{KW}, слушай.",
    "Эй, {KW}, какая погода?", "Слушай, {KW}, сколько времени?",
    "Скажи, {KW}, что делать?", "Привет, {KW}.", "Так, {KW}, записывай.",
    "Ну-ка, {KW}, напомни про дела.", "Послушай, {KW}, тише.",
    "Итак, {KW}, поехали.", "Ладно, {KW}, выключи всё.", "Хорошо, {KW}, спасибо.",
    "Включи свет, {KW}.", "Какая погода, {KW}?", "Сколько времени, {KW}?",
    "Спасибо, {KW}.", "Пока, {KW}.", "Я спрашиваю тебя, {KW}.",
    "Где ты, {KW}?", "Поставь таймер, {KW}.", "Напомни мне, {KW}, про врача.",
    "Давай, {KW}, расскажи сказку.",
]

TEST_POS_ZHORA = [
    "Жора, включи свет на кухне.", "Эй, Жора, какая сегодня погода?",
    "Скажи-ка, Жора, сколько времени?", "Жора!",
    "Жора, напомни позвонить другу.", "Слушай, Жора, расскажи анекдот.",
    "Жора, поставь будильник на семь.", "А ну-ка, Жора, сколько будет дважды два?",
    "Жора, тише.", "Привет, Жора.", "Спасибо, Жора.", "Включи музыку, Жора.",
]
TEST_POS_ALISA = [
    "Алиса, включи музыку.", "Алиса, какая погода завтра?",
    "Эй, Алиса, сколько времени?", "Алиса!", "Привет, Алиса.",
]
TEST_NEG_SENT = [
    "Сегодня на улице очень жарко.", "Такая жара стоит всю неделю.",
    "Открой шторы в спальне.", "Закрой, пожалуйста, штору на кухне.",
    "Егор и Фёдор скоро приедут.", "Игорь уже вышел из дома.",
    "Хорошо, договорились на завтра.", "Дорога до города занимает час.",
    "Пора выходить, уже скоро поезд.", "В коридоре горит старый абажур.",
    "Он включил новый тренажёр.", "Это отличный мажорный аккорд.",
    "Ворона сидит на воротах.", "Надень шорты и возьми шоколад.",
    "У кота мягкая кожура и жёлтый хвост.", "Помидоры лежат в коробе.",
    "Утром был сильный мороз и шторм.", "Высокая температура спала к вечеру.",
    "Журнал лежит рядом со светофором.", "Мотор завёлся с первой попытки.",
    "Юра и Шура гуляли в горах.", "Какая красивая природа весной.",
    "Включи свет на кухне.", "Какая завтра погода?",
    "Напомни позвонить другу.", "Сколько времени?",
    "Джарвис, включи музыку.", "Лариса, Мелисса и Василиса.",
]


# ---------------- audio helpers ----------------
def write_wav(path: str | Path, x: np.ndarray) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    x = np.clip(x, -1.0, 1.0)
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((x * 32767.0).astype(np.int16).tobytes())


def read_wav_i16(path: str | Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32)
        if w.getnchannels() == 2:
            x = x.reshape(-1, 2).mean(axis=1)
        if w.getframerate() != SR:
            n = int(round(len(x) * SR / w.getframerate()))
            x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)
    return x


def resample(x: np.ndarray, sr: int) -> np.ndarray:
    if sr == SR:
        return x
    n = int(round(len(x) * SR / sr))
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


def trim(x: np.ndarray, thr_db: float = -40.0, pad: float = 0.08) -> np.ndarray:
    if len(x) == 0:
        return x
    thr = 10 ** (thr_db / 20.0) * max(1e-6, float(np.abs(x).max()))
    idx = np.where(np.abs(x) > thr)[0]
    if len(idx) == 0:
        return x
    a = max(0, int(idx[0]) - int(pad * SR))
    b = min(len(x), int(idx[-1]) + int(pad * SR))
    return x[a:b]


def pause_segments(x: np.ndarray, min_gap: float = 0.10, min_len: float = 0.12):
    hop = 80
    n = len(x) // hop
    if n <= 0:
        return []
    e = np.sqrt(np.mean(x[: n * hop].reshape(n, hop) ** 2, axis=1) + 1e-6)
    thr = max(float(np.percentile(e, 20)) * 4.0, float(np.max(e)) * 0.02, 40.0)
    v = e > thr
    segs = []
    i = 0
    while i < n:
        if v[i]:
            j = i
            while j < n:
                if v[j]:
                    j += 1
                    continue
                k = j
                while k < n and not v[k]:
                    k += 1
                if (k - j) * hop / SR >= min_gap or k >= n:
                    break
                j = k
            segs.append((i * hop / SR, j * hop / SR))
            i = j
        else:
            i += 1
    return [s for s in segs if s[1] - s[0] >= min_len]


def align_keyword_end(path: str | Path, text: str, kw: str) -> float | None:
    ch = [c.strip() for c in re.split(r"[,.!?;:]+", text) if c.strip()]
    idx = next((i for i, c in enumerate(ch) if kw in c.lower()), None)
    if idx is None:
        return None
    segs = pause_segments(read_wav_i16(path))
    if len(segs) != len(ch):
        return None
    words = ch[idx].lower().split()
    hit = next((w for w in words if kw in w), None)
    if hit is None:
        return None
    if len(words) > 1 and words.index(hit) != len(words) - 1:
        return None
    return round(float(segs[idx][1]), 3)


# ---------------- local TTS backends (venv_tts) ----------------
class SayBackend:
    name = "say"
    voices = ["Milena"]

    def synth(self, text: str, voice: str) -> np.ndarray:
        rate = random.choice([125, 145, 165, 185, 205, 225, 240])
        with tempfile.TemporaryDirectory() as d:
            aiff = os.path.join(d, "t.aiff")
            wavp = os.path.join(d, "t.wav")
            subprocess.run(["say", "-v", voice, "-r", str(rate), "-o", aiff, text.replace("+", "")], check=True)
            subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", aiff, wavp], check=True)
            with wave.open(wavp, "rb") as w:
                x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0
        return x


class SileroBackend:
    name = "silero"
    voices = ["aidar", "baya", "kseniya", "xenia", "eugene"]

    def __init__(self):
        import torch
        torch.set_num_threads(4)
        imp = torch.package.PackageImporter(str(TTS_DIR / "v4_ru.pt"))
        self.model = imp.load_pickle("tts_models", "model")
        self.model.to(torch.device("cpu"))

    def synth(self, text: str, voice: str) -> np.ndarray:
        rate = random.choice(["x-slow", "slow", "medium", "medium", "fast", "x-fast"])
        pitch = random.choice(["x-low", "low", "medium", "medium", "high", "x-high"])
        ssml = f"<speak><prosody rate='{rate}' pitch='{pitch}'>{text}</prosody></speak>"
        try:
            a = self.model.apply_tts(ssml_text=ssml, speaker=voice, sample_rate=24000, put_accent=True, put_yo=True)
        except Exception:
            a = self.model.apply_tts(text=text.replace("+", ""), speaker=voice, sample_rate=24000)
        return resample(a.numpy().astype(np.float32), 24000)


class PiperBackend:
    name = "piper"
    voices = ["irina", "denis", "dmitri", "ruslan"]

    def __init__(self):
        from piper import PiperVoice
        self.v = {n: PiperVoice.load(str(TTS_DIR / f"ru_RU-{n}-medium.onnx")) for n in self.voices}

    def synth(self, text: str, voice: str) -> np.ndarray:
        ls = random.choice([0.78, 0.88, 0.96, 1.0, 1.08, 1.18, 1.28])
        v = self.v[voice]
        txt = text.replace("+", "")
        try:
            from piper import SynthesisConfig
            cfg = SynthesisConfig(
                length_scale=ls,
                noise_scale=random.uniform(0.45, 0.85),
                noise_w_scale=random.uniform(0.55, 1.05),
            )
            chunks = list(v.synthesize(txt, syn_config=cfg))
            pcm = b"".join(c.audio_int16_bytes for c in chunks)
            sr = chunks[0].sample_rate if chunks else v.config.sample_rate
        except ImportError:
            pcm = b"".join(v.synthesize_stream_raw(txt, length_scale=ls))
            sr = v.config.sample_rate
        x = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0
        return resample(x, sr)


def cmd_gen_local(args) -> int:
    out = Path(args.out).resolve()
    raw_dir = out / "raw_local"
    test_dir = out / "test"
    raw_dir.mkdir(parents=True, exist_ok=True)
    test_dir.mkdir(parents=True, exist_ok=True)
    random.seed(args.seed)

    backends = []
    for name in args.backends.split(","):
        try:
            cls = {"say": SayBackend, "silero": SileroBackend, "piper": PiperBackend}[name.strip()]
            backends.append(cls())
            print(f"[gen-local] backend OK: {name}", flush=True)
        except Exception as exc:
            print(f"[gen-local] backend SKIP: {name}: {exc}", flush=True)

    man_path = raw_dir / "manifest.jsonl"
    test_man_path = test_dir / "manifest_local.jsonl"

    with open(man_path, "w", encoding="utf-8") as man, open(test_man_path, "w", encoding="utf-8") as tman:
        def emit(base_dir: Path, writer, kind: str, vtag: str, text: str, x: np.ndarray, tag: str, kw: str | None = None):
            x = trim(x)
            if len(x) < int(SR * 0.14):
                return
            p = base_dir / kind / f"{vtag}-{tag}.wav"
            write_wav(p, x)
            rec = {"path": str(p), "kind": kind, "voice": vtag, "text": text, "dur": round(len(x) / SR, 3)}
            if kw:
                rec["kw"] = kw
                rec["kw_end"] = align_keyword_end(p, text, kw)
            writer.write(json.dumps(rec, ensure_ascii=False) + "\n")

        for be in backends:
            for voice in be.voices:
                vtag = f"{be.name}-{voice}"
                t0 = time.time()
                # Isolated keywords
                for kw, variants in KEYWORDS.items():
                    cnt = args.per_voice if kw == "zhora" else max(20, int(args.per_voice * 0.7))
                    for i in range(cnt):
                        txt = random.choice(variants)
                        try:
                            emit(raw_dir, man, f"pos_{kw}", vtag, txt, be.synth(txt, voice), f"{i:03d}")
                        except Exception as e:
                            print(f"err {vtag} {txt}: {e}", flush=True)
                # Whole sentences with keyword
                for kw, kind in (("Жора", "sent_zhora"), ("Алиса", "sent_alisa")):
                    cnt = args.sent_per_voice if kw == "Жора" else max(18, int(args.sent_per_voice * 0.6))
                    for i in range(cnt):
                        txt = random.choice(SENT_TEMPLATES).replace("{KW}", kw)
                        try:
                            emit(raw_dir, man, kind, vtag, txt, be.synth(txt, voice), f"s{i:03d}", kw=kw.lower())
                        except Exception as e:
                            print(f"err {vtag} {txt}: {e}", flush=True)
                # Hard negative words (each 1x or 2x for silero/piper)
                reps = 2 if be.name in ("silero", "piper") else 1
                for i, w in enumerate(NEG_WORDS):
                    for r in range(reps):
                        try:
                            emit(raw_dir, man, "neg_word", vtag, w, be.synth(w, voice), f"{i:03d}-{r}")
                        except Exception as e:
                            print(f"err {vtag} {w}: {e}", flush=True)
                # Negative sentences
                sents = random.sample(NEG_SENTENCES, min(args.neg_sent_per_voice, len(NEG_SENTENCES)))
                for i, s in enumerate(sents):
                    try:
                        emit(raw_dir, man, "neg_sent", vtag, s, be.synth(s, voice), f"{i:03d}")
                    except Exception as e:
                        print(f"err {vtag} {s}: {e}", flush=True)
                # Prefixes
                for i, pfx in enumerate(PREFIXES):
                    try:
                        emit(raw_dir, man, "neg_prefix", vtag, pfx, be.synth(pfx, voice), f"{i:03d}")
                    except Exception as e:
                        print(f"err {vtag} {pfx}: {e}", flush=True)

                # Independent testset for Silero & Piper (not say, to avoid overfitting testset)
                if be.name in ("silero", "piper"):
                    for kind, texts in (("pos_zhora", TEST_POS_ZHORA), ("pos_alisa", TEST_POS_ALISA), ("neg_sent", TEST_NEG_SENT)):
                        for i, txt in enumerate(texts):
                            try:
                                emit(test_dir, tman, kind, vtag, txt, be.synth(txt, voice), f"{i:02d}")
                            except Exception as e:
                                print(f"test err {vtag} {txt}: {e}", flush=True)
                man.flush()
                tman.flush()
                print(f"[gen-local] done {vtag} in {time.time() - t0:.1f}s", flush=True)
    return 0


# ---------------- Edge-TTS backend (tg_venv) ----------------
EDGE_PROFILES = [
    ("edge-dmitry-deep", "ru-RU-DmitryNeural", (-20, -14)),
    ("edge-dmitry-norm", "ru-RU-DmitryNeural", (-4, 4)),
    ("edge-dmitry-high", "ru-RU-DmitryNeural", (14, 22)),
    ("edge-svetlana-deep", "ru-RU-SvetlanaNeural", (-20, -14)),
    ("edge-svetlana-norm", "ru-RU-SvetlanaNeural", (-4, 4)),
    ("edge-svetlana-high", "ru-RU-SvetlanaNeural", (14, 24)),
]


def _ffmpeg_mp3_to_wav(mp3_path: str, wav_path: str) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", mp3_path, "-ac", "1", "-ar", str(SR), "-sample_fmt", "s16", wav_path],
        check=True,
    )


def _read_wav_pcm_py(path: str | Path) -> list[int]:
    with wave.open(str(path), "rb") as w:
        raw = w.readframes(w.getnframes())
    arr = array.array("h")
    arr.frombytes(raw)
    return list(arr)


def _trim_pcm_py(samples: list[int], thr_db: float = -40.0, pad: float = 0.08) -> list[int]:
    if not samples:
        return samples
    peak = max(1, max(abs(v) for v in samples))
    thr = (10.0 ** (thr_db / 20.0)) * peak
    first = next((i for i, v in enumerate(samples) if abs(v) > thr), None)
    if first is None:
        return samples
    last = next((i for i in range(len(samples) - 1, -1, -1) if abs(samples[i]) > thr), first)
    a = max(0, first - int(pad * SR))
    b = min(len(samples), last + int(pad * SR))
    return samples[a:b]


def _write_wav_pcm_py(path: str | Path, samples: list[int]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    arr = array.array("h", (max(-32767, min(32767, int(v))) for v in samples))
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(arr.tobytes())


def _align_keyword_end_py(samples: list[int], text: str, kw: str) -> float | None:
    ch = [c.strip() for c in re.split(r"[,.!?;:]+", text) if c.strip()]
    idx = next((i for i, c in enumerate(ch) if kw in c.lower()), None)
    if idx is None:
        return None
    hop = 80
    n = len(samples) // hop
    if n <= 0:
        return None
    energies = []
    for i in range(n):
        seg = samples[i * hop:(i + 1) * hop]
        energies.append(math.sqrt(sum(v * v for v in seg) / hop + 1e-6))
    se = sorted(energies)
    p20 = se[max(0, int(0.2 * len(se)) - 1)]
    thr = max(p20 * 4.0, max(energies) * 0.02, 40.0)
    voiced = [e > thr for e in energies]
    segs = []
    i = 0
    while i < n:
        if voiced[i]:
            j = i
            while j < n:
                if voiced[j]:
                    j += 1
                    continue
                k = j
                while k < n and not voiced[k]:
                    k += 1
                if (k - j) * hop / SR >= 0.10 or k >= n:
                    break
                j = k
            a, b = i * hop / SR, j * hop / SR
            if b - a >= 0.12:
                segs.append((a, b))
            i = j
        else:
            i += 1
    if len(segs) != len(ch):
        return None
    words = ch[idx].lower().split()
    hit = next((w for w in words if kw in w), None)
    if hit is None:
        return None
    if len(words) > 1 and words.index(hit) != len(words) - 1:
        return None
    return round(float(segs[idx][1]), 3)


async def _edge_synth_one(edge_tts, text: str, voice: str, pitch_hz: int, rate_pct: int, dest_wav: Path) -> bool:
    clean = text.replace("+", "")
    pitch = f"{pitch_hz:+d}Hz"
    rate = f"{rate_pct:+d}%"
    for attempt in range(3):
        with tempfile.TemporaryDirectory() as td:
            mp3_p = os.path.join(td, "t.mp3")
            wav_p = os.path.join(td, "t.wav")
            try:
                comm = edge_tts.Communicate(clean, voice=voice, rate=rate, pitch=pitch)
                await asyncio.wait_for(comm.save(mp3_p), timeout=18.0)
                _ffmpeg_mp3_to_wav(mp3_p, wav_p)
                samples = _trim_pcm_py(_read_wav_pcm_py(wav_p))
                if len(samples) < int(SR * 0.14):
                    return False
                _write_wav_pcm_py(dest_wav, samples)
                return True
            except Exception as exc:
                if attempt == 2:
                    print(f"[gen-edge] skip {voice} '{clean[:24]}': {type(exc).__name__}: {exc}", flush=True)
                    return False
                await asyncio.sleep(0.8 * (attempt + 1))
    return False


async def _run_edge_gen(args) -> int:
    import edge_tts
    out = Path(args.out).resolve()
    raw_dir = out / "raw_edge"
    test_dir = out / "test"
    raw_dir.mkdir(parents=True, exist_ok=True)
    test_dir.mkdir(parents=True, exist_ok=True)
    random.seed(args.seed)

    # Probe connectivity quickly before scheduling full batch
    probe_wav = raw_dir / "_probe.wav"
    ok_probe = await _edge_synth_one(edge_tts, "Жора", "ru-RU-DmitryNeural", 0, 0, probe_wav)
    if probe_wav.exists():
        probe_wav.unlink()
    if not ok_probe:
        print("[gen-edge] Edge-TTS unavailable right now; exiting gracefully with code 2", flush=True)
        return 2

    sem = asyncio.Semaphore(4)
    tasks_raw = []
    tasks_test = []

    for vtag, voice, (p_lo, p_hi) in EDGE_PROFILES:
        for i in range(args.per_voice):
            txt = random.choice(KEYWORDS["zhora"])
            tasks_raw.append(("pos_zhora", vtag, voice, p_lo, p_hi, txt, raw_dir / "pos_zhora" / f"{vtag}-{i:03d}.wav", None))
        for i in range(max(12, int(args.per_voice * 0.6))):
            txt = random.choice(KEYWORDS["alisa"])
            tasks_raw.append(("pos_alisa", vtag, voice, p_lo, p_hi, txt, raw_dir / "pos_alisa" / f"{vtag}-{i:03d}.wav", None))
        for i in range(args.sent_per_voice):
            txt = random.choice(SENT_TEMPLATES).replace("{KW}", "Жора")
            tasks_raw.append(("sent_zhora", vtag, voice, p_lo, p_hi, txt, raw_dir / "sent_zhora" / f"{vtag}-s{i:03d}.wav", "жора"))
        for i in range(max(10, args.sent_per_voice // 2)):
            txt = random.choice(SENT_TEMPLATES).replace("{KW}", "Алиса")
            tasks_raw.append(("sent_alisa", vtag, voice, p_lo, p_hi, txt, raw_dir / "sent_alisa" / f"{vtag}-s{i:03d}.wav", "алиса"))
        sampled_neg_words = random.sample(NEG_WORDS, min(args.neg_words_per_voice, len(NEG_WORDS)))
        for i, w in enumerate(sampled_neg_words):
            tasks_raw.append(("neg_word", vtag, voice, p_lo, p_hi, w, raw_dir / "neg_word" / f"{vtag}-{i:03d}.wav", None))
        sampled_neg_sents = random.sample(NEG_SENTENCES, min(args.neg_sent_per_voice, len(NEG_SENTENCES)))
        for i, s in enumerate(sampled_neg_sents):
            tasks_raw.append(("neg_sent", vtag, voice, p_lo, p_hi, s, raw_dir / "neg_sent" / f"{vtag}-{i:03d}.wav", None))

        # Testset samples from edge profiles (diverse pitch/gender)
        for i, txt in enumerate(TEST_POS_ZHORA[:6]):
            tasks_test.append(("pos_zhora", vtag, voice, p_lo, p_hi, txt, test_dir / "pos_zhora" / f"{vtag}-{i:02d}.wav"))
        for i, txt in enumerate(TEST_POS_ALISA[:3]):
            tasks_test.append(("pos_alisa", vtag, voice, p_lo, p_hi, txt, test_dir / "pos_alisa" / f"{vtag}-{i:02d}.wav"))
        for i, txt in enumerate(TEST_NEG_SENT[:10]):
            tasks_test.append(("neg_sent", vtag, voice, p_lo, p_hi, txt, test_dir / "neg_sent" / f"{vtag}-{i:02d}.wav"))

    print(f"[gen-edge] scheduled {len(tasks_raw)} train + {len(tasks_test)} test clips", flush=True)
    ok_raw = 0
    done_raw = 0

    async def worker_raw(item):
        nonlocal ok_raw, done_raw
        kind, vtag, voice, p_lo, p_hi, txt, dest, kw = item
        if dest.is_file() and dest.stat().st_size > 2000:
            ok_raw += 1
            done_raw += 1
            pcm = _read_wav_pcm_py(dest)
            rec = {"path": str(dest), "kind": kind, "voice": vtag, "text": txt, "dur": round(len(pcm) / SR, 3)}
            if kw:
                rec["kw"] = kw
                rec["kw_end"] = _align_keyword_end_py(pcm, txt, kw)
            return rec
        pitch_hz = random.randint(p_lo, p_hi)
        rate_pct = random.randint(-20, 20)
        async with sem:
            ok = await _edge_synth_one(edge_tts, txt, voice, pitch_hz, rate_pct, dest)
        done_raw += 1
        if done_raw % 60 == 0:
            print(f"[gen-edge] raw {done_raw}/{len(tasks_raw)} (ok={ok_raw})", flush=True)
        if not ok:
            return None
        ok_raw += 1
        pcm = _read_wav_pcm_py(dest)
        rec = {"path": str(dest), "kind": kind, "voice": vtag, "text": txt, "dur": round(len(pcm) / SR, 3)}
        if kw:
            rec["kw"] = kw
            rec["kw_end"] = _align_keyword_end_py(pcm, txt, kw)
        return rec

    async def worker_test(item):
        kind, vtag, voice, p_lo, p_hi, txt, dest = item
        if dest.is_file() and dest.stat().st_size > 2000:
            return {"path": str(dest), "kind": kind, "voice": vtag, "text": txt}
        pitch_hz = random.randint(p_lo, p_hi)
        rate_pct = random.randint(-12, 12)
        async with sem:
            ok = await _edge_synth_one(edge_tts, txt, voice, pitch_hz, rate_pct, dest)
        if not ok:
            return None
        return {"path": str(dest), "kind": kind, "voice": vtag, "text": txt}

    res_raw = await asyncio.gather(*(worker_raw(it) for it in tasks_raw))
    res_test = await asyncio.gather(*(worker_test(it) for it in tasks_test))

    with open(raw_dir / "manifest.jsonl", "w", encoding="utf-8") as f:
        for r in res_raw:
            if r:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    with open(test_dir / "manifest_edge.jsonl", "w", encoding="utf-8") as f:
        for r in res_test:
            if r:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"[gen-edge] finished: {sum(1 for r in res_raw if r)} raw, {sum(1 for r in res_test if r)} test", flush=True)
    return 0


def cmd_gen_edge(args) -> int:
    return asyncio.run(_run_edge_gen(args))


def cmd_decode_music(args) -> int:
    out = Path(args.out).resolve() / "music"
    out.mkdir(parents=True, exist_ok=True)
    found = sorted(REAL_UPLOADS.glob("music_*.oga"))
    decoded = 0
    for src in found:
        dst = out / f"{src.stem}.wav"
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-ac", "1", "-ar", str(SR), "-sample_fmt", "s16", str(dst)],
            check=True,
        )
        decoded += 1
        print(f"[decode-music] {src.name} -> {dst.name} ({dst.stat().st_size} bytes)", flush=True)
    print(f"[decode-music] total: {decoded} files", flush=True)
    return 0


def _ffmpeg_pitch_shift(src: str | Path, dst: str | Path, ratio: float) -> None:
    p = Path(dst)
    p.parent.mkdir(parents=True, exist_ok=True)
    rate_hz = int(round(SR * ratio))
    atempo = round(1.0 / ratio, 4)
    filt = f"asetrate={rate_hz},aresample={SR},atempo={atempo}"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-af", filt, "-ac", "1", "-ar", str(SR), "-sample_fmt", "s16", str(p)],
        check=True,
    )


def cmd_gen_shifted(args) -> int:
    from concurrent.futures import ThreadPoolExecutor

    out = Path(args.out).resolve()
    local_man = out / "raw_local" / "manifest.jsonl"
    test_man = out / "test" / "manifest_local.jsonl"
    if not local_man.is_file():
        raise RuntimeError(f"Missing {local_man}; run gen-local first")

    random.seed(args.seed)
    holdout = {"piper-denis", "silero-xenia"}
    local_items = [json.loads(l) for l in local_man.read_text(encoding="utf-8").splitlines() if l.strip()]
    test_items = [json.loads(l) for l in test_man.read_text(encoding="utf-8").splitlines() if l.strip()] if test_man.is_file() else []

    by_voice_kind: dict[tuple[str, str], list[dict]] = {}
    for it in local_items:
        if it["voice"] in holdout:
            continue
        by_voice_kind.setdefault((it["voice"], it["kind"]), []).append(it)

    train_profiles = [
        ("shift-bass", ["silero-aidar", "piper-ruslan"], 0.80),
        ("shift-baritone", ["silero-eugene", "piper-dmitri"], 0.88),
        ("shift-male-mid", ["silero-aidar", "piper-dmitri"], 0.94),
        ("shift-male-tenor", ["piper-ruslan", "silero-eugene"], 1.08),
        ("shift-soprano", ["silero-baya", "piper-irina"], 1.15),
        ("shift-child", ["silero-kseniya", "say-Milena"], 1.28),
    ]
    kind_caps = {
        "pos_zhora": 35,
        "pos_alisa": 20,
        "sent_zhora": 25,
        "sent_alisa": 15,
        "neg_word": 70,
        "neg_sent": 35,
    }

    shifted_dir = out / "raw_shifted"
    test_dir = out / "test"
    shifted_dir.mkdir(parents=True, exist_ok=True)
    jobs: list[tuple[str, str, float, dict, bool]] = []

    for ptag, src_voices, ratio in train_profiles:
        for kind, cap in kind_caps.items():
            pool: list[dict] = []
            for sv in src_voices:
                pool.extend(by_voice_kind.get((sv, kind), []))
            if not pool:
                continue
            random.shuffle(pool)
            for idx, it in enumerate(pool[:cap]):
                dst = shifted_dir / kind / f"{ptag}-{idx:03d}.wav"
                rec = dict(it)
                rec["path"] = str(dst)
                rec["voice"] = ptag
                jobs.append((it["path"], str(dst), ratio, rec, False))

    # Honest holdout-only shifted test profiles derived ONLY from holdout test wavs
    holdout_test_profiles = [
        ("shift-holdout-bass", "piper-denis", 0.82),
        ("shift-holdout-child", "silero-xenia", 1.24),
    ]
    for ptag, src_voice, ratio in holdout_test_profiles:
        items_for_v = [it for it in test_items if it["voice"] == src_voice]
        for idx, it in enumerate(items_for_v):
            kind = it["kind"]
            dst = test_dir / kind / f"{ptag}-{idx:02d}.wav"
            rec = dict(it)
            rec["path"] = str(dst)
            rec["voice"] = ptag
            jobs.append((it["path"], str(dst), ratio, rec, True))

    print(f"[gen-shifted] running {len(jobs)} ffmpeg pitch/formant shifts...", flush=True)
    t0 = time.time()

    def _run_one(job):
        src, dst, ratio, rec, is_test = job
        _ffmpeg_pitch_shift(src, dst, ratio)
        return rec, is_test

    train_recs = []
    test_recs = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for rec, is_test in ex.map(_run_one, jobs):
            if is_test:
                test_recs.append(rec)
            else:
                train_recs.append(rec)

    (shifted_dir / "manifest.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in train_recs) + "\n",
        encoding="utf-8",
    )
    (test_dir / "manifest_shifted.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in test_recs) + "\n",
        encoding="utf-8",
    )
    print(f"[gen-shifted] done in {time.time() - t0:.1f}s: {len(train_recs)} train, {len(test_recs)} holdout test", flush=True)
    return 0


# ---------------- features & speaker-independent augmentations ----------------
def mel_matrix(alpha: float = 1.0) -> np.ndarray:
    def hz2mel(f):
        return 1127.0 * np.log(1.0 + f / 700.0)
    def mel2hz(m):
        return 700.0 * (np.exp(m / 1127.0) - 1.0)
    pts = mel2hz(np.linspace(hz2mel(20.0), hz2mel(SR / 2.0), NMEL + 2))
    if alpha != 1.0:
        fmax = SR / 2.0
        brk = 0.8 * fmax
        pts = np.where(pts <= brk, pts * alpha, brk * alpha + (pts - brk) * (fmax - brk * alpha) / (fmax - brk))
        pts = np.clip(pts, 0, fmax)
    bins = np.floor((NFFT + 1) * pts / SR).astype(int)
    M = np.zeros((NMEL, NFFT // 2 + 1), dtype=np.float32)
    for i in range(NMEL):
        a, b, c = bins[i], bins[i + 1], bins[i + 2]
        for k in range(a, b):
            M[i, k] = (k - a) / max(1, b - a)
        for k in range(b, c):
            M[i, k] = (c - k) / max(1, c - b)
    return M


MEL = mel_matrix(1.0) if np is not None else None
_ALPHAS = np.round(np.linspace(0.82, 1.20, 20), 3) if np is not None else None
_MELS = {float(a): mel_matrix(float(a)) for a in _ALPHAS} if np is not None else {}
WIN = ((0.5 - 0.5 * np.cos(2 * np.pi * np.arange(FRAME) / (FRAME - 1))) ** 0.85).astype(np.float32) if np is not None else None


def fbank(x16: np.ndarray, alpha: float = 1.0) -> np.ndarray:
    n = 1 + max(0, (len(x16) - FRAME) // SHIFT)
    if n <= 0:
        return np.zeros((0, NMEL), np.float32)
    idx = np.arange(FRAME)[None, :] + SHIFT * np.arange(n)[:, None]
    fr = x16[idx].astype(np.float32)
    fr -= fr.mean(axis=1, keepdims=True)
    fr[:, 1:] -= 0.97 * fr[:, :-1]
    fr[:, 0] *= 0.03
    fr *= WIN
    spec = np.abs(np.fft.rfft(fr, NFFT)) ** 2
    M = MEL if alpha == 1.0 else _MELS.get(float(alpha), MEL)
    return np.log(np.maximum(spec @ M.T, 1e-10)).astype(np.float32)


class NoiseBank:
    def __init__(self, speech: list[np.ndarray], music: list[np.ndarray]):
        self.speech = speech
        self.music = music
        self.rng = np.random.default_rng(0)

    def colored(self, n: int) -> np.ndarray:
        w = self.rng.normal(0, 1, n).astype(np.float32)
        kind = self.rng.integers(0, 3)
        if kind == 1:
            from scipy.signal import lfilter
            w = lfilter([1.0], [1.0, -0.98], w).astype(np.float32)
        elif kind == 2:
            w = np.cumsum(w)
            w -= np.linspace(w[0], w[-1], n)
        return w / (float(np.abs(w).max()) + 1e-6)

    def hum(self, n: int) -> np.ndarray:
        t = np.arange(n) / SR
        return (np.sin(2 * np.pi * 50 * t) + 0.35 * np.sin(2 * np.pi * 100 * t)).astype(np.float32)

    def babble(self, n: int) -> np.ndarray:
        y = np.zeros(n, np.float32)
        for _ in range(int(self.rng.integers(2, 5))):
            s = self.speech[int(self.rng.integers(len(self.speech)))]
            if len(s) >= n:
                o = int(self.rng.integers(0, len(s) - n + 1))
                seg = s[o:o + n]
            else:
                seg = np.pad(s, (0, n - len(s)))
            y += seg / (float(np.abs(seg).max()) + 1e-6)
        return y / (float(np.abs(y).max()) + 1e-6)

    def music_seg(self, n: int) -> np.ndarray:
        m = self.music[int(self.rng.integers(len(self.music)))]
        if len(m) >= n:
            o = int(self.rng.integers(0, len(m) - n + 1))
            seg = m[o:o + n].copy()
        else:
            reps = (n // max(1, len(m))) + 1
            seg = np.tile(m, reps)[:n].copy()
        return seg / (float(np.abs(seg).max()) + 1e-6)

    def sample(self, n: int) -> np.ndarray:
        k = self.rng.random()
        if self.music and k < 0.25:
            return self.music_seg(n)
        if k < 0.52:
            return self.colored(n)
        if k < 0.62:
            return self.hum(n)
        if k < 0.92:
            return self.babble(n)
        return np.zeros(n, np.float32)


def make_rir(rng) -> np.ndarray:
    rt60 = float(rng.uniform(0.12, 0.75))
    n = int(rt60 * SR)
    h = rng.normal(0, 1, n).astype(np.float32) * np.exp(-6.9 * np.arange(n) / n)
    h[0] = 1.0
    return h / (float(np.abs(h).sum()) + 1e-6)


def augment_wave(x: np.ndarray, rng) -> tuple[np.ndarray, float]:
    # Stronger speaker-independent tempo/pitch scaling
    f = float(rng.uniform(0.80, 1.25)) if rng.random() < 0.75 else 1.0
    if f != 1.0:
        n = max(16, int(len(x) / f))
        x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)
    # Volume range (-20..+6 dB)
    x = x * (10.0 ** (float(rng.uniform(-20.0, 6.0)) / 20.0))
    # Room reverberation
    if rng.random() < 0.45:
        from scipy.signal import fftconvolve
        h = make_rir(rng)
        x = fftconvolve(x, h)[: len(x)].astype(np.float32)
    # Spectral tilt
    if rng.random() < 0.35:
        a = float(rng.uniform(-0.65, 0.65))
        y = x.copy()
        y[1:] = x[1:] + a * x[:-1]
        x = y
    # Far-mic lowpass or highpass simulation
    if rng.random() < 0.25:
        from scipy.signal import lfilter
        a = float(rng.uniform(0.25, 0.72))
        x = lfilter([1.0 - a], [1.0, -a], x).astype(np.float32)
    return x, f


def mix_noise(x: np.ndarray, rng, noise: NoiseBank) -> np.ndarray:
    if rng.random() < 0.85:
        nz = noise.sample(len(x))
        snr = float(rng.uniform(-3.0, 25.0))
        px = float(np.mean(x ** 2)) + 1e-6
        pn = float(np.mean(nz ** 2)) + 1e-9
        x = x + nz * np.sqrt(px / (pn * 10.0 ** (snr / 10.0)))
    if rng.random() < 0.05:
        x = np.clip(x, -8000, 8000)
    return np.clip(x, -32767, 32767)


def apply_spec_augment(f: np.ndarray, rng) -> np.ndarray:
    if rng.random() >= 0.35:
        return f
    out = f.copy()
    mean_v = float(out.mean())
    for _ in range(int(rng.integers(1, 3))):
        fw = int(rng.integers(1, 5))
        f0 = int(rng.integers(0, NMEL - fw))
        out[:, f0:f0 + fw] = mean_v
    if len(out) > 12:
        tw = int(rng.integers(2, 7))
        t0 = int(rng.integers(0, len(out) - tw))
        out[t0:t0 + tw, :] = mean_v
    return out


class ZhoraComposer:
    def __init__(self, items: list[dict], music: list[np.ndarray], zhora_share: float = 0.68, seed: int = 0):
        self.rng = np.random.default_rng(seed)
        self.zhora_share = zhora_share
        clean_items = [
            it for it in items
            if not (str(it.get("kind", "")).startswith("neg_") and "жор" in str(it.get("text", "")).lower())
        ]
        self.pos_by_voice: dict[int, dict[str, list[np.ndarray]]] = {1: {}, 2: {}}
        self.sent_by_voice: dict[int, dict[str, list[tuple[np.ndarray, float]]]] = {1: {}, 2: {}}
        for it in clean_items:
            v = it["voice"]
            c = KIND2CLS.get(it["kind"])
            if c:
                self.pos_by_voice[c].setdefault(v, []).append(read_wav_i16(it["path"]))
            sc = SENT2CLS.get(it["kind"])
            if sc and it.get("kw_end"):
                self.sent_by_voice[sc].setdefault(v, []).append((read_wav_i16(it["path"]), float(it["kw_end"])))

        self.pos_genders: dict[int, dict[str, list[str]]] = {}
        self.sent_genders: dict[int, dict[str, list[str]]] = {}
        for c in (1, 2):
            self.pos_genders[c] = {
                "male": [v for v in self.pos_by_voice[c] if VOICE_GENDER.get(v) == "male"],
                "female": [v for v in self.pos_by_voice[c] if VOICE_GENDER.get(v) != "male"],
            }
            self.sent_genders[c] = {
                "male": [v for v in self.sent_by_voice[c] if VOICE_GENDER.get(v) == "male"],
                "female": [v for v in self.sent_by_voice[c] if VOICE_GENDER.get(v) != "male"],
            }

        self.pos = {c: [w for ws in self.pos_by_voice[c].values() for w in ws] for c in (1, 2)}
        self.sent = {c: [w for ws in self.sent_by_voice[c].values() for w in ws] for c in (1, 2)}
        self.neg_word = [read_wav_i16(it["path"]) for it in clean_items if it["kind"] == "neg_word"]
        self.neg_sent = [read_wav_i16(it["path"]) for it in clean_items if it["kind"] == "neg_sent"]
        self.neg_all = self.neg_word + self.neg_sent
        self.pfx = [read_wav_i16(it["path"]) for it in clean_items if it["kind"] == "neg_prefix"]
        self.music = music
        self.noise = NoiseBank(self.neg_all or [np.zeros(SR, np.float32)], music)
        dropped = len(items) - len(clean_items)
        print(
            f"[composer] алиса={len(self.pos[1])}+{len(self.sent[1])}sent "
            f"жора={len(self.pos[2])}+{len(self.sent[2])}sent "
            f"(M={len(self.pos_genders[2]['male'])}v/{len(self.sent_genders[2]['male'])}sv "
            f"F={len(self.pos_genders[2]['female'])}v/{len(self.sent_genders[2]['female'])}sv) "
            f"neg_w={len(self.neg_word)} neg_s={len(self.neg_sent)} dropped_zhor={dropped} music={len(music)}",
            flush=True,
        )

    def _sample_balanced(self, by_voice: dict, genders: dict, rng):
        males = genders["male"]
        females = genders["female"]
        if males and females:
            vpool = males if rng.random() < 0.55 else females
        else:
            vpool = males or females
        v = vpool[int(rng.integers(len(vpool)))]
        clips = by_voice[v]
        return clips[int(rng.integers(len(clips)))]

    def _pick_neg(self, rng) -> np.ndarray:
        if self.neg_word and rng.random() < 0.38:
            return self.neg_word[int(rng.integers(len(self.neg_word)))]
        pool = self.neg_sent or self.neg_all
        return pool[int(rng.integers(len(pool)))]

    def one(self):
        rng = self.rng
        total = SEQ * SHIFT + FRAME
        r = rng.random()
        if r < 0.48:
            cls = 2 if rng.random() < self.zhora_share else 1
        else:
            cls = 0

        parts = []
        for _ in range(int(rng.integers(0, 3))):
            parts.append(self._pick_neg(rng))
        labels_end = []

        if cls and self.sent[cls] and rng.random() < 0.5:
            clip, kw_end = self._sample_balanced(self.sent_by_voice[cls], self.sent_genders[cls], rng)
            clip, f = augment_wave(clip, rng)
            x = np.concatenate(parts + [clip]) if parts else clip
            end = len(x) - len(clip) + int(kw_end * SR / f)
            labels_end.append((cls, end))
        elif cls and self.pos[cls]:
            kw = self._sample_balanced(self.pos_by_voice[cls], self.pos_genders[cls], rng)
            kw, _ = augment_wave(kw, rng)
            pre = []
            if rng.random() < 0.4 and self.pfx:
                pre.append(self.pfx[int(rng.integers(len(self.pfx)))])
            gap = np.zeros(int(float(rng.uniform(0.0, 0.55)) * SR), np.float32)
            seq = pre + [gap, kw]
            x = np.concatenate(parts + seq) if parts else np.concatenate(seq)
            end = len(x)
            if rng.random() < 0.5:
                x = np.concatenate([
                    x,
                    np.zeros(int(float(rng.uniform(0.08, 0.5)) * SR), np.float32),
                    self._pick_neg(rng),
                ])
            labels_end.append((cls, end))
        else:
            cls = 0
            # Pure music hard negative ~10% of the time if music bank exists
            if self.music and rng.random() < 0.12:
                x = self.noise.music_seg(total) * float(rng.uniform(2000, 24000))
            else:
                if not parts:
                    parts.append(self._pick_neg(rng))
                x = np.concatenate(parts)
                x, _ = augment_wave(x, rng)

        if len(x) < total:
            padl = int(rng.integers(0, total - len(x) + 1))
            x = np.pad(x, (padl, total - len(x) - padl))
            labels_end = [(c, e + padl) for c, e in labels_end]
        else:
            if labels_end:
                c, e = labels_end[0]
                lo = max(0, e - total + int(0.2 * SR))
                hi = max(0, min(e - int(0.3 * SR), len(x) - total))
                start = int(rng.integers(lo, hi + 1)) if hi >= lo else max(0, e - total)
            else:
                start = int(rng.integers(0, len(x) - total + 1))
            x = x[start:start + total]
            labels_end = [(c, e - start) for c, e in labels_end]

        x = mix_noise(x, rng, self.noise)
        alpha = float(_ALPHAS[int(rng.integers(len(_ALPHAS)))]) if rng.random() < 0.75 else 1.0
        f = fbank(x, alpha)[:SEQ]
        if len(f) < SEQ:
            f = np.pad(f, ((0, SEQ - len(f)), (0, 0)))
        f = apply_spec_augment(f, rng)

        y = np.zeros(SEQ, np.int64)
        for c, e in labels_end:
            fe = int(e / SHIFT)
            y[max(0, fe - POS_BEFORE):min(SEQ, fe + POS_AFTER)] = c

        # Two simulated mic channels (main + BNR copy with slight offset)
        f2 = f + rng.normal(0, 0.16, f.shape).astype(np.float32) + float(rng.uniform(-0.55, 0.55))
        return np.concatenate([f, f2], axis=1).astype(np.float32), y

    def batch(self, b: int):
        xs, ys = zip(*(self.one() for _ in range(b)))
        return np.stack(xs), np.stack(ys)


_W: dict = {}


def _init_worker(items, music, seed, share):
    _W["comp"] = ZhoraComposer(items, music, zhora_share=share, seed=seed + os.getpid())


def _make_batch(arg):
    seed, b = arg
    _W["comp"].rng = np.random.default_rng(seed)
    return _W["comp"].batch(b)


def load_all_manifests(out_dir: Path) -> list[dict]:
    items = []
    for rel in ("raw_local/manifest.jsonl", "raw_shifted/manifest.jsonl", "raw_edge/manifest.jsonl"):
        mp = out_dir / rel
        if mp.is_file():
            for line in mp.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                it = json.loads(line)
                if str(it.get("kind", "")).startswith("neg_") and "жор" in str(it.get("text", "")).lower():
                    continue
                if os.path.exists(it["path"]):
                    items.append(it)
    return items


def load_music(out_dir: Path) -> list[np.ndarray]:
    mdir = out_dir / "music"
    if not mdir.is_dir():
        return []
    return [read_wav_i16(p) for p in sorted(mdir.glob("*.wav"))]


def cmd_train(args) -> int:
    sys.path.insert(0, str(WW_TOOLS))
    import sonet_train as ST
    import tensorflow as tf

    out_dir = Path(args.out).resolve()
    run_dir = Path(args.run_dir).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)

    random.seed(args.seed)
    np.random.seed(args.seed)
    tf.random.set_seed(args.seed)

    items = load_all_manifests(out_dir)
    music = load_music(out_dir)
    holdout = {v.strip() for v in args.holdout_voices.split(",") if v.strip()}
    train_items = [it for it in items if it["voice"] not in holdout]
    val_items = [it for it in items if it["voice"] in holdout] or items[:200]

    print(f"[train] total={len(items)} train={len(train_items)} val={len(val_items)} holdout={sorted(holdout)}", flush=True)
    vc = Counter(it["voice"] for it in items)
    print(f"[train] voices ({len(vc)}): {dict(sorted(vc.items()))}", flush=True)

    vcomp = ZhoraComposer(val_items, music, zhora_share=args.zhora_share, seed=args.seed + 100)
    Xv, Yv = vcomp.batch(256)

    import multiprocessing as mp
    ctx = mp.get_context("spawn")
    pool = ctx.Pool(args.workers, initializer=_init_worker, initargs=(train_items, music, args.seed, args.zhora_share)) if args.workers > 0 else None
    comp = None if pool else ZhoraComposer(train_items, music, zhora_share=args.zhora_share, seed=args.seed)

    kernels = [int(k) for k in args.kernels.split(",")]
    model = ST.build(tf, kernels, args.width, len(CLASSES))
    if args.init_weights:
        model.load_weights(args.init_weights)
        print(f"[train] initialized weights from {args.init_weights}", flush=True)

    opt = tf.keras.optimizers.Adam(args.lr)
    cw = tf.constant([1.0, 3.0, 4.0])
    loss_fn = tf.keras.losses.SparseCategoricalCrossentropy(from_logits=True, reduction="none")

    @tf.function
    def train_step(X, Y):
        with tf.GradientTape() as tape:
            lg = model(X, training=True)
            l = loss_fn(Y, lg) * tf.gather(cw, Y)
            l = tf.reduce_mean(l)
        g = tape.gradient(l, model.trainable_variables)
        opt.apply_gradients(zip(g, model.trainable_variables))
        return l

    def evaluate_val():
        p = tf.nn.softmax(model.predict(Xv, verbose=0), -1).numpy()
        res = {}
        for c in (1, 2):
            has = (Yv == c).any(axis=1)
            det = (p[:, :, c].max(axis=1) > 0.5)
            res[CLASSES[c]] = {
                "recall": float((det & has).sum() / max(1, has.sum())),
                "fa": float((det & ~has).sum() / max(1, (~has).sum())),
            }
        return res

    best = -1e9
    log_p = run_dir / "train.log"
    try:
        with open(log_p, "a", encoding="utf-8") as logf:
            for ep in range(args.epochs):
                t0 = time.time()
                ls = []
                if pool:
                    for X, Y in pool.imap_unordered(_make_batch, [(args.seed * 100000 + ep * 100003 + i, args.batch) for i in range(args.steps)]):
                        ls.append(float(train_step(tf.constant(X), tf.constant(Y))))
                else:
                    for _ in range(args.steps):
                        X, Y = comp.batch(args.batch)
                        ls.append(float(train_step(tf.constant(X), tf.constant(Y))))
                ev = evaluate_val()
                score = ev["жора"]["recall"] - 2.2 * ev["жора"]["fa"] + 0.4 * (ev["алиса"]["recall"] - 2.0 * ev["алиса"]["fa"])
                msg = f"ep {ep + 1}/{args.epochs} loss {np.mean(ls):.4f} val {json.dumps(ev, ensure_ascii=False)} {time.time() - t0:.0f}s"
                print(msg, flush=True)
                logf.write(msg + "\n")
                logf.flush()
                model.save_weights(str(run_dir / f"ep{ep + 1:02d}.weights.h5"))
                if score > best:
                    best = score
                    model.save_weights(str(run_dir / "best.weights.h5"))
                if (ep + 1) % 5 == 0:
                    opt.learning_rate.assign(float(opt.learning_rate) * 0.72)
    finally:
        if pool:
            pool.close()
            pool.join()

    meta = {
        "kernels": kernels,
        "width": args.width,
        "classes": CLASSES,
        "holdout_voices": sorted(holdout),
        "best_val": evaluate_val(),
    }
    (run_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[train] finished -> {run_dir}", flush=True)
    return 0


# ---------------- selection & export ----------------
def _feats_with_warmup(path: str, warm: float = 2.0) -> np.ndarray:
    x = read_wav_i16(path)
    rng = np.random.default_rng(0)
    x = np.concatenate([
        rng.normal(0, 30, int(warm * SR)).astype(np.float32),
        x,
        rng.normal(0, 30, SR // 2).astype(np.float32),
    ])
    f = fbank(x)
    return np.concatenate([f, f], axis=1)


def _smooth(p: np.ndarray, warm_frames: int = 180) -> np.ndarray:
    sm = np.convolve(p, np.ones(11) / 11.0, mode="same") if len(p) >= 11 else p.copy()
    sm[:warm_frames] = 0
    return sm


def _count_events(sm: np.ndarray, thr: float) -> int:
    ev = 0
    last = -10**9
    for i in np.where(sm >= thr)[0]:
        if i - last >= 100:
            ev += 1
        last = i
    return ev


def _voice_from_path(p: str) -> str:
    stem = Path(p).stem
    return stem.rsplit("-", 1)[0]


def cmd_select(args) -> int:
    sys.path.insert(0, str(WW_TOOLS))
    import sonet_train as ST
    import tensorflow as tf

    out_dir = Path(args.out).resolve()
    run_dir = Path(args.run_dir).resolve()
    test_dir = out_dir / "test"
    long_wav = Path(args.long_neg)

    kernels = [int(k) for k in args.kernels.split(",")]
    model = ST.build(tf, kernels, args.width, len(CLASSES))
    holdout = {v.strip() for v in args.holdout_voices.split(",") if v.strip()}

    sets = {
        "pos_zhora": sorted(glob.glob(str(test_dir / "pos_zhora" / "*.wav"))),
        "pos_alisa": sorted(glob.glob(str(test_dir / "pos_alisa" / "*.wav"))),
        "neg": sorted(glob.glob(str(test_dir / "neg_sent" / "*.wav"))),
    }
    F = {k: [_feats_with_warmup(p) for p in v] for k, v in sets.items()}
    z_voices = [_voice_from_path(p) for p in sets["pos_zhora"]]

    long_x = read_wav_i16(long_wav)
    long_hrs = len(long_x) / SR / 3600.0
    fl = fbank(long_x)
    FL = np.concatenate([fl, fl], axis=1)
    print(f"[select] test sizes={ {k: len(v) for k, v in F.items()} }, long={long_hrs*60:.1f} min", flush=True)

    def pred_scores(fs, cls):
        maxlen = max(f.shape[0] for f in fs)
        X = np.zeros((len(fs), maxlen, 80), np.float32)
        for i, f in enumerate(fs):
            X[i, :len(f)] = f
        lg = model(tf.constant(X), training=False).numpy()
        e = np.exp(lg - lg.max(-1, keepdims=True))
        p = e / e.sum(-1, keepdims=True)
        return np.array([float(_smooth(p[i, :len(f), cls]).max()) for i, f in enumerate(fs)])

    weights = sorted(run_dir.glob("ep*.weights.h5"))
    rows = []
    thr = args.thr
    FL_t = tf.constant(FL[None].astype(np.float32))
    best_rz = None
    best_score = -1e9
    for w in weights:
        model.load_weights(str(w))
        rz = pred_scores(F["pos_zhora"], 2)
        ra = pred_scores(F["pos_alisa"], 1)
        nz = pred_scores(F["neg"] + F["pos_alisa"], 2)
        na = pred_scores(F["neg"] + F["pos_zhora"], 1)
        lg = model(FL_t, training=False).numpy()[0]
        e = np.exp(lg - lg.max(-1, keepdims=True))
        p = e / e.sum(-1, keepdims=True)
        ev_hr = _count_events(_smooth(p[:, 2], 0), thr) / max(long_hrs, 1e-9)

        rec_z = float((rz >= thr).mean())
        ho_mask = np.array([v in holdout for v in z_voices])
        rec_ho = float((rz[ho_mask] >= thr).mean()) if ho_mask.any() else rec_z
        m_mask = np.array([VOICE_GENDER.get(v) == "male" for v in z_voices])
        f_mask = np.array([VOICE_GENDER.get(v) == "female" for v in z_voices])
        rec_m = float((rz[m_mask] >= thr).mean()) if m_mask.any() else rec_z
        rec_f = float((rz[f_mask] >= thr).mean()) if f_mask.any() else rec_z
        rec_a = float((ra >= thr).mean())
        fa_z = int((nz >= thr).sum())
        fa_a = int((na >= thr).sum())

        score = (0.45 * rec_ho + 0.55 * min(rec_m, rec_f) + 0.25 * rec_z) - 0.015 * fa_z - 0.012 * ev_hr + 0.15 * (rec_a - 0.015 * fa_a)
        if score > best_score:
            best_score = score
            best_rz = rz
        row = {
            "weights": w.name,
            "score": round(score, 4),
            "rec_z": round(rec_z, 3),
            "rec_ho": round(rec_ho, 3),
            "rec_m": round(rec_m, 3),
            "rec_f": round(rec_f, 3),
            "fa_z": fa_z,
            "ev_hr": round(ev_hr, 2),
            "rec_a": round(rec_a, 3),
            "fa_a": fa_a,
        }
        rows.append(row)
        print(
            f"{w.name}: Жора all={rec_z:.2f} ho={rec_ho:.2f} M={rec_m:.2f} F={rec_f:.2f} "
            f"FA={fa_z} stream={ev_hr:.1f}/ч | Алиса={rec_a:.2f} FA={fa_a} | score={score:.3f}",
            flush=True,
        )

    best = max(rows, key=lambda r: r["score"])
    print(f"[select] BEST: {best['weights']} score={best['score']}", flush=True)
    if best_rz is not None:
        print("[select] Per-voice breakdown for BEST:", flush=True)
        for v in sorted(set(z_voices)):
            idx = [i for i, vv in enumerate(z_voices) if vv == v]
            vals = best_rz[idx]
            print(f"  {v:20s} ({VOICE_GENDER.get(v, '?'):6s}): rec={(vals >= thr).mean():.2f} med={np.median(vals):.2f}", flush=True)
    (run_dir / "select.json").write_text(json.dumps({"best": best, "thr": thr, "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


def _check_opcodes(tfl_path: Path) -> list[tuple[str, int]]:
    from tensorflow.lite.python import schema_py_generated as s
    names = {v: k for k, v in vars(s.BuiltinOperator).items() if k.isupper()}
    m = s.Model.GetRootAsModel(tfl_path.read_bytes(), 0)
    ops = []
    bad = []
    for i in range(m.OperatorCodesLength()):
        c = m.OperatorCodes(i)
        code = max(c.BuiltinCode(), c.DeprecatedBuiltinCode())
        nm = names.get(code, str(code))
        ver = c.Version()
        ops.append((nm, ver))
        if ENGINE_OPS.get(nm) != ver:
            bad.append(f"{nm} v{ver}")
    print("[export] opcodes:", ops, flush=True)
    if bad:
        raise RuntimeError(f"Unsupported engine opcodes: {', '.join(bad)}")
    return ops


def _eval_tflite_full(tfl_path: Path, test_dir: Path, long_wav: Path, holdout: set[str]):
    from ai_edge_litert.interpreter import Interpreter

    it = Interpreter(model_path=str(tfl_path))
    it.allocate_tensors()
    sig = it.get_signature_runner("serving_default")
    ins = sig.get_input_details()

    def run_seq(feats80: np.ndarray, cls: int) -> np.ndarray:
        st = {}
        for k, d in ins.items():
            if k.startswith("state"):
                zp = d.get("quantization_parameters", {}).get("zero_points", [])
                st[k] = np.full(d["shape"], int(zp[0]) if len(zp) else 0, dtype=d["dtype"])
        probs = []
        for i in range(0, len(feats80) // CHUNK * CHUNK, CHUNK):
            out = sig(frames=feats80[i:i + CHUNK][None, None].astype(np.float32), **st)
            st = {k: out[k + "_new"] for k in st}
            lg = out["logits"][0, 0]
            e = np.exp(lg - lg.max(axis=1, keepdims=True))
            p = e / e.sum(axis=1, keepdims=True)
            probs.extend(p[:, cls].tolist())
        return np.array(probs)

    pos_z_files = sorted(glob.glob(str(test_dir / "pos_zhora" / "*.wav")))
    pos_a_files = sorted(glob.glob(str(test_dir / "pos_alisa" / "*.wav")))
    neg_files = sorted(glob.glob(str(test_dir / "neg_sent" / "*.wav")))

    z_voices = [_voice_from_path(p) for p in pos_z_files]
    z_scores = np.array([float(_smooth(run_seq(_feats_with_warmup(p), 2)).max()) for p in pos_z_files])
    a_scores = np.array([float(_smooth(run_seq(_feats_with_warmup(p), 1)).max()) for p in pos_a_files])
    nz_scores = np.array([float(_smooth(run_seq(_feats_with_warmup(p), 2)).max()) for p in (neg_files + pos_a_files)])
    na_scores = np.array([float(_smooth(run_seq(_feats_with_warmup(p), 1)).max()) for p in (neg_files + pos_z_files)])

    long_x = read_wav_i16(long_wav)
    long_hrs = len(long_x) / SR / 3600.0
    fl = fbank(long_x)
    FL = np.concatenate([fl, fl], axis=1)
    long_z = _smooth(run_seq(FL, 2), 0)
    long_a = _smooth(run_seq(FL, 1), 0)

    ho_mask = np.array([v in holdout for v in z_voices])
    m_mask = np.array([VOICE_GENDER.get(v) == "male" for v in z_voices])
    f_mask = np.array([VOICE_GENDER.get(v) == "female" for v in z_voices])

    print("\n=== TFLite int8 Threshold Sweep (Жора) ===", flush=True)
    sweep = []
    for thr in (0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75):
        rz = float((z_scores >= thr).mean())
        rm = float((z_scores[m_mask] >= thr).mean()) if m_mask.any() else rz
        rf = float((z_scores[f_mask] >= thr).mean()) if f_mask.any() else rz
        rho = float((z_scores[ho_mask] >= thr).mean()) if ho_mask.any() else rz
        faz = int((nz_scores >= thr).sum())
        ev_hr = _count_events(long_z, thr) / max(long_hrs, 1e-9)
        row = {
            "thr": thr,
            "recall_all": round(rz, 3),
            "recall_male": round(rm, 3),
            "recall_female": round(rf, 3),
            "recall_holdout": round(rho, 3),
            "fa_files": faz,
            "fa_total": len(nz_scores),
            "fa_per_hour": round(ev_hr, 2),
        }
        sweep.append(row)
        print(f"thr={thr:.2f} | all={rz:.3f} M={rm:.3f} F={rf:.3f} holdout={rho:.3f} | FA={faz}/{len(nz_scores)} | stream={ev_hr:.1f}/ч", flush=True)

    print("\n=== TFLite int8 Threshold Sweep (Алиса) ===", flush=True)
    alisa_sweep = []
    for thr in (0.35, 0.45, 0.55, 0.65):
        ra = float((a_scores >= thr).mean())
        faa = int((na_scores >= thr).sum())
        ev_a = _count_events(long_a, thr) / max(long_hrs, 1e-9)
        alisa_sweep.append({"thr": thr, "recall_all": round(ra, 3), "fa_files": faa, "fa_per_hour": round(ev_a, 2)})
        print(f"thr={thr:.2f} | АЛИСА all={ra:.3f} | FA={faa}/{len(na_scores)} | stream={ev_a:.1f}/ч", flush=True)

    # Pick balanced recommended threshold: 10-min stream has 6.0/h granularity
    good = [r for r in sweep if r["fa_per_hour"] <= 6.5]
    pool = good if good else sweep
    rec = max(pool, key=lambda r: (min(r["recall_male"], r["recall_female"]) + r["recall_holdout"] - 0.015 * r["fa_files"] - 0.03 * r["fa_per_hour"]))

    # Pick Alisa threshold with low stream FA
    good_a = [r for r in alisa_sweep if r["fa_per_hour"] <= 6.5] or alisa_sweep
    rec_a = max(good_a, key=lambda r: r["recall_all"] - 0.03 * r["fa_per_hour"])
    return rec, rec_a, sweep, alisa_sweep, len(pos_z_files), len(neg_files)


def cmd_export(args) -> int:
    sys.path.insert(0, str(WW_TOOLS))
    import sonet_train as ST
    import tensorflow as tf

    out_dir = Path(args.out).resolve()
    run_dir = Path(args.run_dir).resolve()
    test_dir = out_dir / "test"
    dest_dir = Path(args.dest).resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)
    holdout = {v.strip() for v in args.holdout_voices.split(",") if v.strip()}

    wavs = sorted(glob.glob(str(test_dir / "**" / "*.wav"), recursive=True))
    if not wavs:
        raise RuntimeError(f"No test wavs in {test_dir} for representative dataset")

    kernels = [int(k) for k in args.kernels.split(",")]
    model = ST.build(tf, kernels, args.width, len(CLASSES))
    w_path = run_dir / args.weights
    model.load_weights(str(w_path))
    print(f"[export] loaded {w_path}", flush=True)

    # Representative dataset balanced across voices (cap to 120 files for speed)
    step = max(1, len(wavs) // 120)
    rep_wavs = wavs[::step][:120]
    rep = [_feats_with_warmup(p) for p in rep_wavs]

    raw_tfl = run_dir / "model_engine_int8.tflite"
    ST.export_engine(tf, model, kernels, args.width, len(CLASSES), str(raw_tfl), rep_feats=rep, quantize=True)
    ops = _check_opcodes(raw_tfl)

    final_tfl = dest_dir / "model.tflite"
    subprocess.run(
        [
            sys.executable,
            str(WW_TOOLS / "tfl_add_metadata.py"),
            str(raw_tfl),
            str(final_tfl),
            "--right-context", "16",
            "--min-runtime", "1.15.0",
            "--fix-io",
        ],
        check=True,
    )
    _check_opcodes(final_tfl)

    rec_z, rec_a, sweep_z, sweep_a, n_pos, n_neg = _eval_tflite_full(final_tfl, test_dir, Path(args.long_neg), holdout)

    # Write words.txt
    words_txt = "\n".join(f"{c} {i}" for i, c in enumerate(CLASSES)) + "\n"
    (dest_dir / "words.txt").write_text(words_txt, encoding="utf-8")

    # Write flags.txt.template based on verified flags.txt
    base_flags = DEFAULT_FLAGS_TPL.read_text(encoding="utf-8")
    thr_z = rec_z["thr"]
    sub_z = round(max(0.18, thr_z * 0.65), 2)
    thr_a = rec_a["thr"]
    sub_a = round(max(0.18, thr_a * 0.65), 2)
    version = args.version
    replacements = {
        "commands": "1:2",
        "string-representations": "алиса:жора",
        "thresholds": f"{thr_a:.2f}:{thr_z:.2f}",
        "subthresholds": f"{sub_a:.2f}:{sub_z:.2f}",
        "use-tts-blocker": "false",
        "spotter-npu-model-path": "model.tflite",
        "spotter-npu-use-nnapi-delegate": "false",
        "spotter-npu-use-streaming": "true",
        "version": version,
    }
    lines = []
    seen = set()
    for line in base_flags.splitlines():
        key = line.split(" ", 1)[0].strip() if line.strip() else ""
        if key in replacements:
            lines.append(f"{key} {replacements[key]}")
            seen.add(key)
        else:
            lines.append(line)
    for k, v in replacements.items():
        if k not in seen:
            lines.append(f"{k} {v}")
    (dest_dir / "flags.txt.template").write_text("\n".join(lines) + "\n", encoding="utf-8")

    raw_bytes = final_tfl.read_bytes()
    info = {
        "name": "Станция Жора — мультиголосая TFLite-модель активации «Жора»",
        "version": version,
        "weights_source": w_path.name,
        "size_bytes": len(raw_bytes),
        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "classes": CLASSES,
        "kernels": kernels,
        "width": args.width,
        "holdout_voices": sorted(holdout),
        "opcodes": [[n, v] for n, v in ops],
        "recommended_thresholds": {
            "zhora_only": {
                "thresholds": f"0.99:{thr_z:.2f}",
                "subthresholds": f"0.99:{sub_z:.2f}",
            },
            "zhora_and_alisa": {
                "thresholds": f"{thr_a:.2f}:{thr_z:.2f}",
                "subthresholds": f"{sub_a:.2f}:{sub_z:.2f}",
            },
        },
        "metrics": {
            "zhora": rec_z,
            "alisa": rec_a,
            "test_pos_zhora_count": n_pos,
            "test_neg_count": n_neg,
        },
        "sweep_zhora": sweep_z,
        "sweep_alisa": sweep_a,
    }
    (dest_dir / "model_info.json").write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n[export] SAVED to {dest_dir} ({len(raw_bytes)} bytes, sha256={info['sha256'][:12]})", flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_loc = sub.add_parser("gen-local")
    p_loc.add_argument("--out", required=True)
    p_loc.add_argument("--backends", default="silero,piper,say")
    p_loc.add_argument("--per-voice", type=int, default=45)
    p_loc.add_argument("--sent-per-voice", type=int, default=45)
    p_loc.add_argument("--neg-sent-per-voice", type=int, default=55)
    p_loc.add_argument("--seed", type=int, default=11)

    p_edge = sub.add_parser("gen-edge")
    p_edge.add_argument("--out", required=True)
    p_edge.add_argument("--per-voice", type=int, default=35)
    p_edge.add_argument("--sent-per-voice", type=int, default=30)
    p_edge.add_argument("--neg-words-per-voice", type=int, default=75)
    p_edge.add_argument("--neg-sent-per-voice", type=int, default=40)
    p_edge.add_argument("--seed", type=int, default=23)

    p_mus = sub.add_parser("decode-music")
    p_mus.add_argument("--out", required=True)

    p_sh = sub.add_parser("gen-shifted")
    p_sh.add_argument("--out", required=True)
    p_sh.add_argument("--seed", type=int, default=31)

    p_tr = sub.add_parser("train")
    p_tr.add_argument("--out", required=True)
    p_tr.add_argument("--run-dir", required=True)
    p_tr.add_argument("--epochs", type=int, default=35)
    p_tr.add_argument("--steps", type=int, default=160)
    p_tr.add_argument("--batch", type=int, default=48)
    p_tr.add_argument("--width", type=int, default=64)
    p_tr.add_argument("--kernels", default="9,13,17,21,25,29,33")
    p_tr.add_argument("--lr", type=float, default=1e-3)
    p_tr.add_argument("--zhora-share", type=float, default=0.68)
    p_tr.add_argument("--holdout-voices", default="piper-denis,silero-xenia")
    p_tr.add_argument("--init-weights", default="")
    p_tr.add_argument("--workers", type=int, default=5)
    p_tr.add_argument("--seed", type=int, default=1)

    p_sel = sub.add_parser("select")
    p_sel.add_argument("--out", required=True)
    p_sel.add_argument("--run-dir", required=True)
    p_sel.add_argument("--thr", type=float, default=0.55)
    p_sel.add_argument("--long-neg", default=str(DEFAULT_LONG_NEG))
    p_sel.add_argument("--holdout-voices", default="piper-denis,silero-xenia")
    p_sel.add_argument("--width", type=int, default=64)
    p_sel.add_argument("--kernels", default="9,13,17,21,25,29,33")

    p_exp = sub.add_parser("export")
    p_exp.add_argument("--out", required=True)
    p_exp.add_argument("--run-dir", required=True)
    p_exp.add_argument("--weights", required=True)
    p_exp.add_argument("--dest", default=str(REPO_ROOT / "provisioner" / "wakeword"))
    p_exp.add_argument("--long-neg", default=str(DEFAULT_LONG_NEG))
    p_exp.add_argument("--holdout-voices", default="piper-denis,silero-xenia")
    p_exp.add_argument("--width", type=int, default=64)
    p_exp.add_argument("--kernels", default="9,13,17,21,25,29,33")
    p_exp.add_argument("--version", default="ru-RU-custom-zhora-alisa-v1-int8-io")

    args = ap.parse_args()
    dispatch = {
        "gen-local": cmd_gen_local,
        "gen-edge": cmd_gen_edge,
        "decode-music": cmd_decode_music,
        "gen-shifted": cmd_gen_shifted,
        "train": cmd_train,
        "select": cmd_select,
        "export": cmd_export,
    }
    return dispatch[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
