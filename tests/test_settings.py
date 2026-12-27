"""Settings merge/validation and hotkey parsing tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.core.hotkeys import parse_combo
from src.core.settings import SettingsManager


def test_settings_merge_and_validation(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "window": {"opacity": 2.0, "width": 100},
                "vision": {"region": [0.9, 0.9, 0.9, 0.9]},
                "data": {"seed_file": "data/seed_16.23.json"},
            }
        ),
        encoding="utf-8",
    )
    manager = SettingsManager(path)
    settings = manager.settings
    assert settings.window.opacity == 1.0
    assert settings.window.width == 320
    assert settings.vision.region[0] == 0.9
    assert 0.0 <= settings.vision.region[2] <= 1.0
    assert settings.window.height == 680  # default preserved
    assert settings.seed_path().name == "seed_16.23.json"


def test_settings_save_reload(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    manager = SettingsManager(path)
    manager.settings.window.width = 440
    manager.settings.window.opacity = 0.8
    manager.save()
    loaded = SettingsManager(path)
    assert loaded.settings.window.width == 440
    assert loaded.settings.window.opacity == 0.8


def test_settings_ignore_removed_fields(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "window": {"start_hidden": True, "opacity": 0.9},
                "ui": {"show_data_badge": True},
                "demo": {"auto_advance": True},
            }
        ),
        encoding="utf-8",
    )
    manager = SettingsManager(path)
    assert manager.settings.window.opacity == 0.9
    assert manager.settings.ui.exclude_from_capture is True


def test_corrupt_settings_backup(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("{ definitely not json", encoding="utf-8")
    manager = SettingsManager(path)
    assert manager.settings.window.width == 420
    assert any("读取失败" in warning for warning in manager.warnings)
    assert (tmp_path / "settings.json.broken").exists()


@pytest.mark.parametrize(
    ("combo", "expected_key", "modifier_count"),
    [
        ("Ctrl+Shift+H", 0x48, 2),
        ("Alt+F4", 0x73, 1),
        ("Ctrl+Shift+R", 0x52, 2),
    ],
)
def test_parse_hotkey(combo: str, expected_key: int, modifier_count: int) -> None:
    modifiers, key = parse_combo(combo)
    assert key == expected_key
    assert len(modifiers) == modifier_count


def test_parse_invalid_hotkey() -> None:
    with pytest.raises(ValueError):
        parse_combo("Ctrl+NotAKey")
    with pytest.raises(ValueError):
        parse_combo("Hyper+H")
