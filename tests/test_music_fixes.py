from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest
import wavelink


def _make_ctx(guild_id: int = 1001, user_id: int = 2002, vc_channel=None, voice_client=None):
    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.guild.id = guild_id
    ctx.guild.voice_client = voice_client
    ctx.guild.me = MagicMock()
    ctx.channel = MagicMock()
    ctx.channel.id = 3003
    ctx.author = MagicMock()
    ctx.author.id = user_id
    ctx.author.display_name = "tester"
    ctx.author.guild_permissions = SimpleNamespace(manage_guild=False, administrator=False, manage_channels=False)
    ctx.author.voice = SimpleNamespace(channel=vc_channel) if vc_channel is not None else None
    ctx.voice_client = voice_client
    ctx.send = AsyncMock(return_value=MagicMock())
    ctx.message = MagicMock()
    ctx.message.add_reaction = AsyncMock()
    ctx.bot = MagicMock()
    ctx.bot.user = MagicMock(id=9999)
    return ctx


# ── Playlists ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_playlists_paginator_views_and_max_limit(monkeypatch):
    import cogs.playlists as pl_mod

    bot = MagicMock()
    cog = pl_mod.Playlists(bot)
    ctx = _make_ctx()

    saved_names = [f"mix{i}" for i in range(25)]
    monkeypatch.setattr(pl_mod, "list_playlists", lambda uid: list(saved_names))
    monkeypatch.setattr(pl_mod, "load_playlist", lambda uid, name: ["Artist - Track 1", "https://example.com/2"])
    save_mock = MagicMock()
    monkeypatch.setattr(pl_mod, "save_playlist", save_mock)

    send_panel_mock = AsyncMock()
    monkeypatch.setattr(pl_mod, "send_panel", send_panel_mock)

    await cog.list.callback(cog, ctx)
    await cog.playlist.callback(cog, ctx, name=None)
    await cog.info.callback(cog, ctx, name="mix0")
    assert send_panel_mock.await_count == 3

    # Enforce 25 playlist limit cleanly with canonical whitespace stripping
    class _DummyQueue(list):
        @property
        def is_empty(self):
            return len(self) == 0

    player = MagicMock()
    player.current = SimpleNamespace(title="Song", author="Artist", uri="")
    player.queue = _DummyQueue()
    ctx.voice_client = player
    bot.get_cog.return_value = MagicMock()

    await cog.save.callback(cog, ctx, name="  mix25  ")
    save_mock.assert_not_called()
    assert any("25" in str(c) for c in ctx.send.call_args_list)

    # Updating an existing playlist ignores whitespace differences
    await cog.save.callback(cog, ctx, name="  mix0  ")
    save_mock.assert_called_once_with(ctx.author.id, "mix0", ["Artist - Song"])


# ── Music: Loop Skip, AutoPlay Race, Queue Guard, Search, SSRF, Bitrate, V2 ──


@pytest.mark.asyncio
async def test_skip_under_loop_mode_does_not_replay_and_clears_loaded():
    from cogs.music import Music

    cog = Music(MagicMock())
    guild_id = 321
    t1 = SimpleNamespace(uri="https://sc/1", identifier="1", title="Track 1", author="A", length=1000)
    t2 = SimpleNamespace(uri="https://sc/2", identifier="2", title="Track 2", author="B", length=1000)

    class _LoopQueue:
        def __init__(self, items):
            self._items = list(items)
            self.mode = wavelink.QueueMode.loop
            self.loaded = t1

        @property
        def is_empty(self):
            return len(self._items) == 0

        def get(self):
            if self.mode == wavelink.QueueMode.loop and self.loaded is not None:
                return self.loaded
            item = self._items.pop(0)
            self.loaded = item
            return item

        def put(self, item):
            self._items.append(item)

    player = MagicMock()
    player.guild = SimpleNamespace(id=guild_id)
    player.channel = None
    player.home = None
    player.autoplay = wavelink.AutoPlayMode.disabled
    player.queue = _LoopQueue([t2])
    player.play = AsyncMock()

    # Skip track t1 (`reason="stopped"`) under QueueMode.loop -> must advance to t2, NOT replay t1
    await cog.on_wavelink_track_end(SimpleNamespace(player=player, track=t1, reason="stopped"))
    player.play.assert_awaited_once_with(t2)
    assert player.queue.loaded is t2

    # Natural end (`reason="finished"`) under QueueMode.loop -> replays t2
    player.play.reset_mock()
    await cog.on_wavelink_track_end(SimpleNamespace(player=player, track=t2, reason="finished"))
    player.play.assert_awaited_once_with(t2)

    # Replacement (`reason="replaced"`) -> ignored completely (no play / no queue advance)
    player.play.reset_mock()
    await cog.on_wavelink_track_end(SimpleNamespace(player=player, track=t2, reason="replaced"))
    player.play.assert_not_awaited()


