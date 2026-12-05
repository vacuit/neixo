import asyncio
import copy
import json
import pytest
from unittest.mock import AsyncMock, MagicMock
import utils

@pytest.fixture(autouse=True)
def reset_config_state(monkeypatch, tmp_path):
    test_db = tmp_path / "test.db"
    monkeypatch.setattr(utils, "DB_FILE", str(test_db))
    monkeypatch.setattr(utils, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(utils, "CONFIG_FILE", str(tmp_path / "config.json"))
    utils._db_initialized = False
    utils._config_cache = None
    utils._config_last_good = {}
    utils._config_cache_time = 0
    utils._config_lock = asyncio.Lock()

def test_load_json_strict_missing_returns_default(tmp_path):
    assert utils.load_json_strict(str(tmp_path / "nonexistent.json")) == {}

def test_load_json_strict_corrupt_raises(tmp_path):
    bad_file = tmp_path / "corrupt.json"
    bad_file.write_text("not json {{{")
    with pytest.raises(json.JSONDecodeError):
        utils.load_json_strict(str(bad_file))

def test_save_json_strict_raises_on_invalid_data():
    with pytest.raises(Exception):
        utils.save_json_strict(utils.CONFIG_FILE, object())

def test_config_decode_failure_serves_last_good_and_mutation_refuses(monkeypatch, tmp_path):
    utils._config_last_good = {"123": {"prefix": "!"}}
    
    utils._run_migration_once()
    with utils._db() as conn:
        conn.execute("INSERT INTO kv (filepath, data) VALUES (?, ?)", (utils.CONFIG_FILE, "corrupt {{{"))

    # Read serves last good without raising
    assert utils.get_config() == {"123": {"prefix": "!"}}

    # Mutation strictly refuses to save on corrupt data
    async def run_mutation():
        def _m(cfg):
            cfg["123"] = {"prefix": "?"}
        with pytest.raises(json.JSONDecodeError):
            await utils.update_config(_m)

    asyncio.run(run_mutation())
    assert utils._config_last_good == {"123": {"prefix": "!"}}

def test_invalidate_config_preserves_last_good(tmp_path):
    utils._config_cache = {"123": {"prefix": "!"}}
    utils._config_last_good = {"123": {"prefix": "!"}}
    utils.invalidate_config()
    assert utils._config_cache is None
    
    with utils._db() as conn:
        conn.execute("INSERT INTO kv (filepath, data) VALUES (?, ?)", (utils.CONFIG_FILE, "corrupt {{{"))
    assert utils.get_config() == {"123": {"prefix": "!"}}

@pytest.mark.asyncio
async def test_update_config_candidate_copy_and_rollback():
    utils._config_cache = {"123": {"prefix": "."}}
    utils._config_last_good = {"123": {"prefix": "."}}
    utils.save_json_strict(utils.CONFIG_FILE, {"123": {"prefix": "."}})

    def bad_mutator(cfg):
        cfg["123"]["prefix"] = "!"
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        await utils.update_config(bad_mutator)

    assert utils.get_config()["123"]["prefix"] == "."
    assert utils._config_last_good["123"]["prefix"] == "."

import time
import discord

def test_has_supreme_role_member_check_first():
    user = MagicMock(spec=discord.User)
    user.id = utils.CREATOR_ID
    assert utils.has_supreme_role(user) is False

def test_has_supreme_role_creator():
    member = MagicMock(spec=discord.Member)
    member.id = utils.CREATOR_ID
    member.guild.id = 12345
    assert utils.has_supreme_role(member) is True

def test_has_supreme_role_member_with_role():
    member = MagicMock(spec=discord.Member)
    member.id = 99999
    member.guild.id = 12345
    role = MagicMock()
    role.id = 777
    member.roles = [role]

    utils._config_cache = {"12345": {"supreme_role_id": 777}}
    utils._config_cache_time = time.time()
    assert utils.has_supreme_role(member) is True

    member.roles = []
    assert utils.has_supreme_role(member) is False

def test_has_supreme_role_fail_closed_on_error(monkeypatch):
    member = MagicMock(spec=discord.Member)
    member.id = 99999
    member.guild.id = 12345
    monkeypatch.setattr(utils, "get_config", lambda: (_ for _ in ()).throw(RuntimeError("disk error")))
    assert utils.has_supreme_role(member) is False

@pytest.mark.asyncio
async def test_set_supreme_role_persists_and_clears():
    await utils.set_supreme_role(12345, 777)
    assert utils.get_supreme_role_id(12345) == 777

    await utils.set_supreme_role(12345, None)
    assert utils.get_supreme_role_id(12345) is None
    assert "supreme_role_id" not in utils.get_config().get("12345", {})

import ast
from pathlib import Path

def test_no_direct_save_json_calls_for_config_or_uwulocked():
    """Guard against unmanaged writes to CONFIG_FILE or UWULOCKED_FILE.
    save_json or save_json_strict calls with these targets are ONLY permitted inside
    update_config and save_json_strict in utils.py, and update_state, _load_state,
    and _persist_webhook_url in cogs/fun.py."""
    repo_root = Path(__file__).resolve().parent.parent
    violations = []
    
    ALLOWED = {
        ("utils.py", "save_json_strict"),
        ("utils.py", "update_config"),
        ("utils.py", "save_json"),
        ("cogs/fun.py", "update_state"),
        ("cogs/fun.py", "_load_state"),
        ("cogs/fun.py", "_persist_webhook_url"),
    }
    target_names = {"CONFIG_FILE", "UWULOCKED_FILE"}

    def is_target_arg(node):
        if isinstance(node, ast.Name) and node.id in target_names:
            return True
        if isinstance(node, ast.Attribute) and node.attr in target_names:
            return True
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value.endswith("config.json") or node.value.endswith("uwulocked.json"):
                return True
        return False

    for py_file in repo_root.glob("**/*.py"):
        if any(p in py_file.parts for p in ("tests", "venv", ".agents", "dashboard")):
            continue
        rel = py_file.relative_to(repo_root).as_posix()
        try:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        except Exception:
            continue

        class Visitor(ast.NodeVisitor):
            def __init__(self):
                self.fn_stack = []

            def visit_FunctionDef(self, node):
                self.fn_stack.append(node.name)
                self.generic_visit(node)
                self.fn_stack.pop()

            def visit_AsyncFunctionDef(self, node):
                self.fn_stack.append(node.name)
                self.generic_visit(node)
                self.fn_stack.pop()

            def visit_Call(self, node):
                current_fn = self.fn_stack[-1] if self.fn_stack else "<module>"
                callee_name = None
                if isinstance(node.func, ast.Name):
                    callee_name = node.func.id
                elif isinstance(node.func, ast.Attribute):
                    callee_name = node.func.attr

                if callee_name in ("save_json", "save_json_strict"):
                    if any(is_target_arg(arg) for arg in node.args):
                        if (rel, current_fn) not in ALLOWED:
                            violations.append(f"{rel}:{node.lineno} in {current_fn}() -> {callee_name}")
                elif callee_name == "to_thread" and node.args:
                    first_arg = node.args[0]
                    first_name = (
                        first_arg.id if isinstance(first_arg, ast.Name)
                        else (first_arg.attr if isinstance(first_arg, ast.Attribute) else None)
                    )
                    if first_name in ("save_json", "save_json_strict"):
                        if any(is_target_arg(arg) for arg in node.args[1:]):
                            if (rel, current_fn) not in ALLOWED:
                                violations.append(f"{rel}:{node.lineno} in {current_fn}() -> to_thread({first_name})")

                self.generic_visit(node)

        Visitor().visit(tree)

    assert not violations, f"Direct save_json calls detected outside helpers:\n" + "\n".join(violations)

from cogs.supreme import Supreme

@pytest.fixture
def supreme_cog():
    bot = MagicMock()
    return Supreme(bot)

@pytest.mark.asyncio
async def test_supreme_set_non_creator_rejected(supreme_cog):
    ctx = MagicMock()
    ctx.author.id = 12345
    ctx.send = AsyncMock()
    role = MagicMock()
    await supreme_cog.supreme_set.callback(supreme_cog, ctx, role=role)
    ctx.send.assert_called_with("-# no perms")

@pytest.mark.asyncio
async def test_supreme_set_cross_guild_rejected(supreme_cog):
    ctx = MagicMock()
    ctx.author.id = utils.CREATOR_ID
    ctx.guild.id = 111
    ctx.send = AsyncMock()

    other_role = MagicMock(id=555)
    other_role.guild.id = 999 # different guild
    await supreme_cog.supreme_set.callback(supreme_cog, ctx, role=other_role)
    ctx.send.assert_called_with("-# invalid role")

@pytest.mark.asyncio
async def test_supreme_set_everyone_or_managed_rejected(supreme_cog):
    ctx = MagicMock()
    ctx.author.id = utils.CREATOR_ID
    ctx.guild.id = 111
    ctx.send = AsyncMock()

    everyone = MagicMock()
    everyone.guild.id = 111 # same guild
    everyone.is_default.return_value = True
    everyone.managed = False
    await supreme_cog.supreme_set.callback(supreme_cog, ctx, role=everyone)
    ctx.send.assert_called_with("-# invalid role")

    managed = MagicMock()
    managed.guild.id = 111
    managed.is_default.return_value = False
    managed.managed = True
    await supreme_cog.supreme_set.callback(supreme_cog, ctx, role=managed)
    ctx.send.assert_called_with("-# invalid role")

@pytest.mark.asyncio
async def test_supreme_set_valid_role(supreme_cog):
    ctx = MagicMock()
    ctx.author.id = utils.CREATOR_ID
    ctx.guild.id = 111
    ctx.message.add_reaction = AsyncMock()

    role = MagicMock()
    role.id = 555
    role.guild.id = 111
    role.is_default.return_value = False
    role.managed = False

    await supreme_cog.supreme_set.callback(supreme_cog, ctx, role=role)
    assert utils.get_supreme_role_id(111) == 555
    ctx.message.add_reaction.assert_called_with("<:pinklotus:1263556545686405170>")

@pytest.mark.asyncio
async def test_supreme_set_save_error_message(supreme_cog, monkeypatch):
    ctx = MagicMock()
    ctx.author.id = utils.CREATOR_ID
    ctx.guild.id = 111
    ctx.send = AsyncMock()
    role = MagicMock(id=555, managed=False)
    role.guild.id = 111
    role.is_default.return_value = False

    # Patch cogs.supreme.set_supreme_role where imported
    monkeypatch.setattr("cogs.supreme.set_supreme_role", AsyncMock(side_effect=RuntimeError("db locked")))
    await supreme_cog.supreme_set.callback(supreme_cog, ctx, role=role)
    ctx.send.assert_called_with("-# couldn't save, try again")

@pytest.mark.asyncio
async def test_supreme_clear_and_show(supreme_cog):
    ctx = MagicMock()
    ctx.author.id = utils.CREATOR_ID
    ctx.guild.id = 111
    ctx.guild.owner_id = 999
    ctx.message.add_reaction = AsyncMock()
    ctx.send = AsyncMock()

    # Valid role show
    valid_role = MagicMock(name="Operators")
    valid_role.name = "Operators"
    ctx.guild.get_role.return_value = valid_role
    await utils.set_supreme_role(111, 555)
    await supreme_cog.supreme_show.callback(supreme_cog, ctx)
    ctx.send.assert_called_with("-# supreme role is @Operators")

    # Stale/deleted role show
    ctx.guild.get_role.return_value = None
    await supreme_cog.supreme_show.callback(supreme_cog, ctx)
    ctx.send.assert_called_with("-# supreme role is deleted/invalid (id: 555)")

    # Clear role
    await supreme_cog.supreme_clear.callback(supreme_cog, ctx)
    assert utils.get_supreme_role_id(111) is None
    ctx.message.add_reaction.assert_called_with("<:redlotus:1263556248310386800>")

    # Unset show
    await supreme_cog.supreme_show.callback(supreme_cog, ctx)
    ctx.send.assert_called_with("-# no supreme role set")



