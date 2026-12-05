import re
import pytest
from unittest.mock import AsyncMock, MagicMock
import discord
from cogs.lastword import LastWord, Player
from cogs.minigames import MiniGames


@pytest.mark.asyncio
async def test_lastword_validate_reasons():
    bot = MagicMock()
    lw = LastWord(bot)
    lw.word_set = {"apple", "banana", "cat", "dog", "night"}

    # Mock game
    channel_id = 12345
    lw._games[channel_id] = {
        "letter": "n",
        "used": {"night"},
        "players": [Player(MagicMock(id=1, name="p1"))],
    }

    # Already used word
    ok, reason = lw._validate(channel_id, "night")
    assert not ok
    assert reason == "already used"

    # Wrong starting letter
    ok, reason = lw._validate(channel_id, "apple")
    assert not ok
    assert "must start with N" in reason

    # Not in dictionary
    ok, reason = lw._validate(channel_id, "notrealword")
    assert not ok
    assert "not in dictionary" in reason

    # Valid word
    lw.word_set.add("nine")
    ok, reason = lw._validate(channel_id, "nine")
    assert ok
    assert reason == ""


@pytest.mark.asyncio
async def test_lastword_stale_lobby_cleanup():
    bot = MagicMock()
    lw = LastWord(bot)

    channel_id = 999
    # Simulate a lobby starting
    lw._lobbies[channel_id] = MagicMock()
    lw._lobby_players[channel_id] = [Player(MagicMock(id=1))]
    lw._lobby_host[channel_id] = 1
    lw._lobby_msg[channel_id] = MagicMock()

    mock_channel = AsyncMock()
    bot.get_channel.return_value = mock_channel
    lw._get_first_letter = AsyncMock(return_value="a")
    lw._update_board = AsyncMock()
    lw._reset_timer = MagicMock()

    # Start game from lobby
    p1 = Player(MagicMock(id=1, name="p1"))
    p2 = Player(MagicMock(id=2, name="p2"))
    await lw._start_from_lobby(channel_id, players=[p1, p2], host_id=1, view=None, msg=None)



    # State must be popped
    assert channel_id not in lw._lobbies
    assert channel_id not in lw._lobby_players
    assert channel_id not in lw._lobby_host
    assert channel_id not in lw._lobby_msg
    assert channel_id in lw._games


@pytest.mark.asyncio
async def test_ai_search_commands():
    from cogs.ai import AICog
    bot = MagicMock()
    bot.cogs = {}
    ai = AICog(bot)

    # Test searching commands with empty query returns categories
    res_empty = await ai.search_commands("")
    assert "Available command categories" in res_empty

    # Test natural query intent
    res_fun = await ai.search_commands("what are fun commands to use?")
    assert "Matching bot commands" in res_fun or "Available categories" in res_fun

    # Test feature search
    res_music = await ai.search_commands("how do i play music")
    assert "Matching bot commands" in res_music or "Available categories" in res_music


@pytest.mark.asyncio
async def test_actions_gif_pool_rotation():
    import cogs.actions as actions_mod
    from unittest.mock import patch

    # Mock pool with 3 distinct URLs
    urls = ["https://nekos.best/v2/punch/1.gif", "https://nekos.best/v2/punch/2.gif", "https://nekos.best/v2/punch/3.gif"]
    actions_mod._gif_pool["punch"] = (urls, 9999999999.0)
    actions_mod._last_picked.clear()

    # Consecutive calls should not return the exact same URL back-to-back
    pick1 = await actions_mod.get_action_gif("punch")
    pick2 = await actions_mod.get_action_gif("punch")
    assert pick1 in urls
    assert pick2 in urls
    assert pick1 != pick2, "Consecutive gif picks should rotate and avoid duplicate back-to-back"

    # Action verbs list
    verbs = actions_mod.get_action_verbs()
    assert "hug" in verbs
    assert "punch" in verbs
    assert "blush" in verbs


@pytest.mark.asyncio
async def test_ai_search_gif_synonym_routing():
    from cogs.ai import AICog
    import cogs.actions as actions_mod
    bot = MagicMock()
    bot.cogs = {}
    ai = AICog(bot)

    actions_mod._gif_pool["cry"] = (["https://nekos.best/v2/cry/1.gif"], 9999999999.0)
    # "sad" should route to "cry"
    gif = await ai.search_gif("sad")
    assert gif == "https://nekos.best/v2/cry/1.gif"


@pytest.mark.asyncio
async def test_cerebras_payload_formatting():
    from cogs.ai import AICog
    bot = MagicMock()
    bot.cogs = {}
    ai = AICog(bot)

    # Test basic text message
    msgs = [{"role": "user", "content": "hello neixo"}]
    res = await ai._format_cerebras_payload(msgs)
    assert res == msgs

    # Test multimodal payload with image URL converted to base64
    sample_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.read.return_value = sample_png
    mock_resp.headers = {"Content-Type": "image/png"}

    mock_session = MagicMock()
    mock_session.get.return_value.__aenter__.return_value = mock_resp
    ai.session = mock_session

    msgs_vision = [{
        "role": "user",
        "content": [
            {"type": "text", "text": "describe this image"},
            {"type": "image_url", "image_url": {"url": "https://example.com/test.png"}},
        ],
    }]
    res_vision = await ai._format_cerebras_payload(msgs_vision)
    assert len(res_vision) == 1
    assert res_vision[0]["content"][0]["type"] == "text"
    assert res_vision[0]["content"][1]["type"] == "image_url"
    img_url = res_vision[0]["content"][1]["image_url"]["url"]
    assert img_url.startswith("data:image/png;base64,")


