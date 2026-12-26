"""OS-Bound Encryption (Windows DPAPI) & Disk-Space Safety Guard for AIVO AI."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import shutil
from typing import Any


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def dpapi_protect(plaintext: bytes) -> bytes:
    """Encrypt bytes using Windows DPAPI bound to the current OS user profile."""
    blob_in = _DATA_BLOB(len(plaintext), ctypes.create_string_buffer(plaintext, len(plaintext)))
    blob_out = _DATA_BLOB()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    ok = crypt32.CryptProtectData(
        ctypes.byref(blob_in),
        "AIVO-AI",
        None,
        None,
        None,
        0,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise RuntimeError("Windows DPAPI CryptProtectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def dpapi_unprotect(ciphertext: bytes) -> bytes:
    """Decrypt bytes previously encrypted by `dpapi_protect` on the same Windows user."""
    blob_in = _DATA_BLOB(len(ciphertext), ctypes.create_string_buffer(ciphertext, len(ciphertext)))
    blob_out = _DATA_BLOB()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        0,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise RuntimeError("Windows DPAPI CryptUnprotectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def check_disk_space(min_c_gb: float = 1.0, min_d_gb: float = 5.0) -> dict[str, Any]:
    """Check C: and D: free space and flag critical low-disk conditions."""
    c_free = round(shutil.disk_usage("C:\\").free / (1024 ** 3), 2)
    try:
        d_free = round(shutil.disk_usage("D:\\").free / (1024 ** 3), 2)
    except OSError:
        d_free = 0.0
    return {
        "c_free_gb": c_free,
        "d_free_gb": d_free,
        "c_critical": c_free < min_c_gb,
        "d_critical": d_free < min_d_gb,
        "allow_c_writes": c_free >= min_c_gb,
        "allow_d_model_downloads": d_free >= min_d_gb,
    }
