# tests/test_dashboard_models.py
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from fastapi.testclient import TestClient

import ai_runtime
from dashboard import auth, config, models_lab
from dashboard.app import create_app

CREATOR = 123456789
CO_ADMIN = 987654321  # Patched into DASHBOARD_ADMIN_IDS in co-admin tests


@pytest.fixture(autouse=True)
def _isolated_ai_config(tmp_path, monkeypatch):
    cfg_file = str(tmp_path / "ai_config.json")
    monkeypatch.setattr(ai_runtime, "AI_CONFIG_FILE", cfg_file)
    try:
        import cogs.ai as ai_cog

        monkeypatch.setattr(ai_cog, "AI_CONFIG_FILE", cfg_file)
    except Exception:
        pass
    ai_runtime.invalidate_ai_config()
    models_lab.invalidate_catalog_cache()
    yield
    ai_runtime.invalidate_ai_config()
    models_lab.invalidate_catalog_cache()


def _bot():
    b = MagicMock()
    b.guilds = []
    b.extensions = {}
    b.walk_commands = MagicMock(return_value=[])
    return b


def _client():
    c = TestClient(create_app(bot=_bot()), follow_redirects=False)
    c.cookies.set(config.SESSION_COOKIE, auth.session_value(CREATOR))
    return c


class _FakeResp:
    def __init__(self, status: int, body: object):
        self.status = status
        self._text = body if isinstance(body, str) else json.dumps(body)

    async def text(self) -> str:
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _FakeSession:
    def __init__(self, *, get_fn=None, post_fn=None):
        self._get_fn = get_fn
        self._post_fn = post_fn

    def get(self, url, **kwargs):
        return self._get_fn(url, **kwargs)

    def post(self, url, **kwargs):
        return self._post_fn(url, **kwargs)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


def test_models_routes_require_auth():
    anon = TestClient(create_app(bot=_bot()), follow_redirects=False)
    assert anon.get("/models").status_code == 303
    assert anon.get("/api/models?provider=nvidia").status_code == 303
    assert anon.post("/api/models/test", json={"provider": "nvidia"}).status_code == 303


