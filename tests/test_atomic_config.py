import glob
import os
import pytest
import tomlkit
import neixoconfig
from neixoconfig import atomic_update_config, DEFAULT_CONFIG_PATH

@pytest.mark.asyncio
async def test_atomic_update_and_backup_rotation(tmp_path):
    test_toml = tmp_path / "neixoset.toml"
    test_toml.write_text("[neixoemojis]\ncheck = '<:old:123>'\n", encoding="utf-8")

    # Perform 7 sequential updates with a plain sync updater_fn
    for i in range(7):
        def updater(doc):
            doc["neixoemojis"]["check"] = f"<:new:{i}>"
        await atomic_update_config(updater, toml_path=str(test_toml))

    with open(test_toml, "r", encoding="utf-8") as f:
        final_doc = tomlkit.load(f)
    assert final_doc["neixoemojis"]["check"] == "<:new:6>"

    # Verify backup pruning (max 5 backups kept)
    backups = sorted(glob.glob(str(tmp_path / "neixoset.toml.bak.*")))
    assert len(backups) == 5

@pytest.mark.asyncio
async def test_atomic_update_refreshes_in_memory_config(tmp_path):
    test_toml = tmp_path / "neixoset.toml"
    test_toml.write_text("[testserver]\nguild_id = 123\n", encoding="utf-8")

    def updater(doc):
        doc["testserver"]["guild_id"] = 456
        doc["testserver"]["channels"] = {"bot_logs": 789}

    await atomic_update_config(updater, toml_path=str(test_toml))
    assert neixoconfig._config.get("testserver", {}).get("guild_id") == 456
    assert neixoconfig._config.get("testserver", {}).get("channels", {}).get("bot_logs") == 789

@pytest.mark.asyncio
async def test_atomic_update_cleans_up_tmp_on_failure(tmp_path):
    test_toml = tmp_path / "neixoset.toml"
    test_toml.write_text("[neixoemojis]\ncheck = '<:val:1>'\n", encoding="utf-8")

    def failing_updater(doc):
        raise ValueError("simulated crash inside updater")

    with pytest.raises(ValueError, match="simulated crash inside updater"):
        await atomic_update_config(failing_updater, toml_path=str(test_toml))

    # Verify .tmp does not linger
    tmp_path_file = tmp_path / "neixoset.toml.tmp"
    assert not tmp_path_file.exists()


def test_load_config_values_per_key_validation(tmp_path):
    bad_toml = tmp_path / "neixoset.toml"
    bad_toml.write_text(
        'neixoname = "CustomBot"\n'
        'embedcolor = "not_a_hex_color"\n'
        'primary_guild_id = "bad_id"\n'
        '\n'
        '[neixoemojis]\n'
        'check = "<:ok:123>"\n'
        'bad_num = 999\n',
        encoding="utf-8",
    )
    cfg, name, color, emojis, gifs, guild_id = neixoconfig.load_config_values(str(bad_toml))
    assert name == "CustomBot"
    assert color == 0x000000
    assert emojis == {"check": "<:ok:123>"}
    assert gifs == {}
    assert guild_id == 0
    assert isinstance(cfg, dict)
