import pytest
from cogs.music_helpers import _gen_music_card
import discord


@pytest.mark.asyncio
async def test_gen_music_card_without_artwork():
    card = await _gen_music_card(
        title="you never really cared",
        author="Anna Marx",
        artwork_url=None,
        duration="3:45",
        progress=0.25,
        position_str="0:56",
    )
    assert isinstance(card, discord.File)
    assert card.filename == "neixomusiccard.png"
    buf_data = card.fp.getvalue()
    assert len(buf_data) > 0
    # PNG signature check
    assert buf_data.startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.asyncio
async def test_gen_music_card_with_invalid_artwork():
    card = await _gen_music_card(
        title="V ecstase",
        author="Eldzhey",
        artwork_url="https://invalid.example.com/nonexistent_image_123.jpg",
        duration="2:30",
    )
    assert isinstance(card, discord.File)
    assert card.filename == "neixomusiccard.png"
    buf_data = card.fp.getvalue()
    assert len(buf_data) > 0
    assert buf_data.startswith(b"\x89PNG\r\n\x1a\n")