@pytest.mark.asyncio
async def test_cerebras_fallback_order_dm_vs_server():
    from cogs.ai import AICog
    from unittest.mock import patch
    bot = MagicMock()
    bot.cogs = {}
    ai = AICog(bot)
    ai.primary_model = "stepfun-ai/step-5-preview"

    called_models = []

    async def mock_primary(messages, model=None, **kwargs):
        called_models.append(model)
        raise RuntimeError("simulated provider 429 rate limit")

    with patch.object(ai, "primary_complete", side_effect=mock_primary):
        # Server fallback
        try:
            await ai._fallback_complete([{"role": "user", "content": "hi"}], is_dm=False)
        except Exception:
            pass
        server_calls = list(called_models)
        called_models.clear()

        # DM fallback
        try:
            await ai._fallback_complete([{"role": "user", "content": "hi"}], is_dm=True)
        except Exception:
            pass
        dm_calls = list(called_models)

    # In server mode, qwen3.8-27b should be tried first after stepfun-ai/step-5-preview
    assert server_calls[0] == "qwen3.8-27b"
    assert "deepseek-ai/deepseek-v4.1-flash" in server_calls
    assert "minimax-m3" in server_calls

    # In DM mode, minimax-m3 should be the #1 fallback
    assert dm_calls[0] == "minimax-m3"
    assert "qwen3.8-27b" in dm_calls
    assert "deepseek-ai/deepseek-v4.1-flash" in dm_calls


@pytest.mark.asyncio
async def test_call_with_status_no_leak_or_delayed_status_edits():
    import asyncio
    from cogs.ai import AICog, STATUS_IMAGES
    from unittest.mock import AsyncMock, MagicMock, patch

    bot = MagicMock()
    bot.cogs = {}
    ai = AICog(bot)

    mock_channel = AsyncMock()
    mock_status_msg = AsyncMock()
    mock_channel.send.return_value = mock_status_msg

    # Fast primary_complete (e.g. 50ms)
    async def fast_primary(*args, **kwargs):
        await asyncio.sleep(0.05)
        resp = MagicMock()
        resp.choices = [MagicMock(message=MagicMock(content="hello gapyong"))]
        return resp

    with patch.object(ai, "primary_complete", side_effect=fast_primary):
        resp, status_msg, used_fallback = await ai._call_with_status(
            mock_channel, [{"role": "user", "content": "test"}], has_images=True
        )

    # Status message was created with context-aware message (STATUS_IMAGES)
    sent_content = mock_channel.send.call_args[0][0]
    assert any(img_status in sent_content for img_status in STATUS_IMAGES)

    # Ensure no status edits were performed during or after the fast reply
    assert mock_status_msg.edit.call_count == 0

    # Wait a bit to ensure background task isn't still running and editing later
    await asyncio.sleep(0.2)
    assert mock_status_msg.edit.call_count == 0


@pytest.mark.asyncio
@pytest.mark.asyncio
async def test_handle_tool_calls_no_response_stays_silent():
    from cogs.ai import AICog

    bot = MagicMock()
    bot.cogs = {}
    ai = AICog(bot)

    mock_resp = MagicMock()
    mock_resp.choices = [MagicMock(message=MagicMock(content="<NO_RESPONSE>", tool_calls=None))]

    mock_reply_to = MagicMock()
    mock_status_msg = AsyncMock()

    handled, history_text = await ai._handle_tool_calls(
        mock_resp,
        messages_payload=[],
        reply_to=mock_reply_to,
        bot_memory={},
        mem_key="test_mem",
        status_msg=mock_status_msg,
    )

    assert handled is True
    assert history_text == ""
    # Status message should be deleted so no trace remains
    mock_status_msg.delete.assert_awaited_once()


@pytest.mark.asyncio
async def test_store_message_context_resolves_clean_content_and_bot_reply():
    from cogs.ai import AICog
    from unittest.mock import patch

    bot = MagicMock()
    bot.user.id = 999
    bot.cogs = {}
    ai = AICog(bot)

    mock_msg = MagicMock(spec=discord.Message)
    mock_msg.guild.id = 111
    mock_msg.channel.id = 222
    mock_msg.channel.name = "lounge"
    mock_msg.author.name = "mooi"
    mock_msg.author.display_name = "mooi"
    mock_msg.content = "<@123> its not larping"
    mock_msg.clean_content = "@zul its not larping"
    mock_msg.embeds = []
    mock_msg.attachments = []

    # Mock replying to the bot
    ref_msg = MagicMock(spec=discord.Message)
    ref_msg.author.id = 999
    ref_msg.author.bot = True
    ref_msg.clean_content = "ok so martial peak is basically..."
    mock_msg.reference.resolved = ref_msg

    fake_db = {}
    with patch("cogs.ai.load_json", return_value=fake_db), \
         patch("cogs.ai.save_json") as mock_save:
        await ai.store_message_context(mock_msg)
        saved = mock_save.call_args[0][1]
        entry = saved["111_222"][-1]
        assert entry["content"] == "@zul its not larping"
        assert entry["reply_to"]["author"] == "xo"
        assert "martial peak" in entry["reply_to"]["content"]


