import threading
from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def isolate_data_dir(monkeypatch, tmp_path):
    import utils as u

    u._local = threading.local()
    data_dir = tmp_path / 'data'
    data_dir.mkdir()
    monkeypatch.setattr('utils.DATA_DIR', str(data_dir))
    monkeypatch.setattr('utils.DB_FILE', str(data_dir / 'bot.db'))
    monkeypatch.setattr('utils._db_initialized', False)
    for cache_attr in ['_config_cache', '_ignore_cache', '_dm_whitelist_cache', '_aliases_cache']:
        monkeypatch.setattr(f'utils.{cache_attr}', None)
    for time_attr in ['_config_cache_time', '_ignore_cache_time', '_dm_whitelist_cache_time', '_aliases_cache_time']:
        monkeypatch.setattr(f'utils.{time_attr}', 0)
    u.init_files()
    # leveling_settings is created by Leveling.cog_load(), which tests never
    # call — create it here so the level-branch tests hit a real table.
    with u._db() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS leveling_settings ("
            "guild_id TEXT PRIMARY KEY, "
            "notifications_enabled INTEGER DEFAULT 1, "
            "disabled INTEGER DEFAULT 0)"
        )


def test_disabled_empty_by_default():
    from utils import get_disabled_commands

    assert get_disabled_commands(111) == []


def test_add_and_get_disabled():
    from utils import add_disabled_command, get_disabled_commands

    add_disabled_command(111, 'welcome test')
    add_disabled_command(111, 'rtop')
    add_disabled_command(222, 'snipe')
    assert get_disabled_commands(111) == ['welcome test', 'rtop']
    assert get_disabled_commands(222) == ['snipe']


def test_remove_disabled():
    from utils import add_disabled_command, get_disabled_commands, remove_disabled_command

    add_disabled_command(111, 'rtop')
    remove_disabled_command(111, 'rtop')
    assert get_disabled_commands(111) == []
    remove_disabled_command(111, 'never-added')
    assert get_disabled_commands(111) == []


def test_is_command_disabled_exact_and_prefix():
    from utils import add_disabled_command, is_command_disabled

    add_disabled_command(111, 'welcome')
    assert is_command_disabled(111, 'welcome') is True
    assert is_command_disabled(111, 'welcome test') is True
    assert is_command_disabled(111, 'welcometest') is False
    assert is_command_disabled(222, 'welcome') is False


def test_is_command_disabled_multiword_name():
    from utils import add_disabled_command, is_command_disabled

    add_disabled_command(111, 'welcome test')
    assert is_command_disabled(111, 'welcome test') is True
    assert is_command_disabled(111, 'welcome test setup') is True
    assert is_command_disabled(111, 'welcome') is False


class FakeCtx:
    def __init__(self, guild_id=111, owner_id=99, author_id=123456789, send_to=None):
        self.guild = SimpleNamespace(id=guild_id, owner_id=owner_id)
        self.author = SimpleNamespace(id=author_id)
        self.message = SimpleNamespace(add_reaction=self._react)
        self.sent = []
        self.reacted = []

    async def _react(self, emoji):
        self.reacted.append(emoji)

    async def send(self, *a, **k):
        self.sent.append((a, k))
        return self.sent[-1]


def _make_cog(bot_commands=None):
    from cogs.admin import AdminCog

    lvl_mock = SimpleNamespace(_leveling_disabled=False)
    cog = AdminCog(None)
    cog.bot = SimpleNamespace(
        get_command=lambda n: bot_commands.get(n) if bot_commands else None,
        get_cog=lambda n: lvl_mock if n == "Leveling" else None,
    )
    cog.lvl_mock = lvl_mock
    cog.disable_cmd.cog = cog
    cog.enable_cmd.cog = cog
    return cog


async def test_disable_unknown_command():
    cog = _make_cog()
    ctx = FakeCtx()
    await cog.disable_cmd(ctx, command="nonexistent")
    assert ctx.sent[0][0][0] == "-# no command called that"


async def test_disable_exempt_commands():
    for name in ("disable", "enable", "help"):
        cog = _make_cog()
        ctx = FakeCtx()
        await cog.disable_cmd(ctx, command=name)
        assert ctx.sent[0][0][0] == "-# can't disable that"


async def test_disable_requires_permission():
    cog = _make_cog({"rtop": SimpleNamespace(qualified_name="rtop")})
    ctx = FakeCtx(owner_id=99, author_id=123)  # author is not owner, not creator
    await cog.disable_cmd(ctx, command="rtop")
    assert ctx.sent[0][0][0] == "-# no perms"


