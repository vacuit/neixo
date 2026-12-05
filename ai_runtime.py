# ai_runtime.py
"""Shared runtime AI configuration, API credential store, and provider registry.

Single source of truth shared between `cogs/ai.py` and `dashboard/models_lab.py`.
Persists settings atomically into `AI_CONFIG_FILE` (`data/ai_config.json`) without
requiring code edits or bot restarts.
"""
from __future__ import annotations

import copy
import logging
import os
import re
import threading
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

from utils import DATA_DIR, is_safe_url, load_json, save_json

log = logging.getLogger(__name__)

AI_CONFIG_FILE = f"{DATA_DIR}/ai_config.json"

_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()
_CACHED_RAW: dict[str, Any] | None = None
_CONFIG_VERSION = 0

BUILTIN_PROVIDERS: dict[str, dict[str, Any]] = {
    "nvidia": {
        "id": "nvidia",
        "name": "NVIDIA NIM",
        "base_url": "https://integrate.api.nvidia.com/v1",
        "env_vars": ("NVIDIA_API_KEY_1", "NVIDIA_API_KEY_2", "NVIDIA_API_KEY_3", "NVIDIA_API_KEY"),
        "note": "primary pool · 40 rpm/key",
        "builtin": True,
    },
    "intern": {
        "id": "intern",
        "name": "Intern-AI",
        "base_url": "https://discovery-api.intern-ai.org.cn/v1",
        "env_vars": ("INTERN_AI_API_KEY",),
        "note": "discovery api",
        "builtin": True,
    },
    "groq": {
        "id": "groq",
        "name": "Groq",
        "base_url": "https://api.groq.com/openai/v1",
        "env_vars": ("GROQ_API_KEY",),
        "note": "translate reserved (8k tpm free)",
        "builtin": True,
    },
    "openrouter": {
        "id": "openrouter",
        "name": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "env_vars": ("OPENROUTER_API_KEY",),
        "note": "use :free models for zero cost",
        "builtin": True,
    },
    "together": {
        "id": "together",
        "name": "Together AI",
        "base_url": "https://api.together.xyz/v1",
        "env_vars": ("TOGETHER_API_KEY",),
        "note": "hosted open-weight catalog",
        "builtin": True,
    },
}

DEFAULT_MODEL = "stepfun-ai/step-5-preview"
DEFAULT_DM_MODEL = "minimax-m3"
DEFAULT_FALLBACK = "qwen3.8-27b"

DEFAULT_SERVER_FALLBACKS: list[str] = [
    "stepfun-ai/step-5-preview",
    "qwen3.8-27b",
    "deepseek-ai/deepseek-v4.1-flash",
    "z-ai/glm-5.3-flash",
    "minimax-m3",
    "free/minimax-m3.1-flash",
    "deepseek-v4-flash-vision",
]

DEFAULT_DM_FALLBACKS: list[str] = [
    "minimax-m3",
    "stepfun-ai/step-5-preview",
    "qwen3.8-27b",
    "deepseek-ai/deepseek-v4.1-flash",
    "z-ai/glm-5.3-flash",
    "free/minimax-m3.1-flash",
    "deepseek-v4-flash-vision",
]

DEFAULT_VISION_MODELS: list[str] = [
    "stepfun-ai/step-5-preview",
    "free/minimax-m3.1-flash",
    "qwen3.8-27b",
    "deepseek-v4-flash-vision",
    "deepseek-ai/deepseek-v4.1-flash",
    "z-ai/glm-5.3-flash",
]

DEFAULT_SERVER_SETTINGS: dict[str, Any] = {
    "enabled": True,
    "temperature": 0.95,
    "top_p": 0.95,
    "max_tokens": 350,
    "timeout": 30.0,
    "vision_timeout": 45.0,
    "history_msg_cap": 120,
    "reaction_enabled": True,
    "reaction_cooldown": 60,
    "extra_instructions": "",
    "persona_override": "",
}

DEFAULT_DM_SETTINGS: dict[str, Any] = {
    "enabled": True,
    "temperature": 0.95,
    "top_p": 0.95,
    "max_tokens": 350,
    "timeout": 30.0,
    "vision_timeout": 45.0,
    "history_msg_cap": 120,
    "extra_instructions": "",
    "persona_override": "",
}

ALL_TOOL_NAMES: tuple[str, ...] = (
    "web_search",
    "web_fetch",
    "image_search",
    "gif_search",
    "generate_image",
    "weather",
    "wikipedia",
    "search_commands",
)