@pytest.mark.asyncio
async def test_fetch_recent_channel_context_includes_reply_target():
    import datetime
    from cogs.ai import AICog

    bot = MagicMock()
    bot.user.id = 999
    bot.cogs = {}
    ai = AICog(bot)

    curr_msg = MagicMock(spec=discord.Message)
    curr_msg.id = 555
    curr_msg.guild = MagicMock()

    past_ref = MagicMock(spec=discord.Message)
    past_ref.author.id = 999
    past_ref.author.display_name = "xo"
    past_ref.clean_content = "what do u think?"

    m1 = MagicMock(spec=discord.Message)
    m1.id = 101
    m1.author.bot = False
    m1.author.display_name = "Retro"
    m1.clean_content = "yk that this @zul is a complete idiot"
    m1.content = "yk that this <@123> is a complete idiot"
    m1.embeds = []
    m1.attachments = []
    m1.created_at = datetime.datetime.now(datetime.timezone.utc)
    m1.reference = MagicMock()
    m1.reference.resolved = past_ref

    async def fake_history(limit, before):
        yield m1

    curr_msg.channel.history = fake_history

    out = await ai._fetch_recent_channel_context(curr_msg, stored_history=[])
    assert len(out) == 1
    assert "[Retro]" in out[0]
    assert '(replying to @xo: "what do u think?")' in out[0]
    assert "yk that this @zul is a complete idiot" in out[0]


@pytest.mark.asyncio
async def test_call_with_status_replies_to_user_message():
    import asyncio
    from cogs.ai import AICog
    from unittest.mock import AsyncMock, MagicMock, patch

    bot = MagicMock()
    bot.cogs = {}
    ai = AICog(bot)

    mock_msg = MagicMock(spec=discord.Message)
    mock_status_msg = AsyncMock(spec=discord.Message)
    mock_status_msg.id = 777
    mock_msg.reply = AsyncMock(return_value=mock_status_msg)

    async def fast_primary(*args, **kwargs):
        await asyncio.sleep(0.05)
        resp = MagicMock()
        resp.choices = [MagicMock(message=MagicMock(content="hello"))]
        return resp

    with patch.object(ai, "primary_complete", side_effect=fast_primary):
        resp, status_msg, used_fallback = await ai._call_with_status(
            mock_msg, [{"role": "user", "content": "test"}]
        )

    mock_msg.reply.assert_awaited_once()
    assert mock_msg.reply.call_args.kwargs.get("mention_author") is False
    assert status_msg == mock_status_msg
    assert 777 in ai._ai_message_ids


@pytest.mark.asyncio
async def test_handle_tool_calls_recovers_from_empty_stripped_text():
    from cogs.ai import AICog
    from unittest.mock import AsyncMock, MagicMock, patch

    bot = MagicMock()
    bot.cogs = {}
    ai = AICog(bot)

    # First response triggers tool call
    tc = MagicMock()
    tc.id = "call_1"
    tc.function.name = "web_search"
    tc.function.arguments = '{"query": "qwen"}'

    resp0 = MagicMock()
    resp0.choices = [MagicMock(message=MagicMock(content=None, tool_calls=[tc]))]

    # Follow-up responses return only raw XML tool call that gets stripped
    resp_raw = MagicMock()
    resp_raw.choices = [
        MagicMock(message=MagicMock(content="<tool_call><function=web_search></function></tool_call>", tool_calls=None))
    ]

    # Recovery response returns actual text
    resp_rec = MagicMock()
    resp_rec.choices = [MagicMock(message=MagicMock(content="here is the answer", tool_calls=None))]

    mock_reply_to = MagicMock(spec=discord.Message)
    mock_status_msg = AsyncMock(spec=discord.Message)

    call_count = 0
    async def mock_primary(payload, **kwargs):
        nonlocal call_count
        call_count += 1
        # If payload has user asking for recovery
        if payload and payload[-1].get("role") == "user" and "direct reply" in payload[-1].get("content", ""):
            return resp_rec
        return resp_raw

    with patch.object(ai, "_run_single_tool", return_value=("page content", [])), \
         patch.object(ai, "primary_complete", side_effect=mock_primary):
        handled, history_text = await ai._handle_tool_calls(
            resp0,
            messages_payload=[{"role": "user", "content": "test"}],
            reply_to=mock_reply_to,
            bot_memory={},
            mem_key="test_mem",
            max_rounds=2,
            status_msg=mock_status_msg,
        )

    assert handled is True
    assert history_text == "here is the answer"






