"""Headless Qt smoke test for the main overlay and its panels."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from src.core.settings import SettingsManager
from src.data.matcher import StatsMatcher
from src.data.models import ChampSelectState
from src.data.store import StatsRepository


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_overlay_renders_all_tabs(qapp, repo: StatsRepository, settings: SettingsManager, tmp_path) -> None:
    from src.ui.overlay_window import OverlayWindow

    settings.settings.window.mini = False
    settings.settings.window.click_through = False
    settings.settings.window.opacity = 0.97
    window = OverlayWindow(settings)
    matcher = StatsMatcher(repo)
    window.set_meta(repo.dataset_meta())
    summary = matcher.champion_summary(157, top_n=3)
    assert summary is not None
    state = ChampSelectState(
        my_champion_id=157,
        bench_champion_ids=(10, 103, 1),
        local_cell_id=0,
        phase="ChampSelect",
        queue_id=2400,
        queue_name="海克斯大乱斗",
        game_mode="KIWI",
        is_aram=True,
        is_mayhem=True,
        mode_label="海克斯大乱斗",
    )
    window.set_champ_select(state, summary, [matcher.champion_summary(cid) for cid in state.bench_champion_ids])
    window.show()
    qapp.processEvents()
    assert window.stack.currentIndex() == 0
    assert window.width() >= 360

    evaluations = matcher.evaluate_choices(157, [3081, 1030, 1001])
    window.set_augments(summary.champion, evaluations)
    qapp.processEvents()
    assert window.stack.currentIndex() == 1
    assert window.tab_buttons[1].text().startswith("海克斯")

    window._set_tab(2)
    qapp.processEvents()
    assert window.stack.currentIndex() == 2

    screenshot = tmp_path / "overlay.png"
    assert window.grab().save(str(screenshot))
    assert screenshot.stat().st_size > 1000

    window._set_mini(True, save=False)
    qapp.processEvents()
    assert window.width() == 360
    assert window.height() == 58
    window._set_mini(False, save=False)
    qapp.processEvents()
    assert window.width() >= 360

    window.close()
    qapp.processEvents()
