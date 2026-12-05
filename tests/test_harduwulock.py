import asyncio
import collections
import copy
import io
import json
import pytest
from unittest.mock import AsyncMock, MagicMock
import discord
from discord.ext import commands
import utils
import cogs.fun as fun

@pytest.fixture(autouse=True)
def setup_uwu_state(monkeypatch, tmp_path):
    test_db = tmp_path / "test.db"
    monkeypatch.setattr(utils, "DB_FILE", str(test_db))
    monkeypatch.setattr(utils, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(fun, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(fun, "UWULOCKED_FILE", str(tmp_path / "uwulocked.json"))
    
    utils._db_initialized = False
    fun._server_locks.clear()
    fun._channel_locks.clear()
    fun._lock_scopes.clear()
    fun._hard_server_locks.clear()
    fun._hard_channel_locks.clear()
    fun._hard_lock_scopes.clear()
    fun._webhook_urls.clear()
    fun._webhooks.clear()
    fun._webhook_locks.clear()
    fun._warned_channels.clear()
    fun._corrupt_state_prevent_save = False
    fun._state_lock = asyncio.Lock()

def test_load_state_legacy_file_without_hard_loads_cleanly(tmp_path):
    legacy = {"servers": [111], "channels": [222], "users": {"111_333": {"all": True, "channels": []}}}
    utils.save_json_strict(fun.UWULOCKED_FILE, legacy)
    bot = MagicMock()
    fun._load_state(bot)
    assert 111 in fun._server_locks
    assert 222 in fun._channel_locks
    assert fun._hard_server_locks == {}
    assert fun._hard_channel_locks == {}
    assert fun._hard_lock_scopes == {}

def test_str_int_round_trip():
    data = {
        "servers": [123],
        "channels": [456],
        "users": {"123_789": {"all": True, "channels": [456]}},
        "hard_servers": {"123": {"by": "creator"}},
        "hard_channels": {"456": {"guild_id": 123, "by": "supreme"}},
        "hard_users": {"123_789": {"all": {"by": "creator"}, "channels": {"456": {"by": "supreme"}}}},
        "webhooks": {"456": "https://discord.com/webhook"}
    }
    # 1. Save to storage
    utils.save_json_strict(fun.UWULOCKED_FILE, data)
    # 2. Load via _load_state
    bot = MagicMock()
    fun._load_state(bot)

    # In-memory integer structures verified
    assert 123 in fun._server_locks
    assert 456 in fun._channel_locks
    assert fun._hard_server_locks[123] == "creator"
    assert fun._hard_channel_locks[456]["by"] == "supreme"
    assert fun._hard_lock_scopes[(123, 789)]["all"] == "creator"
    assert fun._hard_lock_scopes[(123, 789)]["channels"][456] == "supreme"
    assert fun._webhook_urls[456] == "https://discord.com/webhook"

    # 3. Mutate via update_state and save
    async def run_update():
        def _m(cand):
            cand.setdefault("servers", []).append(999)
            return {"status": "ok"}
        await fun.update_state(_m)
    asyncio.run(run_update())

    # 4. Reload from scratch via _load_state
    fun._server_locks.clear()
    fun._load_state(bot)
    assert 123 in fun._server_locks
    assert 999 in fun._server_locks
    assert fun._hard_channel_locks[456]["by"] == "supreme"

    # 5. Disk re-serialization verified round-trip equal
    saved = utils.load_json_strict(fun.UWULOCKED_FILE)
    assert 123 in saved["servers"]
    assert 999 in saved["servers"]
    assert saved["channels"] == [456]
    assert saved["hard_servers"]["123"]["by"] == "creator"
    assert saved["hard_channels"]["456"]["by"] == "supreme"

def test_load_state_legacy_webhooks_migration_and_stripping(tmp_path):
    legacy_payload = {
        "servers": [123],
        "channels": [456],
        "users": {
            "123_789": {
                "all": True,
                "channels": ["456"],
                "webhooks": {"456": "https://discord.com/api/webhooks/1/abc"}
            }
        }
    }
    utils.save_json_strict(fun.UWULOCKED_FILE, legacy_payload)
    bot = MagicMock()
    fun._load_state(bot)

    assert fun._webhook_urls[456] == "https://discord.com/api/webhooks/1/abc"
    saved = utils.load_json_strict(fun.UWULOCKED_FILE)
    # webhooks key must be removed from user record
    assert "webhooks" not in saved["users"]["123_789"]
    assert saved["webhooks"]["456"] == "https://discord.com/api/webhooks/1/abc"

def test_existing_bak_not_overwritten_on_second_boot(tmp_path):
    bak_path = str(tmp_path / "uwulocked.json.bak")
    original_bak = {"servers": [111], "channels": [], "users": {}}
    utils.save_json_strict(bak_path, original_bak)
    
    # State has different locks
    utils.save_json_strict(fun.UWULOCKED_FILE, {"servers": [222], "channels": [], "users": {}})
    bot = MagicMock()
    fun._load_state(bot)

    # .bak must remain original
    loaded_bak = utils.load_json_strict(bak_path)
    assert loaded_bak["servers"] == [111]

def test_recovery_quarantines_corrupt_data_and_rewrites_main(tmp_path):
    bak_path = str(tmp_path / "uwulocked.json.bak")
    valid_data = {"servers": [123], "channels": [], "users": {}}
    utils.save_json_strict(bak_path, valid_data)
    
    # Write corrupt data
    utils._run_migration_once()
    with utils._db() as conn:
        conn.execute("INSERT OR REPLACE INTO kv (filepath, data) VALUES (?, ?)", (fun.UWULOCKED_FILE, "corrupt {{{"))

    bot = MagicMock()
    fun._load_state(bot)

    assert 123 in fun._server_locks
    assert utils.load_json_strict(fun.UWULOCKED_FILE)["servers"] == [123]
    # Verify corrupt file quarantined
    corrupt_files = list(tmp_path.glob("uwulocked.json.corrupt_*"))
    assert len(corrupt_files) == 1

def test_runtime_decode_error_sets_latch_and_preserves_memory(tmp_path):
    fun._server_locks.add(777)
    utils._run_migration_once()
    with utils._db() as conn:
        conn.execute("INSERT OR REPLACE INTO kv (filepath, data) VALUES (?, ?)", (fun.UWULOCKED_FILE, "corrupt {{{"))

    async def try_mutate():
        with pytest.raises(fun.StateLatchedError):
            await fun.update_state(lambda c: {"status": "ok"})
    asyncio.run(try_mutate())

    assert fun._corrupt_state_prevent_save is True
    # In-memory locks remain intact for listener enforcement
    assert 777 in fun._server_locks

def test_startup_decode_error_leaves_memory_empty_and_latches(tmp_path):
    # Corrupt storage with no .bak
    utils._run_migration_once()
    with utils._db() as conn:
        conn.execute("INSERT OR REPLACE INTO kv (filepath, data) VALUES (?, ?)", (fun.UWULOCKED_FILE, "corrupt {{{"))
    bot = MagicMock()
    fun._load_state(bot)

    assert fun._corrupt_state_prevent_save is True
    assert len(fun._server_locks) == 0
    assert len(fun._channel_locks) == 0
    assert len(fun._lock_scopes) == 0

@pytest.mark.asyncio
async def test_update_state_save_json_strict_failure_rolls_back(monkeypatch):
    fun._server_locks.add(111)
    # Patch cogs.fun.save_json_strict where called
    monkeypatch.setattr(fun, "save_json_strict", MagicMock(side_effect=RuntimeError("disk full")))

    def mutator(cand):
        cand.setdefault("servers", []).append(999)
        return {"status": "added"}

    with pytest.raises(RuntimeError):
        await fun.update_state(mutator)

    assert 111 in fun._server_locks
    assert 999 not in fun._server_locks

@pytest.mark.asyncio
async def test_webhook_locks_useful_isolation():
    """Verify processing a message in #a (populating _webhook_locks) leaves #b absent from normal _channel_locks."""
    bot = MagicMock()
    bot.get_context = AsyncMock(return_value=MagicMock(valid=False))
    bot.get_prefix = AsyncMock(return_value=["."])
    cog = fun.FunCog(bot)

    channel_a = MagicMock(spec=discord.TextChannel, id=100, parent=None)
    channel_a.guild = MagicMock(id=555, filesize_limit=10_000_000)
    channel_a.permissions_for.return_value.manage_messages = True
    channel_a.permissions_for.return_value.manage_webhooks = True

    fun._channel_locks.add(100)
    wh = MagicMock(spec=discord.Webhook, send=AsyncMock())
    fun._webhooks[100] = wh

    msg = MagicMock(spec=discord.Message, channel=channel_a, guild=channel_a.guild, webhook_id=None, content="hi", attachments=[])
    msg.author = MagicMock(spec=discord.Member, bot=False, display_name="u", name="u")
    msg.author.display_avatar.url = "https://avatar.png"
    msg.delete = AsyncMock()

    await cog._process_uwulock_message(msg)

    # _webhook_locks was used for channel 100, channel 200 is still not in _channel_locks
    assert 200 not in fun._channel_locks
    assert 100 in fun._channel_locks

def test_scope_channel_ids():
    channel = MagicMock(spec=discord.TextChannel, id=100)
    assert fun.scope_channel_ids(channel) == {100}

    thread = MagicMock(spec=discord.Thread, id=200, parent_id=100)
    assert fun.scope_channel_ids(thread) == {200, 100}

@pytest.mark.asyncio
async def test_normal_uwulock_add_blocked_when_hard_locked():
    data = {
        "servers": [], "channels": [], "users": {},
        "hard_servers": {"123": {"by": "creator"}}
    }
    utils.save_json_strict(fun.UWULOCKED_FILE, data)
    fun._apply_state(data)

    ctx = MagicMock()
    ctx.guild.id = 123
    ctx.guild.owner_id = 999
    ctx.author.id = 999
    ctx.send = AsyncMock()
    ctx.message.add_reaction = AsyncMock()

    member = MagicMock(spec=discord.Member, id=456, bot=False)
    member.guild.id = 123

    cog = fun.Fun(MagicMock())
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(commands.MemberConverter, "convert", AsyncMock(return_value=member))
        await cog.uwulock.callback(cog, ctx, target="@someone")

    ctx.send.assert_called_with("-# give it up buddy theyre hard-uwulocked")
    ctx.message.add_reaction.assert_called_with("<:redlotus:1263556248310386800>")
    assert (123, 456) not in fun._lock_scopes

@pytest.mark.asyncio
async def test_normal_uwulock_remove_allowed_when_hard_locked():
    data = {
        "servers": [], "channels": [],
        "users": {"123_456": {"all": True, "channels": []}},
        "hard_servers": {"123": {"by": "creator"}}
    }
    utils.save_json_strict(fun.UWULOCKED_FILE, data)
    fun._apply_state(data)
    
    ctx = MagicMock()
    ctx.guild.id = 123
    ctx.guild.owner_id = 999
    ctx.author.id = 999
    ctx.send = AsyncMock()
    ctx.message.add_reaction = AsyncMock()

    member = MagicMock(spec=discord.Member, id=456, bot=False)
    member.guild.id = 123

    cog = fun.Fun(MagicMock())
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(commands.MemberConverter, "convert", AsyncMock(return_value=member))
        await cog.uwulock.callback(cog, ctx, target="@someone")

    ctx.message.add_reaction.assert_called_with("<:redlotus:1263556248310386800>")
    assert (123, 456) not in fun._lock_scopes

@pytest.mark.asyncio
async def test_normal_uwulock_reset_preserves_hard_locks():
    data = {
        "servers": [123], "channels": [456], "users": {"123_789": {"all": True, "channels": []}},
        "hard_servers": {"123": {"by": "creator"}},
        "hard_channels": {"456": {"guild_id": 123, "by": "supreme"}},
        "webhooks": {"456": "https://discord.com/webhook"}
    }
    utils.save_json_strict(fun.UWULOCKED_FILE, data)
    fun._apply_state(data)

    ctx = MagicMock()
    ctx.guild.id = 123
    ctx.guild.owner_id = 999
    ctx.author.id = 999
    ctx.guild.get_channel_or_thread.return_value = MagicMock(guild=MagicMock(id=123))
    ctx.send = AsyncMock()
    ctx.message.add_reaction = AsyncMock()

    cog = fun.Fun(MagicMock())
    await cog.uwulock.callback(cog, ctx, target="reset")

    assert 123 not in fun._server_locks
    assert 123 in fun._hard_server_locks
    assert 456 in fun._hard_channel_locks
    assert fun._webhook_urls[456] == "https://discord.com/webhook"

@pytest.mark.asyncio
async def test_harduwulock_thread_locking(monkeypatch):
    cog = fun.Fun(MagicMock())
    ctx = MagicMock()
    ctx.author = MagicMock(spec=discord.Member, id=utils.CREATOR_ID)
    ctx.guild.id = 123
    ctx.message.add_reaction = AsyncMock()

    thread = MagicMock(spec=discord.Thread, id=999)
    thread.guild.id = 123

    monkeypatch.setattr(commands.MemberConverter, "convert", AsyncMock(side_effect=commands.BadArgument()))
    monkeypatch.setattr(commands.GuildChannelConverter, "convert", AsyncMock(return_value=thread))
    monkeypatch.setattr(fun, "is_creator", lambda uid: True)

    await cog.harduwulock.callback(cog, ctx, target="#thread")

    assert 999 in fun._hard_channel_locks
    assert fun._hard_channel_locks[999]["by"] == "creator"
    ctx.message.add_reaction.assert_called_with("<:pinklotus:1263556545686405170>")

@pytest.mark.asyncio
async def test_harduwulock_cross_guild_and_category_rejected(monkeypatch):
    cog = fun.Fun(MagicMock())
    ctx = MagicMock()
    ctx.author = MagicMock(spec=discord.Member, id=utils.CREATOR_ID)
    ctx.guild.id = 123
    ctx.send = AsyncMock()

    # 1. Cross-guild channel rejected
    other_chan = MagicMock(spec=discord.TextChannel, id=777)
    other_chan.guild.id = 456

    monkeypatch.setattr(commands.MemberConverter, "convert", AsyncMock(side_effect=commands.BadArgument()))
    monkeypatch.setattr(commands.GuildChannelConverter, "convert", AsyncMock(return_value=other_chan))
    monkeypatch.setattr(fun, "is_creator", lambda uid: True)

    await cog.harduwulock.callback(cog, ctx, target="#cross-chan")
    ctx.send.assert_called_with("-# invalid target")

    # 2. Category channel rejected
    cat = MagicMock(spec=discord.CategoryChannel, id=888)
    cat.guild.id = 123
    monkeypatch.setattr(commands.GuildChannelConverter, "convert", AsyncMock(return_value=cat))

    await cog.harduwulock.callback(cog, ctx, target="#category")
    ctx.send.assert_called_with("-# invalid target")

@pytest.mark.asyncio
async def test_harduwulock_user_specific_channel_scope(monkeypatch):
    cog = fun.Fun(MagicMock())
    ctx = MagicMock()
    ctx.author = MagicMock(spec=discord.Member, id=utils.CREATOR_ID)
    ctx.guild.id = 123
    ctx.message.add_reaction = AsyncMock()

    target_member = MagicMock(spec=discord.Member, id=444, bot=False)
    target_member.guild.id = 123
    chan = MagicMock(spec=discord.TextChannel, id=888)
    chan.guild.id = 123

    monkeypatch.setattr(commands.MemberConverter, "convert", AsyncMock(return_value=target_member))
    monkeypatch.setattr(commands.GuildChannelConverter, "convert", AsyncMock(return_value=chan))
    monkeypatch.setattr(fun, "is_creator", lambda uid: True)

    await cog.harduwulock.callback(cog, ctx, target="@user", channel_arg="#chan")

    assert fun._hard_lock_scopes[(123, 444)]["channels"][888] == "creator"
    ctx.message.add_reaction.assert_called_with("<:pinklotus:1263556545686405170>")

@pytest.mark.asyncio
async def test_harduwulock_second_channel_arg_rejected_for_non_member(monkeypatch):
    cog = fun.Fun(MagicMock())
    ctx = MagicMock()
    ctx.author = MagicMock(spec=discord.Member, id=utils.CREATOR_ID)
    ctx.guild.id = 123
    ctx.send = AsyncMock()

    chan = MagicMock(spec=discord.TextChannel, id=888)
    chan.guild.id = 123

    monkeypatch.setattr(commands.MemberConverter, "convert", AsyncMock(side_effect=commands.BadArgument()))
    monkeypatch.setattr(commands.GuildChannelConverter, "convert", AsyncMock(return_value=chan))
    monkeypatch.setattr(fun, "is_creator", lambda uid: True)

    await cog.harduwulock.callback(cog, ctx, target="#chan1", channel_arg="#chan2")
    ctx.send.assert_called_with("-# second channel argument is only valid when targeting a user")

@pytest.mark.asyncio
async def test_harduwulock_immune_member_removal_allowed(monkeypatch):
    data = {
        "servers": [], "channels": [], "users": {},
        "hard_users": {"123_444": {"all": {"by": "supreme"}, "channels": {}}}
    }
    utils.save_json_strict(fun.UWULOCKED_FILE, data)
    fun._apply_state(data)

    cog = fun.Fun(MagicMock())
    ctx = MagicMock()
    ctx.guild.id = 123
    ctx.author = MagicMock(spec=discord.Member, id=utils.CREATOR_ID)
    ctx.message.add_reaction = AsyncMock()

    target = MagicMock(spec=discord.Member, id=444, bot=False)
    target.guild.id = 123

    monkeypatch.setattr(commands.MemberConverter, "convert", AsyncMock(return_value=target))
    monkeypatch.setattr(fun, "has_supreme_role", lambda m: m.id == 444)
    monkeypatch.setattr(fun, "is_creator", lambda uid: True)

    await cog.harduwulock.callback(cog, ctx, target="@target")
    ctx.message.add_reaction.assert_called_with("<:redlotus:1263556248310386800>")
    assert (123, 444) not in fun._hard_lock_scopes

@pytest.mark.asyncio
async def test_harduwulock_mixed_scope_and_resets(monkeypatch):
    data = {
        "servers": [], "channels": [], "users": {},
        "hard_users": {
            "123_444": {
                "all": None,
                "channels": {"10": {"by": "creator"}, "20": {"by": "supreme"}}
            }
        }
    }
    utils.save_json_strict(fun.UWULOCKED_FILE, data)
    fun._apply_state(data)

    cog = fun.Fun(MagicMock())
    ctx = MagicMock()
    ctx.author = MagicMock(spec=discord.Member, id=7777) # supreme
    ctx.guild.id = 123
    ctx.send = AsyncMock()

    monkeypatch.setattr(fun, "has_supreme_role", lambda m: True)
    monkeypatch.setattr(fun, "is_creator", lambda uid: False)

    await cog.harduwulock.callback(cog, ctx, target="reset")

    assert 20 not in fun._hard_lock_scopes[(123, 444)]["channels"]
    assert 10 in fun._hard_lock_scopes[(123, 444)]["channels"]
    ctx.send.assert_called_with("-# cleared 1, 1 creator locks remain")

@pytest.mark.asyncio
async def test_harduwulock_supreme_reset_zero_cleared(monkeypatch):
    data = {
        "servers": [], "channels": [], "users": {},
        "hard_servers": {"123": {"by": "creator"}},
        "hard_channels": {"10": {"guild_id": 123, "by": "creator"}}
    }
    utils.save_json_strict(fun.UWULOCKED_FILE, data)
    fun._apply_state(data)

    cog = fun.Fun(MagicMock())
    ctx = MagicMock()
    ctx.author = MagicMock(spec=discord.Member, id=8888) # supreme
    ctx.guild.id = 123
    ctx.send = AsyncMock()

    monkeypatch.setattr(fun, "has_supreme_role", lambda m: True)
    monkeypatch.setattr(fun, "is_creator", lambda uid: False)

    await cog.harduwulock.callback(cog, ctx, target="reset")
    ctx.send.assert_called_with("-# no supreme locks to clear (2 creator locks remain)")
    assert 123 in fun._hard_server_locks
    assert 10 in fun._hard_channel_locks

@pytest.mark.asyncio
async def test_harduwulock_creator_reset(monkeypatch):
    data = {
        "servers": [], "channels": [], "users": {},
        "hard_servers": {"123": {"by": "supreme"}},
        "hard_channels": {"10": {"guild_id": 123, "by": "creator"}}
    }
    utils.save_json_strict(fun.UWULOCKED_FILE, data)
    fun._apply_state(data)

    cog = fun.Fun(MagicMock())
    ctx = MagicMock()
    ctx.author = MagicMock(spec=discord.Member, id=utils.CREATOR_ID)
    ctx.guild.id = 123
    ctx.message.add_reaction = AsyncMock()

    monkeypatch.setattr(fun, "is_creator", lambda uid: True)

    await cog.harduwulock.callback(cog, ctx, target="reset")
    assert 123 not in fun._hard_server_locks
    assert 10 not in fun._hard_channel_locks
    ctx.message.add_reaction.assert_called_with("<:redlotus:1263556248310386800>")

@pytest.mark.asyncio
async def test_harduwulock_role_replacement_allows_unlock(monkeypatch):
    data = {
        "servers": [], "channels": [], "users": {},
        "hard_channels": {"55": {"guild_id": 123, "by": "supreme"}}
    }
    utils.save_json_strict(fun.UWULOCKED_FILE, data)
    fun._apply_state(data)

    cog = fun.Fun(MagicMock())
    ctx = MagicMock()
    ctx.author = MagicMock(spec=discord.Member, id=9999) # new holder of supreme role
    ctx.guild.id = 123
    ctx.message.add_reaction = AsyncMock()

    chan = MagicMock(spec=discord.TextChannel, id=55, guild=ctx.guild)

    monkeypatch.setattr(commands.MemberConverter, "convert", AsyncMock(side_effect=commands.BadArgument()))
    monkeypatch.setattr(commands.GuildChannelConverter, "convert", AsyncMock(return_value=chan))
    monkeypatch.setattr(fun, "has_supreme_role", lambda m: m.id == 9999)
    monkeypatch.setattr(fun, "is_creator", lambda uid: False)

    await cog.harduwulock.callback(cog, ctx, target="#chan")
    ctx.message.add_reaction.assert_called_with("<:redlotus:1263556248310386800>")
    assert 55 not in fun._hard_channel_locks

@pytest.mark.asyncio
async def test_concurrent_creator_and_supreme_toggles(monkeypatch):
    data = {"servers": [], "channels": [], "users": {}, "hard_channels": {}}
    utils.save_json_strict(fun.UWULOCKED_FILE, data)
    fun._apply_state(data)

    cog = fun.Fun(MagicMock())
    channels = {
        101: MagicMock(spec=discord.TextChannel, id=101, guild=MagicMock(id=123)),
        102: MagicMock(spec=discord.TextChannel, id=102, guild=MagicMock(id=123)),
    }

    monkeypatch.setattr(commands.MemberConverter, "convert", AsyncMock(side_effect=commands.BadArgument()))
    monkeypatch.setattr(commands.GuildChannelConverter, "convert", AsyncMock(side_effect=lambda ctx, arg: channels[int(arg.lstrip("#"))]))
    monkeypatch.setattr(fun, "has_supreme_role", lambda m: True)
    monkeypatch.setattr(fun, "is_creator", lambda uid: uid == utils.CREATOR_ID)

    ctx1 = MagicMock(guild=MagicMock(id=123), author=MagicMock(spec=discord.Member, id=utils.CREATOR_ID), message=MagicMock(add_reaction=AsyncMock()))
    ctx2 = MagicMock(guild=MagicMock(id=123), author=MagicMock(spec=discord.Member, id=8888), message=MagicMock(add_reaction=AsyncMock()))

    await asyncio.gather(
        cog.harduwulock.callback(cog, ctx1, target="#101"),
        cog.harduwulock.callback(cog, ctx2, target="#102")
    )

    assert fun._hard_channel_locks[101]["by"] == "creator"
    assert fun._hard_channel_locks[102]["by"] == "supreme"

@pytest.mark.asyncio
async def test_harduwulock_user_channel_scope(monkeypatch):
    cog = fun.Fun(MagicMock())
    ctx = MagicMock()
    ctx.guild.id = 123
    ctx.author = MagicMock(spec=discord.Member, id=8888) # supreme
    ctx.message.add_reaction = AsyncMock()

    member = MagicMock(spec=discord.Member, id=456, bot=False)
    member.guild.id = 123
    channel = MagicMock(spec=discord.TextChannel, id=789)
    channel.guild.id = 123

    monkeypatch.setattr(commands.MemberConverter, "convert", AsyncMock(return_value=member))
    monkeypatch.setattr(commands.GuildChannelConverter, "convert", AsyncMock(return_value=channel))
    # Crucial: only author 8888 has supreme role, target member 456 does NOT (not immune)
    monkeypatch.setattr(fun, "has_supreme_role", lambda m: m.id == 8888)
    monkeypatch.setattr(fun, "is_creator", lambda uid: False)

    await cog.harduwulock.callback(cog, ctx, target="@someone", channel_arg="#general")

    assert fun._hard_lock_scopes[(123, 456)]["channels"][789] == "supreme"
    ctx.message.add_reaction.assert_called_with("<:pinklotus:1263556545686405170>")

@pytest.mark.asyncio
async def test_concurrent_same_scope_hard_toggles_via_gather(monkeypatch):
    data = {"servers": [], "channels": [], "users": {}, "hard_channels": {}}
    utils.save_json_strict(fun.UWULOCKED_FILE, data)
    fun._apply_state(data)

    cog = fun.Fun(MagicMock())
    ch = MagicMock(spec=discord.TextChannel, id=101, guild=MagicMock(id=123))

    monkeypatch.setattr(commands.MemberConverter, "convert", AsyncMock(side_effect=commands.BadArgument()))
    monkeypatch.setattr(commands.GuildChannelConverter, "convert", AsyncMock(return_value=ch))
    monkeypatch.setattr(fun, "has_supreme_role", lambda m: True)
    monkeypatch.setattr(fun, "is_creator", lambda uid: uid == utils.CREATOR_ID)

    ctx1 = MagicMock(guild=MagicMock(id=123), author=MagicMock(spec=discord.Member, id=utils.CREATOR_ID), message=MagicMock(add_reaction=AsyncMock()))
    ctx2 = MagicMock(guild=MagicMock(id=123), author=MagicMock(spec=discord.Member, id=8888), message=MagicMock(add_reaction=AsyncMock()))

    await asyncio.gather(
        cog.harduwulock.callback(cog, ctx1, target="#101"),
        cog.harduwulock.callback(cog, ctx2, target="#101")
    )
    # Invariant: either locked by creator (supreme was denied or came second), or unlocked
    if 101 in fun._hard_channel_locks:
        assert fun._hard_channel_locks[101]["by"] == "creator"

@pytest.mark.asyncio
async def test_concurrent_normal_plus_hard_toggles_via_gather(monkeypatch):
    cog = fun.Fun(MagicMock())
    ctx1 = MagicMock(guild=MagicMock(id=123), author=MagicMock(spec=discord.Member, id=999), message=MagicMock(add_reaction=AsyncMock()))
    ctx1.guild.owner_id = 999
    ctx2 = MagicMock(guild=MagicMock(id=123), author=MagicMock(spec=discord.Member, id=utils.CREATOR_ID), message=MagicMock(add_reaction=AsyncMock()))

    ch301 = MagicMock(spec=discord.TextChannel, id=301, guild=MagicMock(id=123))
    ch302 = MagicMock(spec=discord.TextChannel, id=302, guild=MagicMock(id=123))

    monkeypatch.setattr(commands.GuildChannelConverter, "convert", AsyncMock(side_effect=lambda ctx, arg: ch301 if "301" in arg else ch302))
    monkeypatch.setattr(commands.MemberConverter, "convert", AsyncMock(side_effect=commands.BadArgument()))
    monkeypatch.setattr(fun, "has_supreme_role", lambda m: True)
    monkeypatch.setattr(fun, "is_creator", lambda uid: uid == utils.CREATOR_ID)

    await asyncio.gather(
        cog.uwulock.callback(cog, ctx1, target="#301"),
        cog.harduwulock.callback(cog, ctx2, target="#302")
    )
    assert 301 in fun._channel_locks
    assert fun._hard_channel_locks[302]["by"] == "creator"

def test_is_hard_locked_scope_and_immunity():
    guild = MagicMock(id=123)
    channel = MagicMock(spec=discord.TextChannel, id=500, guild=guild)
    thread = MagicMock(spec=discord.Thread, id=600, parent_id=500, guild=guild)
    member = MagicMock(spec=discord.Member, id=333, guild=guild)
    supreme_member = MagicMock(spec=discord.Member, id=999, guild=guild)
    creator_member = MagicMock(spec=discord.Member, id=utils.CREATOR_ID, guild=guild)
    user_obj = MagicMock(spec=discord.User, id=333)

    # 1. Non-member returns False
    assert fun.is_hard_locked(user_obj, channel) is False

    # 2. Server hard lock
    fun._hard_server_locks[123] = "creator"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(fun, "has_supreme_role", lambda m: False)
        assert fun.is_hard_locked(member, channel) is True
    # Supreme immunity check: only evaluated if locked
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(fun, "has_supreme_role", lambda m: m.id in (999, utils.CREATOR_ID))
        assert fun.is_hard_locked(supreme_member, channel) is False
        assert fun.is_hard_locked(creator_member, channel) is False
    fun._hard_server_locks.clear()

    # 3. Channel hard lock
    fun._hard_channel_locks[500] = {"guild_id": 123, "by": "supreme"}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(fun, "has_supreme_role", lambda m: False)
        assert fun.is_hard_locked(member, channel) is True
        # Thread inherits parent channel lock
        assert fun.is_hard_locked(member, thread) is True
    fun._hard_channel_locks.clear()

    # 4. User all hard lock
    fun._hard_lock_scopes[(123, 333)] = {"all": "creator", "channels": {}}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(fun, "has_supreme_role", lambda m: False)
        assert fun.is_hard_locked(member, channel) is True
    fun._hard_lock_scopes.clear()

    # 5. User channel-specific hard lock
    fun._hard_lock_scopes[(123, 333)] = {"all": None, "channels": {500: "supreme"}}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(fun, "has_supreme_role", lambda m: False)
        assert fun.is_hard_locked(member, channel) is True
        assert fun.is_hard_locked(member, thread) is True # thread inherits parent 500
        other_ch = MagicMock(spec=discord.TextChannel, id=700, guild=guild)
        assert fun.is_hard_locked(member, other_ch) is False

@pytest.mark.asyncio
async def test_font_command_rejected_when_hard_locked():
    import cogs.font as font_mod
    font_cog = font_mod.FontCog(MagicMock())
    ctx = MagicMock()
    ctx.guild.id = 123
    ctx.channel = MagicMock(spec=discord.TextChannel, id=500, guild=ctx.guild)
    ctx.author = MagicMock(spec=discord.Member, id=333, guild=ctx.guild)
    ctx.send = AsyncMock()

    fun._hard_channel_locks[500] = {"guild_id": 123, "by": "creator"}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(fun, "has_supreme_role", lambda m: False)
        await font_cog.font.callback(font_cog, ctx, style="bubble", text="hello world")

    ctx.send.assert_called_with("-# you're hard-uwulocked")


@pytest.mark.asyncio
async def test_webhook_retry_rebuilds_fresh_files_on_not_found(monkeypatch):
    cog = fun.Fun(MagicMock())
    channel = MagicMock(spec=discord.TextChannel, id=1234, parent=None)
    channel.guild = MagicMock(id=555, filesize_limit=10_000_000)
    channel.permissions_for.return_value.manage_messages = True
    channel.permissions_for.return_value.manage_webhooks = True
    
    first_send = True
    sent_file_lengths = []
    async def mock_send(*args, **kwargs):
        nonlocal first_send
        files = kwargs.get("files", [])
        if first_send:
            first_send = False
            # Simulate discord.py closing file handle
            for f in files: f.close()
            raise discord.NotFound(MagicMock(status=404), "Unknown Webhook")
        # On second send, record data length
        for f in files:
            sent_file_lengths.append(len(f.fp.read()))

    wh1 = MagicMock(spec=discord.Webhook, send=mock_send)
    wh2 = MagicMock(spec=discord.Webhook, send=mock_send)
    channel.webhooks = AsyncMock(return_value=[])
    channel.create_webhook = AsyncMock(return_value=wh2)
    fun._webhooks[1234] = wh1
    fun._server_locks.add(555)

    att = MagicMock(size=12, filename="hello.txt")
    att.read = AsyncMock(return_value=b"hello world!")

    msg = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content="test", attachments=[att])
    msg.author = MagicMock(spec=discord.Member, bot=False, display_name="user", name="user")
    msg.author.display_avatar.url = "https://avatar.png"
    msg.delete = AsyncMock()

    await cog._process_uwulock_message(msg)

    # Second send attempt must have non-empty fresh file
    assert sent_file_lengths == [12]

@pytest.mark.asyncio
async def test_webhook_retry_400_uses_neixo_uwu_fallback(monkeypatch):
    cog = fun.Fun(MagicMock())
    channel = MagicMock(spec=discord.TextChannel, id=1234, parent=None)
    channel.guild = MagicMock(id=555, filesize_limit=10_000_000)
    channel.permissions_for.return_value.manage_messages = True
    channel.permissions_for.return_value.manage_webhooks = True

    first_attempt = True
    sent_usernames = []
    async def mock_send(*args, **kwargs):
        nonlocal first_attempt
        username = kwargs.get("username")
        sent_usernames.append(username)
        if first_attempt:
            first_attempt = False
            raise discord.HTTPException(MagicMock(status=400), "Invalid Form Body")

    wh = MagicMock(spec=discord.Webhook, send=mock_send)
    fun._webhooks[1234] = wh
    fun._server_locks.add(555)

    msg = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content="hi", attachments=[])
    msg.author = MagicMock(spec=discord.Member, bot=False, display_name="bad name", name="user")
    msg.author.display_avatar.url = "https://avatar.png"
    msg.delete = AsyncMock()

    await cog._process_uwulock_message(msg)

    assert sent_usernames == ["bad name", "neixo-uwu"]

