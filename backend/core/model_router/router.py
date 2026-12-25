"""Free-first, local-fallback ModelRouter for AIVO AI."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Optional

import httpx

from backend.config import settings
from backend.security.credentials import get_api_key

logger = logging.getLogger("aivo.model_router")


@dataclass
class ProviderStatus:
    name: str
    configured: bool
    healthy: bool = True
    cooldown_until: float = 0.0
    requests_today: int = 0
    last_error: Optional[str] = None
    default_model: str = ""


@dataclass
class ModelResponse:
    text: str
    provider: str
    model: str
    latency_ms: float
    raw: dict[str, Any] = field(default_factory=dict)


class ModelRouter:
    """Routes AI requests across Gemini, Groq, OpenRouter (:free), and local Ollama."""

    def __init__(self) -> None:
        self.providers: dict[str, ProviderStatus] = {
            "gemini": ProviderStatus(
                name="gemini",
                configured=bool(get_api_key("gemini")),
                default_model="gemini-2.5-flash",
            ),
            "groq": ProviderStatus(
                name="groq",
                configured=bool(get_api_key("groq")),
                default_model="llama-3.3-70b-versatile",
            ),
            "openrouter": ProviderStatus(
                name="openrouter",
                configured=bool(get_api_key("openrouter")),
                default_model="meta-llama/llama-3.3-70b-instruct:free",
            ),
            "ollama": ProviderStatus(
                name="ollama",
                configured=True,
                default_model="qwen2.5:3b",
            ),
        }

    def refresh_configuration(self) -> None:
        for name in ("gemini", "groq", "openrouter"):
            self.providers[name].configured = bool(get_api_key(name))

    def mark_rate_limited(self, provider: str, cooldown_seconds: float = 60.0, error: str = "") -> None:
        st = self.providers[provider]
        st.cooldown_until = time.time() + cooldown_seconds
        st.healthy = False
        st.last_error = error or "Rate limited"
        logger.warning("Provider %s placed on %.0fs cooldown: %s", provider, cooldown_seconds, st.last_error)

    def available_chain(self, preferred: Optional[str] = None) -> list[str]:
        self.refresh_configuration()
        now = time.time()
        order = ["gemini", "groq", "openrouter", "ollama"]
        if preferred and preferred in order:
            order = [preferred] + [p for p in order if p != preferred]
        return [
            p
            for p in order
            if self.providers[p].configured and self.providers[p].cooldown_until <= now
        ]

    async def check_ollama_available(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                resp = await client.get(f"{settings.ollama_base_url}/api/tags")
                return resp.status_code == 200
        except Exception:
            return False

    async def generate(
        self,
        prompt: str,
        system_instruction: str = "",
        preferred_provider: Optional[str] = None,
    ) -> ModelResponse:
        chain = self.available_chain(preferred_provider)
        errors: list[str] = []

        for provider in chain:
            start = time.perf_counter()
            try:
                if provider == "gemini":
                    text = await self._call_gemini(prompt, system_instruction)
                elif provider == "groq":
                    text = await self._call_openai_compat(
                        url="https://api.groq.com/openai/v1/chat/completions",
                        api_key=get_api_key("groq") or "",
                        model=self.providers["groq"].default_model,
                        prompt=prompt,
                        system_instruction=system_instruction,
                    )
                elif provider == "openrouter":
                    text = await self._call_openai_compat(
                        url="https://openrouter.ai/api/v1/chat/completions",
                        api_key=get_api_key("openrouter") or "",
                        model=self.providers["openrouter"].default_model,
                        prompt=prompt,
                        system_instruction=system_instruction,
                    )
                else:
                    text = await self._call_ollama(prompt, system_instruction)

                elapsed = (time.perf_counter() - start) * 1000.0
                st = self.providers[provider]
                st.requests_today += 1
                st.healthy = True
                st.last_error = None
                return ModelResponse(
                    text=text,
                    provider=provider,
                    model=st.default_model,
                    latency_ms=round(elapsed, 2),
                )
            except Exception as exc:
                msg = str(exc)
                errors.append(f"{provider}: {msg}")
                if "429" in msg or "rate" in msg.lower() or "quota" in msg.lower():
                    self.mark_rate_limited(provider, cooldown_seconds=60.0, error=msg)
                else:
                    self.providers[provider].last_error = msg
                    self.providers[provider].healthy = False

        raise RuntimeError("All AI providers failed or are unconfigured: " + " | ".join(errors))

    async def _call_gemini(self, prompt: str, system_instruction: str) -> str:
        from google import genai
        from google.genai import types

        api_key = get_api_key("gemini")
        if not api_key:
            raise RuntimeError("Gemini API key not configured")
        client = genai.Client(api_key=api_key)
        config = types.GenerateContentConfig(
            system_instruction=system_instruction or None,
            temperature=0.3,
        )
        response = await client.aio.models.generate_content(
            model=self.providers["gemini"].default_model,
            contents=prompt,
            config=config,
        )
        return response.text or ""

    async def _call_openai_compat(
        self,
        url: str,
        api_key: str,
        model: str,
        prompt: str,
        system_instruction: str,
    ) -> str:
        if not api_key:
            raise RuntimeError(f"API key missing for {url}")
        messages = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": prompt})

        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={"model": model, "messages": messages, "temperature": 0.3},
            )
            if resp.status_code == 429:
                raise RuntimeError(f"429 Rate limit from {url}")
            resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"]

    async def _call_ollama(self, prompt: str, system_instruction: str) -> str:
        messages = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": prompt})

        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{settings.ollama_base_url}/api/chat",
                json={
                    "model": self.providers["ollama"].default_model,
                    "messages": messages,
                    "stream": False,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            return data["message"]["content"]

    async def get_status_snapshot(self) -> list[dict[str, Any]]:
        self.refresh_configuration()
        ollama_up = await self.check_ollama_available()
        self.providers["ollama"].healthy = ollama_up
        now = time.time()
        return [
            {
                "name": st.name,
                "configured": st.configured if st.name != "ollama" else ollama_up,
                "healthy": st.healthy,
                "in_cooldown": st.cooldown_until > now,
                "requests_today": st.requests_today,
                "default_model": st.default_model,
                "last_error": st.last_error,
            }
            for st in self.providers.values()
        ]


model_router = ModelRouter()