DEFAULT_TOOLS_ENABLED: dict[str, bool] = {name: True for name in ALL_TOOL_NAMES}

DEFAULT_HISTORY_TOKEN_BUDGET = 150_000

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")


def config_version() -> int:
    with _CACHE_LOCK:
        return _CONFIG_VERSION


def _bump_version(new_raw: dict[str, Any] | None = None) -> None:
    global _CACHED_RAW, _CONFIG_VERSION
    with _CACHE_LOCK:
        _CACHED_RAW = copy.deepcopy(new_raw) if new_raw is not None else None
        _CONFIG_VERSION += 1


def invalidate_ai_config() -> None:
    _bump_version(None)


def _config_path() -> str:
    return AI_CONFIG_FILE


def mask_secret(secret: str) -> str:
    """Return a non-reversible masked preview of an API key."""
    s = (secret or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "•" * len(s)
    if len(s) <= 14:
        return f"{s[:2]}••••{s[-3:]}"
    return f"{s[:5]}••••{s[-4:]}"


def _clamp_float(val: Any, default: float, lo: float, hi: float) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, num))


def _clamp_int(val: Any, default: int, lo: int, hi: int) -> int:
    try:
        num = int(float(val))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, num))


def _clean_str_list(val: Any, fallback: list[str], *, limit: int = 40) -> list[str]:
    if not isinstance(val, list):
        return list(fallback)
    out: list[str] = []
    seen: set[str] = set()
    for item in val:
        s = str(item or "").strip()
        if s and len(s) <= 200 and s not in seen:
            seen.add(s)
            out.append(s)
            if len(out) >= limit:
                break
    return out


def _normalize_section(raw: Any, defaults: dict[str, Any], *, is_dm: bool) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    out: dict[str, Any] = {
        "enabled": bool(src.get("enabled", defaults["enabled"])),
        "temperature": round(_clamp_float(src.get("temperature"), defaults["temperature"], 0.0, 2.0), 3),
        "top_p": round(_clamp_float(src.get("top_p"), defaults["top_p"], 0.05, 1.0), 3),
        "max_tokens": _clamp_int(src.get("max_tokens"), defaults["max_tokens"], 32, 4096),
        "timeout": round(_clamp_float(src.get("timeout"), defaults["timeout"], 5.0, 120.0), 1),
        "vision_timeout": round(
            _clamp_float(src.get("vision_timeout"), defaults["vision_timeout"], 5.0, 150.0), 1
        ),
        "history_msg_cap": _clamp_int(src.get("history_msg_cap"), defaults["history_msg_cap"], 5, 300),
        "extra_instructions": str(src.get("extra_instructions") or "").strip()[:4000],
        "persona_override": str(src.get("persona_override") or "").strip()[:6000],
    }
    if not is_dm:
        out["reaction_enabled"] = bool(src.get("reaction_enabled", defaults["reaction_enabled"]))
        out["reaction_cooldown"] = _clamp_int(
            src.get("reaction_cooldown"), defaults["reaction_cooldown"], 5, 3600
        )
    return out


