"""Secure API key storage using Windows Credential Manager via keyring."""

from __future__ import annotations

import logging
import os
from typing import Optional

import keyring
from keyring.errors import KeyringError

logger = logging.getLogger("aivo.security.credentials")

SERVICE_NAME = "AIVO-AI"
SUPPORTED_PROVIDERS = (
    "gemini",
    "groq",
    "openrouter",
    "livekit_url",
    "livekit_api_key",
    "livekit_api_secret",
)


def _env_var_name(provider: str) -> str:
    p = provider.upper()
    if p.startswith("LIVEKIT_"):
        return p
    return f"{p}_API_KEY"


def store_api_key(provider: str, api_key: str) -> bool:
    """Store an API key in Windows Credential Manager (never plaintext disk)."""
    provider_key = provider.lower().strip()
    if provider_key not in SUPPORTED_PROVIDERS:
        raise ValueError(f"Unsupported provider: {provider}")
    cleaned = api_key.strip()
    if not cleaned:
        raise ValueError("API key cannot be empty")
    try:
        keyring.set_password(SERVICE_NAME, provider_key, cleaned)
        return True
    except KeyringError as exc:
        logger.error("Failed to store credential for %s: %s", provider_key, exc)
        return False


def get_api_key(provider: str) -> Optional[str]:
    """Retrieve an API key from Windows Credential Manager, falling back to env."""
    provider_key = provider.lower().strip()
    try:
        secret = keyring.get_password(SERVICE_NAME, provider_key)
        if secret:
            return secret
    except KeyringError as exc:
        logger.warning("Keyring lookup failed for %s: %s", provider_key, exc)

    env_val = os.environ.get(_env_var_name(provider_key), "").strip()
    return env_val or None


def delete_api_key(provider: str) -> bool:
    """Remove an API key from Windows Credential Manager."""
    provider_key = provider.lower().strip()
    try:
        keyring.delete_password(SERVICE_NAME, provider_key)
        return True
    except KeyringError:
        return False


def get_configured_providers() -> dict[str, bool]:
    """Return availability status (without exposing keys) for all providers."""
    return {p: bool(get_api_key(p)) for p in SUPPORTED_PROVIDERS}
