from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import pytest
import discord


@pytest.mark.asyncio
async def test_maximize_vc_bitrate_sets_max_bitrate():
    from cogs.music import Music

    bot = SimpleNamespace(user=SimpleNamespace(id=999))
    cog = Music(bot)

    guild = SimpleNamespace(id=123, bitrate_limit=384000)
    me = SimpleNamespace(id=999)
    guild.me = me

    perms = SimpleNamespace(manage_channels=True)
    channel = MagicMock(spec=discord.VoiceChannel)
    channel.id = 456
    channel.guild = guild
    channel.bitrate = 64000
    channel.permissions_for = MagicMock(return_value=perms)
    channel.edit = AsyncMock()

    await cog._maximize_vc_bitrate(channel)

    assert cog._original_bitrates[123] == (456, 64000)
    channel.edit.assert_called_once_with(bitrate=384000, reason="Neixo: maximizing audio quality for music playback")


@pytest.mark.asyncio
async def test_maximize_vc_bitrate_skips_when_no_permission():
    from cogs.music import Music

    bot = SimpleNamespace(user=SimpleNamespace(id=999))
    cog = Music(bot)

    guild = SimpleNamespace(id=123, bitrate_limit=384000)
    me = SimpleNamespace(id=999)
    guild.me = me

    perms = SimpleNamespace(manage_channels=False)
    channel = MagicMock(spec=discord.VoiceChannel)
    channel.id = 456
    channel.guild = guild
    channel.bitrate = 64000
    channel.permissions_for = MagicMock(return_value=perms)
    channel.edit = AsyncMock()

    await cog._maximize_vc_bitrate(channel)

    assert 123 not in cog._original_bitrates
    channel.edit.assert_not_called()


@pytest.mark.asyncio
async def test_maximize_vc_bitrate_skips_when_already_at_max():
    from cogs.music import Music

    bot = SimpleNamespace(user=SimpleNamespace(id=999))
    cog = Music(bot)

    guild = SimpleNamespace(id=123, bitrate_limit=96000)
    me = SimpleNamespace(id=999)
    guild.me = me

    perms = SimpleNamespace(manage_channels=True)
    channel = MagicMock(spec=discord.VoiceChannel)
    channel.id = 456
    channel.guild = guild
    channel.bitrate = 96000
    channel.permissions_for = MagicMock(return_value=perms)
    channel.edit = AsyncMock()

    await cog._maximize_vc_bitrate(channel)

    assert 123 not in cog._original_bitrates
    channel.edit.assert_not_called()


@pytest.mark.asyncio
async def test_restore_vc_bitrate_restores_original_value():
    from cogs.music import Music

    bot = MagicMock()
    cog = Music(bot)

    guild = MagicMock()
    guild.id = 123
    me = MagicMock()
    guild.me = me
    bot.get_guild.return_value = guild

    perms = SimpleNamespace(manage_channels=True)
    channel = MagicMock(spec=discord.VoiceChannel)
    channel.id = 456
    channel.bitrate = 384000
    channel.permissions_for.return_value = perms
    channel.edit = AsyncMock()
    guild.get_channel.return_value = channel

    cog._original_bitrates[123] = (456, 64000)
    cog._restore_vc_bitrate(123)

    # Wait for the async task to execute
    assert 456 in cog._bitrate_restore_tasks
    await cog._bitrate_restore_tasks[456]

    channel.edit.assert_called_once_with(bitrate=64000, reason="Neixo: restoring original VC bitrate after playback")
    assert 123 not in cog._original_bitrates