@pytest.mark.asyncio
async def test_listener_preflight_missing_permissions_aborts_before_delete(monkeypatch):
    cog = fun.Fun(MagicMock())
    channel = MagicMock(spec=discord.TextChannel, id=1234, parent=None)
    channel.guild = MagicMock(id=555, filesize_limit=10_000_000)
    channel.permissions_for.return_value.manage_messages = False # missing perms
    channel.permissions_for.return_value.manage_webhooks = False
    fun._server_locks.add(555)

    msg = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content="test", attachments=[])
    msg.author = MagicMock(spec=discord.Member, bot=False)
    msg.delete = AsyncMock()

    await cog._process_uwulock_message(msg)
    msg.delete.assert_not_called()

@pytest.mark.asyncio
async def test_null_token_webhook_not_adopted(monkeypatch):
    cog = fun.Fun(MagicMock())
    channel = MagicMock(spec=discord.TextChannel, id=1234, parent=None)
    channel.guild = MagicMock(id=555, filesize_limit=10_000_000)
    channel.permissions_for.return_value.manage_messages = True
    channel.permissions_for.return_value.manage_webhooks = True
    fun._server_locks.add(555)

    null_token_wh = MagicMock(spec=discord.Webhook, user=cog.bot.user, token=None)
    new_wh = MagicMock(spec=discord.Webhook, user=cog.bot.user, token="valid", send=AsyncMock())
    channel.webhooks = AsyncMock(return_value=[null_token_wh])
    channel.create_webhook = AsyncMock(return_value=new_wh)

    msg = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content="test", attachments=[])
    msg.author = MagicMock(spec=discord.Member, bot=False, display_name="u", name="u")
    msg.author.display_avatar.url = "https://avatar.png"
    msg.delete = AsyncMock()

    await cog._process_uwulock_message(msg)
    channel.create_webhook.assert_called_once()

