"""Aivo Vision: Screen Capture, Frame-Diffing, Local OCR, and Selective Gemini Vision."""

from __future__ import annotations

import ctypes
import io
import os
from ctypes import wintypes
from pathlib import Path
from typing import Any, Optional

import cv2
import mss
import numpy as np
import pytesseract
from PIL import Image

from backend.core.model_router.router import model_router
from backend.engines.system_control.native import get_active_window_title

# Configure local Tesseract binary if present
_DEFAULT_TESSERACT = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
if _DEFAULT_TESSERACT.exists():
    pytesseract.pytesseract.tesseract_cmd = str(_DEFAULT_TESSERACT)

_SENSITIVE_WINDOW_KEYWORDS = (
    "1password",
    "bitwarden",
    "keepass",
    "lastpass",
    "password",
    "incognito",
    "inprivate",
)


class AivoVision:
    """Lightweight, privacy-aware Windows screen vision engine (zero GPU VRAM resident)."""

    def __init__(self) -> None:
        self._last_gray_frame: Optional[np.ndarray] = None

    def is_sensitive_window(self, window_title: Optional[str] = None) -> bool:
        title = (window_title if window_title is not None else get_active_window_title()).lower()
        return any(kw in title for kw in _SENSITIVE_WINDOW_KEYWORDS)

    def capture_screen(self, active_window_only: bool = False, monitor_index: int = 1) -> tuple[Image.Image, dict[str, Any]]:
        """Capture full monitor or active foreground window via MSS."""
        with mss.MSS() as sct:
            if active_window_only:
                rect = self._get_foreground_rect()
                if rect and rect["width"] > 50 and rect["height"] > 50:
                    shot = sct.grab(rect)
                    img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                    return img, {"mode": "active_window", **rect}

            idx = min(monitor_index, len(sct.monitors) - 1)
            mon = sct.monitors[idx]
            shot = sct.grab(mon)
            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
            return img, {"mode": "monitor", **mon}

    def _get_foreground_rect(self) -> Optional[dict[str, int]]:
        try:
            user32 = ctypes.windll.user32
            hwnd = user32.GetForegroundWindow()
            if not hwnd:
                return None
            rect = wintypes.RECT()
            if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return None
            return {
                "left": max(0, rect.left),
                "top": max(0, rect.top),
                "width": max(1, rect.right - rect.left),
                "height": max(1, rect.bottom - rect.top),
            }
        except Exception:
            return None

    def has_screen_changed(self, img: Image.Image, threshold: float = 0.015) -> bool:
        """Return True if frame differs from previous frame by > threshold ratio."""
        small = cv2.cvtColor(np.array(img.resize((320, 180))), cv2.COLOR_RGB2GRAY)
        if self._last_gray_frame is None:
            self._last_gray_frame = small
            return True
        diff = cv2.absdiff(self._last_gray_frame, small)
        changed_ratio = float(np.count_nonzero(diff > 18)) / float(diff.size)
        self._last_gray_frame = small
        return changed_ratio >= threshold

    def capture_region(self, left: int, top: int, width: int, height: int) -> Image.Image:
        """Capture a specific screen region (much faster for region OCR)."""
        with mss.MSS() as sct:
            rect = {
                "left": max(0, left),
                "top": max(0, top),
                "width": max(10, width),
                "height": max(10, height),
            }
            shot = sct.grab(rect)
            return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    def extract_text_region(self, left: int, top: int, width: int, height: int) -> str:
        """Fast region-based Tesseract OCR."""
        img = self.capture_region(left, top, width, height)
        return self.extract_text_ocr(img)

    def extract_text_ocr(self, img: Image.Image) -> str:
        """Run local Tesseract OCR (zero VRAM)."""
        try:
            return pytesseract.image_to_string(img).strip()
        except Exception as exc:
            return f"[OCR unavailable: {exc}]"

    async def observe_and_ocr(self, active_window_only: bool = True) -> dict[str, Any]:
        """Local-only screen observation + OCR (never sends to cloud)."""
        img, meta = self.capture_screen(active_window_only=active_window_only)
        changed = self.has_screen_changed(img)
        text = self.extract_text_ocr(img)
        return {
            "window_title": get_active_window_title(),
            "capture": meta,
            "screen_changed": changed,
            "ocr_text": text[:4000],
        }

    async def analyze_with_vlm(
        self,
        question: str,
        active_window_only: bool = True,
    ) -> dict[str, Any]:
        """Selective Gemini Vision analysis with privacy guard."""
        title = get_active_window_title()
        if self.is_sensitive_window(title):
            return {
                "status": "blocked",
                "reason": f"Sensitive window detected ('{title}'); cloud screenshot blocked for privacy.",
            }

        img, meta = self.capture_screen(active_window_only=active_window_only)
        # Downscale slightly to save bandwidth & tokens while preserving readability
        img.thumbnail((1280, 720))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        png_bytes = buf.getvalue()

        resp = await model_router.analyze_image(
            image_bytes=png_bytes,
            prompt=question,
            mime_type="image/png",
        )
        return {
            "status": "ok",
            "window_title": title,
            "capture": meta,
            "provider": resp.provider,
            "model": resp.model,
            "analysis": resp.text,
        }


aivo_vision = AivoVision()
