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
    avg_latency_ms: float = 0.0
    last_error: Optional[str] = None
    default_model: str = ""


@dataclass
class ModelResponse:
    text: str
    provider: str
    model: str
    latency_ms: float
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolCallRequest:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ToolTurnResponse:
    text: str
    tool_calls: list[ToolCallRequest]
    provider: str
    model: str
    latency_ms: float
    raw_content: Any = None


class ModelRouter:
    """Routes AI requests across Gemini, Groq, OpenRouter (:free), and local Ollama."""

    def __init__(self) -> None:
        self._http_client: Optional[httpx.AsyncClient] = None
        self.providers: dict[str, ProviderStatus] = {
            "gemini": ProviderStatus(
                name="gemini",
                configured=bool(get_api_key("gemini")),
                default_model="gemini-3.5-flash-lite",
            ),
            "groq": ProviderStatus(
                name="groq",
                configured=bool(get_api_key("groq")),
                default_model="qwen/qwen3.8-27b",
            ),
            "openrouter": ProviderStatus(
                name="openrouter",
                configured=bool(get_api_key("openrouter")),
                default_model="nvidia/nemotron-3.5-lightning:free",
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

    def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(timeout=45.0)
        return self._http_client

    def _record_latency(self, provider: str, elapsed_ms: float) -> None:
        st = self.providers[provider]
        if st.avg_latency_ms <= 0:
            st.avg_latency_ms = round(elapsed_ms, 2)
        else:
            st.avg_latency_ms = round(st.avg_latency_ms * 0.7 + elapsed_ms * 0.3, 2)

    def available_chain(self, preferred: Optional[str] = None, prefer_fast: bool = False) -> list[str]:
        self.refresh_configuration()
        now = time.time()
        order = ["gemini", "groq", "openrouter", "ollama"]
        candidates = [
            p
            for p in order
            if self.providers[p].configured and self.providers[p].cooldown_until <= now
        ]
        if prefer_fast:
            # Prefer Groq (measured ~340ms with qwen3.8-27b) when fast voice latency is requested
            candidates.sort(
                key=lambda p: (
                    0 if p == "groq" else (1 if p == "gemini" else 2),
                    self.providers[p].avg_latency_ms or 9999.0,
                )
            )
        if preferred and preferred in candidates:
            candidates = [preferred] + [p for p in candidates if p != preferred]
        return candidates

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
        prefer_fast: bool = False,
    ) -> ModelResponse:
        chain = self.available_chain(preferred_provider, prefer_fast=prefer_fast)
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
                self._record_latency(provider, elapsed)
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

    async def generate_chat(
        self,
        messages: list[dict[str, str]],
        system_instruction: str = "",
        preferred_provider: Optional[str] = None,
        prefer_fast: bool = False,
        temperature: float = 0.45,
        max_tokens: Optional[int] = None,
    ) -> ModelResponse:
        """Multi-turn chat generation preserving conversation history across provider fallback."""
        chain = self.available_chain(preferred_provider, prefer_fast=prefer_fast)
        errors: list[str] = []

        for provider in chain:
            start = time.perf_counter()
            try:
                if provider == "gemini":
                    text = await self._call_gemini_chat(messages, system_instruction, temperature=temperature, max_tokens=max_tokens)
                elif provider == "groq":
                    text = await self._call_openai_compat_chat(
                        url="https://api.groq.com/openai/v1/chat/completions",
                        api_key=get_api_key("groq") or "",
                        model=self.providers["groq"].default_model,
                        messages=messages,
                        system_instruction=system_instruction,
                        temperature=temperature,
                        max_tokens=max_tokens,
                    )
                elif provider == "openrouter":
                    text = await self._call_openai_compat_chat(
                        url="https://openrouter.ai/api/v1/chat/completions",
                        api_key=get_api_key("openrouter") or "",
                        model=self.providers["openrouter"].default_model,
                        messages=messages,
                        system_instruction=system_instruction,
                        temperature=temperature,
                        max_tokens=max_tokens,
                    )
                else:
                    text = await self._call_ollama_chat(messages, system_instruction)

                elapsed = (time.perf_counter() - start) * 1000.0
                st = self.providers[provider]
                st.requests_today += 1
                st.healthy = True
                st.last_error = None
                self._record_latency(provider, elapsed)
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

    async def generate_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        system_instruction: str = "",
        preferred_provider: Optional[str] = None,
    ) -> ToolTurnResponse:
        """Execute one structured tool-calling turn with automatic provider fallback."""
        chain = self.available_chain(preferred_provider)
        errors: list[str] = []

        for provider in chain:
            start = time.perf_counter()
            raw_content: Any = None
            try:
                if provider == "gemini":
                    text, tool_calls, raw_content = await self._call_gemini_tools(messages, tools, system_instruction)
                elif provider == "groq":
                    text, tool_calls = await self._call_openai_compat_tools(
                        url="https://api.groq.com/openai/v1/chat/completions",
                        api_key=get_api_key("groq") or "",
                        model=self.providers["groq"].default_model,
                        messages=messages,
                        tools=tools,
                        system_instruction=system_instruction,
                    )
                elif provider == "openrouter":
                    text, tool_calls = await self._call_openai_compat_tools(
                        url="https://openrouter.ai/api/v1/chat/completions",
                        api_key=get_api_key("openrouter") or "",
                        model=self.providers["openrouter"].default_model,
                        messages=messages,
                        tools=tools,
                        system_instruction=system_instruction,
                    )
                else:
                    text, tool_calls = await self._call_ollama_tools(messages, tools, system_instruction)

                elapsed = (time.perf_counter() - start) * 1000.0
                st = self.providers[provider]
                st.requests_today += 1
                st.healthy = True
                st.last_error = None
                self._record_latency(provider, elapsed)
                return ToolTurnResponse(
                    text=text,
                    tool_calls=tool_calls,
                    provider=provider,
                    model=st.default_model,
                    latency_ms=round(elapsed, 2),
                    raw_content=raw_content,
                )
            except Exception as exc:
                msg = str(exc)
                errors.append(f"{provider}: {msg}")
                if "429" in msg or "rate" in msg.lower() or "quota" in msg.lower():
                    self.mark_rate_limited(provider, cooldown_seconds=60.0, error=msg)
                else:
                    self.providers[provider].last_error = msg
                    self.providers[provider].healthy = False

        raise RuntimeError("All AI providers failed for tool calling: " + " | ".join(errors))

    async def analyze_image(
        self,
        image_bytes: bytes,
        prompt: str,
        mime_type: str = "image/png",
    ) -> ModelResponse:
        """Analyze an image using Gemini Vision."""
        from google import genai
        from google.genai import types

        api_key = get_api_key("gemini")
        if not api_key:
            raise RuntimeError("Gemini API key is required for Vision VLM analysis.")
        start = time.perf_counter()
        client = genai.Client(api_key=api_key)
        response = await client.aio.models.generate_content(
            model=self.providers["gemini"].default_model,
            contents=[
                types.Part.from_bytes(data=image_bytes, mime_type=mime_type),
                prompt,
            ],
        )
        elapsed = (time.perf_counter() - start) * 1000.0
        st = self.providers["gemini"]
        st.requests_today += 1
        st.healthy = True
        return ModelResponse(
            text=response.text or "",
            provider="gemini",
            model=st.default_model,
            latency_ms=round(elapsed, 2),
        )

    async def _call_gemini_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        system_instruction: str,
    ) -> tuple[str, list[ToolCallRequest], Any]:
        from google import genai
        from google.genai import types

        api_key = get_api_key("gemini")
        if not api_key:
            raise RuntimeError("Gemini API key not configured")
        client = genai.Client(api_key=api_key)

        declarations = []
        for t in tools:
            declarations.append(
                types.FunctionDeclaration(
                    name=t["name"],
                    description=t["description"],
                    parameters_json_schema=t["parameters"],
                )
            )

        contents: list[types.Content] = []
        for msg in messages:
            role = msg["role"]
            if role == "user":
                contents.append(types.Content(role="user", parts=[types.Part.from_text(text=msg["content"])]))
            elif role == "assistant":
                if msg.get("raw_content") is not None:
                    contents.append(msg["raw_content"])
                else:
                    parts: list[types.Part] = []
                    if msg.get("content"):
                        parts.append(types.Part.from_text(text=msg["content"]))
                    for tc in msg.get("tool_calls", []):
                        parts.append(types.Part.from_function_call(name=tc["name"], args=tc["arguments"]))
                    if parts:
                        contents.append(types.Content(role="model", parts=parts))
            elif role == "tool":
                contents.append(
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_function_response(
                                name=msg["name"],
                                response={"result": msg["content"]},
                            )
                        ],
                    )
                )

        config = types.GenerateContentConfig(
            system_instruction=system_instruction or None,
            tools=[types.Tool(function_declarations=declarations)] if declarations else None,
            temperature=0.2,
        )
        response = await client.aio.models.generate_content(
            model=self.providers["gemini"].default_model,
            contents=contents,
            config=config,
        )
        text_parts: list[str] = []
        calls: list[ToolCallRequest] = []
        raw_content = response.candidates[0].content if response.candidates else None
        if raw_content:
            for idx, part in enumerate(raw_content.parts or []):
                if getattr(part, "text", None):
                    text_parts.append(part.text)
                if getattr(part, "function_call", None):
                    fc = part.function_call
                    calls.append(
                        ToolCallRequest(
                            id=f"gem_{idx}_{fc.name}",
                            name=fc.name,
                            arguments=dict(fc.args or {}),
                        )
                    )
        return "\n".join(text_parts).strip(), calls, raw_content

    async def _call_openai_compat_tools(
        self,
        url: str,
        api_key: str,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        system_instruction: str,
    ) -> tuple[str, list[ToolCallRequest]]:
        import json as _json

        if not api_key:
            raise RuntimeError(f"API key missing for {url}")
        oai_messages: list[dict[str, Any]] = []
        if system_instruction:
            oai_messages.append({"role": "system", "content": system_instruction})
        for m in messages:
            if m["role"] == "tool":
                oai_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": m.get("tool_call_id", m["name"]),
                        "content": _json.dumps(m["content"]),
                    }
                )
            elif m["role"] == "assistant" and m.get("tool_calls"):
                oai_messages.append(
                    {
                        "role": "assistant",
                        "content": m.get("content") or "",
                        "tool_calls": [
                            {
                                "id": tc["id"],
                                "type": "function",
                                "function": {"name": tc["name"], "arguments": _json.dumps(tc["arguments"])},
                            }
                            for tc in m["tool_calls"]
                        ],
                    }
                )
            else:
                oai_messages.append({"role": m["role"], "content": m.get("content", "")})

        oai_tools = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": t["parameters"],
                },
            }
            for t in tools
        ]

        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={"model": model, "messages": oai_messages, "tools": oai_tools, "temperature": 0.2},
            )
            if resp.status_code == 429:
                raise RuntimeError(f"429 Rate limit from {url}")
            resp.raise_for_status()
            data = resp.json()
            choice = data["choices"][0]["message"]
            calls: list[ToolCallRequest] = []
            for tc in choice.get("tool_calls") or []:
                args_raw = tc["function"].get("arguments", "{}")
                args = _json.loads(args_raw) if isinstance(args_raw, str) else dict(args_raw)
                calls.append(ToolCallRequest(id=tc["id"], name=tc["function"]["name"], arguments=args))
            return (choice.get("content") or "").strip(), calls

    async def _call_ollama_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        system_instruction: str,
    ) -> tuple[str, list[ToolCallRequest]]:
        oai_tools = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": t["parameters"],
                },
            }
            for t in tools
        ]
        oai_messages = ([{"role": "system", "content": system_instruction}] if system_instruction else []) + messages
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{settings.ollama_base_url}/api/chat",
                json={
                    "model": self.providers["ollama"].default_model,
                    "messages": oai_messages,
                    "tools": oai_tools,
                    "stream": False,
                },
            )
            resp.raise_for_status()
            msg = resp.json()["message"]
            calls: list[ToolCallRequest] = []
            for idx, tc in enumerate(msg.get("tool_calls") or []):
                fn = tc["function"]
                calls.append(
                    ToolCallRequest(
                        id=f"ollama_{idx}_{fn['name']}",
                        name=fn["name"],
                        arguments=dict(fn.get("arguments") or {}),
                    )
                )
            return (msg.get("content") or "").strip(), calls

    async def _call_gemini_chat(
        self,
        messages: list[dict[str, str]],
        system_instruction: str,
        temperature: float = 0.45,
        max_tokens: Optional[int] = None,
    ) -> str:
        from google import genai
        from google.genai import types

        api_key = get_api_key("gemini")
        if not api_key:
            raise RuntimeError("Gemini API key not configured")
        client = genai.Client(api_key=api_key)
        contents: list[types.Content] = []
        for m in messages:
            role = "model" if m.get("role") == "assistant" else "user"
            txt = (m.get("content") or "").strip()
            if txt:
                contents.append(types.Content(role=role, parts=[types.Part.from_text(text=txt)]))
        cfg_kwargs: dict[str, Any] = {
            "system_instruction": system_instruction or None,
            "temperature": temperature,
        }
        if max_tokens:
            cfg_kwargs["max_output_tokens"] = max_tokens
        response = await client.aio.models.generate_content(
            model=self.providers["gemini"].default_model,
            contents=contents,
            config=types.GenerateContentConfig(**cfg_kwargs),
        )
        return response.text or ""

    async def _call_openai_compat_chat(
        self,
        url: str,
        api_key: str,
        model: str,
        messages: list[dict[str, str]],
        system_instruction: str,
        temperature: float = 0.45,
        max_tokens: Optional[int] = None,
    ) -> str:
        if not api_key:
            raise RuntimeError(f"API key missing for {url}")
        oai_messages: list[dict[str, str]] = []
        if system_instruction:
            oai_messages.append({"role": "system", "content": system_instruction})
        for m in messages:
            txt = (m.get("content") or "").strip()
            if txt:
                oai_messages.append({"role": m.get("role", "user"), "content": txt})

        payload: dict[str, Any] = {"model": model, "messages": oai_messages, "temperature": temperature}
        if max_tokens:
            payload["max_tokens"] = max_tokens

        client = self._get_http_client()
        resp = await client.post(
            url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=payload,
        )
        if resp.status_code == 429:
            raise RuntimeError(f"429 Rate limit from {url}")
        resp.raise_for_status()
        data = resp.json()
        return (data["choices"][0]["message"]["content"] or "").strip()

    async def _call_ollama_chat(self, messages: list[dict[str, str]], system_instruction: str) -> str:
        oai_messages = ([{"role": "system", "content": system_instruction}] if system_instruction else []) + [
            {"role": m.get("role", "user"), "content": m.get("content", "")} for m in messages if m.get("content")
        ]
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{settings.ollama_base_url}/api/chat",
                json={
                    "model": self.providers["ollama"].default_model,
                    "messages": oai_messages,
                    "stream": False,
                },
            )
            resp.raise_for_status()
            return (resp.json()["message"]["content"] or "").strip()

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

        client = self._get_http_client()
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

    async def test_provider(self, provider: str) -> dict[str, Any]:
        """Test a single provider live and discover available models."""
        p = provider.lower().strip()
        if p not in self.providers:
            return {"status": "error", "provider": p, "error": "Unknown provider"}
        self.refresh_configuration()
        if p != "ollama" and not self.providers[p].configured:
            return {"status": "error", "provider": p, "error": "API key not configured"}

        start = time.perf_counter()
        try:
            if p == "gemini":
                from google import genai

                client = genai.Client(api_key=get_api_key("gemini"))
                models = [m.name for m in client.models.list() if "gemini" in (m.name or "").lower()][:8]
                resp = await self._call_gemini("Reply with OK.", "")
                return {
                    "status": "ok",
                    "provider": p,
                    "model": self.providers[p].default_model,
                    "latency_ms": round((time.perf_counter() - start) * 1000.0, 2),
                    "reply": resp[:60],
                    "discovered_models": models,
                }
            if p == "groq":
                key = get_api_key("groq") or ""
                async with httpx.AsyncClient(timeout=15.0) as client:
                    m_res = await client.get(
                        "https://api.groq.com/openai/v1/models",
                        headers={"Authorization": f"Bearer {key}"},
                    )
                    m_res.raise_for_status()
                    models = [m["id"] for m in m_res.json().get("data", [])][:8]
                    chat_models = [m for m in models if "whisper" not in m.lower() and "guard" not in m.lower()]
                    if chat_models and self.providers["groq"].default_model not in chat_models:
                        self.providers["groq"].default_model = chat_models[0]
                resp = await self._call_openai_compat(
                    "https://api.groq.com/openai/v1/chat/completions",
                    key,
                    self.providers["groq"].default_model,
                    "Reply with OK.",
                    "",
                )
                return {
                    "status": "ok",
                    "provider": p,
                    "model": self.providers["groq"].default_model,
                    "latency_ms": round((time.perf_counter() - start) * 1000.0, 2),
                    "reply": resp[:60],
                    "discovered_models": models,
                }
            if p == "openrouter":
                key = get_api_key("openrouter") or ""
                async with httpx.AsyncClient(timeout=15.0) as client:
                    m_res = await client.get("https://openrouter.ai/api/v1/models")
                    free_models = [
                        m["id"] for m in m_res.json().get("data", []) if str(m.get("id", "")).endswith(":free")
                    ][:8]
                    if free_models and self.providers["openrouter"].default_model not in free_models:
                        self.providers["openrouter"].default_model = free_models[0]
                resp = await self._call_openai_compat(
                    "https://openrouter.ai/api/v1/chat/completions",
                    key,
                    self.providers["openrouter"].default_model,
                    "Reply with OK.",
                    "",
                )
                return {
                    "status": "ok",
                    "provider": p,
                    "model": self.providers["openrouter"].default_model,
                    "latency_ms": round((time.perf_counter() - start) * 1000.0, 2),
                    "reply": resp[:60],
                    "discovered_models": free_models,
                }
            resp = await self._call_ollama("Reply with OK.", "")
            return {
                "status": "ok",
                "provider": p,
                "model": self.providers["ollama"].default_model,
                "latency_ms": round((time.perf_counter() - start) * 1000.0, 2),
                "reply": resp[:60],
            }
        except Exception as exc:
            self.providers[p].healthy = False
            self.providers[p].last_error = str(exc)
            return {"status": "error", "provider": p, "error": str(exc)}


model_router = ModelRouter()
