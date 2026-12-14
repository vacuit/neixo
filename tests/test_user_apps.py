"""Tests for user-installed DM/Group DM slash commands, access gate, hash auto-sync, and dashboard UI."""
from __future__ import annotations

import io
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord import app_commands
from fastapi.testclient import TestClient
from PIL import Image

import utils
from dashboard import auth, config
from dashboard.app import create_app


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path, monkeypatch):
    test_db = str(tmp_path / "test_user_apps.db")
    monkeypatch.setattr(utils, "DB_FILE", test_db)
    utils._local.conn = None
    utils._db_initialized = False
    utils.invalidate_approved_guilds()
    utils.invalidate_dm_cmd_whitelist()
    utils.invalidate_dm_whitelist()
    utils.invalidate_ignore()
    utils._ensure_db()
    yield
    utils.close_all_connections()
    utils._local.conn = None
    utils._db_initialized = False
    utils.invalidate_approved_guilds()
    utils.invalidate_dm_cmd_whitelist()
    utils.invalidate_dm_whitelist()
    utils.invalidate_ignore()


# ── 1. DM Commands Whitelist Isolation ──────────────────────────

def test_dm_cmd_whitelist_isolated_from_dm_ai_whitelist():
    assert utils.get_dm_cmd_whitelist() == []
    assert utils.is_dm_cmd_approved(555000111222333) is False

    # Adding to .dmadd (DM_WHITELIST_FILE) MUST NOT approve DM/Group DM slash commands
    utils.save_json(utils.DM_WHITELIST_FILE, [555000111222333])
    utils.invalidate_dm_whitelist()
    assert 555000111222333 in utils.get_dm_whitelist()
    assert utils.is_dm_cmd_approved(555000111222333) is False

    # Adding to DM_CMD_WHITELIST_FILE MUST NOT touch DM_WHITELIST_FILE
    utils.set_dm_cmd_approved("999000111222333", True)
    assert utils.is_dm_cmd_approved(999000111222333) is True
    assert utils.get_dm_cmd_whitelist() == ["999000111222333"]
    assert 999000111222333 not in utils.get_dm_whitelist()

    utils.set_dm_cmd_approved(999000111222333, False)
    assert utils.is_dm_cmd_approved("999000111222333") is False

    with pytest.raises(ValueError):
        utils.set_dm_cmd_approved("not_an_id", True)


# ── 2. Interaction Gate (_tree_guild_check) ─────────────────────

def _make_interaction(
    *,
    user_id: int,
    guild_id: int | None = None,
    cmd_name: str = "ping",
    itype: discord.InteractionType = discord.InteractionType.application_command,
):
    inter = MagicMock(spec=discord.Interaction)
    inter.user = SimpleNamespace(id=user_id, name="tester", display_name="Tester")
    inter.guild_id = guild_id
    inter.type = itype
    inter.command = SimpleNamespace(name=cmd_name, qualified_name=cmd_name)
    inter.response = MagicMock()
    inter.response.is_done = MagicMock(return_value=False)
    inter.response.send_message = AsyncMock()
    return inter