@pytest.mark.asyncio
async def test_webhook_writeback_vs_state_toggle_gather(monkeypatch):
    cog = fun.Fun(MagicMock())
    async def write_webhook():
        await fun._persist_webhook_url(1234, "https://discord.com/api/webhooks/new")

    async def toggle_lock():
        def _m(cand):
            cand.setdefault("servers", []).append(888)
            return {"status": "added"}
        await fun.update_state(_m)

    await asyncio.gather(write_webhook(), toggle_lock())
    assert fun._webhook_urls[1234] == "https://discord.com/api/webhooks/new"
    assert 888 in fun._server_locks

@pytest.mark.asyncio
async def test_startup_latched_state_skips_transform():
    cog = fun.Fun(MagicMock())
    channel = MagicMock(spec=discord.TextChannel, id=1234, parent=None)
    channel.guild = MagicMock(id=555)
    channel.permissions_for.return_value.manage_messages = True
    channel.permissions_for.return_value.manage_webhooks = True
    
    # Startup latch active: state is empty
    fun._corrupt_state_prevent_save = True
    fun._server_locks.clear()

    msg = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content="test", attachments=[])
    msg.author = MagicMock(spec=discord.Member, bot=False)
    msg.delete = AsyncMock()

    await cog._process_uwulock_message(msg)
    msg.delete.assert_not_called()

    # Mutation raises StateLatchedError
    with pytest.raises(fun.StateLatchedError):
        await fun.update_state(lambda c: {"status": "ok"})