def normalize_ai_config(raw: Any) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}

    custom_providers: dict[str, dict[str, Any]] = {}
    raw_custom = src.get("custom_providers")
    if isinstance(raw_custom, dict):
        for pid, pinfo in raw_custom.items():
            clean_id = str(pid or "").strip().lower()
            if not _SLUG_RE.match(clean_id) or clean_id in BUILTIN_PROVIDERS or not isinstance(pinfo, dict):
                continue
            base_url = str(pinfo.get("base_url") or "").strip().rstrip("/")
            if not base_url.startswith("https://"):
                continue
            keys = _clean_str_list(pinfo.get("keys"), [], limit=10)
            custom_providers[clean_id] = {
                "id": clean_id,
                "name": str(pinfo.get("name") or clean_id).strip()[:64] or clean_id,
                "base_url": base_url,
                "keys": keys,
                "note": str(pinfo.get("note") or "custom openai-compatible api").strip()[:120],
                "enabled": bool(pinfo.get("enabled", True)),
            }

    provider_overrides: dict[str, dict[str, Any]] = {}
    raw_overrides = src.get("provider_overrides")
    if isinstance(raw_overrides, dict):
        for pid, ov in raw_overrides.items():
            clean_id = str(pid or "").strip().lower()
            if clean_id not in BUILTIN_PROVIDERS or not isinstance(ov, dict):
                continue
            provider_overrides[clean_id] = {
                "keys": _clean_str_list(ov.get("keys"), [], limit=10),
                "disabled_env_keys": _clean_str_list(ov.get("disabled_env_keys"), [], limit=10),
            }

    bot_roster: dict[str, dict[str, Any]] = {}
    raw_roster = src.get("bot_roster")
    if isinstance(raw_roster, dict):
        for mid, minfo in raw_roster.items():
            clean_mid = str(mid or "").strip()
            if not clean_mid or len(clean_mid) > 200 or any(c in clean_mid for c in "\r\n\x00"):
                continue
            if not isinstance(minfo, dict):
                continue
            prov = str(minfo.get("provider") or "nvidia").strip().lower()
            bot_roster[clean_mid] = {
                "name": str(minfo.get("name") or clean_mid.split("/")[-1]).strip()[:80] or clean_mid,
                "desc": str(minfo.get("desc") or f"Configured via {prov}").strip()[:140],
                "provider": prov,
                "vision": bool(minfo.get("vision", False)),
                "tools": bool(minfo.get("tools", True)),
            }

    removed_builtin = _clean_str_list(src.get("removed_builtin_models"), [], limit=40)

    raw_tools = src.get("tools_enabled") if isinstance(src.get("tools_enabled"), dict) else {}
    tools_enabled = {
        name: bool(raw_tools.get(name, DEFAULT_TOOLS_ENABLED[name]))
        for name in ALL_TOOL_NAMES
    }

    return {
        "primary_model": str(src.get("primary_model") or DEFAULT_MODEL).strip() or DEFAULT_MODEL,
        "dm_primary_model": str(src.get("dm_primary_model") or DEFAULT_DM_MODEL).strip() or DEFAULT_DM_MODEL,
        "custom_providers": custom_providers,
        "provider_overrides": provider_overrides,
        "bot_roster": bot_roster,
        "removed_builtin_models": removed_builtin,
        "server_fallbacks": _clean_str_list(src.get("server_fallbacks"), DEFAULT_SERVER_FALLBACKS, limit=30),
        "dm_fallbacks": _clean_str_list(src.get("dm_fallbacks"), DEFAULT_DM_FALLBACKS, limit=30),
        "vision_models": _clean_str_list(src.get("vision_models"), DEFAULT_VISION_MODELS, limit=30),
        "server": _normalize_section(src.get("server"), DEFAULT_SERVER_SETTINGS, is_dm=False),
        "dm": _normalize_section(src.get("dm"), DEFAULT_DM_SETTINGS, is_dm=True),
        "tools_enabled": tools_enabled,
        "history_token_budget": _clamp_int(
            src.get("history_token_budget"), DEFAULT_HISTORY_TOKEN_BUDGET, 4_000, 400_000
        ),
    }


def load_ai_config(*, bypass_cache: bool = False) -> dict[str, Any]:
    global _CACHED_RAW
    if not bypass_cache:
        with _CACHE_LOCK:
            if _CACHED_RAW is not None:
                return copy.deepcopy(_CACHED_RAW)
    with _LOCK:
        raw = load_json(_config_path()) or {}
        norm = normalize_ai_config(raw)
    _bump_version(norm)
    return copy.deepcopy(norm)


def _write_config_locked(norm: dict[str, Any]) -> None:
    path = _config_path()
    save_json(path, norm)
    try:
        if os.path.exists(path):
            os.chmod(path, 0o600)
    except OSError:
        pass
    _bump_version(norm)


def update_ai_config(mutator: Callable[[dict[str, Any]], Any]) -> dict[str, Any]:
    """Atomically load, mutate, normalize, save (0o600), and return AI config."""
    with _LOCK:
        raw = load_json(_config_path()) or {}
        cfg = normalize_ai_config(raw)
        mutator(cfg)
        norm = normalize_ai_config(cfg)
        _write_config_locked(norm)
        return copy.deepcopy(norm)


def get_builtin_catalog_models() -> dict[str, dict[str, Any]]:
    """Return built-in model registry from cogs.ai when available."""
    try:
        from cogs import ai as ai_cog

        models = getattr(ai_cog, "ALL_SUPPORTED_MODELS", None)
        if isinstance(models, dict) and models:
            return {k: dict(v) for k, v in models.items()}
    except Exception as exc:
        log.debug("cogs.ai fallback catalog unavailable: %s", exc)
    return {
        DEFAULT_MODEL: {
            "name": "StepFun 5 Preview",
            "desc": "Flagship multimodal reasoning powerhouse",
            "provider": "nvidia",
            "vision": True,
        },
        DEFAULT_DM_MODEL: {
            "name": "MiniMax M3",
            "desc": "Fast text conversation & roleplay",
            "provider": "intern",
            "vision": False,
        },
        DEFAULT_FALLBACK: {
            "name": "Qwen 3.8 27B",
            "desc": "Multimodal reasoning via Intern-AI",
            "provider": "intern",
            "vision": True,
        },
    }


