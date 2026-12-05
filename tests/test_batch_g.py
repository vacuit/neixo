from __future__ import annotations

import unittest.mock as mock
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
import wavelink

from cogs.music import MusicConfirmView
from cogs.music_views import (
    GenreView,
    LoopView,
    LyricsPaginationView,
    NowPlayingView,
    QueueView,
    SCRetryView,
    SimilarView,
)
from v2ui import OwnedLayoutView, check_limits


def test_now_playing_view_limits_and_buttons():
    cog = MagicMock()
    player = MagicMock()
    player.guild = MagicMock(id=123)
    player.channel = MagicMock(id=456)
    player.current = SimpleNamespace(title="Test Song", author="Test Artist", uri="https://example.com/song")
    player.queue = MagicMock()
    player.queue.mode = wavelink.QueueMode.normal
    player.paused = False

    view = NowPlayingView(cog, player)
    assert isinstance(view, discord.ui.LayoutView)
    assert hasattr(view, "prev_btn")
    assert hasattr(view, "pause_btn")
    assert hasattr(view, "next_btn")
    assert hasattr(view, "loop_btn")
    assert hasattr(view, "lyrics_btn")

    # verify all buttons are secondary style
    for btn in [view.prev_btn, view.pause_btn, view.next_btn, view.loop_btn, view.lyrics_btn]:
        assert btn.style == discord.ButtonStyle.secondary

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)


def test_sc_retry_view_limits():
    cog = MagicMock()
    ctx = MagicMock()
    ctx.author.id = 123
    ctx.guild.id = 456

    view = SCRetryView(cog, ctx, "test query")
    assert isinstance(view, OwnedLayoutView)
    assert view.author_id == 123
    assert view.retry_btn.style == discord.ButtonStyle.secondary
    assert view.bandcamp_btn.style == discord.ButtonStyle.secondary

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)


def test_loop_view_limits():
    player = MagicMock()
    player.guild = MagicMock(id=123)
    player.queue = MagicMock()
    player.queue.mode = wavelink.QueueMode.loop

    view = LoopView(player, author_id=123)
    assert isinstance(view, OwnedLayoutView)
    assert view.author_id == 123

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)


def test_similar_view_limits():
    player = MagicMock()
    player.guild = MagicMock(id=123)
    tracks = [
        {"identifier": f"id_{i}", "title": f"Song {i}", "url": f"https://example.com/{i}"}
        for i in range(5)
    ]

    view = SimilarView(tracks, player, author_id=123)
    assert isinstance(view, OwnedLayoutView)
    assert view.author_id == 123

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)


def test_queue_view_limits_and_pagination():
    ctx = MagicMock()
    ctx.author.id = 123
    ctx.guild.id = 456

    player = MagicMock()
    player.current = SimpleNamespace(title="Now Playing Song", uri="https://example.com/np")
    tracks = [
        SimpleNamespace(title=f"Queued Song {i}", uri=f"https://example.com/{i}", length=180000)
        for i in range(25)
    ]
    class DummyQueue(list):
        def __init__(self, items):
            super().__init__(items)
            self.mode = wavelink.QueueMode.normal

    player.queue = DummyQueue(tracks)

    view = QueueView(ctx, player)
    assert isinstance(view, OwnedLayoutView)
    assert view.author_id == 123
    assert view.total_pages == 3
    assert view.prev_button.style == discord.ButtonStyle.secondary
    assert view.next_button.style == discord.ButtonStyle.secondary

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)


def test_lyrics_pagination_view_limits():
    pages = [
        [f"Line {j} of page {i}" for j in range(20)]
        for i in range(4)
    ]
    view = LyricsPaginationView(123, pages, title="Test Song", artist="Test Artist", guild_id=456)
    assert isinstance(view, OwnedLayoutView)
    assert view.author_id == 123
    assert view.prev_button.style == discord.ButtonStyle.secondary
    assert view.next_button.style == discord.ButtonStyle.secondary
    assert view.delete_button.style == discord.ButtonStyle.secondary

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)


def test_genre_view_limits():
    cog = MagicMock()
    ctx = MagicMock()
    ctx.author.id = 123
    ctx.guild.id = 456

    view = GenreView(cog, ctx)
    assert isinstance(view, OwnedLayoutView)
    assert view.author_id == 123

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)


def test_music_confirm_view_limits():
    on_confirm = AsyncMock()
    view = MusicConfirmView(author_id=123, on_confirm=on_confirm, action_text="stopped playback", guild_id=456)
    assert isinstance(view, OwnedLayoutView)
    assert view.author_id == 123
    assert view.confirm_button.style == discord.ButtonStyle.secondary
    assert view.cancel_button.style == discord.ButtonStyle.secondary

    assert view.total_children_count <= 40
    assert view.content_length() <= 4000
    check_limits(view)