async def test_disable_subcommand_full_name():
    from utils import get_disabled_commands

    cmd = SimpleNamespace(qualified_name="welcome test")
    cog = _make_cog({"welcome test": cmd})
    ctx = FakeCtx(owner_id=99, author_id=99)
    await cog.disable_cmd(ctx, command="welcome test")
    assert get_disabled_commands(111) == ["welcome test"]
    assert ctx.reacted == ["<:redlotus:1263556248310386800>"]


async def test_enable_removes_from_list():
    from utils import add_disabled_command, get_disabled_commands

    add_disabled_command(111, "rtop")
    cmd = SimpleNamespace(qualified_name="rtop")
    cog = _make_cog({"rtop": cmd})
    ctx = FakeCtx(owner_id=99, author_id=99)
    await cog.enable_cmd(ctx, command="rtop")
    assert get_disabled_commands(111) == []
    assert ctx.reacted == ["<:pinklotus:1263556545686405170>"]


async def test_disable_no_args_lists():
    from utils import add_disabled_command

    add_disabled_command(111, "welcome test")
    add_disabled_command(111, "rtop")
    cog = _make_cog()
    ctx = FakeCtx(owner_id=99, author_id=99)
    await cog.disable_cmd(ctx)
    assert ctx.sent[0][0][0] == "-# disabled here: .welcome test, .rtop"


async def test_disable_level_routes_to_system_flag():
    cog = _make_cog()
    cog.lvl_mock._disabled_guilds = set()
    ctx = FakeCtx(author_id=123456789)  # CREATOR_ID from conftest
    await cog.disable_cmd(ctx, command="level")
    assert str(ctx.guild.id) in cog.lvl_mock._disabled_guilds
    from utils import _db
    with _db() as conn:
        row = conn.execute("SELECT disabled FROM leveling_settings WHERE guild_id = ?", (str(ctx.guild.id),)).fetchone()
        assert row and row[0] == 1


async def test_enable_level_routes_to_system_flag():
    cog = _make_cog()
    cog.lvl_mock._disabled_guilds = {str(111)}
    ctx = FakeCtx(author_id=123456789)
    await cog.enable_cmd(ctx, command="level")
    assert str(ctx.guild.id) not in cog.lvl_mock._disabled_guilds
    from utils import _db
    with _db() as conn:
        row = conn.execute("SELECT disabled FROM leveling_settings WHERE guild_id = ?", (str(ctx.guild.id),)).fetchone()
        assert row and row[0] == 0


async def test_disable_whitelist_allowed():
    from utils import CONFIG_FILE, get_disabled_commands, save_json

    save_json(CONFIG_FILE, {str(111): {"whitelist": ["42"]}})
    cog = _make_cog({"rtop": SimpleNamespace(qualified_name="rtop")})
    ctx = FakeCtx(owner_id=99, author_id=42)  # not owner/creator — whitelisted
    await cog.disable_cmd(ctx, command="rtop")
    assert get_disabled_commands(111) == ["rtop"]
    assert ctx.reacted == ["<:redlotus:1263556248310386800>"]
    assert not ctx.sent


async def test_disable_alias_stores_canonical_name():
    import inspect
    import discord
    from discord.ext import commands
    from cogs.admin import AdminCog

    bot = commands.Bot(command_prefix='.', intents=discord.Intents.all())
    res = bot.add_cog(AdminCog(bot))
    if inspect.isawaitable(res):
        await res
    cog = bot.get_cog('Admin')
    ctx = FakeCtx(owner_id=99, author_id=99)
    cmd_mock = SimpleNamespace(qualified_name="levelleaderboard")
    bot.get_command = lambda n: cmd_mock if n in ("levelleaderboard", "llb") else None
    await cog.disable_cmd(ctx, command="llb")
    from utils import get_disabled_commands

    assert get_disabled_commands(111) == ['levelleaderboard']
    assert ctx.reacted == ["<:redlotus:1263556248310386800>"]


