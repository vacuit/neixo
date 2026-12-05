import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from cogs.ai import (
    ALL_SUPPORTED_MODELS,
    APINEX_MODELS,
    VISION_MODELS,
    _format_provider_name,
    build_model_embed,
    AICog,
)


def test_apinex_models_registration():
    assert "free/minimax-m3.1-flash" in APINEX_MODELS
    assert "free/minimax-m3.1-flash" in ALL_SUPPORTED_MODELS
    assert "free/minimax-m3.1-flash" in VISION_MODELS
    info = ALL_SUPPORTED_MODELS["free/minimax-m3.1-flash"]
    assert info["provider"] == "apinex"
    assert info["vision"] is True


def test_format_provider_name():
    assert _format_provider_name("apinex") == "apinex"


def test_build_model_embed_includes_apinex():
    embed = build_model_embed(
        guild_id=123,
        current_model="free/minimax-m3.1-flash",
        is_dm_menu=False,
    )
    assert "**apinex**" in embed.description
    assert "free/minimax-m3.1-flash" in embed.description
    assert "MiniMax M3.1 Flash" in embed.description


@pytest.mark.asyncio
async def test_get_apinex_client_raises_without_key(monkeypatch):
    monkeypatch.delenv("APINEX_API_KEY", raising=False)
    cog = MagicMock(spec=AICog)
    cog._get_apinex_client = AICog._get_apinex_client.__get__(cog, AICog)
    with pytest.raises(ValueError, match="APINEX_API_KEY not set"):
        cog._get_apinex_client()


@pytest.mark.asyncio
async def test_primary_complete_dispatches_to_apinex(monkeypatch):
    monkeypatch.setenv("APINEX_API_KEY", "test-key")
    cog = MagicMock(spec=AICog)
    cog.primary_model = "free/minimax-m3.1-flash"
    cog._format_vision_payload = AsyncMock(side_effect=lambda p: p)

    mock_client = MagicMock()
    mock_resp = MagicMock()
    mock_resp.choices = [MagicMock(message=MagicMock(content="hello from apinex"))]
    mock_client.chat.completions.create = AsyncMock(return_value=mock_resp)

    cog._get_apinex_client = MagicMock(return_value=mock_client)
    res = await AICog.primary_complete(
        cog,
        messages_payload=[{"role": "user", "content": "hi"}],
        model="free/minimax-m3.1-flash",
    )
    assert res == mock_resp
    mock_client.chat.completions.create.assert_awaited_once()
    kwargs = mock_client.chat.completions.create.await_args.kwargs
    assert kwargs["model"] == "free/minimax-m3.1-flash"
