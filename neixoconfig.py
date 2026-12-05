import asyncio
import datetime
import glob
import logging
import os

import tomlkit

try:
    import tomllib
except ImportError:
    import tomli as tomllib

log = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG_PATH = os.path.join(BASE_DIR, "neixoset.toml")
CONFIG_WRITE_LOCK = asyncio.Lock()

_DEFAULT_NAME = "Neixo"
_DEFAULT_COLOR = 0x000000
_DEFAULT_PRIMARY_GUILD_ID = 0


def _parse_color(raw, default: int = _DEFAULT_COLOR) -> int:
    if isinstance(raw, int) and not isinstance(raw, bool):
        if 0 <= raw <= 0xFFFFFF:
            return raw
        log.warning("Invalid embedcolor int %r in neixoset.toml; using default", raw)
        return default
    if isinstance(raw, str):
        cleaned = raw.strip().lstrip("#")
        if cleaned.lower().startswith("0x"):
            cleaned = cleaned[2:]
        try:
            val = int(cleaned, 16)
            if 0 <= val <= 0xFFFFFF:
                return val
        except ValueError:
            pass
    if raw is not None:
        log.warning("Invalid embedcolor %r in neixoset.toml; using default", raw)
    return default


def _parse_neixoname(raw, default: str = _DEFAULT_NAME) -> str:
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    if raw is not None:
        log.warning("Invalid neixoname %r in neixoset.toml; using default", raw)
    return default


def _parse_emojis(raw) -> dict[str, str]:
    if not isinstance(raw, dict):
        if raw is not None:
            log.warning("Invalid [neixoemojis] section in neixoset.toml; using empty dict")
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        if isinstance(k, str) and isinstance(v, str):
            out[k] = v
        else:
            log.warning("Skipping invalid neixoemojis entry %r=%r", k, v)
    return out


def _parse_dict_section(raw, section_name: str) -> dict:
    if isinstance(raw, dict):
        return dict(raw)
    if raw is not None:
        log.warning("Invalid [%s] section in neixoset.toml; using empty dict", section_name)
    return {}


def _parse_guild_id(raw, default: int = _DEFAULT_PRIMARY_GUILD_ID) -> int:
    if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        val = int(raw.strip())
        if val > 0:
            return val
    if raw is not None:
        log.warning("Invalid primary_guild_id %r in neixoset.toml; using default", raw)
    env_raw = (os.getenv("PRIMARY_GUILD_ID") or "").strip()
    if env_raw.isdigit() and int(env_raw) > 0:
        return int(env_raw)
    return default


def load_config_values(toml_path: str = DEFAULT_CONFIG_PATH) -> tuple[dict, str, int, dict[str, str], dict, int]:
    """Load and per-key validate neixoset.toml so one bad key never wipes unrelated globals."""
    cfg: dict = {}
    try:
        with open(toml_path, "rb") as f:
            loaded = tomllib.load(f)
        if isinstance(loaded, dict):
            cfg = loaded
        else:
            log.warning("Unexpected root TOML type in %s; using defaults", toml_path)
    except Exception as e:
        log.warning("Failed to load %s: %s", toml_path, e)

    raw_guild_id = cfg.get("primary_guild_id")
    if raw_guild_id is None:
        raw_guild_id = cfg.get("seoulities_server_id")

    return (
        cfg,
        _parse_neixoname(cfg.get("neixoname")),
        _parse_color(cfg.get("embedcolor")),
        _parse_emojis(cfg.get("neixoemojis")),
        _parse_dict_section(cfg.get("gifs"), "gifs"),
        _parse_guild_id(raw_guild_id),
    )


(
    _config,
    Neixoname,
    Neixocolor,
    Neixoemojis,
    Neixogifs,
    PrimaryGuildID,
) = load_config_values(DEFAULT_CONFIG_PATH)


def _sync_atomic_update(updater_fn, toml_path: str = DEFAULT_CONFIG_PATH, max_backups: int = 5) -> None:
    if os.path.exists(toml_path):
        with open(toml_path, "r", encoding="utf-8") as f:
            doc = tomlkit.load(f)

        # Create timestamped backup with microseconds
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        bak_path = f"{toml_path}.bak.{ts}"
        with open(bak_path, "w", encoding="utf-8") as bf:
            tomlkit.dump(doc, bf)
            bf.flush()
            os.fsync(bf.fileno())

        # Prune older backups
        backups = sorted(glob.glob(f"{toml_path}.bak.*"))
        while len(backups) > max_backups:
            oldest = backups.pop(0)
            try:
                os.remove(oldest)
            except OSError:
                pass
    else:
        doc = tomlkit.document()

    tmp_path = f"{toml_path}.tmp"
    try:
        updater_fn(doc)
        with open(tmp_path, "w", encoding="utf-8") as f:
            tomlkit.dump(doc, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, toml_path)

        # Refresh in-memory _config & Neixoemojis
        global _config, Neixoemojis
        try:
            with open(toml_path, "rb") as rf:
                new_cfg = tomllib.load(rf)
            if isinstance(_config, dict):
                _config.clear()
                _config.update(new_cfg)
            if "neixoemojis" in _config and isinstance(Neixoemojis, dict):
                Neixoemojis.clear()
                Neixoemojis.update(_parse_emojis(_config["neixoemojis"]))
        except Exception as e:
            log.warning("failed to refresh in-memory config: %s", e)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


async def atomic_update_config(updater_fn, toml_path: str = DEFAULT_CONFIG_PATH) -> None:
    async with CONFIG_WRITE_LOCK:
        await asyncio.to_thread(_sync_atomic_update, updater_fn, toml_path)
