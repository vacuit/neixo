# dashboard/models_lab.py
"""Live provider /models catalog fetcher and interactive completion tester."""
from __future__ import annotations

import logging
import re
import time
from typing import Any

import aiohttp

import ai_runtime

log = logging.getLogger(__name__)

CATALOG_TTL_SECONDS = 120.0
_FETCH_TIMEOUT = aiohttp.ClientTimeout(total=12.0)
_TEST_TIMEOUT = aiohttp.ClientTimeout(total=30.0)

# Kept exported for test/import compatibility; live lookups use ai_runtime.get_all_providers()
PROVIDERS = ai_runtime.BUILTIN_PROVIDERS

# Cache: provider_id -> (monotonic_timestamp, normalized_models)
_CATALOG_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}

_SECRET_PATTERN = re.compile(
    r"(nvapi-[A-Za-z0-9_-]{8,}|gsk_[A-Za-z0-9_-]{8,}|sk-or-[A-Za-z0-9_-]{8,}|"
    r"sk-[A-Za-z0-9_-]{12,}|tgp_[A-Za-z0-9_-]{8,}|Bearer\s+[A-Za-z0-9._-]{8,})"
)

_SAMPLE_TOOL = [
    {
        "type": "function",
        "function": {
            "name": "ping_check",
            "description": "Echo back a short verification note to confirm tool calling support.",
            "parameters": {
                "type": "object",
                "properties": {
                    "note": {"type": "string", "description": "Short verification word or phrase."},
                },
                "required": ["note"],
            },
        },
    }
]


def invalidate_catalog_cache(provider_id: str | None = None) -> None:
    if provider_id:
        _CATALOG_CACHE.pop(provider_id.strip().lower(), None)
    else:
        _CATALOG_CACHE.clear()


def provider_summaries() -> list[dict[str, Any]]:
    """Return safe, non-secret metadata for all configured built-in & custom model APIs."""
    return ai_runtime.get_safe_provider_summaries()


def _sanitize_error(text: str, extra_secrets: list[str] | None = None) -> str:
    cleaned = ai_runtime.redact_all_secrets(str(text or ""))
    for secret in extra_secrets or []:
        if secret and len(secret) >= 6:
            cleaned = cleaned.replace(secret, "[redacted]")
    cleaned = _SECRET_PATTERN.sub("[redacted]", cleaned)
    return cleaned.strip()[:600]


def _parse_int(val: Any) -> int | None:
    try:
        num = int(val)
        return num if num > 0 else None
    except (TypeError, ValueError):
        return None


def _is_zero_price(val: Any) -> bool:
    if val is None or val == "":
        return False
    try:
        return float(val) == 0.0
    except (TypeError, ValueError):
        return False