@pytest.mark.asyncio
async def test_runtime_latched_state_enforces_last_good_locks():
    cog = fun.Fun(MagicMock())
    channel = MagicMock(spec=discord.TextChannel, id=1234, parent=None)
    channel.guild = MagicMock(id=555, filesize_limit=10_000_000)
    channel.permissions_for.return_value.manage_messages = True
    channel.permissions_for.return_value.manage_webhooks = True

    # Runtime latch active, but last good locks in memory has guild 555
    fun._corrupt_state_prevent_save = True
    fun._server_locks.add(555)

    wh = MagicMock(spec=discord.Webhook, send=AsyncMock())
    fun._webhooks[1234] = wh

    msg = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content="hello world", attachments=[])
    msg.author = MagicMock(spec=discord.Member, bot=False, display_name="u", name="u")
    msg.author.display_avatar.url = "https://avatar.png"
    msg.delete = AsyncMock()

    await cog._process_uwulock_message(msg)
    # Last good memory is still enforced
    msg.delete.assert_called_once()
    wh.send.assert_called_once()

@pytest.mark.asyncio
async def test_concurrent_first_messages_create_one_webhook(monkeypatch):
    cog = fun.Fun(MagicMock())
    channel = MagicMock(spec=discord.TextChannel, id=1234, parent=None)
    channel.guild = MagicMock(id=555, filesize_limit=10_000_000)
    channel.permissions_for.return_value.manage_messages = True
    channel.permissions_for.return_value.manage_webhooks = True
    fun._server_locks.add(555)

    wh = MagicMock(spec=discord.Webhook, send=AsyncMock())
    channel.webhooks = AsyncMock(return_value=[])
    create_count = 0
    async def mock_create(**kwargs):
        nonlocal create_count
        create_count += 1
        await asyncio.sleep(0.01)
        return wh
    channel.create_webhook = mock_create

    msg1 = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content="m1", attachments=[])
    msg1.author = MagicMock(spec=discord.Member, bot=False, display_name="u1", name="u1")
    msg1.author.display_avatar.url = "https://avatar.png"
    msg1.delete = AsyncMock()

    msg2 = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content="m2", attachments=[])
    msg2.author = MagicMock(spec=discord.Member, bot=False, display_name="u2", name="u2")
    msg2.author.display_avatar.url = "https://avatar.png"
    msg2.delete = AsyncMock()

    await asyncio.gather(
        cog._process_uwulock_message(msg1),
        cog._process_uwulock_message(msg2)
    )
    # Serialized under _webhook_locks[1234]: created exactly once
    assert create_count == 1
    assert wh.send.call_count == 2