@pytest.mark.asyncio
async def test_autoplay_keeps_wavelink_native_disabled():
    from cogs.music import Music

    cog = Music(MagicMock())
    vc_chan = MagicMock(id=10, members=[SimpleNamespace(bot=False, id=2002)])
    player = MagicMock()
    player.channel = vc_chan
    player.playing = True
    player.autoplay = wavelink.AutoPlayMode.disabled
    ctx = _make_ctx(guild_id=501, vc_channel=vc_chan, voice_client=player)

    await cog.autoplay.callback(cog, ctx)
    assert cog._autoplay[501] is True
    assert player.autoplay == wavelink.AutoPlayMode.disabled

    await cog.autoplay.callback(cog, ctx)
    assert cog._autoplay[501] is False
    assert player.autoplay == wavelink.AutoPlayMode.disabled


@pytest.mark.asyncio
async def test_queue_subcommands_do_not_crash_when_voice_client_is_none():
    from cogs.music import Music

    cog = Music(MagicMock())
    vc_chan = MagicMock(id=50)
    vc_chan.permissions_for.return_value = SimpleNamespace(view_channel=True, connect=True, speak=True)
    vc_chan.user_limit = 0
    ctx = _make_ctx(guild_id=601, vc_channel=vc_chan, voice_client=None)

    await cog.queue_remove.callback(cog, ctx, 1)
    await cog.queue_shuffle.callback(cog, ctx)
    await cog.queue_move.callback(cog, ctx, 1, 2)
    await cog.queue_skipto.callback(cog, ctx, 1)
    await cog.queue_dedupe.callback(cog, ctx)

    assert ctx.send.await_count == 5


@pytest.mark.asyncio
async def test_search_order_ytm_first_and_no_double_prefix(monkeypatch):
    from cogs.music import Music

    cog = Music(MagicMock())
    calls: list[tuple[str, str | None]] = []

    async def _fake_search(q, *, source=None):
        calls.append((q, source))
        if source == "ytmsearch":
            return [SimpleNamespace(title="YTM Hit")]
        return []

    monkeypatch.setattr(wavelink.Playable, "search", staticmethod(_fake_search))
    res = await cog._search_with_fallback("never gonna give you up")
    assert res and res[0].title == "YTM Hit"
    assert calls == [("never gonna give you up", "ytmsearch")]

    # Prefixed query & URL must pass source=None (no double-prefix) and not fall through to text searches
    calls.clear()
    res2 = await cog._search_with_fallback("scsearch:my track")
    assert res2 == []
    assert calls == [("scsearch:my track", None)]


