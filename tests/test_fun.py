"""Tests for cogs/fun.py — uwulock state, transform, and command flows."""
import json
import random
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import cogs.fun as fun
from cogs.fun import (
    FunCog,
    _is_locked,
    _uwufy,
    _SENTINEL,
    _server_locks,
    _channel_locks,
    _lock_scopes,
    _webhooks,
    _find_reusable_webhook,
)


@pytest.fixture(autouse=True)
def clean_state():
    """uwulock state is module-global — reset around every test."""
    for s in (_server_locks, _channel_locks, _webhooks):
        s.clear()
    _lock_scopes.clear()
    yield
    for s in (_server_locks, _channel_locks, _webhooks):
        s.clear()
    _lock_scopes.clear()


@pytest.fixture
def cog():
    return FunCog(MagicMock())


# ── _uwufy transform ────────────────────────────────────────────────
def test_uwufy_word_swaps_and_rl():
    random.seed(1)
    out = _uwufy("hello there")
    assert "hewwo" in out.lower()


def test_uwufy_preserves_links_and_mentions():
    random.seed(1)
    url = "https://example.com/very/long/path"
    out = _uwufy(f"check {url} rn")
    assert url in out, f"link mangled: {out}"
    mention = "<@123456789012345678>"
    out = _uwufy(f"hey {mention} hi")
    assert mention in out, f"mention mangled: {out}"


def test_uwufy_preserves_literal_sentinel_chars():
    random.seed(1)
    text = f"hello {_SENTINEL} world"
    out = _uwufy(text)
    assert _SENTINEL in out, f"literal sentinel char was stripped: {out!r}"


def test_uwufy_empty_passthrough():
    assert _uwufy("") == ""


def test_uwufy_uppercase_word_keeps_case():
    random.seed(1)
    out = _uwufy("HELLO")
    assert "Hewwo" in out


# ── _is_locked scope logic ──────────────────────────────────────────
def test_is_locked_server_wide():
    _server_locks.add(1)
    assert _is_locked(1, 2, 3)
    assert not _is_locked(2, 2, 3)


def test_is_locked_channel_wide():
    _channel_locks.add(3)
    assert _is_locked(1, 2, 3)
    assert not _is_locked(1, 2, 4)


def test_is_locked_user_scopes():
    _lock_scopes[(1, 2)] = {"all": False, "channels": {3}}
    assert _is_locked(1, 2, 3)
    assert not _is_locked(1, 2, 4)
    _lock_scopes[(1, 2)] = {"all": True, "channels": set()}
    assert _is_locked(1, 2, 999)
    assert not _is_locked(9, 2, 3)  # other guild


# ── uwulock command: reset leak fix ─────────────────────────────────
def _make_ctx(guild_id=4242, author_id=555, guild_channels=None, bot_channels=None):
    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.guild.id = guild_id
    ctx.guild.owner_id = author_id
    ctx.guild.get_channel = lambda cid: (guild_channels or {}).get(cid)
    ctx.author = SimpleNamespace(id=author_id, display_name="Boss", bot=False)
    ctx.send = AsyncMock()
    ctx.message = MagicMock()
    ctx.message.add_reaction = AsyncMock()
    return ctx


@pytest.mark.asyncio
async def test_uwulock_reset_clears_deleted_channel_locks(cog, monkeypatch):
    monkeypatch.setattr(fun, "is_owner_or_creator", lambda ctx: True)
    monkeypatch.setattr(fun, "load_json", lambda path: {})

    live = SimpleNamespace(guild=SimpleNamespace(id=4242))
    other = SimpleNamespace(guild=SimpleNamespace(id=9999))
    cog.bot.get_channel = lambda cid: {111: live, 333: other}.get(cid)
    monkeypatch.setattr(
        type(cog.bot), "get_channel",
        lambda self, cid: {111: live, 333: other}.get(cid), raising=False,
    )
    # command uses self.bot.get_channel — patch the instance directly
    cog.bot.get_channel = lambda cid: {111: live, 333: other}.get(cid)

    _server_locks.add(4242)
    _channel_locks.update({111, 222, 333})  # 111 live here, 222 deleted, 333 other guild
    _lock_scopes[(4242, 777)] = {"all": True, "channels": set()}
    _lock_scopes[(9999, 888)] = {"all": True, "channels": set()}

    ctx = _make_ctx(guild_channels={111: live})
    await cog.uwulock.callback(cog, ctx, "reset")

    assert 4242 not in _server_locks
    # 111 (this guild) and 222 (deleted, resolves nowhere) must be cleared;
    # 333 (another guild's channel) must survive
    assert 111 not in _channel_locks
    assert 222 not in _channel_locks, "deleted-channel lock leaked"
    assert 333 in _channel_locks
    assert (4242, 777) not in _lock_scopes
    assert (9999, 888) in _lock_scopes


