"""Measure a short machine recording and draw its spectrogram.

Plain signal processing with no judgement: it says what the sound contains, not
whether the machine is healthy. The AI provider sees only these numbers and the
picture, never the audio itself.
"""

from __future__ import annotations

import io
import struct
import wave
import zlib
from dataclasses import dataclass

import numpy as np

MIN_SECONDS = 1.0
MAX_SECONDS = 10.5  # 10 s plus tolerance for resampling
MIN_RATE, MAX_RATE = 8000, 48000
FFT_SIZE = 1024
HOP = 512
FLOOR_DB = -90.0
SILENCE_DBFS = -60.0
BANDS_HZ = ((0, 250), (250, 1000), (1000, 4000), (4000, 8000))


class AudioError(ValueError):
    """The recording cannot be analysed; the message is safe to show to the user."""


@dataclass(frozen=True)
class Recording:
    samples: np.ndarray  # mono float in [-1, 1]
    rate: int


def read_wav(data: bytes) -> Recording:
    """Decode 16-bit mono PCM WAV, which is what the dashboard sends."""
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            if wav.getnchannels() != 1 or wav.getsampwidth() != 2:
                raise AudioError("The recording must be 16-bit mono WAV")
            rate, count = wav.getframerate(), wav.getnframes()
            if not MIN_RATE <= rate <= MAX_RATE:
                raise AudioError(f"The sample rate must be {MIN_RATE} to {MAX_RATE} Hz")
            if count > MAX_SECONDS * rate:
                raise AudioError("The recording must be 10 seconds or shorter")
            frames = wav.readframes(count)
    except (wave.Error, EOFError, struct.error) as exc:
        raise AudioError("The file is not a readable WAV recording") from exc
    samples = np.frombuffer(frames[: len(frames) // 2 * 2], dtype="<i2") / 32768.0
    if len(samples) < MIN_SECONDS * rate:
        raise AudioError("The recording must be at least 1 second long")
    return Recording(samples, rate)


def _db(value: float) -> float:
    return round(max(FLOOR_DB, 20.0 * float(np.log10(max(value, 1e-12)))), 1)


def _power(recording: Recording) -> tuple[np.ndarray, np.ndarray]:
    """Power per (time frame, frequency), scaled so a full-scale sine peaks at 1."""
    samples = recording.samples - recording.samples.mean()
    window = np.hanning(FFT_SIZE)
    starts = range(0, len(samples) - FFT_SIZE + 1, HOP)
    frames = np.stack([samples[i : i + FFT_SIZE] for i in starts]) * window
    spectrum = np.abs(np.fft.rfft(frames, axis=1)) * 2.0 / window.sum()
    return np.fft.rfftfreq(FFT_SIZE, 1.0 / recording.rate), spectrum**2


def _peaks(freqs: np.ndarray, mean_power: np.ndarray, count: int = 5) -> list[dict]:
    """The strongest separate tones between 40 Hz and the Nyquist limit."""
    inner = np.arange(1, len(freqs) - 1)
    is_peak = (mean_power[inner] > mean_power[inner - 1]) & (
        mean_power[inner] >= mean_power[inner + 1]
    )
    candidates = [i for i in inner[is_peak] if freqs[i] >= 40]
    candidates.sort(key=lambda i: mean_power[i], reverse=True)
    chosen: list[int] = []
    for i in candidates:
        if all(abs(i - j) > 3 for j in chosen):
            chosen.append(i)
        if len(chosen) == count:
            break
    return [
        {"frequency_hz": round(float(freqs[i])), "level_db": _db(np.sqrt(mean_power[i]))}
        for i in chosen
    ]


def measure(recording: Recording) -> dict:
    """Named measurements that the AI must cite."""
    samples = recording.samples
    freqs, power = _power(recording)
    mean_power = power.mean(axis=0)
    total = float(mean_power.sum()) or 1e-20
    centred = samples - samples.mean()
    rms = float(np.sqrt(np.mean(centred**2)))
    peak = float(np.abs(samples).max())
    variance = max(rms**2, 1e-20)
    level = _db(rms)
    clipped = float(np.mean(np.abs(samples) >= 0.999))

    warnings = []
    if level < SILENCE_DBFS:
        warnings.append("The recording is almost silent.")
    if clipped > 0.001:
        warnings.append("The recording is clipped: it was too loud for the microphone.")

    return {
        "duration_s": round(len(samples) / recording.rate, 2),
        "sample_rate_hz": recording.rate,
        "level_dbfs": level,
        "peak_dbfs": _db(peak),
        "clipped_percent": round(100 * clipped, 2),
        # Knocks and clicks raise both; a steady tone has a crest factor near 1.4.
        "crest_factor": round(peak / max(rms, 1e-10), 2),
        "kurtosis": round(float(np.mean(centred**4)) / variance**2, 2),
        "spectral_centroid_hz": round(float((freqs * mean_power).sum() / total)),
        "strongest_tones": _peaks(freqs, mean_power),
        "band_energy_percent": {
            f"{low}-{high} Hz": round(
                100 * float(mean_power[(freqs >= low) & (freqs < high)].sum()) / total, 1
            )
            for low, high in BANDS_HZ
            if low < recording.rate / 2
        },
        "warnings": warnings,
    }


def spectrogram_png(recording: Recording) -> bytes:
    """Greyscale picture: time runs left to right, low frequencies at the bottom."""
    _, power = _power(recording)
    level = 10.0 * np.log10(np.maximum(power, 1e-12))
    pixels = np.clip((level - FLOOR_DB) / -FLOOR_DB * 255, 0, 255).astype(np.uint8)
    pixels = np.repeat(pixels.T[::-1], 2, axis=1)
    return _png(pixels)


def _png(pixels: np.ndarray) -> bytes:
    """Encode 8-bit greyscale without adding an imaging dependency."""

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        )

    height, width = pixels.shape
    rows = b"".join(b"\x00" + row.tobytes() for row in pixels)
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )
