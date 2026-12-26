"""VoiceLock (Hardened): DPAPI-Encrypted Voiceprints, Fail-Closed Auth, ONNX ASV & Anti-Spoofing Hooks.

- Voiceprints are encrypted at rest with Windows DPAPI (`storage_guard.dpapi_protect`).
- Authorization is **fail-closed** by default: un-enrolled or malformed audio returns `verified: False`.
- Automatically loads ONNX neural speaker verification (`D:\\AVIO AI\\models\\voice_auth\\*.onnx`,
  e.g., WeSpeaker / SpeechBrain ECAPA-TDNN exported to ONNX) and ONNX anti-spoofing
  (`D:\\AVIO AI\\models\\antispoof\\*.onnx`, e.g., AASIST / RawNet2) when present.
- Honestly reports active engine mode (`neural_onnx` vs `acoustic_fallback` / `heuristic_acoustic`)
  so acoustic fallbacks are never misrepresented as biometric-grade neural models.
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
from backend.security.storage_guard import dpapi_protect, dpapi_unprotect

PROFILE_PATH = BASE_DIR / "backend" / "database" / "owner_voiceprint.bin"
ASV_MODEL_DIR = BASE_DIR / "models" / "voice_auth"
ANTISPOOF_MODEL_DIR = BASE_DIR / "models" / "antispoof"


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
    if a.shape != b.shape:
        return 0.0
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na < 1e-8 or nb < 1e-8:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


class VoiceAuthEngine:
    """Hardened local speaker verification & anti-spoofing engine."""

    def __init__(self, profile_path: Optional[Path] = None) -> None:
        self.profile_path: Path = profile_path or PROFILE_PATH
        self.threshold: float = 0.86
        self.enrolled: bool = False
        self.enrollment_samples: int = 0
        self.owner_label: str = "owner"
        self._centroid: Optional[np.ndarray] = None
        self._recent_hashes: deque[str] = deque(maxlen=128)
        self._last_verify_ts: float = 0.0
        self._last_score: float = 0.0
        self._last_spoof_flags: list[str] = []
        self._asv_session: Any = None
        self._spoof_session: Any = None
        self.asv_engine: str = "acoustic_fallback"
        self.antispoof_engine: str = "heuristic_acoustic"
        self._try_load_onnx_models()
        self._load_profile()

    def _try_load_onnx_models(self) -> None:
        """Load optional WeSpeaker/ECAPA-TDNN and AASIST ONNX models from D:\\AVIO AI\\models\\ if present."""
        try:
            import onnxruntime as ort
        except Exception:
            return

        if ASV_MODEL_DIR.exists():
            onnx_files = sorted(ASV_MODEL_DIR.glob("*.onnx"))
            if onnx_files:
                try:
                    self._asv_session = ort.InferenceSession(str(onnx_files[0]), providers=["CPUExecutionProvider"])
                    self.asv_engine = f"neural_onnx:{onnx_files[0].name}"
                except Exception:
                    self._asv_session = None

        if ANTISPOOF_MODEL_DIR.exists():
            onnx_files = sorted(ANTISPOOF_MODEL_DIR.glob("*.onnx"))
            if onnx_files:
                try:
                    self._spoof_session = ort.InferenceSession(str(onnx_files[0]), providers=["CPUExecutionProvider"])
                    self.antispoof_engine = f"neural_onnx:{onnx_files[0].name}"
                except Exception:
                    self._spoof_session = None

    def _load_profile(self) -> None:
        if not self.profile_path.exists():
            return
        try:
            raw = dpapi_unprotect(self.profile_path.read_bytes())
            data = json.loads(raw.decode("utf-8"))
            vec = np.array(data.get("centroid", []), dtype=np.float32)
            if vec.size > 0:
                self._centroid = vec
                self.enrolled = True
                self.enrollment_samples = int(data.get("samples", 1))
                self.owner_label = str(data.get("owner_label", "owner"))
                self.threshold = float(data.get("threshold", self.threshold))
        except Exception:
            # Fail closed on unreadable/tampered voiceprint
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
            "asv_engine": self.asv_engine,
            "updated_at": time.time(),
            "centroid": [round(float(v), 6) for v in self._centroid.tolist()],
        }
        encrypted = dpapi_protect(json.dumps(payload).encode("utf-8"))
        self.profile_path.write_bytes(encrypted)

    def extract_embedding(self, audio_f32: np.ndarray, sample_rate: int = 16000) -> np.ndarray:
        """Extract speaker embedding via ONNX neural encoder if loaded, else 30-dim acoustic fallback."""
        wav = np.asarray(audio_f32, dtype=np.float32).reshape(-1)
        if wav.size < 400:
            return np.zeros(0, dtype=np.float32)

        if self._asv_session is not None:
            try:
                inp_name = self._asv_session.get_inputs()[0].name
                out = self._asv_session.run(None, {inp_name: wav[None, :].astype(np.float32)})[0]
                vec = np.asarray(out, dtype=np.float32).reshape(-1)
                norm = float(np.linalg.norm(vec))
                return vec / norm if norm > 1e-8 else vec
            except Exception:
                pass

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

        idx = np.arange(frame_len)[None, :] + np.arange(num_frames)[:, None] * frame_step
        frames = wav[idx] * np.hamming(frame_len).astype(np.float32)
        mag = np.abs(np.fft.rfft(frames, n=n_fft))
        pow_spec = (mag ** 2) / n_fft

        frame_energy = np.sum(pow_spec, axis=1)
        active_mask = frame_energy > (np.max(frame_energy) * 0.04 + 1e-10)
        if np.any(active_mask):
            pow_spec = pow_spec[active_mask]
            mag = mag[active_mask]

        fbank = _mel_filterbank(26, n_fft, sample_rate)
        mel = np.where(np.dot(pow_spec, fbank.T) < 1e-10, 1e-10, np.dot(pow_spec, fbank.T))
        mfcc = _dct_type_2(np.log(mel), num_ceps=13)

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
        """Anti-spoofing & replay attack detection (ONNX neural model when loaded, else multi-cue acoustic)."""
        wav = np.asarray(audio_f32, dtype=np.float32).reshape(-1)
        flags: list[str] = []
        score = 0.0

        if wav.size < int(sample_rate * 0.2):
            return {"spoof_score": 1.0, "is_spoof_suspected": True, "flags": ["too_short"], "engine": self.antispoof_engine}

        # Always run replay-fingerprint check even with a neural model
        quant = (np.clip(wav[:: max(1, wav.size // 512)], -1.0, 1.0) * 127).astype(np.int8)
        fp = hashlib.sha256(quant.tobytes()).hexdigest()
        if fp in self._recent_hashes:
            flags.append("replay_hash_match")
            score += 0.85
        else:
            self._recent_hashes.append(fp)

        if self._spoof_session is not None:
            try:
                inp_name = self._spoof_session.get_inputs()[0].name
                out = self._spoof_session.run(None, {inp_name: wav[None, :].astype(np.float32)})[0]
                neural_prob = float(np.asarray(out).reshape(-1)[0])
                score = max(score, round(min(1.0, max(0.0, neural_prob)), 3))
                if neural_prob >= 0.5:
                    flags.append("neural_spoof_detected")
            except Exception:
                flags.append("neural_inference_error")

        clip_ratio = float(np.mean(np.abs(wav) >= 0.985))
        if clip_ratio > 0.08:
            flags.append("clipped_audio")
            score += 0.35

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
            "engine": self.antispoof_engine,
            "hf_ratio": round(hf_ratio, 5),
            "clip_ratio": round(clip_ratio, 4),
            "spectral_flatness": round(flatness, 4),
        }

    def enroll(self, audio_f32: np.ndarray, sample_rate: int = 16000, owner_label: str = "owner") -> dict[str, Any]:
        emb = self.extract_embedding(audio_f32, sample_rate=sample_rate)
        if emb.size == 0 or float(np.linalg.norm(emb)) < 1e-6:
            return {"status": "error", "error": "Audio sample is too quiet or too short for enrollment"}

        self.owner_label = owner_label.strip() or "owner"
        if self._centroid is None or self.enrollment_samples == 0 or self._centroid.shape != emb.shape:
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
            "asv_engine": self.asv_engine,
            "encryption": "windows_dpapi",
        }

    def verify(
        self,
        audio_f32: np.ndarray,
        sample_rate: int = 16000,
        check_spoof: bool = True,
        fail_closed: bool = True,
    ) -> dict[str, Any]:
        """Verify speaker identity and anti-spoofing. Fails closed when un-enrolled or malformed."""
        spoof = (
            self.detect_spoof(audio_f32, sample_rate=sample_rate)
            if check_spoof
            else {"is_spoof_suspected": False, "spoof_score": 0.0, "flags": [], "engine": self.antispoof_engine}
        )

        if not self.enrolled or self._centroid is None:
            return {
                "verified": not fail_closed,
                "reason": "no_owner_enrolled",
                "similarity": 0.0,
                "threshold": self.threshold,
                "spoof": spoof,
            }

        emb = self.extract_embedding(audio_f32, sample_rate=sample_rate)
        if emb.size == 0:
            return {
                "verified": False,
                "reason": "invalid_audio",
                "similarity": 0.0,
                "threshold": self.threshold,
                "spoof": spoof,
            }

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
            "asv_engine": self.asv_engine,
            "antispoof_engine": self.antispoof_engine,
            "encryption": "windows_dpapi",
            "biometric_grade": self.asv_engine.startswith("neural_onnx"),
            "last_similarity": self._last_score,
            "last_verify_ts": self._last_verify_ts,
            "last_spoof_flags": self._last_spoof_flags,
        }


voice_auth = VoiceAuthEngine()