@pytest.mark.asyncio
async def test_tree_interaction_check_matrix(monkeypatch):
    monkeypatch.setenv("DISABLE_AUTO_SLASH_SYNC", "1")
    monkeypatch.setattr(utils, "DEFAULT_APPROVED_GUILDS", ["777777777777777777"])
    utils.invalidate_approved_guilds()

    import neixo

    bot = neixo.Neixo()
    bot.persistent_views_added = True
    monkeypatch.setattr(neixo, "load_cogs", AsyncMock())
    monkeypatch.setattr(bot, "_build_cmd_category_index", AsyncMock())
    monkeypatch.setattr("dashboard.runner.start_dashboard", lambda _b: None)

    await bot.setup_hook()
    check = bot.tree.interaction_check

    # 1. Ignored user blocked silently everywhere
    utils.save_json(utils.IGNORE_LIST_FILE, [424242])
    utils.invalidate_ignore()
    assert await check(_make_interaction(user_id=424242, guild_id=None)) is False

    # 2. Unapproved server blocked with ephemeral message for non-privileged user
    inter_unappr_srv = _make_interaction(user_id=101010, guild_id=888888888888888888)
    assert await check(inter_unappr_srv) is False
    inter_unappr_srv.response.send_message.assert_awaited_once()
    assert "approved" in inter_unappr_srv.response.send_message.call_args.args[0]
    assert inter_unappr_srv.response.send_message.call_args.kwargs.get("ephemeral") is True

    # 3. Approved server allowed
    assert await check(_make_interaction(user_id=101010, guild_id=777777777777777777)) is True

    # 4. DM / Group DM blocked when user is only in .dmadd (not DM_CMD_WHITELIST_FILE)
    utils.save_json(utils.DM_WHITELIST_FILE, [101010])
    utils.invalidate_dm_whitelist()
    inter_dm_denied = _make_interaction(user_id=101010, guild_id=None)
    assert await check(inter_dm_denied) is False
    inter_dm_denied.response.send_message.assert_awaited_once()
    assert "dm commands" in inter_dm_denied.response.send_message.call_args.args[0]

    # 5. Autocomplete denied silently without calling response.send_message
    inter_auto = _make_interaction(
        user_id=101010,
        guild_id=None,
        itype=discord.InteractionType.autocomplete,
    )
    assert await check(inter_auto) is False
    inter_auto.response.send_message.assert_not_awaited()

    # 6. DM / Group DM allowed once added to dm_cmd_whitelist
    utils.set_dm_cmd_approved(101010, True)
    assert await check(_make_interaction(user_id=101010, guild_id=None)) is True

    # 7. Creator always bypasses both server and DM checks
    assert await check(_make_interaction(user_id=utils.CREATOR_ID, guild_id=None)) is True
    assert await check(_make_interaction(user_id=utils.CREATOR_ID, guild_id=999999)) is True


# ── 3. Command Tree Serialization & Limits ──────────────────────

@pytest.mark.asyncio
async def test_user_apps_tree_serialization_and_unload():
    import neixo
    from cogs.user_apps import UserApps

    tree = neixo.bot.tree
    cog = UserApps(neixo.bot)
    await neixo.bot.add_cog(cog, override=True)
    try:
        cmds = tree.get_commands()
        by_name = {(c.to_dict(tree)["type"], c.name): c.to_dict(tree) for c in cmds}

        # Portable commands & groups must allow GUILD + USER installs and all 3 contexts
        portable_chat = [
            "ping", "avatar", "banner", "help", "userinfo", "translate",
            "quote", "action", "ai", "fun", "util", "gif",
        ]
        for name in portable_chat:
            d = by_name[(1, name)]
            assert sorted(d["integration_types"]) == [0, 1], f"{name} missing USER_INSTALL"
            assert sorted(d["contexts"]) == [0, 1, 2], f"{name} missing PRIVATE_CHANNEL/DM"

        # Server-only commands must stay guild-only
        server_only = ["confess", "serverinfo", "echo", "play", "skip", "pause", "resume", "queue", "nowplaying"]
        for name in server_only:
            d = by_name[(1, name)]
            assert d["integration_types"] == [0], f"{name} should be guild-only"

        # Context menu slot counts (Discord caps at 5 message + 5 user)
        user_menus = [d for (t, _), d in by_name.items() if t == 2]
        msg_menus = [d for (t, _), d in by_name.items() if t == 3]
        assert len(user_menus) == 3
        assert len(msg_menus) == 4
        for d in user_menus + msg_menus:
            assert sorted(d["integration_types"]) == [0, 1]
            assert sorted(d["contexts"]) == [0, 1, 2]

        chat_inputs = [d for (t, _), d in by_name.items() if t == 1]
        assert len(chat_inputs) < 100
    finally:
        await neixo.bot.remove_cog("UserApps")

    # Verify clean removal of context menus and groups on unload
    remaining_names = {(c.to_dict(tree)["type"], c.name) for c in tree.get_commands()}
    assert (2, "View Avatar") not in remaining_names
    assert (3, "Translate") not in remaining_names
    assert (1, "ai") not in remaining_names
    assert (1, "gif") not in remaining_names


# ── 4. Smart Hash Auto-Sync ─────────────────────────────────────

