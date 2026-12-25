"""Configuration management for AIVO AI."""

from __future__ import annotations

import secrets
from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent.parent


class AivoSettings(BaseSettings):
    """Application settings loaded from environment or .env file."""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    aivo_host: str = "127.0.0.1"
    aivo_port: int = 8765
    aivo_log_level: str = "INFO"
    aivo_db_path: str = str(BASE_DIR / "backend" / "database" / "aivo.db")

    # Ephemeral per-session IPC token for local UI <-> Backend auth
    ipc_token: str = Field(default_factory=lambda: secrets.token_urlsafe(32))
    require_ipc_auth: bool = False  # Enabled for production desktop; optional in local dev

    # Provider endpoints & optional env-var keys (Windows Credential Manager preferred)
    gemini_api_key: str = ""
    groq_api_key: str = ""
    openrouter_api_key: str = ""
    ollama_base_url: str = "http://127.0.0.1:11434"

    # Hardware constraints (HP Victus RTX 2050 4 GB VRAM)
    aivo_max_vram_mb: int = 3200
    aivo_default_performance_profile: str = "balanced"


settings = AivoSettings()
