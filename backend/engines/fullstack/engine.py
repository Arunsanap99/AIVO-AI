"""Phase G.1 Autonomous Full-Stack Generation & Minimal-Patch Self-Correction Engine."""

from __future__ import annotations

import json
from pathlib import Path
import re
import time
from typing import Any

from backend.core.model_router.router import model_router
from backend.engines.fullstack.runner import apply_minimal_patches, classify_error, write_project_files
from backend.engines.fullstack.state import fullstack_store

_FILE_BLOCK_RE = re.compile(r"<<<FILE:\s*([^>\r\n]+?)\s*>>>\r?\n(.*?)\r?\n<<<END_FILE>>>", re.DOTALL)


def _extract_json_object(raw: str) -> dict[str, Any]:
    txt = raw.strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.IGNORECASE | re.DOTALL).strip()
    start = txt.find("{")
    end = txt.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("Model response did not contain a valid JSON object.")
    return json.loads(txt[start : end + 1])


def _parse_file_blocks(raw: str) -> dict[str, str]:
    files: dict[str, str] = {}
    for m in _FILE_BLOCK_RE.finditer(raw):
        rel = m.group(1).strip()
        content = m.group(2)
        if rel:
            files[rel] = content + ("\n" if not content.endswith("\n") else "")
    return files


async def generate_fullstack_project_files(
    task_id: str,
    request: str,
    workspace: Path,
    stack_hint: str,
) -> dict[str, Any]:
    """Ask ModelRouter to generate a maintainable multi-file full-stack project using robust file blocks."""
    t0 = time.perf_counter()
    sys_prompt = (
        "You are AIVO AI's principal full-stack engineer. "
        "Output each file strictly using this delimiter format (NO markdown code fences, NO JSON escaping):\n"
        "<<<FILE: relative/path>>>\n"
        "<raw file content>\n"
        "<<<END_FILE>>>\n"
        "Generate clean, minimal, working multi-file code with zero external CDNs, zero placeholder TODOs, and zero hardcoded API keys. "
        "Never use native C++ addons like better-sqlite3 or bcrypt; use Node built-in 'node:sqlite' (DatabaseSync) and 'node:crypto' (scryptSync/randomBytes/timingSafeEqual)."
    )
    last_err = ""
    for attempt in range(2):
        preferred = "groq" if attempt == 1 else None
        resp = await model_router.generate(
            prompt=f"Objective: {request}\nStack constraints:\n{stack_hint}",
            system_instruction=sys_prompt,
            preferred_provider=preferred,
            prefer_fast=False,
        )
        files = _parse_file_blocks(resp.text)
        if not files:
            try:
                parsed = _extract_json_object(resp.text)
                if isinstance(parsed.get("files"), dict):
                    files = {str(k): str(v) for k, v in parsed["files"].items()}
            except Exception as exc:
                last_err = str(exc)
        if files and "package.json" in files:
            written = write_project_files(workspace, files)
            elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
            await fullstack_store.append_log(
                task_id, "project_generation", f"Generated {len(written)} files via {resp.provider}/{resp.model} in {elapsed} ms"
            )
            return {
                "provider": resp.provider,
                "model": resp.model,
                "latency_ms": elapsed,
                "files": written,
                "summary": f"Generated {len(written)} files",
            }
        last_err = f"Incomplete file blocks from {resp.provider} (got {list(files.keys())})"

    raise ValueError(f"Failed to generate complete project files: {last_err}")


async def diagnose_and_patch(
    task_id: str,
    workspace: Path,
    error_message: str,
    target_files: list[str],
    attempt: int,
) -> dict[str, Any]:
    """Classify defect, request minimal targeted patch from ModelRouter, and apply safely."""
    category = classify_error(error_message)
    await fullstack_store.record_error(task_id, "self_correction", category, error_message)

    context_blocks: list[str] = []
    for rel in target_files[:4]:
        p = workspace / rel
        if p.exists() and p.is_file():
            snippet = p.read_text(encoding="utf-8", errors="replace")[:5000]
            context_blocks.append(f"=== FILE: {rel} ===\n{snippet}")

    sys_prompt = (
        "You are AIVO AI's minimal-patch debugger. Fix ONLY the reported defect without rewriting working files. "
        "Return ONLY valid JSON: {\"root_cause\": \"...\", \"patches\": [{\"path\": \"relative/path\", \"find\": \"exact snippet\", \"replace\": \"fixed snippet\"}]}. "
        "If replacing a whole small file is strictly cleaner, you may use {\"path\": \"...\", \"content\": \"...\"}."
    )
    prompt = (
        f"Error category: {category}\n"
        f"Error details: {error_message[:1500]}\n\n"
        "Relevant files:\n" + "\n\n".join(context_blocks)
    )
    t0 = time.perf_counter()
    resp = await model_router.generate(prompt=prompt, system_instruction=sys_prompt, prefer_fast=False)
    parsed = _extract_json_object(resp.text)
    patches = parsed.get("patches") or []
    patch_res = apply_minimal_patches(workspace, patches)
    elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
    summary = f"cat={category}, applied={patch_res['applied']}, failed={len(patch_res['failed'])}, cause={parsed.get('root_cause', '')[:120]}"
    await fullstack_store.record_retry(task_id, "self_correction", attempt, summary)
    return {
        "category": category,
        "root_cause": parsed.get("root_cause", ""),
        "latency_ms": elapsed,
        "provider": resp.provider,
        **patch_res,
    }