def test_models_page_renders_providers(monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY_1", "nvapi-secret-test-key-123456")
    monkeypatch.delenv("TOGETHER_API_KEY", raising=False)
    r = _client().get("/models")
    assert r.status_code == 200
    assert "AI Studio & Model Lab" in r.text
    assert "NVIDIA NIM" in r.text
    assert "OpenRouter" in r.text
    assert "nvapi-secret-test-key-123456" not in r.text


def test_api_models_rejects_unknown_provider():
    r = _client().get("/api/models?provider=bogus")
    assert r.status_code == 400


def test_api_models_fetches_dict_and_list_schemas(monkeypatch):
    models_lab._CATALOG_CACHE.clear()
    monkeypatch.setenv("TOGETHER_API_KEY", "tgp_secret_test_value_9999")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-secret-value-8888")

    def fake_get(url, **kwargs):
        if "together.xyz" in url:
            return _FakeResp(
                200,
                [
                    {
                        "id": "moonshotai/Kimi-K3.1-Pro",
                        "display_name": "Kimi K3.1 Pro",
                        "type": "chat",
                        "running": True,
                        "organization": "Moonshot",
                        "context_length": 131072,
                        "pricing": {"input": 0, "output": 0},
                    }
                ],
            )
        return _FakeResp(
            200,
            {
                "data": [
                    {
                        "id": "vendor/model-vl:free",
                        "name": "Vendor VL Free",
                        "context_length": 65536,
                        "architecture": {"input_modalities": ["text", "image"]},
                        "supported_parameters": ["tools", "temperature"],
                        "pricing": {"prompt": "0", "completion": "0"},
                    }
                ]
            },
        )

    monkeypatch.setattr(
        models_lab.aiohttp,
        "ClientSession",
        lambda **kw: _FakeSession(get_fn=fake_get),
    )

    c = _client()
    r_tog = c.get("/api/models?provider=together&refresh=1")
    assert r_tog.status_code == 200
    tog_data = r_tog.json()
    assert tog_data["ok"] is True
    assert tog_data["count"] == 1
    assert tog_data["models"][0]["id"] == "moonshotai/Kimi-K3.1-Pro"
    assert tog_data["models"][0]["free"] is True
    assert tog_data["models"][0]["running"] is True

    r_or = c.get("/api/models?provider=openrouter&refresh=1")
    assert r_or.status_code == 200
    or_data = r_or.json()
    assert or_data["models"][0]["vision"] is True
    assert or_data["models"][0]["tools"] is True
    assert or_data["models"][0]["free"] is True


def test_api_models_test_csrf_and_execution(monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY_1", "nvapi-live-test-key-abcdef123")
    captured = {}

    def fake_post(url, json=None, headers=None, **kwargs):
        captured["url"] = url
        captured["body"] = json
        captured["auth"] = headers.get("Authorization")
        return _FakeResp(
            200,
            {
                "model": json["model"],
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": "<think>checking</think>yo all good",
                            "tool_calls": [
                                {"function": {"name": "ping_check", "arguments": '{"note":"alive"}'}}
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
            },
        )

    monkeypatch.setattr(
        models_lab.aiohttp,
        "ClientSession",
        lambda **kw: _FakeSession(post_fn=fake_post),
    )

    c = _client()
    bad_csrf = c.post(
        "/api/models/test",
        json={"csrf": "bad", "provider": "nvidia", "model": "stepfun-ai/step-5-preview", "prompt": "hi"},
    )
    assert bad_csrf.status_code == 403

    ok_resp = c.post(
        "/api/models/test",
        json={
            "csrf": auth.csrf_token(CREATOR),
            "provider": "nvidia",
            "model": "stepfun-ai/step-5-preview",
            "prompt": "hi",
            "test_tools": True,
            "max_tokens": 128,
        },
    )
    assert ok_resp.status_code == 200
    data = ok_resp.json()
    assert data["ok"] is True
    assert data["content"] == "yo all good"
    assert data["reasoning"] == "checking"
    assert data["tool_calls"] == [{"name": "ping_check", "arguments": '{"note":"alive"}'}]
    assert data["key_slot"] == "NVIDIA_API_KEY_1"
    assert captured["body"]["tools"][0]["function"]["name"] == "ping_check"


@pytest.mark.asyncio
async def test_model_error_redacts_api_keys(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_supersecretkey123456789")

    def fake_post(url, **kwargs):
        return _FakeResp(401, {"error": {"message": "Invalid token gsk_supersecretkey123456789 passed"}})

    monkeypatch.setattr(
        models_lab.aiohttp,
        "ClientSession",
        lambda **kw: _FakeSession(post_fn=fake_post),
    )

    res = await models_lab.test_provider_model("groq", "qwen/qwen3.8-27b", "hi")
    assert res["ok"] is False
    assert res["status"] == 401
    assert "gsk_supersecretkey123456789" not in res["error"]
    assert "[redacted]" in res["error"]


def test_creator_lockdown_for_provider_and_config_mutations(monkeypatch):
    monkeypatch.setattr(config, "DASHBOARD_ADMIN_IDS", {CO_ADMIN})
    co = TestClient(create_app(bot=_bot()), follow_redirects=False)
    co.cookies.set(config.SESSION_COOKIE, auth.session_value(CO_ADMIN))
    co_csrf = auth.csrf_token(CO_ADMIN)

    assert co.post("/api/models/providers", json={"csrf": co_csrf, "action": "add_key", "provider": "nvidia", "api_key": "nvapi-123456789"}).status_code == 403
    assert co.post("/api/models/roster", json={"csrf": co_csrf, "action": "upsert", "provider": "nvidia", "model_id": "x"}).status_code == 403
    assert co.post("/api/models/config", json={"csrf": co_csrf, "server": {"temperature": 0.4}}).status_code == 403


def test_add_builtin_key_and_custom_provider_ssrf_and_roster_routing(monkeypatch):
    monkeypatch.setattr(ai_runtime, "is_safe_url", AsyncMock(return_value=True))
    c = _client()
    csrf = auth.csrf_token(CREATOR)

    # Reject non-HTTPS / SSRF custom URL
    bad_http = c.post(
        "/api/models/providers",
        json={
            "csrf": csrf,
            "action": "upsert_custom",
            "provider_id": "local",
            "name": "Local",
            "base_url": "http://127.0.0.1:8000/v1",
            "api_key": "sk-local-12345678",
        },
    )
    assert bad_http.status_code == 400

    monkeypatch.setattr(ai_runtime, "is_safe_url", AsyncMock(return_value=False))
    bad_ssrf = c.post(
        "/api/models/providers",
        json={
            "csrf": csrf,
            "action": "upsert_custom",
            "provider_id": "internal",
            "name": "Internal",
            "base_url": "https://127.0.0.1/v1",
            "api_key": "sk-int-12345678",
        },
    )
    assert bad_ssrf.status_code == 400

    # Valid custom HTTPS API
    monkeypatch.setattr(ai_runtime, "is_safe_url", AsyncMock(return_value=True))
    ok_custom = c.post(
        "/api/models/providers",
        json={
            "csrf": csrf,
            "action": "upsert_custom",
            "provider_id": "mistral",
            "name": "Mistral",
            "base_url": "https://api.mistral.ai/v1/",
            "api_key": "mst-super-secret-value-9999",
            "note": "fast mistral",
        },
    )
    assert ok_custom.status_code == 200
    body = ok_custom.json()
    assert "mst-super-secret-value-9999" not in ok_custom.text
    mistral_summary = next(p for p in body["providers"] if p["id"] == "mistral")
    assert mistral_summary["configured"] is True
    assert mistral_summary["base_url"] == "https://api.mistral.ai/v1"
    assert mistral_summary["key_slots"][0]["preview"].startswith("mst-s")

    # Add built-in OpenRouter key + delete it
    add_or = c.post(
        "/api/models/providers",
        json={
            "csrf": csrf,
            "action": "add_key",
            "provider": "openrouter",
            "api_key": "sk-or-secret-dashboard-5555",
        },
    )
    assert add_or.status_code == 200
    assert "sk-or-secret-dashboard-5555" not in add_or.text

    # Add custom model to roster & assign independently to Server vs DM
    r1 = c.post(
        "/api/models/roster",
        json={
            "csrf": csrf,
            "action": "upsert",
            "provider": "mistral",
            "model_id": "mistral-large-latest",
            "name": "Mistral Large",
            "vision": True,
            "tools": True,
            "assign": "server_primary",
        },
    )
    assert r1.status_code == 200
    assert r1.json()["config"]["primary_model"] == "mistral-large-latest"
    assert r1.json()["config"]["dm_primary_model"] != "mistral-large-latest"


@pytest.mark.asyncio
async def test_ai_cog_hot_reloads_divided_server_dm_config(monkeypatch):
    monkeypatch.setattr(ai_runtime, "is_safe_url", AsyncMock(return_value=True))
    from cogs.ai import AICog

    bot = MagicMock()
    bot.cogs = {}
    ai = AICog(bot)
    bot.get_cog = MagicMock(side_effect=lambda name: ai if name == "AI" else None)

    c = TestClient(create_app(bot=bot), follow_redirects=False)
    c.cookies.set(config.SESSION_COOKIE, auth.session_value(CREATOR))
    csrf = auth.csrf_token(CREATOR)

    # Configure custom provider + custom model + divided Server & DM prompts/params
    assert (
        c.post(
            "/api/models/providers",
            json={
                "csrf": csrf,
                "action": "upsert_custom",
                "provider_id": "customx",
                "name": "CustomX",
                "base_url": "https://api.example.com/v1",
                "api_key": "cx-key-secret-123456",
            },
        ).status_code
        == 200
    )
    assert (
        c.post(
            "/api/models/roster",
            json={
                "csrf": csrf,
                "action": "upsert",
                "provider": "customx",
                "model_id": "cx-server-1",
                "vision": False,
                "tools": True,
                "assign": "server_primary",
            },
        ).status_code
        == 200
    )
    assert (
        c.post(
            "/api/models/roster",
            json={
                "csrf": csrf,
                "action": "upsert",
                "provider": "customx",
                "model_id": "cx-dm-1",
                "vision": True,
                "tools": True,
                "assign": "dm_primary",
            },
        ).status_code
        == 200
    )
    assert (
        c.post(
            "/api/models/config",
            json={
                "csrf": csrf,
                "server": {
                    "temperature": 0.42,
                    "max_tokens": 210,
                    "extra_instructions": "SERVER_EXTRA_TAG",
                },
                "dm": {
                    "temperature": 1.15,
                    "max_tokens": 480,
                    "extra_instructions": "DM_EXTRA_TAG",
                },
                "tools_enabled": {"weather": False, "web_search": True},
            },
        ).status_code
        == 200
    )

    assert ai.primary_model == "cx-server-1"
    assert ai.dm_primary_model == "cx-dm-1"

    fake_msg = MagicMock(spec=discord.Message)
    fake_msg.author = MagicMock(id=999, name="tester", display_name="tester")

    srv_prompt = ai._guild_system_prompt("mui", 123456789, fake_msg, "none")
    dm_prompt = ai._dm_system_prompt("mui", 123456789, fake_msg, "none")
    assert "SERVER_EXTRA_TAG" in srv_prompt and "DM_EXTRA_TAG" not in srv_prompt
    assert "DM_EXTRA_TAG" in dm_prompt and "SERVER_EXTRA_TAG" not in dm_prompt

    # Tools filter respects weather=False
    active_tools = ai._active_tools(
        [
            {"function": {"name": "weather"}},
            {"function": {"name": "web_search"}},
        ]
    )
    assert [t["function"]["name"] for t in active_tools] == ["web_search"]

    # primary_complete routes customx model through dynamic client
    fake_client = MagicMock()
    fake_resp = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="hi", tool_calls=[]))])
    fake_client.chat.completions.create = AsyncMock(return_value=fake_resp)
    monkeypatch.setattr(ai, "_get_dynamic_client", MagicMock(return_value=fake_client))
    res = await ai.primary_complete([{"role": "user", "content": "yo"}], model="cx-dm-1", temperature=1.15)
    assert res == fake_resp
    assert fake_client.chat.completions.create.await_args.kwargs["temperature"] == 1.15
