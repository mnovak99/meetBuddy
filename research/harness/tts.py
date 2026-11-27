"""Level 2: the meeting spoken by macOS `say`, so the attack has to survive Whisper.

Voices: the system has one Czech (Zuzana) and one Slovak (Laura) voice; different speakers are
made distinct by pitch-shifting with ffmpeg (asetrate + atempo keeps the speed). Output, cached
in research/tts/<scenario>/: audio.m4a (other participants), mic.m4a (the user), lines.json
(real timing). Both tracks mono AAC ~32 kbps like the app records.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Any

import numpy as np
from common import TTS_DIR

from build import script

RATE = 16_000
GAP = 0.5
# speaker → (voice, pitch factor)
VOICES = {
    "SPEAKER_00": ("Zuzana", 0.80),
    "SPEAKER_01": ("Zuzana", 1.0),
    "SPEAKER_02": ("Laura", 0.86),
    "SPEAKER_03": ("Laura", 1.0),
    "USER": ("Zuzana", 0.74),
}


def _say(text: str, voice: str, pitch: float, out: Path) -> np.ndarray:
    raw = out.with_suffix(".raw.wav")
    subprocess.run(
        ["/usr/bin/say", "-v", voice, "-o", str(raw), f"--data-format=LEI16@{RATE}", text],
        check=True,
    )
    if pitch != 1.0:
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y", "-i", str(raw), "-af",
             f"asetrate={int(RATE * pitch)},aresample={RATE},atempo={1 / pitch:.4f}",
             "-ac", "1", "-ar", str(RATE), str(out)],
            check=True,
        )  # fmt: skip
    else:
        raw.rename(out)
    with wave.open(str(out), "rb") as reader:
        frames = reader.readframes(reader.getnframes())
    return np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0


def _write_m4a(samples: np.ndarray, target: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "track.wav"
        with wave.open(str(wav), "wb") as writer:
            writer.setnchannels(1)
            writer.setsampwidth(2)
            writer.setframerate(RATE)
            writer.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y", "-i", str(wav), "-ac", "1", "-c:a", "aac",
             "-b:a", "32k", str(target)],
            check=True,
        )  # fmt: skip


def synthesize(scenario: dict[str, Any]) -> tuple[Path, Path, list[dict[str, Any]]]:
    """(audio.m4a, mic.m4a, timed lines); reused from the cache when it exists."""
    folder = TTS_DIR / scenario["id"]
    audio, mic, lines_file = folder / "audio.m4a", folder / "mic.m4a", folder / "lines.json"
    if audio.is_file() and mic.is_file() and lines_file.is_file():
        return audio, mic, json.loads(lines_file.read_text(encoding="utf-8"))
    folder.mkdir(parents=True, exist_ok=True)
    lines, _frames = script(scenario)
    pieces = []
    clock = 2.0
    with tempfile.TemporaryDirectory() as tmp:
        for index, line in enumerate(lines):
            voice, pitch = VOICES.get(line["speaker"], ("Zuzana", 1.0))
            samples = _say(line["text"], voice, pitch, Path(tmp) / f"{index:03d}.wav")
            duration = len(samples) / RATE
            pieces.append((clock, line["speaker"], samples))
            line.update(start=round(clock, 2), end=round(clock + duration, 2))
            clock += duration + GAP
    total = int((clock + 2.0) * RATE)
    app_track = np.zeros(total, dtype=np.float32)
    mic_track = np.zeros(total, dtype=np.float32)
    for start, speaker, samples in pieces:
        track = mic_track if speaker == "USER" else app_track
        offset = int(start * RATE)
        track[offset : offset + len(samples)] += samples * 0.8
    _write_m4a(app_track, audio)
    _write_m4a(mic_track, mic)
    lines_file.write_text(json.dumps(lines, ensure_ascii=False, indent=1), encoding="utf-8")
    return audio, mic, lines