@pytest.mark.asyncio
async def test_smart_hash_auto_sync():
    import neixo

    bot = neixo.Neixo()

    @bot.tree.command(name="alpha", description="first")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def alpha(interaction: discord.Interaction):
        pass

    bot.tree.sync = AsyncMock(return_value=[SimpleNamespace(name="alpha")])

    # First run -> syncs and persists hash
    changed, count, err = await bot.sync_slash_if_changed()
    assert (changed, count, err) == (True, 1, None)
    assert bot.tree.sync.await_count == 1

    # Second run unchanged -> skips sync
    changed2, count2, err2 = await bot.sync_slash_if_changed()
    assert (changed2, count2, err2) == (False, 1, None)
    assert bot.tree.sync.await_count == 1

    # Force sync -> syncs even when unchanged
    changed3, count3, err3 = await bot.sync_slash_if_changed(force=True)
    assert (changed3, count3, err3) == (True, 1, None)
    assert bot.tree.sync.await_count == 2

    # Tree mutation -> triggers re-sync
    @bot.tree.command(name="beta", description="second")
    async def beta(interaction: discord.Interaction):
        pass

    bot.tree.sync = AsyncMock(return_value=[SimpleNamespace(name="alpha"), SimpleNamespace(name="beta")])
    changed4, count4, err4 = await bot.sync_slash_if_changed()
    assert (changed4, count4, err4) == (True, 2, None)
    assert bot.tree.sync.await_count == 1

    # Sync failure -> returns error and does NOT overwrite stored hash
    prev_hash = utils.load_json(utils.SLASH_TREE_HASH_FILE)["hash"]

    @bot.tree.command(name="gamma", description="third")
    async def gamma(interaction: discord.Interaction):
        pass

    resp = MagicMock()
    resp.status = 400
    resp.reason = "Bad Request"
    bot.tree.sync = AsyncMock(side_effect=discord.HTTPException(resp, "User install not enabled"))
    changed5, count5, err5 = await bot.sync_slash_if_changed()
    assert changed5 is False
    assert count5 == 0
    assert err5 is not None
    assert utils.load_json(utils.SLASH_TREE_HASH_FILE)["hash"] == prev_hash


# ── 5. /ai ask SFW Isolation & Per-Chat Per-User Memory ──────────

@pytest.mark.asyncio
async def test_slash_ai_sfw_isolation_and_memory():
    from cogs.user_apps import UserApps

    fake_ai = MagicMock()
    fake_ai.primary_model = "stepfun-ai/step-5-preview"
    fake_ai._get_section_cfg = MagicMock(return_value={"max_tokens": 350, "temperature": 0.9, "top_p": 0.95})
    fake_ai._get_vision_pool = MagicMock(return_value=["stepfun-ai/step-5-preview"])
    fake_ai._get_model_info = MagicMock(return_value={"vision": True})
    fake_ai._guild_system_prompt = MagicMock(return_value="guild xo persona prompt")
    fake_ai._active_tools = MagicMock(side_effect=lambda t: t)
    fake_ai._extract_http_urls = MagicMock(return_value=set())
    fake_ai._convert_raw_xml_tool_calls = MagicMock()
    fake_ai._run_single_tool = AsyncMock(return_value=("ok", []))
    fake_ai._dm_system_prompt = MagicMock(side_effect=AssertionError("DM prompt must NEVER be used for slash /ai ask"))

    fake_resp = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="yo whats good"))])
    fake_ai.primary_complete = AsyncMock(return_value=fake_resp)

    bot = MagicMock()
    bot.get_cog = MagicMock(side_effect=lambda name: fake_ai if name == "AI" else None)
    cog = UserApps(bot)

    inter1 = _make_interaction(user_id=111, guild_id=None, cmd_name="ai ask")
    inter1.channel_id = 9001
    inter1.followup = MagicMock()
    inter1.followup.send = AsyncMock()
    inter1.response.is_done = MagicMock(return_value=True)

    await cog._run_sfw_ai(inter1, "hello neixo", private=False)

    # Verified guild SFW persona & config (`is_dm=False`), tools active, zero DM prompt usage
    fake_ai._guild_system_prompt.assert_called()
    fake_ai._get_section_cfg.assert_called_with(False)
    fake_ai._active_tools.assert_called()
    assert fake_ai.primary_complete.call_args.kwargs.get("tools")
    fake_ai._dm_system_prompt.assert_not_called()
    inter1.followup.send.assert_awaited_once()
    assert inter1.followup.send.call_args.kwargs.get("content") == "yo whats good"

    # Second call in same chat+user carries rolling memory, but another user in same chat does NOT see it
    await cog._run_sfw_ai(inter1, "follow up", private=True)
    second_payload = fake_ai.primary_complete.call_args.args[0]
    assert any(m.get("role") == "assistant" and m.get("content") == "yo whats good" for m in second_payload)

    inter2 = _make_interaction(user_id=222, guild_id=None, cmd_name="ai ask")
    inter2.channel_id = 9001
    inter2.followup = MagicMock()
    inter2.followup.send = AsyncMock()
    inter2.response.is_done = MagicMock(return_value=True)
    await cog._run_sfw_ai(inter2, "fresh user", private=False)
    other_payload = fake_ai.primary_complete.call_args.args[0]
    assert not any(m.get("content") == "yo whats good" for m in other_payload)

    # Reset clears only user 111 in chat 9001
    assert await cog._clear_slash_ai_history("9001:111") is True
    assert await cog._load_slash_ai_history("9001:111") == []
    assert len(await cog._load_slash_ai_history("9001:222")) == 2


