# tests/test_dashboard_security_and_fixes.py
import contextlib
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from dashboard import auth, config, media
from dashboard.app import create_app
from dashboard.security import login_limiter
import utils

CREATOR = 123456789


def _bot(guild_id: int = 555):
    guild = MagicMock()
    guild.id = guild_id
    guild.name = "Lotus Guild"
    guild.member_count = 42
    guild.icon = None
    guild.channels = []
    guild.roles = []
    guild.get_member = MagicMock(return_value=None)
    guild.leave = AsyncMock()

    bot = MagicMock()
    bot.user = MagicMock()
    bot.user.id = 999
    bot.user.name = "neixo"
    bot.user.display_avatar = MagicMock()
    bot.user.display_avatar.url = "https://cdn.discordapp.com/avatars/999/a.png"
    bot.user.banner = None
    bot.fetch_user = AsyncMock(return_value=SimpleNamespace(banner=None))
    bot.guilds = [guild]
    bot.get_guild = lambda gid: guild if gid == guild_id else None
    bot.get_channel = MagicMock(return_value=None)
    bot.get_user = MagicMock(return_value=None)
    bot.cogs = {}
    bot.extensions = {"cogs.music": None}
    bot.walk_commands = MagicMock(return_value=[])
    bot.get_command = MagicMock(return_value=None)
    bot.latency = 0.04
    bot.voice_clients = []
    bot.start_time = None
    bot._uptime_start = 0.0
    return bot


def _authed_client(bot=None):
    c = TestClient(create_app(bot or _bot()), follow_redirects=False)
    c.cookies.set(config.SESSION_COOKIE, auth.session_value(CREATOR))
    return c


def test_warns_dict_schema_and_moderation_csrf(tmp_path, monkeypatch):
    wfile = tmp_path / "warns.json"
    cfile = tmp_path / "confessions.json"
    utils.save_json(
        str(wfile),
        {
            "555": {
                "777": {
                    "warns": [
                        {"reason": "spam", "by": "mod1", "at": "2026-11-01T10:00:00Z"},
                        {"reason": "ads", "by": "mod1", "at": "2026-11-02T10:00:00Z"},
                        {"reason": "flood", "by": "mod1", "at": "2026-11-03T10:00:00Z"},
                    ],
                    "last_timeout_iso": "2026-11-03T10:00:00Z",
                }
            }
        },
    )
    utils.save_json(
        str(cfile),
        {
            "555:1": {
                "id": 1,
                "guild_id": "555",
                "user_id": "999888777",
                "text": "confession text",
                "timestamp": "2026-11-03T12:00:00Z",
                "replies": [],
            }
        },
    )
    monkeypatch.setattr("dashboard.app.WARNS_FILE", str(wfile))
    monkeypatch.setattr("dashboard.app.CONFESSIONS_FILE", str(cfile))

    c = _authed_client()
    mod_resp = c.get("/moderation")
    assert mod_resp.status_code == 200
    assert "spam" in mod_resp.text
    assert "2026-11-01" in mod_resp.text
    expected_csrf = auth.csrf_token(CREATOR)
    assert f'value="{expected_csrf}"' in mod_resp.text

    gd_resp = c.get("/guilds/555")
    assert gd_resp.status_code == 200
    assert "spam" in gd_resp.text
    assert "2026-11-01" in gd_resp.text

    del_resp = c.post(
        "/moderation/warns/delete",
        data={"guild_id": "555", "user_id": "777", "idx": "0", "csrf": expected_csrf},
    )
    assert del_resp.status_code == 303
    updated = utils.load_json(str(wfile))
    user_entry = updated["555"]["777"]
    assert isinstance(user_entry, dict)
    assert [w["reason"] for w in user_entry["warns"]] == ["ads", "flood"]
    assert "last_timeout_iso" not in user_entry


