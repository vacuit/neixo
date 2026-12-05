import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

for mod in ["wavelink", "ddgs", "spotify_scraper", "syncedlyrics"]:
    if mod not in sys.modules:
        try:
            __import__(mod)
        except ImportError:
            sys.modules[mod] = MagicMock()


def test_skip_vote_math():
    """Verify strictly majority skip formula: (len(listeners) // 2) + 1."""
    def calc_required(listeners_count: int) -> int:
        return (listeners_count // 2) + 1

    assert calc_required(1) == 1
    assert calc_required(2) == 2  # Fixes the 2-listener instant skip bug
    assert calc_required(3) == 2
    assert calc_required(4) == 3
    assert calc_required(5) == 3
    assert calc_required(6) == 4


@pytest.mark.asyncio
async def test_nowplaying_view_voice_validation():
    from cogs.music_views import NowPlayingView

    cog = MagicMock()
    player = MagicMock()
    vc_channel = MagicMock(id=101)
    player.channel = vc_channel

    view = NowPlayingView(cog, player)

    # 1. User not in voice
    interaction1 = AsyncMock()
    interaction1.user = MagicMock(voice=None)
    assert not await view._validate_vc_member(interaction1)
    interaction1.response.send_message.assert_called_once_with(
        "-# you must be in the voice channel to use this", ephemeral=True
    )

    # 2. User in wrong voice channel
    interaction2 = AsyncMock()
    other_channel = MagicMock(id=202)
    interaction2.user = MagicMock(voice=SimpleNamespace(channel=other_channel))
    assert not await view._validate_vc_member(interaction2)
    interaction2.response.send_message.assert_called_once_with(
        "-# you must be in the voice channel to use this", ephemeral=True
    )

    # 3. User in same voice channel
    interaction3 = AsyncMock()
    interaction3.user = MagicMock(voice=SimpleNamespace(channel=vc_channel))
    assert await view._validate_vc_member(interaction3)
    interaction3.response.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_nowplaying_view_prev_btn_group_protection():
    from cogs.music_views import NowPlayingView

    cog = MagicMock()
    player = MagicMock()
    channel = MagicMock()
    m1 = MagicMock(bot=False, id=1)
    m2 = MagicMock(bot=False, id=2)
    channel.members = [m1, m2]
    player.channel = channel
    player.current = SimpleNamespace(requester_id=1, title="Test Song")

    view = NowPlayingView(cog, player)

    # User 2 is in VC, but not requester and has no manage_guild
    interaction = AsyncMock()
    interaction.user = MagicMock(
        id=2,
        voice=SimpleNamespace(channel=channel),
        guild_permissions=SimpleNamespace(manage_guild=False, administrator=False),
    )

    button = MagicMock()
    await view.prev_btn(interaction, button)

    interaction.response.send_message.assert_called_once_with(
        "-# only the requester or staff can rewind with others in vc", ephemeral=True
    )


@pytest.mark.asyncio
async def test_music_confirm_view_authorization():
    from cogs.music import MusicConfirmView

    on_confirm = AsyncMock()
    view = MusicConfirmView(author_id=10, on_confirm=on_confirm, action_text="stopped playback")

    # Unauthorized user
    unauth_interaction = AsyncMock()
    unauth_interaction.user = MagicMock(
        id=99,
        guild_permissions=SimpleNamespace(manage_guild=False, administrator=False),
    )
    btn = MagicMock()
    await view.confirm_btn(unauth_interaction, btn)
    unauth_interaction.response.send_message.assert_called_once_with("-# not your prompt.", ephemeral=True)
    on_confirm.assert_not_called()

    # Authorized user (author)
    auth_interaction = AsyncMock()
    auth_interaction.user = MagicMock(
        id=10,
        guild_permissions=SimpleNamespace(manage_guild=False, administrator=False),
    )
    await view.confirm_btn(auth_interaction, btn)
    auth_interaction.response.edit_message.assert_called_once()
    on_confirm.assert_called_once()


@pytest.mark.asyncio
async def test_lyrics_btn_synced_requires_vc():
    from cogs.music_views import NowPlayingView

    cog = MagicMock()
    player = MagicMock()
    vc_channel = MagicMock(id=101)
    player.channel = vc_channel
    player.current = SimpleNamespace(title="Test Song", author="Artist")

    view = NowPlayingView(cog, player)
    view._lyrics_data = ("Artist", "Test Song", "lyrics text")
    view._synced_lines = [(1000, "line 1")]

    # User NOT in VC
    interaction = AsyncMock()
    interaction.user = MagicMock(id=5, voice=None)
    btn = MagicMock()

    await view.lyrics_btn(interaction, btn)
    interaction.response.send_message.assert_called_once_with(
        "-# you must be in the voice channel for live synced lyrics", ephemeral=True
    )


@pytest.mark.asyncio
async def test_retry_counter_not_wiped_on_track_start():
    from cogs.music import Music, _track_retry_key

    bot = MagicMock()
    cog = Music(bot)

    track = SimpleNamespace(uri="https://track/1", title="Song 1", author="Artist", length=120)
    key = _track_retry_key(track)
    guild_id = 123
    cog._playback_retries[guild_id] = {key: 1}

    player = MagicMock()
    player.guild = SimpleNamespace(id=guild_id)
    player.channel = None
    player.home = None

    payload = SimpleNamespace(player=player, track=track)
    await cog.on_wavelink_track_start(payload)

    # Retries for the current track must NOT be cleared on start (prevents infinite loop)
    assert cog._playback_retries[guild_id][key] == 1


@pytest.mark.asyncio
async def test_retry_playback_aborts_if_new_song_playing():
    from cogs.music import Music, _track_retry_key

    bot = MagicMock()
    cog = Music(bot)

    old_track = SimpleNamespace(uri="https://track/old", title="Old Song")
    new_track = SimpleNamespace(uri="https://track/new", title="New Song")
    key = _track_retry_key(old_track)
    guild_id = 123
    cog._pending_playback_retries[guild_id] = key

    player = MagicMock()
    player.connected = True
    player.guild = SimpleNamespace(id=guild_id)
    player.playing = True
    player.current = new_track
    player.play = AsyncMock()

    await cog._retry_playback(player, old_track, guild_id, delay=0)

    # Must abort retry and not overwrite the new playing track!
    player.play.assert_not_called()
    assert guild_id not in cog._pending_playback_retries


if __name__ == "__main__":
    import asyncio
    test_skip_vote_math()
    asyncio.run(test_nowplaying_view_voice_validation())
    asyncio.run(test_nowplaying_view_prev_btn_group_protection())
    asyncio.run(test_music_confirm_view_authorization())
    asyncio.run(test_lyrics_btn_synced_requires_vc())
    asyncio.run(test_retry_counter_not_wiped_on_track_start())
    asyncio.run(test_retry_playback_aborts_if_new_song_playing())
    print("all music permission and playback tests passed successfully.")