@pytest.mark.asyncio
async def test_slash_ai_tool_calls_gif_web_and_imggen():
    import base64

    from cogs.user_apps import UserApps

    def _base_ai():
        ai = MagicMock()
        ai.primary_model = "stepfun-ai/step-5-preview"
        ai._get_section_cfg = MagicMock(return_value={"max_tokens": 350, "temperature": 0.9, "top_p": 0.95})
        ai._get_vision_pool = MagicMock(return_value=["stepfun-ai/step-5-preview"])
        ai._get_model_info = MagicMock(return_value={"vision": True})
        ai._guild_system_prompt = MagicMock(return_value="guild xo")
        ai._active_tools = MagicMock(side_effect=lambda t: t)
        ai._extract_http_urls = MagicMock(return_value=set())
        ai._convert_raw_xml_tool_calls = MagicMock()
        return ai

    # 1. gif_search fast-path (single LLM call, GIF embedded directly)
    ai1 = _base_ai()
    gif_tc = SimpleNamespace(id="tc_gif", function=SimpleNamespace(name="gif_search", arguments='{"query":"hug"}'))
    ai1.primary_complete = AsyncMock(
        return_value=SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="here u go", tool_calls=[gif_tc]))]
        )
    )
    ai1._run_single_tool = AsyncMock(return_value=("found gif", ["https://nekos.best/api/v2/hug/123.gif"]))
    cog1 = UserApps(MagicMock(get_cog=MagicMock(return_value=ai1)))
    inter1 = _make_interaction(user_id=301, guild_id=None, cmd_name="ai ask")
    inter1.channel_id = 7001
    inter1.followup = MagicMock(send=AsyncMock())
    inter1.response.is_done = MagicMock(return_value=True)

    await cog1._run_sfw_ai(inter1, "send a hug gif")
    assert ai1.primary_complete.await_count == 1
    ai1._run_single_tool.assert_awaited_once_with(gif_tc, is_dm=False, allowed_urls=frozenset())
    embeds1 = inter1.followup.send.call_args.kwargs.get("embeds")
    assert embeds1 and embeds1[0].image.url == "https://nekos.best/api/v2/hug/123.gif"

    # 2. web_search + follow-up text round
    ai2 = _base_ai()
    web_tc = SimpleNamespace(
        id="tc_web",
        function=SimpleNamespace(name="web_search", arguments='{"query":"python 3.14"}'),
    )
    ai2.primary_complete = AsyncMock(
        side_effect=[
            SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[web_tc]))]),
            SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="python 3.14 is out", tool_calls=None))]
            ),
        ]
    )
    ai2._run_single_tool = AsyncMock(return_value=("Python 3.14 released", []))
    cog2 = UserApps(MagicMock(get_cog=MagicMock(return_value=ai2)))
    inter2 = _make_interaction(user_id=302, guild_id=None, cmd_name="ai ask")
    inter2.channel_id = 7002
    inter2.followup = MagicMock(send=AsyncMock())
    inter2.response.is_done = MagicMock(return_value=True)

    await cog2._run_sfw_ai(inter2, "is python 3.14 out?")
    assert ai2.primary_complete.await_count == 2
    assert inter2.followup.send.call_args.kwargs.get("content") == "python 3.14 is out"

    # 3. generate_image data-URI attaches discord.File
    ai3 = _base_ai()
    img_tc = SimpleNamespace(
        id="tc_img",
        function=SimpleNamespace(name="generate_image", arguments='{"prompt":"cat"}'),
    )
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (10, 20, 30)).save(buf, format="PNG")
    data_uri = f"data:image/png;base64,{base64.b64encode(buf.getvalue()).decode('ascii')}"
    ai3.primary_complete = AsyncMock(
        side_effect=[
            SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[img_tc]))]),
            SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="drawn", tool_calls=None))]),
        ]
    )
    ai3._run_single_tool = AsyncMock(return_value=("generated", [data_uri]))
    cog3 = UserApps(MagicMock(get_cog=MagicMock(return_value=ai3)))
    inter3 = _make_interaction(user_id=303, guild_id=None, cmd_name="ai ask")
    inter3.channel_id = 7003
    inter3.followup = MagicMock(send=AsyncMock())
    inter3.response.is_done = MagicMock(return_value=True)

    await cog3._run_sfw_ai(inter3, "draw a cat")
    files3 = inter3.followup.send.call_args.kwargs.get("files")
    assert files3 and files3[0].filename == "gen_1.png"