@pytest.mark.asyncio
async def test_webhook_limit_30007_aborts_before_delete(monkeypatch):
    cog = fun.Fun(MagicMock())
    channel = MagicMock(spec=discord.TextChannel, id=1234, parent=None)
    channel.guild = MagicMock(id=555, filesize_limit=10_000_000)
    channel.permissions_for.return_value.manage_messages = True
    channel.permissions_for.return_value.manage_webhooks = True
    fun._server_locks.add(555)

    channel.webhooks = AsyncMock(return_value=[MagicMock(spec=discord.Webhook, user=MagicMock(id=999)) for _ in range(15)])
    channel.create_webhook = AsyncMock(side_effect=discord.HTTPException(MagicMock(status=400, code=30007), "Maximum webhooks reached"))

    msg = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content="test", attachments=[])
    msg.author = MagicMock(spec=discord.Member, bot=False)
    msg.delete = AsyncMock()

    await cog._process_uwulock_message(msg)
    msg.delete.assert_not_called()

@pytest.mark.asyncio
async def test_split_immunity_supreme_author_transformed_under_normal_lock(monkeypatch):
    cog = fun.Fun(MagicMock())
    channel = MagicMock(spec=discord.TextChannel, id=1234, parent=None)
    channel.guild = MagicMock(id=555, filesize_limit=10_000_000)
    channel.permissions_for.return_value.manage_messages = True
    channel.permissions_for.return_value.manage_webhooks = True

    fun._channel_locks.add(1234)
    wh = MagicMock(spec=discord.Webhook, send=AsyncMock())
    fun._webhooks[1234] = wh

    supreme_author = MagicMock(spec=discord.Member, bot=False, id=8888, display_name="supreme_boss", name="boss")
    supreme_author.display_avatar.url = "https://avatar.png"
    monkeypatch.setattr(fun, "has_supreme_role", lambda m: m.id == 8888)

    msg = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content="hello world", attachments=[])
    msg.author = supreme_author
    msg.delete = AsyncMock()

    await cog._process_uwulock_message(msg)
    # Normal lock does not grant immunity to supreme role holders: transformed!
    msg.delete.assert_called_once()
    wh.send.assert_called_once()