def test_guild_leave_error_logs_without_nameerror():
    b = _bot(555)
    b.guilds[0].leave = AsyncMock(side_effect=RuntimeError("missing perms"))
    c = _authed_client(b)
    r = c.post("/guilds/555/leave", data={"csrf": auth.csrf_token(CREATOR)})
    assert r.status_code == 303
    assert "/guilds/555?msg=FAIL" in r.headers["location"]


def test_data_xp_non_numeric_resilience_and_level_preservation():
    with utils._db() as conn:
        conn.execute("DELETE FROM user_xp")
        conn.execute(
            "INSERT INTO user_xp (user_id, guild_id, xp, level) VALUES (?, ?, ?, ?)",
            ("not_numeric_uid", "555", 50, 2),
        )
        conn.execute(
            "INSERT INTO user_xp (user_id, guild_id, xp, level) VALUES (?, ?, ?, ?)",
            ("42", "555", 100, 7),
        )

    c = _authed_client()
    r = c.get("/data")
    assert r.status_code == 200
    assert "not_numeric_uid" in r.text
    assert "555" in r.text
    assert "lv 7" in r.text

    bad_uid = c.post(
        "/data/xp",
        data={"user_id": "abc", "guild_id": "555", "xp": "200", "csrf": auth.csrf_token(CREATOR)},
    )
    assert bad_uid.status_code == 400

    bad_gid = c.post(
        "/data/xp",
        data={"user_id": "42", "guild_id": "bad_guild", "xp": "200", "csrf": auth.csrf_token(CREATOR)},
    )
    assert bad_gid.status_code == 400

    edit_resp = c.post(
        "/data/xp",
        data={"user_id": "42", "guild_id": "555", "xp": "250", "csrf": auth.csrf_token(CREATOR)},
    )
    assert edit_resp.status_code == 303

    with utils._db() as conn:
        row = conn.execute(
            "SELECT xp, level FROM user_xp WHERE user_id = ? AND guild_id = ?",
            ("42", "555"),
        ).fetchone()
    assert row == (250, 7)


def test_login_go_param_does_not_bypass_rate_limit():
    login_limiter._hits.clear()
    try:
        c = TestClient(create_app(_bot()), follow_redirects=False)
        for _ in range(login_limiter.max):
            r = c.get("/login?go=1")
            assert r.status_code != 429
        blocked = c.get("/login?go=1")
        assert blocked.status_code == 429
    finally:
        login_limiter._hits.clear()


def test_client_ip_trusted_proxy_handling():
    untrusted = SimpleNamespace(
        client=SimpleNamespace(host="198.51.100.5"),
        headers={"x-forwarded-for": "203.0.113.9"},
    )
    assert auth.client_ip(untrusted) == "198.51.100.5"

    loopback = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={"x-forwarded-for": "1.2.3.4, 203.0.113.9"},
    )
    assert auth.client_ip(loopback) == "203.0.113.9"

    loopback_chain = SimpleNamespace(
        client=SimpleNamespace(host="::1"),
        headers={"x-forwarded-for": "203.0.113.9, 127.0.0.1"},
    )
    assert auth.client_ip(loopback_chain) == "203.0.113.9"


async def test_media_resolve_tenor_and_fetch_image_ssrf(monkeypatch):
    assert await media.resolve_tenor_media("https://eviltenor.com/view/lotus-1") is None
    assert await media.resolve_tenor_media("https://user:pass@tenor.com/view/lotus-1") is None

    monkeypatch.setattr(media, "is_safe_url", AsyncMock(return_value=True))
    monkeypatch.setattr(
        media,
        "safe_fetch_bytes",
        AsyncMock(side_effect=ValueError("Blocked URL")),
    )
    assert await media.resolve_tenor_media("https://tenor.com/view/lotus-1") is None

    html = b'<meta content="https://media1.tenor.com/m/abc/lotus.gif?itemid=1">'
    monkeypatch.setattr(media, "safe_fetch_bytes", AsyncMock(return_value=html))
    resolved = await media.resolve_tenor_media("https://tenor.com/view/lotus-1")
    assert resolved == "https://media1.tenor.com/m/abc/lotus.gif?itemid=1"

    monkeypatch.setattr(
        media,
        "fetch_safe_url",
        AsyncMock(return_value=(b"<html>not png</html>", "image/png")),
    )
    assert await media.fetch_image("https://cdn.example.com/a.png") is None

    png_bytes = b"\x89PNG\r\n\x1a\npayload"
    monkeypatch.setattr(
        media,
        "fetch_safe_url",
        AsyncMock(return_value=(png_bytes, "image/png")),
    )
    assert await media.fetch_image("https://cdn.example.com/a.png") == png_bytes


