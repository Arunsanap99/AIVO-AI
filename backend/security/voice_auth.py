"""Owner-only Voice Authentication & Replay/Anti-Spoofing Detection.

Uses a lightweight, zero-VRAM NumPy acoustic pipeline (pre-emphasis, Hamming-windowed
log-mel filterbank, DCT/MFCC summary statistics, spectral centroid/flatness, and
rolling utterance fingerprinting for replay detection).

Note: Designed for low-latency local gating on a 16 GB RAM / 4 GB VRAM laptop.
For biometric-grade security, an optional ONNX ECAPA-TDNN/WeSpeaker encoder can
be plugged into `_extract_embedding` later without changing the API surface.
"""

from __future__ import annotations

from collections import deque
import hashlib
import json
import time
from pathlib import Path
from typing import Any, Optional

import numpy as np

from backend.config import BASE_DIR

PROFILE_PATH = BASE_DIR / "backend" / "database" / "owner_voiceprint.json"


def _hz_to_mel(hz: float) -> float:
    return 2595.0 * np.log10(1.0 + hz / 700.0)


def _mel_to_hz(mel: float) -> float:
    return 700.0 * (10.0 ** (mel / 2595.0) - 1.0)


def _mel_filterbank(num_filters: int, n_fft: int, sr: int) -> np.ndarray:
    low_mel = _hz_to_mel(80.0)
    high_mel = _hz_to_mel(min(sr / 2.0, 7600.0))
    mel_points = np.linspace(low_mel, high_mel, num_filters + 2)
    hz_points = np.array([_mel_to_hz(float(m)) for m in mel_points])
    bins = np.floor((n_fft + 1) * hz_points / sr).astype(int)
    fbank = np.zeros((num_filters, n_fft // 2 + 1), dtype=np.float32)
    for m in range(1, num_filters + 1):
        f_left, f_center, f_right = bins[m - 1], bins[m], bins[m + 1]
        if f_center > f_left:
            for k in range(f_left, f_center):
                fbank[m - 1, k] = (k - f_left) / (f_center - f_left)
        if f_right > f_center:
            for k in range(f_center, min(f_right, fbank.shape[1])):
                fbank[m - 1, k] = (f_right - k) / (f_right - f_center)
    return fbank


def _dct_type_2(x: np.ndarray, num_ceps: int = 13) -> np.ndarray:
    n = x.shape[1]
    k = np.arange(num_ceps, dtype=np.float32)[:, None]
    i = np.arange(n, dtype=np.float32)[None, :]
    basis = np.cos(np.pi * k * (2.0 * i + 1.0) / (2.0 * n))
    return (x @ basis.T).astype(np.float32)


def _cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na < 1e-8 or nb < 1e-8:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


class VoiceAuthEngine:
    """Local speaker verification and acoustic anti-spoofing engine."""

    def __init__(self, profile_path: Optional[Path] = None) -> None:
        self.profile_path: Path = profile_path or PROFILE_PATH
        self.threshold: float = 0.86
        self.enrolled: bool = False
        self.enrollment_samples: int = 0
        self.owner_label: str = "owner"
        self._centroid: Optional[np.ndarray] = None
        self._recent_hashes: deque[str] = deque(maxlen=64)
        self._last_verify_ts: float = 0.0
        self._last_score: float = 0.0
        self._last_spoof_flags: list[str] = []
        self._load_profile()

    def _load_profile(self) -> None:
        if not self.profile_path.exists():
            return
        try:
            data = json.loads(self.profile_path.read_text(encoding="utf-8"))
            vec = np.array(data.get("centroid", []), dtype=np.float32)
            if vec.size > 0:
                self._centroid = vec
                self.enrolled = True
                self.enrollment_samples = int(data.get("samples", 1))
                self.owner_label = str(data.get("owner_label", "owner"))
                self.threshold = float(data.get("threshold", self.threshold))
        except Exception:
            self.enrolled = False
            self._centroid = None

    def _save_profile(self) -> None:
        if self._centroid is None:
            return
        self.profile_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "owner_label": self.owner_label,
            "samples": self.enrollment_samples,
            "threshold": self.threshold,
            "updated_at": time.time(),
            "centroid": [round(float(v), 6) for v in self._centroid.tolist()],
        }
        self.profile_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def extract_embedding(self, audio_f32: np.ndarray, sample_rate: int = 16000) -> np.ndarray:
        """Extract a normalized 30-dim acoustic speaker descriptor (MFCC mean/std + spectral stats)."""
        wav = np.asarray(audio_f32, dtype=np.float32).reshape(-1)
        if wav.size < 400:
            return np.zeros(30, dtype=np.float32)

        # Pre-emphasis and DC removal
        wav = wav - float(np.mean(wav))
        wav = np.append(wav[0], wav[1:] - 0.97 * wav[:-1])

        frame_len = int(0.025 * sample_rate)
        frame_step = int(0.010 * sample_rate)
        n_fft = 512 if sample_rate <= 16000 else 1024

        num_frames = max(1, 1 + (wav.size - frame_len) // max(1, frame_step))
        pad_len = (num_frames - 1) * frame_step + frame_len
        if pad_len > wav.size:
            wav = np.pad(wav, (0, pad_len - wav.size))

        idx = (
            np.arange(frame_len)[None, :]
            + np.arange(num_frames)[:, None] * frame_step
        )
        frames = wav[idx] * np.hamming(frame_len).astype(np.float32)
        mag = np.abs(np.fft.rfft(frames, n=n_fft))
        pow_spec = (mag ** 2) / n_fft

        # Filter active frames only (simple energy gate)
        frame_energy = np.sum(pow_spec, axis=1)
        active_mask = frame_energy > (np.max(frame_energy) * 0.04 + 1e-10)
        if np.any(active_mask):
            pow_spec = pow_spec[active_mask]
            mag = mag[active_mask]

        fbank = _mel_filterbank(26, n_fft, sample_rate)
        mel = np.dot(pow_spec, fbank.T)
        mel = np.where(mel < 1e-10, 1e-10, mel)
        log_mel = np.log(mel)
        mfcc = _dct_type_2(log_mel, num_ceps=13)

        mfcc_mean = np.mean(mfcc, axis=0)
        mfcc_std = np.std(mfcc, axis=0)

        freqs = np.linspace(0.0, sample_rate / 2.0, mag.shape[1], dtype=np.float32)
        mag_sum = np.sum(mag, axis=1) + 1e-9
        centroid = float(np.mean(np.sum(mag * freqs[None, :], axis=1) / mag_sum)) / (sample_rate / 2.0)

        geo_mean = np.exp(np.mean(np.log(pow_spec + 1e-12), axis=1))
        arith_mean = np.mean(pow_spec, axis=1) + 1e-12
        flatness = float(np.mean(geo_mean / arith_mean))

        zcr = float(np.mean(np.abs(np.diff(np.sign(wav)))) / 2.0)
        rms = float(np.sqrt(np.mean(wav ** 2)))

        vec = np.concatenate([mfcc_mean, mfcc_std, np.array([centroid, flatness, zcr, rms], dtype=np.float32)])
        norm = float(np.linalg.norm(vec))
        return vec / norm if norm > 1e-8 else vec

    def detect_spoof(self, audio_f32: np.ndarray, sample_rate: int = 16000) -> dict[str, Any]:
        """Heuristic anti-spoofing and replay attack detection."""
        wav = np.asarray(audio_f32, dtype=np.float32).reshape(-1)
        flags: list[str] = []
        score = 0.0

        if wav.size < int(sample_rate * 0.2):
            return {"spoof_score": 0.0, "is_spoof_suspected": False, "flags": ["too_short"]}

        # 1. Exact/near-exact replay fingerprint check
        quant = (np.clip(wav[:: max(1, wav.size // 512)], -1.0, 1.0) * 127).astype(np.int8)
        fp = hashlib.sha256(quant.tobytes()).hexdigest()
        if fp in self._recent_hashes:
            flags.append("replay_hash_match")
            score += 0.85
        else:
            self._recent_hashes.append(fp)

        # 2. Hard clipping check (common when phone/speaker overdrives mic)
        clip_ratio = float(np.mean(np.abs(wav) >= 0.985))
        if clip_ratio > 0.08:
            flags.append("clipped_audio")
            score += 0.35

        # 3. High-frequency energy rolloff & flatness (band-limited speaker playback proxy)
        spec = np.abs(np.fft.rfft(wav[: min(wav.size, sample_rate * 3)])) + 1e-10
        freqs = np.fft.rfftfreq(min(wav.size, sample_rate * 3), d=1.0 / sample_rate)
        low_e = float(np.mean(spec[(freqs >= 120) & (freqs < 3000)]))
        high_e = float(np.mean(spec[(freqs >= 5500) & (freqs < 7800)]))
        hf_ratio = high_e / (low_e + 1e-9)
        if hf_ratio < 0.002:
            flags.append("bandlimited_speaker_proxy")
            score += 0.25

        geo_mean = float(np.exp(np.mean(np.log(spec ** 2 + 1e-12))))
        arith_mean = float(np.mean(spec ** 2)) + 1e-12
        flatness = geo_mean / arith_mean
        if flatness > 0.65:
            flags.append("flat_spectrum_noise")
            score += 0.45

        score = round(min(1.0, score), 3)
        self._last_spoof_flags = flags
        return {
            "spoof_score": score,
            "is_spoof_suspected": score >= 0.5,
            "flags": flags,
            "hf_ratio": round(hf_ratio, 5),
            "clip_ratio": round(clip_ratio, 4),
            "spectral_flatness": round(flatness, 4),
        }

    def enroll(self, audio_f32: np.ndarray, sample_rate: int = 16000, owner_label: str = "owner") -> dict[str, Any]:
        """Enroll or incrementally update the owner voiceprint centroid."""
        emb = self.extract_embedding(audio_f32, sample_rate=sample_rate)
        if float(np.linalg.norm(emb)) < 1e-6:
            return {"status": "error", "error": "Audio sample is too quiet or too short for enrollment"}

        self.owner_label = owner_label.strip() or "owner"
        if self._centroid is None or self.enrollment_samples == 0:
            self._centroid = emb
            self.enrollment_samples = 1
        else:
            n = self.enrollment_samples
            combined = (self._centroid * n + emb) / (n + 1)
            norm = float(np.linalg.norm(combined))
            self._centroid = combined / norm if norm > 1e-8 else combined
            self.enrollment_samples = n + 1

        self.enrolled = True
        self._save_profile()
        return {
            "status": "enrolled",
            "owner_label": self.owner_label,
            "samples": self.enrollment_samples,
            "embedding_dim": int(self._centroid.size),
        }

    def verify(self, audio_f32: np.ndarray, sample_rate: int = 16000, check_spoof: bool = True) -> dict[str, Any]:
        """Verify whether an audio utterance matches the enrolled owner and is not replayed/spoofed."""
        spoof = self.detect_spoof(audio_f32, sample_rate=sample_rate) if check_spoof else {"is_spoof_suspected": False, "spoof_score": 0.0, "flags": []}

        if not self.enrolled or self._centroid is None:
            return {
                "verified": True,
                "reason": "no_owner_enrolled",
                "similarity": 1.0,
                "threshold": self.threshold,
                "spoof": spoof,
            }

        emb = self.extract_embedding(audio_f32, sample_rate=sample_rate)
        sim = round(_cosine_similarity(emb, self._centroid), 4)
        self._last_score = sim
        self._last_verify_ts = time.time()

        if spoof.get("is_spoof_suspected"):
            return {
                "verified": False,
                "reason": "spoof_suspected",
                "similarity": sim,
                "threshold": self.threshold,
                "spoof": spoof,
            }

        verified = sim >= self.threshold
        return {
            "verified": verified,
            "reason": "owner_matched" if verified else "speaker_mismatch",
            "similarity": sim,
            "threshold": self.threshold,
            "spoof": spoof,
        }

    def reset_profile(self) -> dict[str, Any]:
        self._centroid = None
        self.enrolled = False
        self.enrollment_samples = 0
        self._recent_hashes.clear()
        if self.profile_path.exists():
            self.profile_path.unlink(missing_ok=True)
        return {"status": "reset"}

    def get_status(self) -> dict[str, Any]:
        return {
            "enrolled": self.enrolled,
            "owner_label": self.owner_label,
            "enrollment_samples": self.enrollment_samples,
            "threshold": self.threshold,
            "last_similarity": self._last_score,
            "last_verify_ts": self._last_verify_ts,
            "last_spoof_flags": self._last_spoof_flags,
        }


voice_auth = VoiceAuthEngine()