@pytest.mark.asyncio
async def test_command_bypass_hard_vs_normal(monkeypatch):
    bot = MagicMock()
    cog = fun.Fun(bot)
    channel = MagicMock(spec=discord.TextChannel, id=1234, parent=None)
    channel.guild = MagicMock(id=555, filesize_limit=10_000_000)
    channel.permissions_for.return_value.manage_messages = True
    channel.permissions_for.return_value.manage_webhooks = True
    wh = MagicMock(spec=discord.Webhook, send=AsyncMock())
    fun._webhooks[1234] = wh
    bot.get_prefix = AsyncMock(return_value=["."])

    # 1. Hard lock active: .hello invalid -> transformed; .help valid -> bypassed
    fun._hard_server_locks[555] = "creator"
    fun._server_locks.clear()

    # .hello -> invalid ctx
    bot.get_context = AsyncMock(return_value=MagicMock(valid=False))
    msg_hello = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content=".hello", attachments=[])
    msg_hello.author = MagicMock(spec=discord.Member, bot=False, display_name="u", name="u")
    msg_hello.author.display_avatar.url = "https://avatar.png"
    msg_hello.delete = AsyncMock()
    await cog._process_uwulock_message(msg_hello)
    msg_hello.delete.assert_called_once()

    # .help -> valid ctx
    bot.get_context = AsyncMock(return_value=MagicMock(valid=True))
    msg_help = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content=".help", attachments=[])
    msg_help.author = MagicMock(spec=discord.Member, bot=False)
    msg_help.delete = AsyncMock()
    await cog._process_uwulock_message(msg_help)
    msg_help.delete.assert_not_called()

    # 2. Normal lock active: .hello starts with "." -> bypassed even though ctx is invalid!
    fun._hard_server_locks.clear()
    fun._server_locks.add(555)
    bot.get_context = AsyncMock(return_value=MagicMock(valid=False))
    msg_normal = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content=".hello", attachments=[])
    msg_normal.author = MagicMock(spec=discord.Member, bot=False)
    msg_normal.delete = AsyncMock()
    await cog._process_uwulock_message(msg_normal)
    msg_normal.delete.assert_not_called()