@pytest.mark.asyncio
async def test_uwulock_all_toggle_owner_gated_and_persists(cog, monkeypatch):
    monkeypatch.setattr(fun, "is_owner_or_creator", lambda ctx: True)
    monkeypatch.setattr(fun, "load_json", lambda path: {})
    saved = []
    monkeypatch.setattr(fun, "save_json", lambda path, data: saved.append(data))

    # owner toggles on
    ctx = _make_ctx()
    await cog.uwulock.callback(cog, ctx, "all")
    assert 4242 in _server_locks
    assert saved and 4242 in saved[-1]["servers"]

    # toggle off
    await cog.uwulock.callback(cog, ctx, "all")
    assert 4242 not in _server_locks

    # non-owner rejected
    ctx2 = _make_ctx(author_id=666)
    ctx2.guild.owner_id = 555
    await cog.uwulock.callback(cog, ctx2, "all")
    assert 4242 not in _server_locks
    ctx2.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_uwulock_member_toggle_roundtrip(cog, monkeypatch):
    monkeypatch.setattr(fun, "is_owner_or_creator", lambda ctx: True)
    monkeypatch.setattr(fun, "load_json", lambda path: {})

    class FakeConverter:
        async def convert(self, ctx, arg):
            if arg == "victim":
                return SimpleNamespace(id=777, bot=False, display_name="victim")
            raise Exception("not found")

    monkeypatch.setattr(fun.commands, "MemberConverter", FakeConverter)

    ctx = _make_ctx()
    await cog.uwulock.callback(cog, ctx, "victim")
    assert _lock_scopes[(4242, 777)]["all"] is True

    # toggle off — scope drops entirely
    await cog.uwulock.callback(cog, ctx, "victim")
    assert (4242, 777) not in _lock_scopes


@pytest.mark.asyncio
async def test_uwulock_state_roundtrip(cog, monkeypatch, tmp_path):
    state_file = tmp_path / "uwulocked.json"
    monkeypatch.setattr(fun, "UWULOCKED_FILE", str(state_file))
    monkeypatch.setattr(
        fun, "save_json", lambda path, data: json.dump(data, open(path, "w"))
    )
    monkeypatch.setattr(
        fun, "load_json", lambda path: json.load(open(path))
    )

    _server_locks.add(4242)
    _channel_locks.add(111)
    _lock_scopes[(4242, 777)] = {"all": True, "channels": {555}}
    await fun._save_state()

    _server_locks.clear()
    _channel_locks.clear()
    _lock_scopes.clear()
    fun._load_state(cog.bot)

    assert _server_locks == {4242}
    assert _channel_locks == {111}
    assert _lock_scopes[(4242, 777)] == {"all": True, "channels": {555}}


def test_load_state_drops_legacy_entries_without_guild_context(cog, monkeypatch, tmp_path):
    """Legacy flat-format entries map to gid=0 and can never match a real
    (guild_id, user_id) lookup — they must be dropped, not resurrected."""
    monkeypatch.setattr(
        fun, "load_json", lambda path: {"777": {"all": True, "channels": []}}
    )
    fun._load_state(cog.bot)
    assert _lock_scopes == {}


# ── webhook helpers ─────────────────────────────────────────────────
def test_find_reusable_webhook_prefers_bot_owned():
    bot_wh = SimpleNamespace(user=SimpleNamespace(id=42))
    other_wh = SimpleNamespace(user=SimpleNamespace(id=99))
    anon_wh = SimpleNamespace(user=None)
    channel = SimpleNamespace(guild=SimpleNamespace(me=SimpleNamespace(id=42)))
    assert _find_reusable_webhook(channel, [other_wh, anon_wh, bot_wh]) is bot_wh
    assert _find_reusable_webhook(channel, [other_wh]) is None