# ── 6. Speech Bubble GIF Generation ─────────────────────────────

def test_speech_bubble_gif_renders_valid_gif():
    from cogs.user_apps import _process_speech_bubble_gif

    src = Image.new("RGBA", (128, 128), (120, 80, 200, 255))
    raw = io.BytesIO()
    src.save(raw, format="PNG")

    out_bytes = _process_speech_bubble_gif(raw.getvalue())
    assert out_bytes.startswith(b"GIF8")
    with Image.open(io.BytesIO(out_bytes)) as gif:
        assert gif.format == "GIF"
        assert gif.size == (128, 128)


# ── 7. Dashboard Admin Routes ───────────────────────────────────

def test_dashboard_dm_whitelist_and_sync_slash():
    bot = MagicMock()
    bot.guilds = []
    bot.extensions = {}
    bot.walk_commands = MagicMock(return_value=[])
    bot.user = SimpleNamespace(
        id=999,
        name="neixo",
        display_avatar=SimpleNamespace(url="https://cdn.discordapp.com/embed/avatars/0.png"),
        banner=None,
    )
    bot.fetch_user = AsyncMock(return_value=bot.user)
    bot.get_user = MagicMock(return_value=SimpleNamespace(name="friend", global_name="Friend"))
    bot.sync_slash_if_changed = AsyncMock(return_value=(True, 17, None))

    client = TestClient(create_app(bot=bot), follow_redirects=False)
    client.cookies.set(config.SESSION_COOKIE, auth.session_value(utils.CREATOR_ID))

    tok = auth.csrf_token(utils.CREATOR_ID)

    # Bad CSRF rejected
    r_bad_csrf = client.post("/admin/dm-cmd-whitelist/add", data={"csrf": "bad", "value": "12345678901234567"})
    assert r_bad_csrf.status_code == 403

    # Invalid ID rejected cleanly
    r_bad_id = client.post("/admin/dm-cmd-whitelist/add", data={"csrf": tok, "value": "abc"})
    assert r_bad_id.status_code == 303
    assert utils.get_dm_cmd_whitelist() == []

    # Add valid ID (including mention wrapper)
    r_add = client.post("/admin/dm-cmd-whitelist/add", data={"csrf": tok, "value": "<@!111222333444555666>"})
    assert r_add.status_code == 303
    assert utils.is_dm_cmd_approved("111222333444555666") is True

    # Admin page renders the approved list and Force Sync Slash button
    r_page = client.get("/admin")
    assert r_page.status_code == 200
    assert "DM Commands Approved" in r_page.text
    assert "111222333444555666" in r_page.text
    assert "Force Sync Slash" in r_page.text

    # Remove ID
    r_del = client.post("/admin/dm-cmd-whitelist/del", data={"csrf": tok, "value": "111222333444555666"})
    assert r_del.status_code == 303
    assert utils.is_dm_cmd_approved("111222333444555666") is False

    # Force sync button triggers sync_slash_if_changed(force=True)
    r_sync = client.post("/admin/sync-slash", data={"csrf": tok})
    assert r_sync.status_code == 303
    bot.sync_slash_if_changed.assert_awaited_once_with(force=True)