def normalize_model_entry(
    provider_id: str,
    raw: dict[str, Any],
    *,
    bot_model_ids: set[str] | None = None,
    ai_cfg: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Normalize a provider's /models item into a uniform dashboard dict."""
    if not isinstance(raw, dict):
        return None
    model_id = str(raw.get("id") or "").strip()
    if not model_id:
        return None

    display_name = str(raw.get("display_name") or raw.get("name") or model_id).strip()
    owned_by = str(raw.get("owned_by") or raw.get("organization") or "").strip()

    context_length = _parse_int(raw.get("context_length") or raw.get("context_window"))
    max_output = _parse_int(raw.get("max_output_length") or raw.get("max_completion_tokens"))

    modality_tokens: list[str] = []
    raw_mods = raw.get("input_modalities")
    if isinstance(raw_mods, list):
        for item in raw_mods:
            if isinstance(item, str):
                modality_tokens.append(item.lower())
            elif isinstance(item, dict) and item.get("type"):
                modality_tokens.append(str(item["type"]).lower())
                if context_length is None:
                    max_ctx = (
                        item.get("supported_inputs", {})
                        .get("max_context_length", {})
                        .get("value")
                    )
                    context_length = _parse_int(max_ctx)

    arch = raw.get("architecture")
    if isinstance(arch, dict):
        arch_mods = arch.get("input_modalities")
        if isinstance(arch_mods, list):
            modality_tokens.extend(str(m).lower() for m in arch_mods)
        modality_str = str(arch.get("modality") or "").lower()
        if "image" in modality_str or "vision" in model_id.lower():
            modality_tokens.append("image")

    vision = "image" in modality_tokens or "vision" in model_id.lower() or "-vl" in model_id.lower()

    supported_params = raw.get("supported_parameters")
    supports_tools: bool | None = None
    if isinstance(supported_params, list):
        supports_tools = "tools" in [str(p).lower() for p in supported_params]

    pricing = raw.get("pricing")
    free: bool | None = None
    if model_id.endswith(":free") or provider_id in ("nvidia", "intern"):
        free = True
    elif isinstance(pricing, dict):
        p_in = pricing.get("prompt") if "prompt" in pricing else pricing.get("input")
        p_out = pricing.get("completion") if "completion" in pricing else pricing.get("output")
        if p_in is not None or p_out is not None:
            free = (_is_zero_price(p_in) if p_in is not None else True) and (
                _is_zero_price(p_out) if p_out is not None else True
            )

    model_type = str(raw.get("type") or "").strip().lower()
    if not model_type:
        low_id = model_id.lower()
        if "whisper" in low_id or "orpheus" in low_id or "tts" in low_id:
            model_type = "audio"
        elif "guard" in low_id or "gliner" in low_id:
            model_type = "guard"
        elif "embed" in low_id:
            model_type = "embedding"
        else:
            model_type = "chat"

    active = raw.get("active")
    is_active = True if active is None else bool(active)
    running = raw.get("running")
    is_running = None if running is None else bool(running)

    cfg = ai_cfg or ai_runtime.load_ai_config()
    if bot_model_ids is None:
        bot_model_ids = set(ai_runtime.get_effective_models(cfg).keys())

    return {
        "id": model_id,
        "name": display_name,
        "provider": provider_id,
        "owned_by": owned_by,
        "context_length": context_length,
        "max_output": max_output,
        "vision": vision,
        "tools": supports_tools,
        "free": free,
        "type": model_type,
        "active": is_active,
        "running": is_running,
        "in_bot": model_id in bot_model_ids,
        "is_server_primary": model_id == cfg.get("primary_model"),
        "is_dm_primary": model_id == cfg.get("dm_primary_model"),
    }


def _extract_error_message(raw_body: str, fallback: str) -> str:
    if not raw_body:
        return fallback
    try:
        import json

        parsed = json.loads(raw_body)
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or err.get("code") or parsed)
            if err:
                return str(err)
            if parsed.get("message"):
                return str(parsed["message"])
            if parsed.get("detail"):
                return str(parsed["detail"])
    except (ValueError, TypeError):
        log.debug("error payload is not json", exc_info=False)
    return raw_body.strip() or fallback