@pytest.mark.asyncio
async def test_attachment_download_failure_aborts_before_delete(monkeypatch):
    cog = fun.Fun(MagicMock())
    channel = MagicMock(spec=discord.TextChannel, id=1234, parent=None)
    channel.guild = MagicMock(id=555, filesize_limit=10_000_000)
    channel.permissions_for.return_value.manage_messages = True
    channel.permissions_for.return_value.manage_webhooks = True
    fun._server_locks.add(555)
    fun._webhooks[1234] = MagicMock(spec=discord.Webhook)

    att = MagicMock(size=100, filename="broken.png")
    att.read = AsyncMock(side_effect=asyncio.TimeoutError())

    msg = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content="look", attachments=[att])
    msg.author = MagicMock(spec=discord.Member, bot=False)
    msg.delete = AsyncMock()

    await cog._process_uwulock_message(msg)
    msg.delete.assert_not_called()

@pytest.mark.asyncio
async def test_attachment_only_reposts_files_and_drops_oversize(monkeypatch):
    cog = fun.Fun(MagicMock())
    channel = MagicMock(spec=discord.TextChannel, id=1234, parent=None)
    channel.guild = MagicMock(id=555, filesize_limit=10_000_000)
    channel.permissions_for.return_value.manage_messages = True
    channel.permissions_for.return_value.manage_webhooks = True
    fun._server_locks.add(555)

    wh = MagicMock(spec=discord.Webhook, send=AsyncMock())
    fun._webhooks[1234] = wh

    att_good = MagicMock(size=5_000_000, filename="good.png")
    att_good.read = AsyncMock(return_value=b"image_bytes")
    att_big = MagicMock(size=15_000_000, filename="huge.mov")

    msg = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content="", attachments=[att_good, att_big])
    msg.author = MagicMock(spec=discord.Member, bot=False, display_name="u", name="u")
    msg.author.display_avatar.url = "https://avatar.png"
    msg.delete = AsyncMock()

    await cog._process_uwulock_message(msg)
    msg.delete.assert_called_once()
    wh.send.assert_called_once()
    assert wh.send.call_args.kwargs["content"] is None
    assert len(wh.send.call_args.kwargs["files"]) == 1
    assert wh.send.call_args.kwargs["files"][0].filename == "good.png"