def test_runner_disables_uvicorn_signals_and_sets_graceful_timeout(monkeypatch):
    import asyncio
    from dashboard import runner

    monkeypatch.setattr(config, "DASHBOARD_ENABLED", True)
    captured = {}

    class FakeServer:
        def __init__(self, cfg):
            captured["cfg"] = cfg
            captured["server"] = self
            self.should_exit = False
            self.started = False

        def capture_signals(self):
            raise AssertionError("original capture_signals must be replaced")

        def install_signal_handlers(self):
            raise AssertionError("original install_signal_handlers must be replaced")

        async def serve(self):
            await asyncio.sleep(3600)

    with patch("dashboard.runner.uvicorn") as m:
        m.Server = FakeServer
        m.Config = lambda *a, **kw: SimpleNamespace(**kw)

        async def run():
            task = runner.start_dashboard(_bot())
            assert task is not None
            await asyncio.sleep(0)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        asyncio.run(run())

    assert captured["cfg"].timeout_graceful_shutdown == 3
    assert captured["server"].capture_signals is contextlib.nullcontext
    assert captured["server"].install_signal_handlers() is None


def test_config_restart_cmd_default_and_runtime_env(monkeypatch):
    monkeypatch.delenv("DASHBOARD_RESTART_CMD", raising=False)
    assert config.get_restart_cmd() == "sudo -n systemctl restart neixo"
    monkeypatch.setenv("DASHBOARD_RESTART_CMD", "pm2 reload neixo")
    assert config.get_restart_cmd() == "pm2 reload neixo"


def test_csp_no_inline_handlers_or_styles_and_safe_app_js(monkeypatch):
    c = _authed_client()
    for path in ("/", "/guilds", "/guilds/555", "/moderation", "/data", "/admin", "/models", "/audit"):
        resp = c.get(path)
        assert resp.status_code == 200, path
        csp = resp.headers["content-security-policy"]
        assert "style-src 'self' https://fonts.googleapis.com" in csp
        assert "font-src 'self' https://fonts.gstatic.com" in csp
        assert "img-src 'self' https:" in csp
        assert "'unsafe-inline'" not in csp
        assert not re.search(r'\sstyle\s*=', resp.text, re.I), f"inline style in {path}"
        assert not re.search(r'\son[a-z]+\s*=', resp.text, re.I), f"inline handler in {path}"

    assert 'data-confirm=' in c.get("/guilds/555").text
    assert 'data-confirm=' in c.get("/admin").text

    monkeypatch.setattr(config, "DISCORD_CLIENT_ID", "")
    login_resp = TestClient(create_app(_bot())).get("/login")
    assert login_resp.status_code == 200
    assert not re.search(r'\sstyle\s*=', login_resp.text, re.I)
    assert not re.search(r'\son[a-z]+\s*=', login_resp.text, re.I)

    app_js = Path(__file__).resolve().parent.parent / "dashboard" / "static" / "app.js"
    js_text = app_js.read_text(encoding="utf-8")
    assert not re.search(r"\binnerHTML\s*=", js_text)
    assert not re.search(r"\bouterHTML\s*=", js_text)
    assert "textContent" in js_text
