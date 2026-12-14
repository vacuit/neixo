import asyncio
import atexit
import copy
import ipaddress
import json
import logging
import os
import socket
import sqlite3
import tempfile
import threading
import time
import typing
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse

import discord

class DataCorruptError(Exception):
    """Raised when JSON stored in SQLite is corrupt or unparseable."""
    def __init__(self, filepath: str, raw_data: str, original_exc: Exception):
        super().__init__(f"Corrupted JSON in {filepath}: {original_exc}")
        self.filepath = filepath
        self.raw_data = raw_data
        self.original_exc = original_exc

DATA_DIR = "data"
DB_FILE  = f"{DATA_DIR}/bot.db"

log = logging.getLogger(__name__)

# Command/channel allow/deny rules (guild only)
# Stored in SQLite via the existing kv+JSON layer, keyed by this "filepath".
CMD_CHANNEL_RULES_FILE = f"{DATA_DIR}/cmd_channel_rules.json"
BAIT_CONFIG_FILE       = f"{DATA_DIR}/bait_config.json"

# ── Legacy path constants (kept so every cog import still works) ─
CONFESSIONS_FILE          = f"{DATA_DIR}/confessions.json"
CONFIG_FILE               = f"{DATA_DIR}/config.json"
AUDIT_FILE                = f"{DATA_DIR}/audit.json"
CONVERSATIONS_FILE        = f"{DATA_DIR}/conversations.json"
CONVERSATIONS_BACKUP_FILE = f"{DATA_DIR}/conversations_backup.json"
BOT_MEMORY_FILE           = f"{DATA_DIR}/bot_memory.json"
BOT_MEMORY_BACKUP_FILE    = f"{DATA_DIR}/bot_memory_backup.json"
DM_WHITELIST_FILE         = f"{DATA_DIR}/dm_whitelist.json"
IGNORE_LIST_FILE          = f"{DATA_DIR}/ignore_list.json"
ALIASES_FILE              = f"{DATA_DIR}/aliases.json"
DISABLED_COGS_FILE            = f"{DATA_DIR}/disabled_cogs.json"
GLOBAL_DISABLED_COMMANDS_FILE = f"{DATA_DIR}/disabled_commands_global.json"
COMMAND_STATS_FILE            = f"{DATA_DIR}/command_stats.json"
MAINTENANCE_MODE_FILE         = f"{DATA_DIR}/maintenance_mode.json"
APPROVED_GUILDS_FILE          = f"{DATA_DIR}/approved_guilds.json"
DM_CMD_WHITELIST_FILE         = f"{DATA_DIR}/dm_cmd_whitelist.json"
SLASH_TREE_HASH_FILE          = f"{DATA_DIR}/slash_tree_hash.json"
SLASH_AI_HISTORY_FILE         = f"{DATA_DIR}/slash_ai_history.json"

os.makedirs(DATA_DIR, exist_ok=True)

# ── SQLite setup (lazy — no side effects at import time) ─────────

# One connection per thread — sqlite3 connections aren't thread-safe.
_local = threading.local()
_db_initialized = False
_kv_write_lock = threading.RLock()
_open_conns: dict[int, sqlite3.Connection] = {}
_conns_lock = threading.Lock()
_conn_gen = 0