@pytest.mark.asyncio
async def test_radio_rejects_ssrf_url_before_wavelink(monkeypatch):
    from cogs.music import Music

    cog = Music(MagicMock())
    vc_chan = MagicMock(id=88)
    player = MagicMock()
    player.playing = False
    player.queue = MagicMock()
    cog._check_vc = AsyncMock(return_value=True)
    cog._connect_player = AsyncMock(return_value=player)

    fake_resp = MagicMock()
    fake_resp.status = 200
    fake_resp.json = AsyncMock(return_value=[{"name": "Evil Radio", "url_resolved": "http://127.0.0.1:8000/stream", "lastcheckok": 1}])
    cm = AsyncMock()
    cm.__aenter__.return_value = fake_resp
    session = MagicMock()
    session.get.return_value = cm
    cog._get_session = AsyncMock(return_value=session)

    search_spy = AsyncMock()
    monkeypatch.setattr(wavelink.Playable, "search", search_spy)

    ctx = _make_ctx(guild_id=701, vc_channel=vc_chan, voice_client=player)
    await cog.radio.callback(cog, ctx, name="evil")

    search_spy.assert_not_awaited()
    assert any("blocked for security" in str(c.kwargs.get("embed").description) for c in ctx.send.call_args_list)


@pytest.mark.asyncio
async def test_bitrate_restore_on_connect_fail_and_bot_move():
    from cogs.music import Music

    cog = Music(MagicMock())
    cog._restore_vc_bitrate = MagicMock()
    cog._maximize_vc_bitrate = AsyncMock()

    # Connect failure must NOT call _maximize_vc_bitrate and must restore
    chan = MagicMock(spec=discord.VoiceChannel)
    chan.connect = AsyncMock(side_effect=RuntimeError("boom"))
    ctx = _make_ctx(guild_id=901, vc_channel=chan, voice_client=None)
    res = await cog._connect_player(ctx)
    assert res is None
    cog._maximize_vc_bitrate.assert_not_awaited()
    cog._restore_vc_bitrate.assert_called_once_with(901)

    # Bot moved between channels -> restores old channel bitrate
    cog._restore_vc_bitrate.reset_mock()
    old_c = MagicMock(spec=discord.VoiceChannel, id=1)
    new_c = MagicMock(spec=discord.VoiceChannel, id=2)
    bot_member = MagicMock(id=9999, guild=SimpleNamespace(id=901))
    cog.bot.user = MagicMock(id=9999)
    await cog.on_voice_state_update(bot_member, SimpleNamespace(channel=old_c), SimpleNamespace(channel=new_c))
    cog._restore_vc_bitrate.assert_called_once_with(901)


@pytest.mark.asyncio
async def test_sc_retry_view_sent_without_embed_and_no_banned_emojis(monkeypatch):
    from cogs.music import Music
    from cogs.music_views import NowPlayingView

    cog = Music(MagicMock())
    cog._check_vc = AsyncMock(return_value=True)
    player = MagicMock()
    player.guild = MagicMock(id=911)
    player.channel = MagicMock(id=22)
    player.current = SimpleNamespace(title="Song", author="Artist", uri="")
    player.queue = SimpleNamespace(mode=wavelink.QueueMode.normal)
    cog._connect_player = AsyncMock(return_value=player)
    cog._search_with_fallback = AsyncMock(return_value=[])

    send_panel_mock = AsyncMock()
    monkeypatch.setattr("cogs.music.send_panel", send_panel_mock)

    ctx = _make_ctx(guild_id=911, vc_channel=player.channel, voice_client=player)
    await cog._play_core(ctx, "obscure nonexistent song")

    send_panel_mock.assert_awaited_once()
    sent_view = send_panel_mock.call_args.args[1]
    assert isinstance(sent_view, discord.ui.LayoutView)

    np_view = NowPlayingView(cog, player)
    assert np_view.lyrics_btn.label == "♪"
    assert np_view.lyrics_btn.emoji is None


def test_nodelink_stats_cpu_nodelink_load_compat():
    import wavelink.payloads as wl_payloads
    from nodelink_compat import apply_nodelink_compat

    if getattr(wl_payloads.StatsEventCPU, "__module__", "") == "unittest.mock":
        pytest.skip("requires real wavelink package")

    apply_nodelink_compat()
    payload = wl_payloads.StatsEventPayload(
        {
            "players": 1,
            "playingPlayers": 1,
            "uptime": 5000,
            "memory": {"free": 100, "used": 50, "allocated": 150, "reservable": 500},
            "cpu": {"cores": 2, "systemLoad": 0.04, "nodelinkLoad": 0.015},
            "frameStats": {"sent": 5, "nulled": 0, "deficit": 0},
        }
    )
    assert payload.cpu.cores == 2
    assert payload.cpu.system_load == pytest.approx(0.04)
    assert payload.cpu.lavalink_load == pytest.approx(0.015)