async def test_help_collect_cog_owner_does_not_hide_public_commands_and_alias_no_leak():
    from unittest.mock import AsyncMock
    import discord
    from discord.ext import commands
    import cogs.help as help_mod
    from utils import ALIASES_FILE, help_meta, save_json_strict

    help_mod._invalidate_collect_cache()
    bot = commands.Bot(command_prefix=".", intents=discord.Intents.none(), help_command=None)
    # Empty bot should not poison _collect_cache
    cats_empty, _ = help_mod._collect(bot, is_owner=False, is_wl=False, has_admin=False)
    assert cats_empty == {}
    assert help_mod._collect_cache == {}

    class OwnerProfileCog(commands.Cog):
        COG_META = {"category": "profile", "label": "Profile", "desc": "Profile tools", "owner": True}

        @commands.command(name="userinfo")
        @help_meta(usage=".userinfo", desc="Shows User Info", section="User")
        async def userinfo(self, ctx):
            pass

        @commands.command(name="setavatar")
        @help_meta(usage=".setavatar", desc="Set bot avatar", section="Bot", owner=True)
        async def setavatar(self, ctx):
            pass

        @commands.command(name="secretop", hidden=True)
        async def secretop(self, ctx):
            pass

    await bot.add_cog(OwnerProfileCog(bot))
    await bot.add_cog(help_mod.HelpCog(bot))

    # Public user sees .userinfo (desc lowercased), does not see .setavatar
    cats, idx = help_mod._collect(
        bot, is_owner=False, is_wl=False, has_admin=False, is_creator=False, is_guild_owner=False
    )
    assert "userinfo" in idx
    assert idx["userinfo"]["desc"] == "shows user info"
    assert "setavatar" not in idx
    assert "profile" in cats

    # Legacy is_creator=None + is_owner=True sees creator command (no `and False` bug)
    help_mod._invalidate_collect_cache()
    _, owner_idx = help_mod._collect(bot, is_owner=True, is_wl=False, has_admin=False)
    assert "setavatar" in owner_idx

    # Alias pointing to hidden/undocumented command must not leak via .help <alias>
    save_json_strict(ALIASES_FILE, {"sneaky": "secretop"})
    help_cog = bot.get_cog("Help")
    ctx = SimpleNamespace(
        guild=SimpleNamespace(id=111, owner_id=99),
        author=SimpleNamespace(id=555, mention="<@555>", guild_permissions=SimpleNamespace(administrator=False)),
        send=AsyncMock(),
    )
    await help_cog.help_command.callback(help_cog, ctx, command="sneaky")
    ctx.send.assert_awaited_once()
    sent_text = ctx.send.call_args.args[0]
    assert "not found" in sent_text
    assert "secretop" not in sent_text


async def test_neixo_core_settings_and_slash_shim(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    import discord
    from discord.ext import commands
    import neixo

    monkeypatch.setattr(neixo.bot, "loop", asyncio.get_running_loop())
    assert neixo.bot._connection.max_messages == 250
    assert neixo.bot.intents.presences is True
    assert neixo.bot.intents.members is True

    # Ensure _invoke_prefix_shim invokes command without channel.send spam and sets author
    captured = {}

    @commands.command(name="_shim_probe")
    async def _shim_probe(ctx, *, arg: str = ""):
        captured["author_id"] = ctx.author.id
        captured["msg_author_id"] = ctx.message.author.id
        captured["arg"] = arg
        await ctx.send(f"ok:{arg}")

    neixo.bot.add_command(_shim_probe)
    try:
        interaction = MagicMock(spec=discord.Interaction)
        interaction.id = 999001
        interaction.message = None
        interaction.client = neixo.bot
        interaction.user = MagicMock(id=424242)
        interaction.guild_id = 111
        interaction.guild = MagicMock(id=111)
        interaction.channel_id = 222
        interaction.channel = MagicMock(id=222, send=AsyncMock())
        interaction.data = {"type": 1}
        interaction.namespace = []
        interaction.command = MagicMock(name="_shim_probe")
        interaction.command_failed = False
        interaction._state = MagicMock()
        interaction.is_expired.return_value = False
        interaction.response = MagicMock()
        interaction.response.is_done = MagicMock(side_effect=[False, True])
        interaction.response.defer = AsyncMock()
        interaction.followup = MagicMock()
        interaction.followup.send = AsyncMock(return_value=MagicMock())

        await neixo._invoke_prefix_shim(interaction, "_shim_probe", "hello world", ephemeral=True, defer=True)
        interaction.channel.send.assert_not_called()
        assert captured == {"author_id": 424242, "msg_author_id": 424242, "arg": "hello world"}
        interaction.followup.send.assert_awaited_once()
        assert interaction.followup.send.call_args.kwargs.get("ephemeral") is True
    finally:
        neixo.bot.remove_command("_shim_probe")