def _ensure_db_on_conn(conn: sqlite3.Connection):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS kv (
            filepath TEXT NOT NULL,
            data     TEXT NOT NULL,
            PRIMARY KEY (filepath)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS playlists (
            user_id TEXT NOT NULL,
            name TEXT NOT NULL,
            tracks TEXT NOT NULL,
            PRIMARY KEY (user_id, name)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS user_xp (
            user_id TEXT NOT NULL,
            guild_id TEXT NOT NULL,
            xp INTEGER DEFAULT 0,
            level INTEGER DEFAULT 0,
            messages INTEGER DEFAULT 0,
            voice_minutes INTEGER DEFAULT 0,
            PRIMARY KEY (user_id, guild_id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS level_roles (
            guild_id TEXT NOT NULL,
            level INTEGER NOT NULL,
            role_id TEXT NOT NULL,
            PRIMARY KEY (guild_id, level)
        )
    """)


def _prune_dead_thread_conns_locked() -> None:
    live_tids = {t.ident for t in threading.enumerate() if t.ident is not None}
    dead_tids = [tid for tid in _open_conns if tid not in live_tids]
    for tid in dead_tids:
        old = _open_conns.pop(tid, None)
        if old is not None:
            try:
                old.close()
            except Exception:
                pass


def close_thread_conn() -> None:
    """Close and untrack the current thread's SQLite connection, if open."""
    tid = threading.get_ident()
    conn = getattr(_local, "conn", None)
    _local.conn = None
    with _conns_lock:
        tracked = _open_conns.pop(tid, None)
    for c in {conn, tracked}:
        if c is not None:
            try:
                c.close()
            except Exception:
                pass


def close_all_connections() -> None:
    """Close all tracked thread SQLite connections cleanly."""
    global _conn_gen
    _local.conn = None
    with _conns_lock:
        _conn_gen += 1
        conns = list(_open_conns.values())
        _open_conns.clear()
    for c in conns:
        try:
            c.close()
        except Exception:
            pass


atexit.register(close_all_connections)


def _get_conn() -> sqlite3.Connection:
    tid = threading.get_ident()
    target_db = DB_FILE if (DB_FILE != "data/bot.db" or DATA_DIR == "data") else f"{DATA_DIR}/bot.db"
    cur_conn = getattr(_local, "conn", None)
    stale = (
        cur_conn is None
        or getattr(_local, "db_file", None) != target_db
        or getattr(_local, "conn_gen", -1) != _conn_gen
    )
    if stale:
        if cur_conn is not None:
            with _conns_lock:
                if _open_conns.get(tid) is cur_conn:
                    _open_conns.pop(tid, None)
            try:
                cur_conn.close()
            except Exception:
                pass
            _local.conn = None
        conn = sqlite3.connect(target_db, check_same_thread=False, timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")        # concurrent reads while writing
        conn.execute("PRAGMA synchronous=NORMAL")       # fast enough, still safe
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA cache_size=-4000")         # ~4MB page cache per connection
        conn.execute("PRAGMA busy_timeout=5000")        # wait up to 5s on lock contention
        conn.execute("PRAGMA wal_autocheckpoint=1000")  # bound WAL size cleanly
        _ensure_db_on_conn(conn)
        with _conns_lock:
            _prune_dead_thread_conns_locked()
            prev = _open_conns.pop(tid, None)
            if prev is not None and prev is not conn:
                try:
                    prev.close()
                except Exception:
                    pass
            _open_conns[tid] = conn
        _local.conn = conn
        _local.db_file = target_db
        _local.conn_gen = _conn_gen
    # Always ensure schema exists on a live connection.
    _ensure_db()
    return _local.conn

@contextmanager
def _db():
    conn = _get_conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise

def _ensure_db():
    global _db_initialized
    if _db_initialized:
        return
    conn = _local.conn if hasattr(_local, "conn") and _local.conn is not None else None
    if conn is None:
        return
    _ensure_db_on_conn(conn)
    _db_initialized = True

# ── List-file detection (same logic as before) ───────────────────

_LIST_FILES = frozenset({
    IGNORE_LIST_FILE,
    DM_WHITELIST_FILE,
    DM_CMD_WHITELIST_FILE,
    AUDIT_FILE,
    DISABLED_COGS_FILE,
    GLOBAL_DISABLED_COMMANDS_FILE,
    APPROVED_GUILDS_FILE,
})
_LIST_BASENAMES = frozenset({
    "ignore_list.json",
    "dm_whitelist.json",
    "dm_cmd_whitelist.json",
    "audit.json",
    "disabled_cogs.json",
    "disabled_commands_global.json",
    "approved_guilds.json",
})

def _is_list_file(filepath: str) -> bool:
    return filepath in _LIST_FILES or os.path.basename(filepath) in _LIST_BASENAMES


def _is_unpatched_default_data_path(filepath: str) -> bool:
    """True when DATA_DIR was redirected (e.g. tests) while filepath still points to relative 'data/...'."""
    return DATA_DIR != "data" and (
        filepath == "data" or filepath.startswith("data/") or filepath.startswith("data\\")
    )

# ── Core load / save (drop-in replacements) ──────────────────────

def load_json(filepath: str):
    """Load a JSON value from SQLite. Falls back to empty default on miss, quarantining corrupt data."""
    _run_migration_once()
    with _db() as conn:
        row = conn.execute(
            "SELECT data FROM kv WHERE filepath = ?", (filepath,)
        ).fetchone()
    if row is None:
        return [] if _is_list_file(filepath) else {}
    raw_str = row[0]
    try:
        return json.loads(raw_str)
    except json.JSONDecodeError as exc:
        base = os.path.basename(filepath).replace(".", "_")
        bak_path = os.path.join(DATA_DIR, f"corrupt_{base}_{int(time.time())}.bak")
        try:
            with open(bak_path, "w", encoding="utf-8") as f:
                f.write(raw_str)
            log.critical("CORRUPT DATA in %s quarantined to %s! Original error: %s", filepath, bak_path, exc)
        except Exception:
            log.exception("Failed to write quarantine file for %s", filepath)
        return [] if _is_list_file(filepath) else {}


def save_json(filepath: str, data):
    """Upsert a JSON value into SQLite. Atomic — no tmp files needed."""
    _run_migration_once()
    try:
        serialized = json.dumps(data, ensure_ascii=False)
        with _db() as conn:
            conn.execute(
                "INSERT INTO kv (filepath, data) VALUES (?, ?) "
                "ON CONFLICT(filepath) DO UPDATE SET data = excluded.data",
                (filepath, serialized),
            )
    except Exception:
        log.exception("error saving %s", filepath)


def load_json_strict(filepath: str):
    """Load JSON from SQLite kv table (or file fallback) strictly raising on decode error."""
    _run_migration_once()
    with _db() as conn:
        row = conn.execute(
            "SELECT data FROM kv WHERE filepath = ?", (filepath,)
        ).fetchone()
    if row is None:
        if not _is_unpatched_default_data_path(filepath) and os.path.exists(filepath):
            with open(filepath, "r", encoding="utf-8") as f:
                return json.load(f)
        return [] if _is_list_file(filepath) else {}
    return json.loads(row[0])


def save_json_strict(filepath: str, data) -> None:
    """Upsert JSON into SQLite kv table and atomically sync to file. Strictly raises on error."""
    _run_migration_once()
    serialized = json.dumps(data, ensure_ascii=False)
    with _kv_write_lock:
        with _db() as conn:
            conn.execute(
                "INSERT INTO kv (filepath, data) VALUES (?, ?) "
                "ON CONFLICT(filepath) DO UPDATE SET data = excluded.data",
                (filepath, serialized),
            )
        if _is_unpatched_default_data_path(filepath):
            return
        parent = os.path.dirname(os.path.abspath(filepath))
        os.makedirs(parent, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            dir=parent,
            prefix=f".{os.path.basename(filepath)}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(serialized)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, filepath)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

# ── Migration helper: import existing JSON files on first run ─────

def migrate_json_files():
    """
    One-time migration: reads any existing .json files and imports them
    into SQLite, then renames them to .json.migrated so they're left as
    a backup but won't be re-imported on restart.
    """
    candidates = [
        CONFESSIONS_FILE, CONFIG_FILE, AUDIT_FILE,
        CONVERSATIONS_FILE, CONVERSATIONS_BACKUP_FILE,
        BOT_MEMORY_FILE, BOT_MEMORY_BACKUP_FILE,
        DM_WHITELIST_FILE, IGNORE_LIST_FILE, ALIASES_FILE,
    ]
    for fp in candidates:
        if not os.path.exists(fp):
            continue
        try:
            with open(fp, encoding="utf-8") as f:
                data = json.load(f)
            # Only import if SQLite doesn't already have this key
            with _db() as conn:
                existing = conn.execute(
                    "SELECT 1 FROM kv WHERE filepath = ?", (fp,)
                ).fetchone()
            if existing is None:
                save_json(fp, data)
                log.info("Migrated %s → SQLite", fp)
            # Rename so we don't import again
            os.rename(fp, fp + ".migrated")
            log.info("Renamed %s → %s.migrated (safe backup)", fp, fp)
        except Exception:
            log.warning("Migration warning for %s", fp, exc_info=True)

_migration_done = False

def _run_migration_once():
    global _migration_done
    if _migration_done:
        return
    # set the flag BEFORE the loop so nested save_json/load_json calls (which
    # call _run_migration_once) don't re-enter mid-migration — previously this
    # recursed ~340x on first boot (data is still imported exactly once)
    _migration_done = True
    migrate_json_files()

# ── init_files: now just a no-op for compat ──────────────────────

def init_files():
    """Kept for import compatibility. SQLite schema is set up at module load."""
    pass

# ── Caches with TTL (Time-To-Live) for auto-refresh ─────────────────────────────────────

_CACHE_TTL_SECONDS = 300  # 5 minutes cache TTL

_cache_lock         = threading.RLock()
_config_cache       = None
_config_cache_time  = 0
_config_last_good: dict = {}
_config_lock = asyncio.Lock()
_ignore_cache       = None
_ignore_cache_time  = 0
_ignore_last_good: list = []
_dm_whitelist_cache = None
_dm_whitelist_cache_time = 0
_aliases_cache      = None
_aliases_cache_time = 0
_aliases_last_good: dict[str, str] = {}


def _cache_valid(cache_time: float) -> bool:
    """Check if cache is still valid based on TTL."""
    return (time.time() - cache_time) < _CACHE_TTL_SECONDS


def get_config():
    global _config_cache, _config_cache_time, _config_last_good
    with _cache_lock:
        if _config_cache is None or not _cache_valid(_config_cache_time):
            try:
                loaded = load_json_strict(CONFIG_FILE)
                if not isinstance(loaded, dict):
                    loaded = {}
                _config_cache = loaded
                _config_last_good = copy.deepcopy(loaded)
            except Exception as e:
                log.error(f"error loading config, serving fallback: {e}")
                _config_cache = copy.deepcopy(_config_last_good)
            _config_cache_time = time.time()
        return copy.deepcopy(_config_cache)


def invalidate_config():
    global _config_cache, _config_cache_time
    with _cache_lock:
        _config_cache = None
        _config_cache_time = 0


async def update_config(mutator: typing.Callable[[dict], None]) -> dict:
    """Applies candidate-copy-then-swap mutation under _config_lock. Rolls back on error."""
    global _config_cache, _config_cache_time, _config_last_good
    async with _config_lock:
        raw = await asyncio.to_thread(load_json_strict, CONFIG_FILE)
        if not isinstance(raw, dict):
            raw = {}
        candidate = copy.deepcopy(raw)
        mutator(candidate)
        await asyncio.to_thread(save_json_strict, CONFIG_FILE, candidate)
        with _cache_lock:
            _config_cache = candidate
            _config_last_good = copy.deepcopy(candidate)
            _config_cache_time = time.time()
        return copy.deepcopy(candidate)


def get_ignore_list():
    global _ignore_cache, _ignore_cache_time, _ignore_last_good
    with _cache_lock:
        if _ignore_cache is None or not _cache_valid(_ignore_cache_time):
            try:
                loaded = load_json_strict(IGNORE_LIST_FILE)
                if not isinstance(loaded, list):
                    loaded = []
                _ignore_cache = loaded
                _ignore_last_good = list(loaded)
            except Exception as e:
                log.error(f"error loading ignore list, serving fallback: {e}")
                _ignore_cache = list(_ignore_last_good)
            _ignore_cache_time = time.time()
        return list(_ignore_cache)


def invalidate_ignore():
    global _ignore_cache, _ignore_cache_time
    with _cache_lock:
        _ignore_cache = None
        _ignore_cache_time = 0


def get_dm_whitelist():
    global _dm_whitelist_cache, _dm_whitelist_cache_time
    with _cache_lock:
        if _dm_whitelist_cache is None or not _cache_valid(_dm_whitelist_cache_time):
            loaded = load_json(DM_WHITELIST_FILE)
            _dm_whitelist_cache = list(loaded) if isinstance(loaded, list) else []
            _dm_whitelist_cache_time = time.time()
        return list(_dm_whitelist_cache)


def invalidate_dm_whitelist():
    global _dm_whitelist_cache, _dm_whitelist_cache_time
    with _cache_lock:
        _dm_whitelist_cache = None
        _dm_whitelist_cache_time = 0


def get_aliases():
    global _aliases_cache, _aliases_cache_time, _aliases_last_good
    with _cache_lock:
        if _aliases_cache is None or not _cache_valid(_aliases_cache_time):
            try:
                raw = load_json_strict(ALIASES_FILE)
                if not isinstance(raw, dict):
                    raw = {}
                normalized = {
                    str(k).lower(): str(v).lower() for k, v in raw.items()
                }
                _aliases_cache = normalized
                _aliases_last_good = dict(normalized)
            except Exception as e:
                log.error(f"error loading aliases, serving fallback: {e}")
                _aliases_cache = dict(_aliases_last_good)
            _aliases_cache_time = time.time()
        return dict(_aliases_cache)


def invalidate_aliases():
    global _aliases_cache, _aliases_cache_time
    with _cache_lock:
        _aliases_cache = None
        _aliases_cache_time = 0


# ── Disabled Cogs & Global Disabled Commands ─────────────────────

_disabled_cogs_cache = None
_disabled_cogs_cache_time = 0.0

def get_disabled_cogs() -> list[str]:
    global _disabled_cogs_cache, _disabled_cogs_cache_time
    if _disabled_cogs_cache is None or not _cache_valid(_disabled_cogs_cache_time):
        raw = load_json(DISABLED_COGS_FILE)
        _disabled_cogs_cache = list(raw) if isinstance(raw, list) else []
        _disabled_cogs_cache_time = time.time()
    return list(_disabled_cogs_cache)

def invalidate_disabled_cogs() -> None:
    global _disabled_cogs_cache, _disabled_cogs_cache_time
    _disabled_cogs_cache = None
    _disabled_cogs_cache_time = 0.0

def set_cog_disabled(ext: str, disabled: bool) -> None:
    with _kv_write_lock:
        cogs = get_disabled_cogs()
        ext = ext.strip()
        if disabled:
            if ext not in cogs:
                cogs.append(ext)
        else:
            if ext in cogs:
                cogs.remove(ext)
        save_json(DISABLED_COGS_FILE, cogs)
        invalidate_disabled_cogs()


_global_disabled_cmds_cache = None
_global_disabled_cmds_cache_time = 0.0

def get_global_disabled_commands() -> list[str]:
    global _global_disabled_cmds_cache, _global_disabled_cmds_cache_time
    if _global_disabled_cmds_cache is None or not _cache_valid(_global_disabled_cmds_cache_time):
        raw = load_json(GLOBAL_DISABLED_COMMANDS_FILE)
        _global_disabled_cmds_cache = list(raw) if isinstance(raw, list) else []
        _global_disabled_cmds_cache_time = time.time()
    return list(_global_disabled_cmds_cache)

def invalidate_global_disabled_commands() -> None:
    global _global_disabled_cmds_cache, _global_disabled_cmds_cache_time
    _global_disabled_cmds_cache = None
    _global_disabled_cmds_cache_time = 0.0

def set_global_command_disabled(cmd_name: str, disabled: bool) -> None:
    with _kv_write_lock:
        cmds = get_global_disabled_commands()
        cmd_name = cmd_name.strip().lower()
        if disabled:
            if cmd_name not in cmds:
                cmds.append(cmd_name)
        else:
            if cmd_name in cmds:
                cmds.remove(cmd_name)
        save_json(GLOBAL_DISABLED_COMMANDS_FILE, cmds)
        invalidate_global_disabled_commands()


# ── Approved Guilds (Per-Server Command Gate) ───────────────────

_approved_guilds_cache = None
_approved_guilds_cache_time = 0.0

DEFAULT_APPROVED_GUILDS: list[str] = [
    x.strip()
    for x in os.getenv("DEFAULT_APPROVED_GUILDS", "").replace(",", " ").split()
    if x.strip().isdigit()
]

def get_approved_guilds() -> list[str]:
    global _approved_guilds_cache, _approved_guilds_cache_time
    if _approved_guilds_cache is None or not _cache_valid(_approved_guilds_cache_time):
        with _db() as conn:
            row = conn.execute(
                "SELECT data FROM kv WHERE filepath = ?", (APPROVED_GUILDS_FILE,)
            ).fetchone()
        if row is None:
            raw = list(DEFAULT_APPROVED_GUILDS)
            save_json(APPROVED_GUILDS_FILE, raw)
        else:
            raw = load_json(APPROVED_GUILDS_FILE)
        _approved_guilds_cache = [str(x) for x in raw] if isinstance(raw, list) else list(DEFAULT_APPROVED_GUILDS)
        _approved_guilds_cache_time = time.time()
    return list(_approved_guilds_cache)

def invalidate_approved_guilds() -> None:
    global _approved_guilds_cache, _approved_guilds_cache_time
    _approved_guilds_cache = None
    _approved_guilds_cache_time = 0.0

def is_guild_approved(guild_id: int | str) -> bool:
    if not guild_id:
        return True
    return str(guild_id) in get_approved_guilds()

def set_guild_approved(guild_id: int | str, approved: bool) -> None:
    with _kv_write_lock:
        guilds = get_approved_guilds()
        gid = str(guild_id).strip()
        if approved:
            if gid not in guilds:
                guilds.append(gid)
        else:
            if gid in guilds:
                guilds.remove(gid)
        save_json(APPROVED_GUILDS_FILE, guilds)
        invalidate_approved_guilds()


# ── DM / Group DM Slash Command Whitelist (Isolated from .dmadd) ──

_dm_cmd_whitelist_cache: list[str] | None = None
_dm_cmd_whitelist_cache_time = 0.0


def get_dm_cmd_whitelist() -> list[str]:
    """Return approved Discord user IDs (as strings) for DM/Group DM slash commands."""
    global _dm_cmd_whitelist_cache, _dm_cmd_whitelist_cache_time
    with _cache_lock:
        if _dm_cmd_whitelist_cache is None or not _cache_valid(_dm_cmd_whitelist_cache_time):
            raw = load_json(DM_CMD_WHITELIST_FILE)
            _dm_cmd_whitelist_cache = (
                [str(x).strip() for x in raw if str(x).strip().isdigit()]
                if isinstance(raw, list)
                else []
            )
            _dm_cmd_whitelist_cache_time = time.time()
        return list(_dm_cmd_whitelist_cache)


def invalidate_dm_cmd_whitelist() -> None:
    """Clear the cached DM/Group DM slash command whitelist."""
    global _dm_cmd_whitelist_cache, _dm_cmd_whitelist_cache_time
    with _cache_lock:
        _dm_cmd_whitelist_cache = None
        _dm_cmd_whitelist_cache_time = 0.0


def is_dm_cmd_approved(user_id: int | str | None) -> bool:
    """Return True if the user ID is approved to run DM/Group DM slash commands."""
    if not user_id:
        return False
    return str(user_id).strip() in get_dm_cmd_whitelist()


def set_dm_cmd_approved(user_id: int | str, approved: bool) -> None:
    """Add or remove a Discord user ID from the DM/Group DM slash command whitelist."""
    uid = str(user_id).strip()
    if not uid.isdigit():
        raise ValueError("user_id must be numeric")
    with _kv_write_lock:
        users = get_dm_cmd_whitelist()
        if approved:
            if uid not in users:
                users.append(uid)
        else:
            if uid in users:
                users.remove(uid)
        save_json(DM_CMD_WHITELIST_FILE, users)
        invalidate_dm_cmd_whitelist()


# ── Global Maintenance Mode ──────────────────────────────────────

_maintenance_mode_cache = None
_maintenance_mode_cache_time = 0.0

def get_maintenance_mode() -> bool:
    global _maintenance_mode_cache, _maintenance_mode_cache_time
    if _maintenance_mode_cache is None or not _cache_valid(_maintenance_mode_cache_time):
        raw = load_json(MAINTENANCE_MODE_FILE)
        _maintenance_mode_cache = bool(raw.get("enabled", False)) if isinstance(raw, dict) else False
        _maintenance_mode_cache_time = time.time()
    return _maintenance_mode_cache

def set_maintenance_mode(enabled: bool) -> None:
    global _maintenance_mode_cache, _maintenance_mode_cache_time
    save_json(MAINTENANCE_MODE_FILE, {"enabled": bool(enabled)})
    _maintenance_mode_cache = bool(enabled)
    _maintenance_mode_cache_time = time.time()


# ── Command Usage Telemetry ──────────────────────────────────────

_command_stats_cache = None
_command_stats_cache_time = 0.0
_command_stats_lock = threading.Lock()

def get_command_stats() -> dict[str, int]:
    global _command_stats_cache, _command_stats_cache_time
    if _command_stats_cache is None or not _cache_valid(_command_stats_cache_time):
        raw = load_json(COMMAND_STATS_FILE)
        _command_stats_cache = dict(raw) if isinstance(raw, dict) else {}
        _command_stats_cache_time = time.time()
    return dict(_command_stats_cache)

def record_command_stat(cmd_name: str) -> None:
    global _command_stats_cache, _command_stats_cache_time
    if not cmd_name:
        return
    cmd_name = cmd_name.lower().strip()
    with _command_stats_lock:
        stats = get_command_stats()
        stats[cmd_name] = stats.get(cmd_name, 0) + 1
        _command_stats_cache = stats
        _command_stats_cache_time = time.time()
        save_json(COMMAND_STATS_FILE, stats)

# ── Helpers ──────────────────────────────────────────────────────

def get_embed_color(guild_id):
    config = get_config()
    saved = config.get(str(guild_id), {}).get("embed_color") if guild_id is not None else None
    if saved is not None:
        return saved
    try:
        from neixoconfig import Neixocolor
        return Neixocolor
    except Exception:
        return 0x000000


def get_next_confession_id(guild_id):
    confessions = load_json_strict(CONFESSIONS_FILE)
    if not isinstance(confessions, dict):
        confessions = {}
    max_id = 0
    for c in confessions.values():
        if isinstance(c, dict) and c.get("guild_id") == str(guild_id):
            try:
                cid = int(c.get("id", 0))
            except (TypeError, ValueError):
                cid = 0
            if cid > max_id:
                max_id = cid
    return max_id + 1


def get_next_reply_id():
    confessions = load_json_strict(CONFESSIONS_FILE)
    if not isinstance(confessions, dict):
        confessions = {}
    reply_count = sum(len(c.get("replies", [])) for c in confessions.values() if isinstance(c, dict))
    return reply_count + 1


_AUDIT_MAX_ENTRIES = 5000

def log_audit(action, guild_id, user_id, details):
    with _kv_write_lock:
        audits = load_json_strict(AUDIT_FILE)
        if not isinstance(audits, list):
            audits = []
        audits.append({
            "action": action,
            "guild_id": str(guild_id),
            "user_id": str(user_id),
            "details": details,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })
        if len(audits) > _AUDIT_MAX_ENTRIES:
            audits = audits[-_AUDIT_MAX_ENTRIES:]
        save_json_strict(AUDIT_FILE, audits)


# ── Date helper (used in ai.py system prompts) ───────────────────

def get_current_date_line() -> str:
    """Returns a compact current-date string to inject into AI system prompts."""
    now = datetime.now(timezone.utc)
    return now.strftime("current date and time: %A, %B %d, %Y, %H:%M UTC")


# ── GIF cooldown helpers (shared by misc & gif_editor cogs) ──────


import random as _random

GIF_COOLDOWN_SECONDS = 10
_gif_cooldowns: dict = {}
_gif_cooldowns_lock = threading.Lock()

def check_gif_cooldown(user_id: int):
    with _gif_cooldowns_lock:
        now = datetime.now(timezone.utc)
        for k in [k for k, v in _gif_cooldowns.items() if isinstance(v, datetime) and v < now]:
            _gif_cooldowns.pop(k, None)
            _gif_cooldowns.pop(f"{k}_warned", None)
        if user_id in _gif_cooldowns:
            time_left = (_gif_cooldowns[user_id] - now).total_seconds()
            if time_left > 0:
                if _gif_cooldowns.get(f"{user_id}_warned"):
                    return "silent"
                _gif_cooldowns[f"{user_id}_warned"] = True
                return time_left
        _gif_cooldowns[user_id] = now + timedelta(seconds=GIF_COOLDOWN_SECONDS)
        _gif_cooldowns.pop(f"{user_id}_warned", None)
        return None

def gif_cooldown_msg(seconds):
    msgs = [
        f"chill lol, wait {seconds}s",
        f"ur too fast omg.. {seconds}s",
        f"slow down bestie {seconds}s",
        f"nuh uh {seconds}s",
        f"wait ur turn {seconds}s",
        f"patience... {seconds}s",
        f"g-go easy on me {seconds}s",
        f"CHILLLL {seconds}s",
        f"sloW DOWN {seconds}s",
        f"nuh uh slower {seconds}s",
    ]
    return _random.choice(msgs)

# ── Constants ────────────────────────────────────────────────────

from neixoconfig import PrimaryGuildID as PRIMARY_GUILD_ID

NVIDIA_API_KEYS: list[str] = [
    k for k in (
        os.getenv("NVIDIA_API_KEY_1"),
        os.getenv("NVIDIA_API_KEY_2"),
        os.getenv("NVIDIA_API_KEY_3"),
        os.getenv("NVIDIA_API_KEY"),
    )
    if k
]

def _parse_int_env(name: str, default: int = 0) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        log.warning("Invalid integer in env %s=%r; using %s", name, raw, default)
        return default


CREATOR_ID           = _parse_int_env("CREATOR_ID", 0)
CREATOR_IDS: set[int] = set()
for _cid in os.getenv("CREATOR_IDS", "").replace(",", " ").split():
    if _cid.strip().isdigit():
        CREATOR_IDS.add(int(_cid.strip()))


def is_creator(user_id) -> bool:
    try:
        uid = int(user_id)
        if CREATOR_ID and uid == CREATOR_ID:
            return True
        return uid in CREATOR_IDS
    except (TypeError, ValueError):
        return False


def is_owner_or_creator(ctx) -> bool:
    user = getattr(ctx, "author", None) or getattr(ctx, "user", None)
    if not user:
        return False
    if is_creator(user.id):
        return True
    guild = getattr(ctx, "guild", None)
    if guild is not None and user.id == getattr(guild, "owner_id", None):
        return True
    return False


def get_supreme_role_id(guild_id: int) -> int | None:
    try:
        cfg = get_config().get(str(guild_id), {})
        rid = cfg.get("supreme_role_id")
        return int(rid) if rid is not None else None
    except Exception as e:
        log.warning(f"error looking up supreme_role_id for {guild_id}: {e}")
        return None


def has_supreme_role(member: discord.Member) -> bool:
    if not isinstance(member, discord.Member):
        return False
    if is_creator(member.id):
        return True
    try:
        role_id = get_supreme_role_id(member.guild.id)
        if role_id is None:
            return False
        return any(r.id == role_id for r in getattr(member, "roles", []))
    except Exception as e:
        log.error(f"has_supreme_role failed closed for member {member.id}: {e}")
        return False


async def set_supreme_role(guild_id: int, role_id: int | None) -> None:
    def _mutate(cfg: dict) -> None:
        gid = str(guild_id)
        if role_id is not None:
            cfg.setdefault(gid, {})["supreme_role_id"] = int(role_id)
        elif gid in cfg:
            cfg[gid].pop("supreme_role_id", None)
    await update_config(_mutate)

# ── Command/channel allow/deny rules (guild only) ──────────────────────
#
# File: data/cmd_channel_rules.json
#
# Structure:
# {
#   "<guild_id>": {
#      "targets": {
#         "<target_key>": {               # target_key is a category id or a command meta key
#            "mode": "allow" | "deny",
#            "channels": ["<channel_id_str>", ...]
#         }
#      }
#   }
# }
#
# target_key examples:
#   - category id from COG_META["category"] (e.g. "music", "theme")
#   - or a specific cog command key from COG_META["commands"] (e.g. "play", "theme apply")
#
# If a target_key does not exist, the command works in all channels.
#
_cmd_channel_rules_cache = None
_cmd_channel_rules_cache_time = 0.0

def get_cmd_channel_rules() -> dict:
    global _cmd_channel_rules_cache, _cmd_channel_rules_cache_time
    with _cache_lock:
        if _cmd_channel_rules_cache is None or not _cache_valid(_cmd_channel_rules_cache_time):
            raw = load_json(CMD_CHANNEL_RULES_FILE)
            _cmd_channel_rules_cache = raw if isinstance(raw, dict) else {}
            _cmd_channel_rules_cache_time = time.time()
        return copy.deepcopy(_cmd_channel_rules_cache)

def invalidate_cmd_channel_rules() -> None:
    global _cmd_channel_rules_cache, _cmd_channel_rules_cache_time
    with _cache_lock:
        _cmd_channel_rules_cache = None
        _cmd_channel_rules_cache_time = 0.0

def get_guild_cmd_rule_targets(guild_id: int | str) -> dict:
    rules = get_cmd_channel_rules()
    g = rules.get(str(guild_id), {})
    if isinstance(g, dict):
        return g.get("targets", {}) or {}
    return {}

def set_cmd_channel_rule(guild_id: int | str, target_key: str, mode: str, channel_ids: list[int | str]) -> None:
    mode = (mode or "").lower().strip()
    if mode not in ("allow", "deny"):
        raise ValueError("mode must be 'allow' or 'deny'")

    with _kv_write_lock:
        rules = get_cmd_channel_rules()
        gid = str(guild_id)

        rules.setdefault(gid, {})
        rules[gid].setdefault("targets", {})
        rules[gid]["targets"][target_key] = {
            "mode": mode,
            "channels": [str(c) for c in channel_ids],
        }
        save_json(CMD_CHANNEL_RULES_FILE, rules)
        invalidate_cmd_channel_rules()

def clear_cmd_channel_rule(guild_id: int | str, target_key: str) -> None:
    with _kv_write_lock:
        rules = get_cmd_channel_rules()
        gid = str(guild_id)
        targets = rules.get(gid, {}).get("targets", {})
        if target_key in targets:
            del targets[target_key]
        if gid in rules:
            rules[gid]["targets"] = targets
        save_json(CMD_CHANNEL_RULES_FILE, rules)
        invalidate_cmd_channel_rules()

def clear_cmd_channel_rules(guild_id: int | str) -> None:
    with _kv_write_lock:
        rules = get_cmd_channel_rules()
        gid = str(guild_id)
        if gid in rules:
            rules[gid]["targets"] = {}
        save_json(CMD_CHANNEL_RULES_FILE, rules)
        invalidate_cmd_channel_rules()

def get_cmd_channel_rule(guild_id: int | str, target_key: str) -> dict | None:
    return get_guild_cmd_rule_targets(guild_id).get(target_key)

# ── Disabled commands (per-guild) ─────────────────────────────

def _disabled_file() -> str:
    return f"{DATA_DIR}/disabled_commands.json"

_disabled_commands_cache = None
_disabled_commands_cache_time = 0.0

def _get_disabled_data() -> dict:
    global _disabled_commands_cache, _disabled_commands_cache_time
    if _disabled_commands_cache is None or not _cache_valid(_disabled_commands_cache_time):
        _disabled_commands_cache = load_json(_disabled_file()) or {}
        _disabled_commands_cache_time = time.time()
    return _disabled_commands_cache

def invalidate_disabled_commands() -> None:
    global _disabled_commands_cache, _disabled_commands_cache_time
    _disabled_commands_cache = None
    _disabled_commands_cache_time = 0.0

def get_disabled_commands(guild_id: int | str) -> list[str]:
    return list(_get_disabled_data().get(str(guild_id), []))

def add_disabled_command(guild_id: int | str, name: str) -> None:
    with _kv_write_lock:
        state = load_json(_disabled_file()) or {}
        names = state.setdefault(str(guild_id), [])
        if name not in names:
            names.append(name)
        save_json(_disabled_file(), state)
        invalidate_disabled_commands()

def remove_disabled_command(guild_id: int | str, name: str) -> None:
    with _kv_write_lock:
        state = load_json(_disabled_file()) or {}
        names = state.get(str(guild_id), [])
        if name in names:
            names.remove(name)
        if not names:
            state.pop(str(guild_id), None)
        save_json(_disabled_file(), state)
        invalidate_disabled_commands()

def is_command_disabled(guild_id: int | str, qualified: str) -> bool:
    for name in get_global_disabled_commands():
        if qualified == name or qualified.startswith(name + " "):
            return True
    for name in get_disabled_commands(guild_id):
        if qualified == name or qualified.startswith(name + " "):
            return True
    return False

# ── Bait moderation config (guild only) ───────────────────────────

BAIT_DEFAULT_DELAY_SECONDS = 12 * 60 * 60
BAIT_MIN_DELAY_SECONDS = 60
BAIT_MAX_DELAY_SECONDS = 28 * 24 * 60 * 60
BAIT_ACTIONS = frozenset({"jail", "timeout"})

_bait_config_cache = None
_bait_config_cache_time = 0.0

def _get_bait_config() -> dict:
    global _bait_config_cache, _bait_config_cache_time
    with _cache_lock:
        if _bait_config_cache is None or not _cache_valid(_bait_config_cache_time):
            raw = load_json(BAIT_CONFIG_FILE)
            _bait_config_cache = raw if isinstance(raw, dict) else {}
            _bait_config_cache_time = time.time()
        return copy.deepcopy(_bait_config_cache)

def invalidate_bait_config() -> None:
    global _bait_config_cache, _bait_config_cache_time
    with _cache_lock:
        _bait_config_cache = None
        _bait_config_cache_time = 0.0

def _empty_bait_settings() -> dict:
    return {
        "enabled": False,
        "channel_id": None,
        "logs_channel_id": None,
        "jailed_role_id": None,
        "delay_seconds": BAIT_DEFAULT_DELAY_SECONDS,
        "action": "jail",
        "exempt_role_ids": [],
        "pending": {},
        "banned": {},
    }

def _save_bait_config(config: dict) -> None:
    save_json(BAIT_CONFIG_FILE, config)
    invalidate_bait_config()


def parse_bait_delay(value: str | None) -> int:
    if not value:
        return BAIT_DEFAULT_DELAY_SECONDS

    raw = str(value).strip().lower()
    if len(raw) < 2:
        raise ValueError("delay must look like 30m, 12h, or 1d")

    unit = raw[-1]
    try:
        amount = int(raw[:-1])
    except ValueError as exc:
        raise ValueError("delay must look like 30m, 12h, or 1d") from exc

    multipliers = {"m": 60, "h": 60 * 60, "d": 24 * 60 * 60}
    if unit not in multipliers:
        raise ValueError("delay unit must be m, h, or d")

    seconds = amount * multipliers[unit]
    if seconds < BAIT_MIN_DELAY_SECONDS or seconds > BAIT_MAX_DELAY_SECONDS:
        raise ValueError("delay must be between 1m and 28d")
    return seconds


def format_bait_delay(seconds: int | str | None) -> str:
    try:
        total = int(seconds or BAIT_DEFAULT_DELAY_SECONDS)
    except (TypeError, ValueError):
        total = BAIT_DEFAULT_DELAY_SECONDS
    if total % 86400 == 0:
        return f"{total // 86400}d"
    if total % 3600 == 0:
        return f"{total // 3600}h"
    if total % 60 == 0:
        return f"{total // 60}m"
    return f"{total}s"


def get_bait_settings(guild_id: int | str) -> dict:
    settings = _empty_bait_settings()
    stored = _get_bait_config().get(str(guild_id), {})
    if isinstance(stored, dict):
        settings.update(stored)
    settings["exempt_role_ids"] = [str(r) for r in settings.get("exempt_role_ids") or []]
    settings["pending"] = settings.get("pending") or {}
    settings["banned"] = settings.get("banned") or {}
    return settings


def save_bait_settings(guild_id: int | str, settings: dict) -> None:
    with _kv_write_lock:
        config = _get_bait_config()
        config[str(guild_id)] = settings
        _save_bait_config(config)


def set_bait_settings(
    guild_id: int | str,
    *,
    channel_id: int | str,
    delay_seconds: int = BAIT_DEFAULT_DELAY_SECONDS,
    action: str = "jail",
) -> dict:
    action = (action or "jail").lower().strip()
    if action not in BAIT_ACTIONS:
        raise ValueError("bait action must be 'jail' or 'timeout'")
    if int(delay_seconds) < BAIT_MIN_DELAY_SECONDS or int(delay_seconds) > BAIT_MAX_DELAY_SECONDS:
        raise ValueError("delay must be between 1m and 28d")

    settings = get_bait_settings(guild_id)
    settings.update({
        "enabled": True,
        "channel_id": str(channel_id),
        "delay_seconds": int(delay_seconds),
        "action": action,
    })
    save_bait_settings(guild_id, settings)
    return settings


def clear_bait_settings(guild_id: int | str) -> dict:
    settings = get_bait_settings(guild_id)
    settings["enabled"] = False
    settings["channel_id"] = None
    settings["pending"] = {}
    settings["failed"] = {}
    save_bait_settings(guild_id, settings)
    return settings


def set_bait_logs_channel(guild_id: int | str, channel_id: int | str) -> dict:
    settings = get_bait_settings(guild_id)
    settings["logs_channel_id"] = str(channel_id)
    save_bait_settings(guild_id, settings)
    return settings


def set_bait_jailed_role(guild_id: int | str, role_id: int | str) -> dict:
    settings = get_bait_settings(guild_id)
    settings["jailed_role_id"] = str(role_id)
    save_bait_settings(guild_id, settings)
    return settings


def add_bait_exempt_role(guild_id: int | str, role_id: int | str) -> dict:
    settings = get_bait_settings(guild_id)
    roles = list(settings.get("exempt_role_ids") or [])
    rid = str(role_id)
    if rid not in roles:
        roles.append(rid)
    settings["exempt_role_ids"] = roles
    save_bait_settings(guild_id, settings)
    return settings


def remove_bait_exempt_role(guild_id: int | str, role_id: int | str) -> bool:
    settings = get_bait_settings(guild_id)
    roles = list(settings.get("exempt_role_ids") or [])
    rid = str(role_id)
    if rid not in roles:
        return False
    settings["exempt_role_ids"] = [r for r in roles if r != rid]
    save_bait_settings(guild_id, settings)
    return True


def _bait_pending_key(user_id: int | str) -> str:
    return str(user_id)


def add_pending_bait_ban(
    guild_id: int | str,
    *,
    user_id: int | str,
    channel_id: int | str,
    message_id: int | str,
    action: str,
    triggered_at: str,
    ban_at: str,
    applied_role_id: int | str | None = None,
) -> dict:
    with _kv_write_lock:
        settings = get_bait_settings(guild_id)
        pending = settings.get("pending") or {}
        key = _bait_pending_key(user_id)
        if key in pending:
            return pending[key]

        entry = {
            "user_id": str(user_id),
            "channel_id": str(channel_id),
            "message_id": str(message_id),
            "action": action,
            "triggered_at": triggered_at,
            "ban_at": ban_at,
        }
        if applied_role_id is not None:
            entry["applied_role_id"] = str(applied_role_id)
        pending[key] = entry
        settings["pending"] = pending
        save_bait_settings(guild_id, settings)
        return entry


def get_pending_bait_bans(guild_id: int | str) -> list[dict]:
    pending = get_bait_settings(guild_id).get("pending") or {}
    entries = [entry for entry in pending.values() if isinstance(entry, dict)]
    return sorted(entries, key=lambda entry: str(entry.get("ban_at") or ""))


def remove_pending_bait_ban(guild_id: int | str, user_id: int | str) -> dict | None:
    with _kv_write_lock:
        settings = get_bait_settings(guild_id)
        pending = settings.get("pending") or {}
        removed = pending.pop(_bait_pending_key(user_id), None)
        settings["pending"] = pending
        save_bait_settings(guild_id, settings)
        return removed


_BAIT_HISTORY_LIMIT = 200


def _trim_bait_records(records: dict, ts_key: str, limit: int = _BAIT_HISTORY_LIMIT) -> None:
    """Keep only the most recent `limit` bait history entries by timestamp."""
    if len(records) <= limit:
        return
    sorted_keys = sorted(
        records,
        key=lambda k: str(records[k].get(ts_key) or records[k].get("ban_at") or "")
        if isinstance(records[k], dict)
        else "",
    )
    for old_key in sorted_keys[:-limit]:
        records.pop(old_key, None)


def mark_bait_banned(guild_id: int | str, user_id: int | str, *, banned_at: str) -> dict | None:
    with _kv_write_lock:
        settings = get_bait_settings(guild_id)
        pending = settings.get("pending") or {}
        entry = pending.pop(_bait_pending_key(user_id), None)
        if not entry:
            return None
        entry = dict(entry)
        entry["banned_at"] = banned_at
        banned = settings.get("banned") or {}
        banned[_bait_pending_key(user_id)] = entry
        _trim_bait_records(banned, "banned_at")
        settings["pending"] = pending
        settings["banned"] = banned
        save_bait_settings(guild_id, settings)
        return entry


def get_bait_banned(guild_id: int | str) -> list[dict]:
    banned = get_bait_settings(guild_id).get("banned") or {}
    entries = [entry for entry in banned.values() if isinstance(entry, dict)]
    return sorted(
        entries,
        key=lambda entry: str(entry.get("banned_at") or entry.get("ban_at") or ""),
        reverse=True,
    )


def mark_bait_failed(
    guild_id: int | str,
    user_id: int | str,
    *,
    failed_at: str,
    reason: str,
) -> dict | None:
    with _kv_write_lock:
        settings = get_bait_settings(guild_id)
        pending = settings.get("pending") or {}
        entry = pending.pop(_bait_pending_key(user_id), None)
        if not entry:
            return None
        entry = dict(entry)
        entry["failed_at"] = failed_at
        entry["failed_reason"] = reason
        failed = settings.get("failed") or {}
        failed[_bait_pending_key(user_id)] = entry
        _trim_bait_records(failed, "failed_at")
        settings["pending"] = pending
        settings["failed"] = failed
        save_bait_settings(guild_id, settings)
        return entry


def get_bait_failed(guild_id: int | str) -> list[dict]:
    failed = get_bait_settings(guild_id).get("failed") or {}
    entries = [entry for entry in failed.values() if isinstance(entry, dict)]
    return sorted(
        entries,
        key=lambda entry: str(entry.get("failed_at") or entry.get("ban_at") or ""),
        reverse=True,
    )


def forgive_bait_user(guild_id: int | str, user_id: int | str) -> dict | None:
    with _kv_write_lock:
        settings = get_bait_settings(guild_id)
        key = _bait_pending_key(user_id)
        pending = settings.get("pending") or {}
        banned = settings.get("banned") or {}
        failed = settings.get("failed") or {}

        if key in pending:
            entry = pending.pop(key)
            entry = dict(entry)
            entry["status"] = "pending"
        elif key in banned:
            entry = banned.pop(key)
            entry = dict(entry)
            entry["status"] = "banned"
        elif key in failed:
            entry = failed.pop(key)
            entry = dict(entry)
            entry["status"] = "failed"
        else:
            return None

        settings["pending"] = pending
        settings["banned"] = banned
        settings["failed"] = failed
        save_bait_settings(guild_id, settings)
        return entry

def help_meta(
    *,
    section: str = None,
    usage: str = None,
    desc: str = None,
    perm_tier: str = None,
    discord_perms: list[str] | None = None,
    staff: bool = False,
    owner: bool = False,
    admin: bool = False,
    examples: list[str] | None = None,
    params: list[dict] | None = None,
    note: str | None = None,
    subcommands: list[dict] | None = None,
):
    """Decorator to attach rich help metadata to a command."""
    # Infer perm_tier if not explicitly provided
    if not perm_tier:
        if owner:
            perm_tier = "creator"
        elif admin:
            perm_tier = "admin"
        elif staff:
            perm_tier = "whitelist"
        else:
            perm_tier = "public"

    def decorator(func):
        meta = {
            "section": section,
            "usage": usage,
            "desc": desc,
            "perm_tier": perm_tier,
            "discord_perms": discord_perms or [],
            "staff": staff or (perm_tier in ("whitelist", "staff", "guild_owner", "creator", "owner")),
            "owner": owner or (perm_tier in ("creator", "owner", "guild_owner")),
            "admin": admin or (perm_tier in ("admin", "guild_owner", "creator", "owner")),
            "examples": examples or [],
            "params": params or [],
            "note": note,
            "subcommands": subcommands or [],
        }
        func.__dict__["help_meta"] = meta
        callback = getattr(func, "callback", None)
        if callback is not None:
            callback.__dict__["help_meta"] = meta
        return func
    return decorator

def get_help_meta(cmd) -> dict | None:
    meta = getattr(cmd, "help_meta", None)
    if not meta:
        callback = getattr(cmd, "callback", None)
        meta = getattr(callback, "help_meta", None) if callback else None
    return meta


# ── NEW: Music Playlist Helpers ──────────────────────────────────────

def save_playlist(user_id: int | str, name: str, tracks: list) -> None:
    """Save a playlist for a user."""
    with _db() as conn:
        conn.execute(
            "INSERT INTO playlists (user_id, name, tracks) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id, name) DO UPDATE SET tracks = excluded.tracks",
            (str(user_id), name.lower(), json.dumps(tracks))
        )


def load_playlist(user_id: int | str, name: str) -> list | None:
    """Load a playlist by name. Returns None if not found."""
    with _db() as conn:
        row = conn.execute(
            "SELECT tracks FROM playlists WHERE user_id = ? AND name = ?",
            (str(user_id), name.lower())
        ).fetchone()
    return json.loads(row[0]) if row else None


def delete_playlist(user_id: int | str, name: str) -> bool:
    """Delete a playlist. Returns True if deleted."""
    with _db() as conn:
        cursor = conn.execute(
            "DELETE FROM playlists WHERE user_id = ? AND name = ?",
            (str(user_id), name.lower())
        )
        return cursor.rowcount > 0


def list_playlists(user_id: int | str) -> list[str]:
    """List all playlist names for a user."""
    with _db() as conn:
        rows = conn.execute(
            "SELECT name FROM playlists WHERE user_id = ?",
            (str(user_id),)
        ).fetchall()
    return [row[0] for row in rows]


# ── NEW: XP & Leveling Helpers ──────────────────────────────────────

def add_xp(user_id: int | str, guild_id: int | str, xp_amount: int = 10, messages: int = 1, voice_minutes: int = 0) -> dict:
    """
    Add XP to a user. Returns dict with level info if leveled up.
    Default: 10 XP per message.
    """
    if xp_amount < 0:
        xp_amount = 0

    level_up_info = {"leveled_up": False}

    with _db() as conn:
        row = conn.execute(
            "SELECT xp, level, messages, voice_minutes FROM user_xp WHERE user_id = ? AND guild_id = ?",
            (str(user_id), str(guild_id))
        ).fetchone()

        if row:
            current_xp, current_level, current_messages, current_voice = row
            new_xp = current_xp + xp_amount
            new_messages = current_messages + messages
            new_voice = current_voice + voice_minutes
        else:
            new_xp = xp_amount
            current_level = 0
            new_messages = messages
            new_voice = voice_minutes

        import math
        new_level = int(math.sqrt(new_xp / 100))

        if new_level > current_level:
            level_up_info["leveled_up"] = True
            level_up_info["old_level"] = current_level
            level_up_info["new_level"] = new_level

        conn.execute(
            "INSERT INTO user_xp (user_id, guild_id, xp, level, messages, voice_minutes) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id, guild_id) DO UPDATE SET "
            "xp = excluded.xp, level = excluded.level, messages = excluded.messages, voice_minutes = excluded.voice_minutes",
            (str(user_id), str(guild_id), new_xp, new_level, new_messages, new_voice)
        )

        level_up_info["xp"] = new_xp
        level_up_info["level"] = new_level
        level_up_info["messages"] = new_messages
        level_up_info["voice_minutes"] = new_voice

    return level_up_info


def add_voice_xp(user_id: int | str, guild_id: int | str, minutes: int = 1) -> dict:
    """Add voice time XP (5 XP per minute). Returns level info if leveled up."""
    return add_xp(user_id, guild_id, xp_amount=minutes * 5, messages=0, voice_minutes=minutes)


def get_user_xp(user_id: int | str, guild_id: int | str) -> dict | None:
    """Get XP data for a user in a guild."""
    with _db() as conn:
        row = conn.execute(
            "SELECT xp, level, messages, voice_minutes FROM user_xp WHERE user_id = ? AND guild_id = ?",
            (str(user_id), str(guild_id))
        ).fetchone()
    if row:
        return {"xp": row[0], "level": row[1], "messages": row[2], "voice_minutes": row[3]}
    return None


def get_leaderboard(guild_id: int | str, limit: int = 10) -> list[dict]:
    """Get top users by XP in a guild."""
    with _db() as conn:
        rows = conn.execute(
            "SELECT user_id, xp, level, messages FROM user_xp "
            "WHERE guild_id = ? ORDER BY xp DESC LIMIT ?",
            (str(guild_id), limit)
        ).fetchall()
    return [{"user_id": row[0], "xp": row[1], "level": row[2], "messages": row[3]} for row in rows]


# ── NEW: Level Roles Helpers ──────────────────────────────────────

def set_level_role(guild_id: int | str, level: int, role_id: int | str) -> None:
    """Set a role to be given at a specific level."""
    with _db() as conn:
        conn.execute(
            "INSERT INTO level_roles (guild_id, level, role_id) VALUES (?, ?, ?) "
            "ON CONFLICT(guild_id, level) DO UPDATE SET role_id = excluded.role_id",
            (str(guild_id), level, str(role_id))
        )


def get_level_role(guild_id: int | str, level: int) -> str | None:
    """Get role ID for a specific level."""
    with _db() as conn:
        row = conn.execute(
            "SELECT role_id FROM level_roles WHERE guild_id = ? AND level = ?",
            (str(guild_id), level)
        ).fetchone()
    return row[0] if row else None


def get_all_level_roles(guild_id: int | str) -> dict[int, str]:
    """Get all level-role mappings for a guild."""
    with _db() as conn:
        rows = conn.execute(
            "SELECT level, role_id FROM level_roles WHERE guild_id = ?",
            (str(guild_id),)
        ).fetchall()
    return {row[0]: row[1] for row in rows}


# ── SSRF-Safe HTTP Utilities ─────────────────────────────────────

def _is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True only if IP is strictly globally routable unicast public IP space."""
    if (
        not ip.is_global
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    ):
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        return _is_public_ip(mapped)
    return True


async def resolve_safe_ip(hostname: str | None) -> str | None:
    """Resolve a hostname once and return the first address, or None if it is
    missing, fails DNS resolution, or resolves to any non-global IP (including
    CGNAT 100.64.0.0/10, loopback, link-local, RFC1918, multicast, unspecified).
    Used to pin connections and prevent DNS-rebinding SSRF."""
    if not hostname or not isinstance(hostname, str):
        return None
    host = hostname.strip().strip("[]")
    if not host or len(host) > 255 or any(ch.isspace() for ch in host):
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = asyncio.get_event_loop_policy().get_event_loop()
    try:
        addrs = await loop.getaddrinfo(host, None)
    except Exception:
        return None
    if not addrs:
        return None
    for _, _, _, _, sa in addrs:
        try:
            ip = ipaddress.ip_address(sa[0])
            if not _is_public_ip(ip):
                return None
        except ValueError:
            return None
    return addrs[0][4][0]


async def is_safe_url(url: str | None) -> bool:
    """Return True if URL is valid HTTP/HTTPS and resolves exclusively to global public IP space."""
    if not url or not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return False
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return False
        if parsed.username is not None or parsed.password is not None:
            return False
        return await resolve_safe_ip(parsed.hostname) is not None
    except Exception:
        return False


async def _read_limited_response(resp, max_bytes: int) -> bytes:
    """Stream an aiohttp response body enforcing a hard max_bytes cap."""
    headers = getattr(resp, "headers", None)
    raw_cl = headers.get("Content-Length") if headers is not None else None
    if raw_cl is not None:
        try:
            if int(raw_cl) > max_bytes:
                raise ValueError(f"Response exceeded max size of {max_bytes} bytes")
        except ValueError as exc:
            if "exceeded max size" in str(exc):
                raise

    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await resp.content.read(65536)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(f"Response exceeded max size of {max_bytes} bytes")
    return b"".join(chunks)


async def fetch_safe_url(
    url: str,
    *,
    max_bytes: int = 15 * 1024 * 1024,
    timeout: int = 15,
    headers: dict | None = None,
) -> tuple[bytes, str]:
    """Fetch remote content over HTTP/HTTPS with DNS pinning and SSRF protection.

    Returns (content_bytes, content_type).
    Raises ValueError on SSRF/security violation or byte limit exceeded.
    """
    import aiohttp
    from aiohttp import TCPConnector, ThreadedResolver

    class _PinnedResolver(ThreadedResolver):
        def __init__(self, pinned: str):
            super().__init__()
            self._pinned = pinned

        async def resolve(self, host, port=0, family=0):
            fam = socket.AF_INET6 if ":" in self._pinned else socket.AF_INET
            return [{
                "hostname": host,
                "host": self._pinned,
                "port": port,
                "family": fam,
                "proto": socket.IPPROTO_TCP,
                "flags": socket.AI_NUMERICHOST,
            }]

    redirect_limit = 5
    current_url = url
    req_headers = {"User-Agent": "Mozilla/5.0 (compatible; NeixoBot/1.0)"}
    if headers:
        req_headers.update(headers)

    client_timeout = aiohttp.ClientTimeout(total=timeout)

    for _hop in range(redirect_limit):
        parsed = urlparse(current_url)
        if parsed.scheme not in ("http", "https"):
            raise ValueError(f"Disallowed scheme '{parsed.scheme}'")

        if not await is_safe_url(current_url):
            raise ValueError(
                f"Blocked URL: host '{parsed.hostname}' resolves to non-global IP or cannot be resolved"
            )

        ip = await resolve_safe_ip(parsed.hostname)
        if ip is None:
            raise ValueError(
                f"Blocked URL: host '{parsed.hostname}' resolves to non-global IP or cannot be resolved"
            )

        connector = TCPConnector(resolver=_PinnedResolver(ip))
        async with aiohttp.ClientSession(connector=connector, timeout=client_timeout) as session:
            async with session.get(current_url, headers=req_headers, allow_redirects=False) as resp:
                if 300 <= resp.status < 400:
                    location = resp.headers.get("Location")
                    if not location:
                        raise ValueError("Redirect response missing Location header")
                    current_url = urljoin(current_url, location)
                    continue

                if resp.status != 200:
                    raise ValueError(f"HTTP {resp.status}")

                data = await _read_limited_response(resp, max_bytes)
                content_type = resp.headers.get("Content-Type", "application/octet-stream")
                return data, content_type

    raise ValueError("Too many redirects")


async def safe_fetch_bytes(
    url: str,
    *,
    session=None,
    max_bytes: int = 8 * 1024 * 1024,
    timeout: int = 15,
    headers: dict | None = None,
) -> bytes:
    """Fetch remote bytes safely with hop-by-hop redirect SSRF validation and hard byte cap.

    If `session` is omitted, uses DNS-pinned `fetch_safe_url` per hop.
    If `session` is provided, reuses it with `allow_redirects=False` and validates
    every redirect hop against `is_safe_url`.
    Raises ValueError on unsafe URL, redirect violation, non-200 status, or >max_bytes.
    """
    if session is None:
        data, _ = await fetch_safe_url(url, max_bytes=max_bytes, timeout=timeout, headers=headers)
        return data

    import aiohttp

    redirect_limit = 5
    current_url = url
    req_headers = {"User-Agent": "Mozilla/5.0 (compatible; NeixoBot/1.0)"}
    if headers:
        req_headers.update(headers)
    client_timeout = aiohttp.ClientTimeout(total=timeout) if isinstance(timeout, (int, float)) else timeout

    for _hop in range(redirect_limit):
        parsed = urlparse(current_url)
        if parsed.scheme not in ("http", "https"):
            raise ValueError(f"Disallowed scheme '{parsed.scheme}'")
        if not await is_safe_url(current_url):
            raise ValueError(
                f"Blocked URL: host '{parsed.hostname}' resolves to non-global IP or cannot be resolved"
            )

        async with session.get(
            current_url,
            headers=req_headers,
            allow_redirects=False,
            timeout=client_timeout,
        ) as resp:
            if 300 <= resp.status < 400:
                location = resp.headers.get("Location")
                if not location:
                    raise ValueError("Redirect response missing Location header")
                current_url = urljoin(current_url, location)
                continue

            if resp.status != 200:
                raise ValueError(f"HTTP {resp.status}")

            return await _read_limited_response(resp, max_bytes)

    raise ValueError("Too many redirects")


# ── Reusable Interactive Confirmation View ────────────────────────
class ConfirmView(discord.ui.View):
    def __init__(self, author_id: int, timeout: float = 30.0):
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self.value: bool | None = None
        self.interaction: discord.Interaction | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("-# not your confirmation", ephemeral=True)
            return False
        return True

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True

    @discord.ui.button(label="confirm", style=discord.ButtonStyle.secondary)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        for item in self.children:
            item.disabled = True
        self.value = True
        self.interaction = interaction
        self.stop()

    @discord.ui.button(label="cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        for item in self.children:
            item.disabled = True
        self.value = False
        self.interaction = interaction
        self.stop()


