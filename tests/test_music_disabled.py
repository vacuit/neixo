from unittest.mock import AsyncMock, MagicMock

import neixo


def test_is_music_enabled_flag(monkeypatch):
    monkeypatch.delenv("MUSIC_ENABLED", raising=False)
    assert neixo.is_music_enabled() is False

    for off_val in ("0", "false", "no", "off", ""):
        monkeypatch.setenv("MUSIC_ENABLED", off_val)
        assert neixo.is_music_enabled() is False

    for on_val in ("1", "true", "yes", "TRUE"):
        monkeypatch.setenv("MUSIC_ENABLED", on_val)
        assert neixo.is_music_enabled() is True


async def test_setup_hook_skips_wavelink_when_music_disabled(monkeypatch):
    monkeypatch.setenv("MUSIC_ENABLED", "0")
    connect_mock = AsyncMock()
    monkeypatch.setattr(neixo.wavelink.Pool, "connect", connect_mock)

    dummy = neixo.bot
    monkeypatch.setattr(dummy, "_build_cmd_category_index", AsyncMock())
    monkeypatch.setattr(dummy, "add_check", MagicMock())

    await neixo.Neixo.setup_hook(dummy)
    connect_mock.assert_not_awaited()


async def test_load_cogs_skips_music_cogs_when_disabled(monkeypatch):
    monkeypatch.setenv("MUSIC_ENABLED", "0")
    loaded = []

    async def fake_load(ext):
        loaded.append(ext)

    monkeypatch.setattr(neixo.bot, "load_extension", fake_load)
    monkeypatch.setattr(neixo.bot, "_build_cmd_category_index", AsyncMock())
    monkeypatch.setattr("utils.get_disabled_cogs", list)

    await neixo.load_cogs()
    assert "cogs.music" not in loaded
    assert "cogs.playlists" not in loaded
    assert "cogs.misc" in loaded
