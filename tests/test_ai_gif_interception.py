from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest


@pytest.mark.asyncio
async def test_intercept_hallucinated_sent_gif_text():
    from cogs.ai import AICog
    bot = MagicMock()
    ai = AICog(bot)

    mock_reply_to = MagicMock()
    mock_reply_to.clean_content = "send a hug gif"
    mock_reply_to.guild = None
    mock_reply_to.channel = MagicMock(spec=discord.DMChannel)

    mock_response = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message = MagicMock()
    mock_choice.message.content = "*sent a gif*"
    mock_choice.message.tool_calls = None
    mock_response.choices = [mock_choice]

    ai._send_tool_response = AsyncMock(return_value="[sent a gif]")

    with patch.object(ai, "search_gif", new_callable=AsyncMock) as mock_search:
        mock_search.return_value = "https://example.com/hug.gif"
        handled, _history = await ai._handle_tool_calls(
            mock_response, [], mock_reply_to, {}, "mem_key", status_msg=None
        )
        assert handled is True
        mock_search.assert_called_once()
        ai._send_tool_response.assert_called_once_with("", ["https://example.com/hug.gif"], [], mock_reply_to, None)


@pytest.mark.asyncio
async def test_intercept_bracketed_sent_a_gif_in_dm():
    from cogs.ai import AICog
    bot = MagicMock()
    ai = AICog(bot)

    mock_reply_to = MagicMock()
    mock_reply_to.clean_content = "can you send a hug gif"
    mock_reply_to.guild = None
    mock_reply_to.channel = MagicMock(spec=discord.DMChannel)

    mock_response = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message = MagicMock()
    mock_choice.message.content = "[sent a gif]"
    mock_choice.message.tool_calls = None
    mock_response.choices = [mock_choice]

    ai._send_tool_response = AsyncMock(return_value="[sent a gif]")

    with patch.object(ai, "search_gif", new_callable=AsyncMock) as mock_search:
        mock_search.return_value = "https://example.com/hug.gif"
        handled, _history = await ai._handle_tool_calls(
            mock_response, [], mock_reply_to, {}, "mem_key", status_msg=None
        )
        assert handled is True
        mock_search.assert_awaited_with("hug", is_dm=True)
        ai._send_tool_response.assert_called_once_with("", ["https://example.com/hug.gif"], [], mock_reply_to, None)


@pytest.mark.asyncio
async def test_intercept_sent_a_kiss_gif_extracts_query():
    from cogs.ai import AICog
    bot = MagicMock()
    ai = AICog(bot)

    mock_reply_to = MagicMock()
    mock_reply_to.clean_content = "hi"
    mock_reply_to.guild = None
    mock_reply_to.channel = MagicMock(spec=discord.DMChannel)

    mock_response = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message = MagicMock()
    mock_choice.message.content = "[sent a kiss gif]"
    mock_choice.message.tool_calls = None
    mock_response.choices = [mock_choice]

    ai._send_tool_response = AsyncMock(return_value="[sent a gif]")

    with patch.object(ai, "search_gif", new_callable=AsyncMock) as mock_search:
        mock_search.return_value = "https://example.com/kiss.gif"
        handled, _history = await ai._handle_tool_calls(
            mock_response, [], mock_reply_to, {}, "mem_key", status_msg=None
        )
        assert handled is True
        mock_search.assert_awaited_with("kiss", is_dm=True)
        ai._send_tool_response.assert_called_once_with("", ["https://example.com/kiss.gif"], [], mock_reply_to, None)


def test_strip_fake_media_text_helper():
    from cogs.ai import _strip_fake_media_text
    assert _strip_fake_media_text("[sent a gif]") == ""
    assert _strip_fake_media_text("*sent a gif*") == ""
    assert _strip_fake_media_text("[sent a hug gif]") == ""
    assert _strip_fake_media_text("*sends a gif*") == ""
    assert _strip_fake_media_text("Sent a gif") == ""
    assert _strip_fake_media_text("here u go [sent a gif] love u") == "here u go love u"
