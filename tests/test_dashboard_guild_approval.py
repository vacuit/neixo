# tests/test_dashboard_guild_approval.py
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
import pytest
from fastapi.testclient import TestClient

from dashboard import config
from dashboard.app import create_app
from dashboard.auth import csrf_token, session_value
import utils

CREATOR = 123456789


def _setup_test_db(tmp_path, monkeypatch):
    test_db = str(tmp_path / "test_bot.db")
    monkeypatch.setattr("utils.DB_FILE", test_db)
    utils._local.conn = None
    utils._db_initialized = False
    utils.invalidate_approved_guilds()
    utils._ensure_db()
    return test_db


def test_utils_approved_guilds(tmp_path, monkeypatch):
    monkeypatch.setattr(utils, "DEFAULT_APPROVED_GUILDS", ["777777777777777777"])
    _setup_test_db(tmp_path, monkeypatch)

    # Initial state should contain default pre-approved guild
    assert utils.is_guild_approved("777777777777777777") is True
    assert utils.is_guild_approved(777777777777777777) is True
    assert utils.is_guild_approved("999999999999999999") is False

    # Approve a new guild
    utils.set_guild_approved("999999999999999999", True)
    assert utils.is_guild_approved("999999999999999999") is True

    # Unapprove it
    utils.set_guild_approved("999999999999999999", False)
    assert utils.is_guild_approved("999999999999999999") is False


def _mock_bot(guild_id=555):
    b = MagicMock()
    g = MagicMock()
    g.name = "Test Server"
    g.id = guild_id
    g.member_count = 10
    g.icon.url = "https://cdn.discordapp.com/x.png"
    g.channels = []
    g.roles = []
    g.me.joined_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    g.leave = AsyncMock()
    b.guilds = [g]
    b.get_guild.return_value = g
    return b, g


def test_dashboard_guilds_list_shows_approval(tmp_path, monkeypatch):
    _setup_test_db(tmp_path, monkeypatch)

    b, g = _mock_bot(555)
    c = TestClient(create_app(bot=b))
    c.cookies.set(config.SESSION_COOKIE, session_value(CREATOR))

    # Guild 555 is not pre-approved, so it should be pending
    res = c.get("/guilds")
    assert res.status_code == 200
    assert "pending" in res.text

    # Approve 555
    utils.set_guild_approved(555, True)
    res2 = c.get("/guilds")
    assert res2.status_code == 200
    assert "approved" in res2.text


def test_dashboard_guild_detail_and_leave(tmp_path, monkeypatch):
    _setup_test_db(tmp_path, monkeypatch)

    b, g = _mock_bot(555)
    c = TestClient(create_app(bot=b), follow_redirects=False)
    c.cookies.set(config.SESSION_COOKIE, session_value(CREATOR))

    # Detail page renders Command Access and Danger Zone
    res = c.get("/guilds/555")
    assert res.status_code == 200
    assert "Command Access" in res.text
    assert "Danger Zone" in res.text
    assert "Leave Server" in res.text

    # POST to approve
    tok = csrf_token(CREATOR)
    r_appr = c.post("/guilds/555/approval", data={"csrf": tok, "action": "approve"})
    assert r_appr.status_code == 303
    assert utils.is_guild_approved(555) is True

    # POST to unapprove
    r_unappr = c.post("/guilds/555/approval", data={"csrf": tok, "action": "unapprove"})
    assert r_unappr.status_code == 303
    assert utils.is_guild_approved(555) is False

    # POST to leave server
    r_leave = c.post("/guilds/555/leave", data={"csrf": tok})
    assert r_leave.status_code == 303
    assert "/guilds?msg=Left" in r_leave.headers.get("location", "")
    g.leave.assert_awaited_once()


@pytest.mark.asyncio
async def test_guild_approval_check(tmp_path, monkeypatch):
    monkeypatch.setattr(utils, "DEFAULT_APPROVED_GUILDS", ["777777777777777777"])
    _setup_test_db(tmp_path, monkeypatch)
    import neixo
    bot = neixo.Neixo()

    # DM context allows commands
    ctx_dm = MagicMock()
    ctx_dm.guild = None
    assert await bot._guild_approval_check(ctx_dm) is True

    # Creator allows commands in any server
    ctx_creator = MagicMock()
    ctx_creator.guild.id = 999999
    ctx_creator.author.id = utils.CREATOR_ID
    assert await bot._guild_approval_check(ctx_creator) is True

    # Approved server allows commands
    ctx_appr = MagicMock()
    ctx_appr.guild.id = 777777777777777777
    ctx_appr.author.id = 111111
    assert await bot._guild_approval_check(ctx_appr) is True

    # Unapproved server blocks commands silently
    ctx_unappr = MagicMock()
    ctx_unappr.guild.id = 999999
    ctx_unappr.author.id = 111111
    assert await bot._guild_approval_check(ctx_unappr) is False