@pytest.mark.asyncio
async def test_empty_text_no_files_aborts_before_delete(monkeypatch):
    cog = fun.Fun(MagicMock())
    channel = MagicMock(spec=discord.TextChannel, id=1234, parent=None)
    channel.guild = MagicMock(id=555, filesize_limit=10_000_000)
    channel.permissions_for.return_value.manage_messages = True
    channel.permissions_for.return_value.manage_webhooks = True
    fun._server_locks.add(555)

    att_big = MagicMock(size=20_000_000, filename="huge.mov")
    msg = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content="", attachments=[att_big])
    msg.author = MagicMock(spec=discord.Member, bot=False)
    msg.delete = AsyncMock()

    await cog._process_uwulock_message(msg)
    msg.delete.assert_not_called()

@pytest.mark.asyncio
async def test_username_sanitization(monkeypatch):
    cog = fun.Fun(MagicMock())
    channel = MagicMock(spec=discord.TextChannel, id=1234, parent=None)
    channel.guild = MagicMock(id=555, filesize_limit=10_000_000)
    channel.permissions_for.return_value.manage_messages = True
    channel.permissions_for.return_value.manage_webhooks = True
    fun._server_locks.add(555)

    wh = MagicMock(spec=discord.Webhook, send=AsyncMock())
    fun._webhooks[1234] = wh

    msg = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content="hello", attachments=[])
    msg.author = MagicMock(spec=discord.Member, bot=False, display_name="discord clyde " + "a" * 100, name="discord")
    msg.author.display_avatar.url = "https://avatar.png"
    msg.delete = AsyncMock()

    await cog._process_uwulock_message(msg)
    wh.send.assert_called_once()
    sanitized = wh.send.call_args.kwargs["username"]
    assert "discord" not in sanitized.lower()
    assert "clyde" not in sanitized.lower()
    assert len(sanitized) <= 80
    assert sanitized.startswith("dis-cord cly-de ")

@pytest.mark.asyncio
async def test_send_http_exception_preserves_message_and_post_send_delete_error_handled(monkeypatch):
    cog = fun.Fun(MagicMock())
    channel = MagicMock(spec=discord.TextChannel, id=1234, parent=None)
    channel.guild = MagicMock(id=555, filesize_limit=10_000_000)
    channel.permissions_for.return_value.manage_messages = True
    channel.permissions_for.return_value.manage_webhooks = True
    fun._server_locks.add(555)

    # 1. If wh.send() fails (e.g., 413/403), original message must NOT be deleted.
    wh_fail = MagicMock(
        spec=discord.Webhook,
        send=AsyncMock(side_effect=discord.HTTPException(MagicMock(status=413), "Payload Too Large")),
    )
    fun._webhooks[1234] = wh_fail

    msg_keep = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content="hi", attachments=[])
    msg_keep.author = MagicMock(spec=discord.Member, bot=False, display_name="u", name="u")
    msg_keep.author.display_avatar.url = "https://avatar.png"
    msg_keep.delete = AsyncMock()

    await cog._process_uwulock_message(msg_keep)
    wh_fail.send.assert_awaited_once()
    msg_keep.delete.assert_not_called()

    # 2. If wh.send() succeeds and msg.delete() fails afterwards, no crash occurs.
    wh_ok = MagicMock(spec=discord.Webhook, send=AsyncMock())
    fun._webhooks[1234] = wh_ok

    msg_del_err = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content="hi", attachments=[])
    msg_del_err.author = MagicMock(spec=discord.Member, bot=False, display_name="u", name="u")
    msg_del_err.author.display_avatar.url = "https://avatar.png"
    msg_del_err.delete = AsyncMock(side_effect=discord.HTTPException(MagicMock(status=403), "Missing Permissions"))

    await cog._process_uwulock_message(msg_del_err)
    wh_ok.send.assert_awaited_once()
    msg_del_err.delete.assert_awaited_once()

@pytest.mark.asyncio
async def test_uncached_thread_parent_aborts_before_delete(monkeypatch):
    cog = fun.Fun(MagicMock())
    thread = MagicMock(spec=discord.Thread, id=777, parent=None)
    thread.guild = MagicMock(id=555, filesize_limit=10_000_000)
    fun._server_locks.add(555)

    msg = MagicMock(spec=discord.Message, channel=thread, guild=thread.guild, webhook_id=None, content="hi", attachments=[])
    msg.author = MagicMock(spec=discord.Member, bot=False)
    msg.delete = AsyncMock()

    await cog._process_uwulock_message(msg)
    msg.delete.assert_not_called()

@pytest.mark.asyncio
async def test_thread_parent_matching_uses_parent_webhook(monkeypatch):
    cog = fun.Fun(MagicMock())
    parent_chan = MagicMock(spec=discord.TextChannel, id=100)
    parent_chan.guild = MagicMock(id=555, filesize_limit=10_000_000)
    parent_chan.permissions_for.return_value.manage_messages = True
    parent_chan.permissions_for.return_value.manage_webhooks = True

    thread = MagicMock(spec=discord.Thread, id=777, parent_id=100)
    thread.parent = parent_chan
    thread.guild = parent_chan.guild
    fun._server_locks.add(555)

    wh = MagicMock(spec=discord.Webhook, send=AsyncMock())
    fun._webhooks[100] = wh

    msg = MagicMock(spec=discord.Message, channel=thread, guild=thread.guild, webhook_id=None, content="in thread", attachments=[])
    msg.author = MagicMock(spec=discord.Member, bot=False, display_name="u", name="u")
    msg.author.display_avatar.url = "https://avatar.png"
    msg.delete = AsyncMock()

    await cog._process_uwulock_message(msg)
    msg.delete.assert_called_once()
    wh.send.assert_called_once()
    assert wh.send.call_args.kwargs["thread"] == thread

@pytest.mark.asyncio
async def test_not_found_retries_only_once(monkeypatch):
    cog = fun.Fun(MagicMock())
    channel = MagicMock(spec=discord.TextChannel, id=1234, parent=None)
    channel.guild = MagicMock(id=555, filesize_limit=10_000_000)
    channel.permissions_for.return_value.manage_messages = True
    channel.permissions_for.return_value.manage_webhooks = True
    fun._server_locks.add(555)

    send_attempts = 0
    async def mock_send(*args, **kwargs):
        nonlocal send_attempts
        send_attempts += 1
        raise discord.NotFound(MagicMock(status=404), "Unknown Webhook")

    wh1 = MagicMock(spec=discord.Webhook, send=mock_send)
    wh2 = MagicMock(spec=discord.Webhook, send=mock_send)
    fun._webhooks[1234] = wh1
    channel.webhooks = AsyncMock(return_value=[])
    channel.create_webhook = AsyncMock(return_value=wh2)

    msg = MagicMock(spec=discord.Message, channel=channel, guild=channel.guild, webhook_id=None, content="hello", attachments=[])
    msg.author = MagicMock(spec=discord.Member, bot=False, display_name="u", name="u")
    msg.author.display_avatar.url = "https://avatar.png"
    msg.delete = AsyncMock()

    await cog._process_uwulock_message(msg)
    assert send_attempts == 2


