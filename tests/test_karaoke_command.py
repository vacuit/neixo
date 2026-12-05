import pytest
from unittest.mock import MagicMock, AsyncMock
from cogs.music import Music

def test_instrumental_does_not_have_karaoke_alias():
    bot = MagicMock()
    cog = Music(bot)
    cmd = cog.instrumental
    assert "karaoke" not in cmd.aliases
    assert "vocalscut" in cmd.aliases

def test_karaoke_command_exists():
    bot = MagicMock()
    cog = Music(bot)
    assert hasattr(cog, "karaoke")
    cmd = getattr(cog, "karaoke")
    assert cmd.name == "karaoke"

@pytest.mark.asyncio
async def test_karaoke_with_query_appends_karaoke():
    bot = MagicMock()
    cog = Music(bot)
    cog._play_core = AsyncMock()

    ctx = MagicMock()
    ctx.send = AsyncMock()

    await cog.karaoke.callback(cog, ctx, query="hotel california")
    cog._play_core.assert_awaited_once_with(ctx, "hotel california karaoke")

@pytest.mark.asyncio
async def test_karaoke_with_url_preserves_url():
    bot = MagicMock()
    cog = Music(bot)
    cog._play_core = AsyncMock()

    ctx = MagicMock()
    ctx.send = AsyncMock()

    url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    await cog.karaoke.callback(cog, ctx, query=url)
    cog._play_core.assert_awaited_once_with(ctx, url)

@pytest.mark.asyncio
async def test_karaoke_with_query_already_containing_karaoke():
    bot = MagicMock()
    cog = Music(bot)
    cog._play_core = AsyncMock()

    ctx = MagicMock()
    ctx.send = AsyncMock()

    await cog.karaoke.callback(cog, ctx, query="hotel california karaoke version")
    cog._play_core.assert_awaited_once_with(ctx, "hotel california karaoke version")

@pytest.mark.asyncio
async def test_karaoke_no_query_uses_current_track():
    bot = MagicMock()
    cog = Music(bot)
    cog._play_core = AsyncMock()

    ctx = MagicMock()
    ctx.send = AsyncMock()
    player = MagicMock()
    player.current = MagicMock()
    player.current.title = "creep"
    player.current.author = "Radiohead"
    ctx.voice_client = player

    await cog.karaoke.callback(cog, ctx, query=None)
    cog._play_core.assert_awaited_once_with(ctx, "creep karaoke")

@pytest.mark.asyncio
async def test_karaoke_no_query_current_track_already_has_karaoke():
    bot = MagicMock()
    cog = Music(bot)
    cog._play_core = AsyncMock()

    ctx = MagicMock()
    ctx.send = AsyncMock()
    player = MagicMock()
    player.current = MagicMock()
    player.current.title = "creep karaoke"
    ctx.voice_client = player

    await cog.karaoke.callback(cog, ctx, query=None)
    cog._play_core.assert_awaited_once_with(ctx, "creep karaoke")

@pytest.mark.asyncio
async def test_karaoke_no_query_and_nothing_playing_errors():
    bot = MagicMock()
    cog = Music(bot)
    cog._play_core = AsyncMock()

    ctx = MagicMock()
    ctx.send = AsyncMock()
    ctx.voice_client = None

    await cog.karaoke.callback(cog, ctx, query=None)
    cog._play_core.assert_not_awaited()
    ctx.send.assert_awaited_once()