def _annotate_bot_flags(models: list[dict[str, Any]], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    eff_ids = set(ai_runtime.get_effective_models(cfg).keys())
    srv_prim = cfg.get("primary_model")
    dm_prim = cfg.get("dm_primary_model")
    return [
        {
            **m,
            "in_bot": m["id"] in eff_ids,
            "is_server_primary": m["id"] == srv_prim,
            "is_dm_primary": m["id"] == dm_prim,
        }
        for m in models
    ]


async def fetch_provider_models(
    provider_id: str,
    *,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Fetch live model list from a provider's /models endpoint (cached briefly)."""
    pid = (provider_id or "").strip().lower()
    cfg = ai_runtime.load_ai_config()
    all_providers = ai_runtime.get_all_providers(cfg)
    spec = all_providers.get(pid)
    if spec is None:
        raise ValueError(f"unknown provider: {provider_id}")

    keys = spec.get("active_keys") or []
    key_labels = [name for name, _ in keys]
    if not keys:
        hint = f" ({', '.join(spec['env_vars'])})" if spec.get("env_vars") else ""
        return {
            "ok": False,
            "provider": pid,
            "name": spec["name"],
            "note": spec["note"],
            "configured": False,
            "key_count": 0,
            "key_labels": [],
            "cached": False,
            "count": 0,
            "models": [],
            "error": f"No active API key configured{hint}",
        }

    now = time.monotonic()
    if not force_refresh and pid in _CATALOG_CACHE:
        cached_at, cached_models = _CATALOG_CACHE[pid]
        if now - cached_at < CATALOG_TTL_SECONDS:
            annotated = _annotate_bot_flags(cached_models, cfg)
            return {
                "ok": True,
                "provider": pid,
                "name": spec["name"],
                "note": spec["note"],
                "configured": True,
                "key_count": len(keys),
                "key_labels": key_labels,
                "cached": True,
                "count": len(annotated),
                "models": annotated,
                "error": None,
            }

    url = f"{spec['base_url']}/models"
    headers = {
        "Authorization": f"Bearer {keys[0][1]}",
        "Accept": "application/json",
        "User-Agent": "neixo-dashboard/1.0",
    }
    raw_secrets = [v for _, v in keys]

    try:
        async with (
            aiohttp.ClientSession(timeout=_FETCH_TIMEOUT) as session,
            session.get(url, headers=headers) as resp,
        ):
            raw_text = await resp.text()
            if resp.status != 200:
                err_msg = _extract_error_message(raw_text, f"HTTP {resp.status}")
                return {
                    "ok": False,
                    "provider": pid,
                    "name": spec["name"],
                    "note": spec["note"],
                    "configured": True,
                    "key_count": len(keys),
                    "key_labels": key_labels,
                    "cached": False,
                    "count": 0,
                    "models": [],
                    "error": f"HTTP {resp.status}: {_sanitize_error(err_msg, raw_secrets)}",
                }
            import json

            payload = json.loads(raw_text)
    except Exception as exc:
        log.warning("models catalog fetch failed for %s: %s", pid, type(exc).__name__)
        return {
            "ok": False,
            "provider": pid,
            "name": spec["name"],
            "note": spec["note"],
            "configured": True,
            "key_count": len(keys),
            "key_labels": key_labels,
            "cached": False,
            "count": 0,
            "models": [],
            "error": _sanitize_error(f"{type(exc).__name__}: {exc}", raw_secrets),
        }

    raw_items = payload.get("data", []) if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
    bot_ids = set(ai_runtime.get_effective_models(cfg).keys())
    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw_items:
        entry = normalize_model_entry(pid, item, bot_model_ids=bot_ids, ai_cfg=cfg)
        if entry and entry["id"] not in seen_ids:
            seen_ids.add(entry["id"])
            normalized.append(entry)

    normalized.sort(
        key=lambda m: (
            0 if m["active"] else 1,
            0 if m["in_bot"] else 1,
            0 if m["type"] == "chat" else 1,
            0 if m["free"] else 1,
            m["id"].lower(),
        )
    )
    _CATALOG_CACHE[pid] = (time.monotonic(), normalized)

    return {
        "ok": True,
        "provider": pid,
        "name": spec["name"],
        "note": spec["note"],
        "configured": True,
        "key_count": len(keys),
        "key_labels": key_labels,
        "cached": False,
        "count": len(normalized),
        "models": normalized,
        "error": None,
    }


def _extract_message_text(msg: dict[str, Any]) -> tuple[str, str]:
    """Extract reply content and optional reasoning text from a chat completion message."""
    raw_content = msg.get("content")
    text = ""
    reasoning_parts: list[str] = []

    if isinstance(raw_content, str):
        text = raw_content
    elif isinstance(raw_content, list):
        text_chunks: list[str] = []
        for part in raw_content:
            if isinstance(part, str):
                text_chunks.append(part)
            elif isinstance(part, dict):
                ptype = str(part.get("type") or "").lower()
                if ptype in ("reasoning", "thinking"):
                    val = part.get("text") or part.get("thinking") or ""
                    if val:
                        reasoning_parts.append(str(val))
                elif "text" in part:
                    text_chunks.append(str(part.get("text") or ""))
        text = "".join(text_chunks)

    for rkey in ("reasoning_content", "reasoning"):
        rval = msg.get(rkey)
        if isinstance(rval, str) and rval.strip():
            reasoning_parts.append(rval.strip())

    think_matches = re.findall(r"<think>(.*?)</think>", text, flags=re.DOTALL)
    if think_matches:
        reasoning_parts.extend(m.strip() for m in think_matches if m.strip())
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()

    return text.strip(), "\n".join(reasoning_parts).strip()


async def test_provider_model(
    provider_id: str,
    model_id: str,
    prompt: str,
    *,
    system_prompt: str = "",
    max_tokens: int = 256,
    temperature: float = 0.7,
    test_tools: bool = False,
    key_index: int = 0,
) -> dict[str, Any]:
    """Execute a live chat completion test against the selected provider and model."""
    pid = (provider_id or "").strip().lower()
    all_providers = ai_runtime.get_all_providers()
    spec = all_providers.get(pid)
    if spec is None:
        raise ValueError(f"unknown provider: {provider_id}")

    clean_model = (model_id or "").strip()
    if not clean_model or len(clean_model) > 200 or any(c in clean_model for c in "\r\n\x00"):
        raise ValueError("invalid model id")

    clean_prompt = (prompt or "").strip()
    if not clean_prompt:
        raise ValueError("prompt cannot be empty")
    clean_prompt = clean_prompt[:4000]
    clean_sys = (system_prompt or "").strip()[:2000]

    clamped_tokens = max(16, min(int(max_tokens or 256), 2048))
    clamped_temp = max(0.0, min(float(temperature if temperature is not None else 0.7), 2.0))

    keys = spec.get("active_keys") or []
    if not keys:
        return {
            "ok": False,
            "provider": pid,
            "model": clean_model,
            "status": 0,
            "latency_ms": 0.0,
            "content": "",
            "reasoning": "",
            "tool_calls": [],
            "finish_reason": None,
            "usage": {},
            "key_slot": None,
            "error": "No active API key configured for this provider",
        }

    idx = key_index if 0 <= key_index < len(keys) else 0
    key_label, api_key = keys[idx]
    raw_secrets = [v for _, v in keys]

    messages: list[dict[str, str]] = []
    if clean_sys:
        messages.append({"role": "system", "content": clean_sys})
    messages.append({"role": "user", "content": clean_prompt})

    body: dict[str, Any] = {
        "model": clean_model,
        "messages": messages,
        "max_tokens": clamped_tokens,
        "temperature": clamped_temp,
    }
    if test_tools:
        body["tools"] = _SAMPLE_TOOL
        body["tool_choice"] = "auto"

    url = f"{spec['base_url']}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "neixo-dashboard/1.0",
    }

    t0 = time.monotonic()
    try:
        async with (
            aiohttp.ClientSession(timeout=_TEST_TIMEOUT) as session,
            session.post(url, json=body, headers=headers) as resp,
        ):
            raw_text = await resp.text()
            latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
            if resp.status != 200:
                err_msg = _extract_error_message(raw_text, f"HTTP {resp.status}")
                return {
                    "ok": False,
                    "provider": pid,
                    "model": clean_model,
                    "status": resp.status,
                    "latency_ms": latency_ms,
                    "content": "",
                    "reasoning": "",
                    "tool_calls": [],
                    "finish_reason": None,
                    "usage": {},
                    "key_slot": key_label,
                    "error": f"HTTP {resp.status}: {_sanitize_error(err_msg, raw_secrets)}",
                }
            import json

            payload = json.loads(raw_text)
    except Exception as exc:
        latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
        return {
            "ok": False,
            "provider": pid,
            "model": clean_model,
            "status": 0,
            "latency_ms": latency_ms,
            "content": "",
            "reasoning": "",
            "tool_calls": [],
            "finish_reason": None,
            "usage": {},
            "key_slot": key_label,
            "error": _sanitize_error(f"{type(exc).__name__}: {exc}", raw_secrets),
        }

    choices = payload.get("choices") if isinstance(payload, dict) else None
    if not isinstance(choices, list) or not choices:
        return {
            "ok": False,
            "provider": pid,
            "model": clean_model,
            "status": 200,
            "latency_ms": latency_ms,
            "content": "",
            "reasoning": "",
            "tool_calls": [],
            "finish_reason": None,
            "usage": payload.get("usage", {}) if isinstance(payload, dict) else {},
            "key_slot": key_label,
            "error": "No choices returned by provider",
        }

    first = choices[0] or {}
    msg = first.get("message") or {}
    content, reasoning = _extract_message_text(msg)
    raw_tcs = msg.get("tool_calls") or []
    tool_calls = []
    if isinstance(raw_tcs, list):
        for tc in raw_tcs:
            if isinstance(tc, dict):
                fn = tc.get("function") or {}
                tool_calls.append(
                    {
                        "name": str(fn.get("name") or tc.get("name") or "?"),
                        "arguments": str(fn.get("arguments") or ""),
                    }
                )

    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    return {
        "ok": True,
        "provider": pid,
        "model": str(payload.get("model") or clean_model),
        "status": 200,
        "latency_ms": latency_ms,
        "content": content[:4000],
        "reasoning": reasoning[:2000],
        "tool_calls": tool_calls,
        "finish_reason": first.get("finish_reason"),
        "usage": {
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "total_tokens": usage.get("total_tokens"),
        },
        "key_slot": key_label,
        "error": None,
    }