def get_effective_models(cfg: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """Return combined built-in (minus removed) + dashboard bot_roster models."""
    c = cfg or load_ai_config()
    builtins = get_builtin_catalog_models()
    removed = set(c.get("removed_builtin_models") or [])
    effective: dict[str, dict[str, Any]] = {}
    for mid, info in builtins.items():
        if mid not in removed:
            effective[mid] = {**info, "source": "builtin"}
    for mid, info in (c.get("bot_roster") or {}).items():
        effective[mid] = {**info, "source": "custom"}
    return effective


def get_all_providers(cfg: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """Return all built-in + custom OpenAI-compatible providers with resolved key tuples."""
    c = cfg or load_ai_config()
    overrides = c.get("provider_overrides") or {}
    out: dict[str, dict[str, Any]] = {}

    for pid, spec in BUILTIN_PROVIDERS.items():
        ov = overrides.get(pid) or {}
        disabled_env = set(ov.get("disabled_env_keys") or [])
        key_slots: list[dict[str, Any]] = []
        seen_vals: set[str] = set()

        for env_name in spec["env_vars"]:
            val = (os.getenv(env_name) or "").strip()
            if not val:
                continue
            enabled = env_name not in disabled_env
            is_dup = val in seen_vals
            if enabled and not is_dup:
                seen_vals.add(val)
            key_slots.append(
                {
                    "slot_id": f"env:{env_name}",
                    "env_name": env_name,
                    "source": "env",
                    "label": env_name,
                    "preview": mask_secret(val),
                    "enabled": enabled,
                    "_secret": val if (enabled and not is_dup) else "",
                }
            )

        for idx, k in enumerate(ov.get("keys") or []):
            if not k or k in seen_vals:
                continue
            seen_vals.add(k)
            key_slots.append(
                {
                    "slot_id": f"dash:{idx}",
                    "index": idx,
                    "source": "dashboard",
                    "label": f"Dashboard Key #{idx + 1}",
                    "preview": mask_secret(k),
                    "enabled": True,
                    "_secret": k,
                }
            )

        active_keys = [(s["label"], s["_secret"]) for s in key_slots if s["enabled"] and s["_secret"]]
        out[pid] = {
            **spec,
            "builtin": True,
            "enabled": True,
            "key_slots": key_slots,
            "active_keys": active_keys,
        }

    for pid, cspec in (c.get("custom_providers") or {}).items():
        key_slots = []
        seen_vals = set()
        for idx, k in enumerate(cspec.get("keys") or []):
            if not k or k in seen_vals:
                continue
            seen_vals.add(k)
            key_slots.append(
                {
                    "slot_id": f"dash:{idx}",
                    "index": idx,
                    "source": "dashboard",
                    "label": f"Key #{idx + 1}",
                    "preview": mask_secret(k),
                    "enabled": True,
                    "_secret": k,
                }
            )
        active_keys = [(s["label"], s["_secret"]) for s in key_slots if s["_secret"]]
        out[pid] = {
            "id": pid,
            "name": cspec["name"],
            "base_url": cspec["base_url"],
            "env_vars": (),
            "note": cspec.get("note") or "custom openai-compatible api",
            "builtin": False,
            "enabled": cspec.get("enabled", True),
            "key_slots": key_slots,
            "active_keys": active_keys,
        }

    return out


def get_safe_provider_summaries(cfg: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Return UI-safe provider summaries with masked key previews (zero raw secrets)."""
    providers = get_all_providers(cfg)
    items: list[dict[str, Any]] = []
    for pid, p in providers.items():
        safe_slots = [
            {
                "slot_id": s["slot_id"],
                "source": s["source"],
                "label": s["label"],
                "preview": s["preview"],
                "enabled": s["enabled"],
                "env_name": s.get("env_name"),
                "index": s.get("index"),
            }
            for s in p["key_slots"]
        ]
        items.append(
            {
                "id": pid,
                "name": p["name"],
                "base_url": p["base_url"],
                "note": p["note"],
                "builtin": p["builtin"],
                "enabled": p["enabled"],
                "configured": bool(p["active_keys"]),
                "key_count": len(p["active_keys"]),
                "key_labels": [lbl for lbl, _ in p["active_keys"]],
                "key_slots": safe_slots,
            }
        )
    return items


def redact_all_secrets(text: str, cfg: dict[str, Any] | None = None) -> str:
    cleaned = str(text or "")
    for p in get_all_providers(cfg).values():
        for _, secret in p["active_keys"]:
            if secret and len(secret) >= 6:
                cleaned = cleaned.replace(secret, "[redacted]")
    return cleaned


async def validate_custom_base_url(url: str) -> str:
    """Validate and normalize a custom OpenAI-compatible HTTPS base URL (SSRF guarded)."""
    raw = (url or "").strip().rstrip("/")
    if not raw.startswith("https://"):
        raise ValueError("base_url must use https://")
    parsed = urlparse(raw)
    if not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError("invalid base_url host")
    if parsed.query or parsed.fragment:
        raise ValueError("base_url must not contain query parameters or fragments")
    if not await is_safe_url(raw):
        raise ValueError("base_url resolved to a blocked or unsafe address")
    return raw


def add_provider_key(provider_id: str, api_key: str) -> dict[str, Any]:
    pid = (provider_id or "").strip().lower()
    secret = (api_key or "").strip()
    if not secret or len(secret) < 8 or len(secret) > 512 or any(c in secret for c in "\r\n\x00"):
        raise ValueError("invalid api key format")

    def _mutate(cfg: dict[str, Any]) -> None:
        if pid in BUILTIN_PROVIDERS:
            ov = cfg["provider_overrides"].setdefault(pid, {"keys": [], "disabled_env_keys": []})
            if secret not in ov["keys"]:
                ov["keys"].append(secret)
        elif pid in cfg["custom_providers"]:
            keys = cfg["custom_providers"][pid]["keys"]
            if secret not in keys:
                keys.append(secret)
        else:
            raise ValueError(f"unknown provider: {provider_id}")

    return update_ai_config(_mutate)


def remove_provider_key(provider_id: str, slot_id: str) -> dict[str, Any]:
    pid = (provider_id or "").strip().lower()
    slot = (slot_id or "").strip()

    def _mutate(cfg: dict[str, Any]) -> None:
        if slot.startswith("env:") and pid in BUILTIN_PROVIDERS:
            env_name = slot[4:]
            ov = cfg["provider_overrides"].setdefault(pid, {"keys": [], "disabled_env_keys": []})
            if env_name not in ov["disabled_env_keys"]:
                ov["disabled_env_keys"].append(env_name)
            return

        if slot.startswith("dash:"):
            try:
                idx = int(slot[5:])
            except ValueError as exc:
                raise ValueError("invalid key slot") from exc
            if pid in BUILTIN_PROVIDERS:
                keys = cfg["provider_overrides"].get(pid, {}).get("keys", [])
                if 0 <= idx < len(keys):
                    keys.pop(idx)
                return
            if pid in cfg["custom_providers"]:
                keys = cfg["custom_providers"][pid]["keys"]
                if 0 <= idx < len(keys):
                    keys.pop(idx)
                return

        raise ValueError("unknown provider or slot")

    return update_ai_config(_mutate)


def toggle_env_key(provider_id: str, env_name: str, enabled: bool) -> dict[str, Any]:
    pid = (provider_id or "").strip().lower()
    if pid not in BUILTIN_PROVIDERS or env_name not in BUILTIN_PROVIDERS[pid]["env_vars"]:
        raise ValueError("unknown env key slot")

    def _mutate(cfg: dict[str, Any]) -> None:
        ov = cfg["provider_overrides"].setdefault(pid, {"keys": [], "disabled_env_keys": []})
        disabled = ov["disabled_env_keys"]
        if enabled:
            ov["disabled_env_keys"] = [k for k in disabled if k != env_name]
        elif env_name not in disabled:
            disabled.append(env_name)

    return update_ai_config(_mutate)


async def upsert_custom_provider(
    provider_id: str,
    name: str,
    base_url: str,
    api_key: str = "",
    note: str = "",
) -> dict[str, Any]:
    pid = (provider_id or "").strip().lower()
    if not _SLUG_RE.match(pid):
        raise ValueError("provider id must be 2-32 lowercase letters, digits, '-' or '_'")
    if pid in BUILTIN_PROVIDERS:
        raise ValueError(f"cannot overwrite built-in provider '{pid}'")
    clean_url = await validate_custom_base_url(base_url)
    clean_secret = (api_key or "").strip()
    if clean_secret and (len(clean_secret) < 8 or any(c in clean_secret for c in "\r\n\x00")):
        raise ValueError("invalid api key format")

    def _mutate(cfg: dict[str, Any]) -> None:
        existing = cfg["custom_providers"].get(pid) or {}
        keys = list(existing.get("keys") or [])
        if clean_secret and clean_secret not in keys:
            keys.append(clean_secret)
        if not keys:
            raise ValueError("api key is required for a new provider")
        cfg["custom_providers"][pid] = {
            "id": pid,
            "name": (name or pid).strip()[:64] or pid,
            "base_url": clean_url,
            "keys": keys,
            "note": (note or "custom openai-compatible api").strip()[:120],
            "enabled": True,
        }

    return update_ai_config(_mutate)


def delete_custom_provider(provider_id: str) -> dict[str, Any]:
    pid = (provider_id or "").strip().lower()
    if pid in BUILTIN_PROVIDERS:
        raise ValueError("built-in providers cannot be deleted")

    def _mutate(cfg: dict[str, Any]) -> None:
        if pid not in cfg["custom_providers"]:
            raise ValueError(f"unknown custom provider: {provider_id}")
        cfg["custom_providers"].pop(pid, None)
        # Clean out custom models tied solely to this deleted provider
        cfg["bot_roster"] = {
            mid: info for mid, info in cfg["bot_roster"].items() if info.get("provider") != pid
        }

    return update_ai_config(_mutate)


def upsert_roster_model(
    model_id: str,
    *,
    provider: str,
    name: str = "",
    vision: bool = False,
    tools: bool = True,
    desc: str = "",
) -> dict[str, Any]:
    mid = (model_id or "").strip()
    if not mid or len(mid) > 200 or any(c in mid for c in "\r\n\x00"):
        raise ValueError("invalid model id")
    pid = (provider or "").strip().lower()
    all_providers = get_all_providers()
    if pid not in all_providers:
        raise ValueError(f"unknown provider: {provider}")

    def _mutate(cfg: dict[str, Any]) -> None:
        cfg["removed_builtin_models"] = [m for m in cfg["removed_builtin_models"] if m != mid]
        cfg["bot_roster"][mid] = {
            "name": (name or mid.split("/")[-1]).strip()[:80] or mid,
            "desc": (desc or f"Added via {all_providers[pid]['name']}").strip()[:140],
            "provider": pid,
            "vision": bool(vision),
            "tools": bool(tools),
        }

    return update_ai_config(_mutate)


def remove_roster_model(model_id: str) -> dict[str, Any]:
    mid = (model_id or "").strip()
    if not mid:
        raise ValueError("model id required")

    builtins = get_builtin_catalog_models()

    def _mutate(cfg: dict[str, Any]) -> None:
        if mid in cfg["bot_roster"]:
            cfg["bot_roster"].pop(mid, None)
        if mid in builtins and mid not in cfg["removed_builtin_models"]:
            cfg["removed_builtin_models"].append(mid)
        cfg["server_fallbacks"] = [m for m in cfg["server_fallbacks"] if m != mid]
        cfg["dm_fallbacks"] = [m for m in cfg["dm_fallbacks"] if m != mid]
        cfg["vision_models"] = [m for m in cfg["vision_models"] if m != mid]

    return update_ai_config(_mutate)


def build_safe_config_snapshot(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return UI-safe AI config snapshot (no raw API keys)."""
    c = cfg or load_ai_config()
    eff_models = get_effective_models(c)
    roster_list = [
        {
            "id": mid,
            "name": info.get("name", mid),
            "provider": info.get("provider", "nvidia"),
            "vision": bool(info.get("vision", False)),
            "tools": bool(info.get("tools", True)),
            "desc": info.get("desc", ""),
            "source": info.get("source", "builtin"),
        }
        for mid, info in eff_models.items()
    ]
    return {
        "primary_model": c["primary_model"],
        "dm_primary_model": c["dm_primary_model"],
        "server_fallbacks": list(c["server_fallbacks"]),
        "dm_fallbacks": list(c["dm_fallbacks"]),
        "vision_models": list(c["vision_models"]),
        "server": dict(c["server"]),
        "dm": dict(c["dm"]),
        "tools_enabled": dict(c["tools_enabled"]),
        "history_token_budget": c["history_token_budget"],
        "roster": roster_list,
    }