@pytest.mark.asyncio
async def test_nodelink_keep_alive_survives_stats_and_non_guild_event(monkeypatch):
    import aiohttp
    import wavelink.websocket as wl_ws
    from nodelink_compat import apply_nodelink_compat

    if getattr(wl_ws.Websocket, "__module__", "") == "unittest.mock":
        pytest.skip("requires real wavelink package")

    apply_nodelink_compat()

    frames = [
        {
            "op": "stats",
            "players": 1,
            "playingPlayers": 1,
            "uptime": 1000,
            "memory": {"free": 1, "used": 1, "allocated": 1, "reservable": 1},
            "cpu": {"cores": 2, "systemLoad": 0.1, "nodelinkLoad": 0.02},
            "frameStats": {"sent": 5, "nulled": 0, "deficit": 0},
        },
        {"op": "event", "type": "SourceHealthSnapshotEvent", "sources": {}},
        {
            "op": "event",
            "type": "TrackEndEvent",
            "guildId": "123",
            "reason": "stopped",
            "track": {
                "encoded": "abc",
                "info": {
                    "identifier": "1",
                    "isSeekable": True,
                    "author": "A",
                    "length": 1000,
                    "isStream": False,
                    "position": 0,
                    "title": "Song",
                    "uri": "https://example.com",
                    "sourceName": "youtube",
                },
                "pluginInfo": {},
            },
        },
    ]

    class _FakeMsg:
        def __init__(self, msg_type, payload=None):
            self.type = msg_type
            self._payload = payload
            self.data = "{}" if payload is not None else None

        def json(self):
            return self._payload

    class _FakeSocket:
        def __init__(self):
            self._msgs = [_FakeMsg(aiohttp.WSMsgType.TEXT, f) for f in frames] + [
                _FakeMsg(aiohttp.WSMsgType.CLOSED)
            ]

        async def receive(self):
            return self._msgs.pop(0)

    dispatched: list[tuple[str, object]] = []
    node = MagicMock()
    ws = wl_ws.Websocket(node=node)
    ws.socket = _FakeSocket()
    ws.connect = AsyncMock()
    ws.get_player = MagicMock(return_value=None)
    ws.dispatch = MagicMock(side_effect=lambda ev, p: dispatched.append((ev, p)))

    await ws.keep_alive()

    events = [ev for ev, _ in dispatched]
    assert events == ["stats_update", "extra_event", "track_end"]


def test_now_playing_buttons_monochrome_no_twemoji():
    from cogs.music import Music
    from cogs.music_views import NowPlayingView

    cog = Music(MagicMock())
    player = MagicMock()
    player.guild = MagicMock(id=911)
    player.channel = MagicMock(id=22)
    player.current = SimpleNamespace(title="Song", author="Artist", uri="")
    player.queue = SimpleNamespace(mode=wavelink.QueueMode.normal)

    view = NowPlayingView(cog, player)
    buttons = [view.prev_btn, view.pause_btn, view.next_btn, view.loop_btn, view.lyrics_btn]
    assert [b.label for b in buttons] == ["«", "‖", "»", "↻", "♪"]
    assert all(b.emoji is None for b in buttons)

    view._paused = True
    view.rebuild()
    assert view.pause_btn.label == "▷"

    for mode, expected in [
        (wavelink.QueueMode.loop, "↻ 1"),
        (wavelink.QueueMode.loop_all, "↻ ∞"),
        (wavelink.QueueMode.normal, "↻"),
    ]:
        player.queue.mode = mode
        view.rebuild()
        assert view.loop_btn.label == expected

    twemoji_glyphs = set("⏮⏸▶◀⏭🔁🔂")
    for b in buttons:
        assert not (set(b.label or "") & twemoji_glyphs)
