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


def test_desktop_overlay_scoreboard_scan_avoids_tab_focus_conflict(qapp, tmp_path, monkeypatch) -> None:
    """Clicking scan while TAB is not held enters armed wait mode; while TAB is held grabs transparently."""

    import scripts.desktop_overlay as ov

    overlay = ov.FloatingOverlay(tmp_path, "http://127.0.0.1:19999", start_expanded=False)
    overlay._poll.stop()
    overlay._top_timer.stop()
    overlay._f9_timer.stop()
    overlay._tab_timer.stop()
    overlay._hotkey_timer.stop()
    overlay._apply_mode(True)
    qapp.processEvents()
    try:
        focused = {"count": 0}
        scanned = {"count": 0}
        monkeypatch.setattr(ov, "_find_game_hwnd", lambda: 123456)
        monkeypatch.setattr(ov, "_focus_game_window", lambda: focused.__setitem__("count", focused["count"] + 1) or True)
        monkeypatch.setattr(overlay._api, "scan_scoreboard", lambda: scanned.__setitem__("count", scanned["count"] + 1))

        # Case 1: TAB is NOT held -> enters armed top-pill wait mode and returns focus to LoL.
        monkeypatch.setattr(ov, "_is_bare_tab_pressed", lambda: False)
        monkeypatch.setattr(ov, "_is_game_foreground", lambda: False)
        overlay._scan_scoreboard_augments()
        assert overlay._scoreboard_armed_until > 0.0
        assert overlay.expanded is False
        assert overlay._in_scan_pill_mode() is True
        assert focused["count"] == 1
        assert "TAB" in overlay.scan_label.text()

        # Clicking icon/pill cancels cleanly and restores expanded panel at 390px.
        overlay._on_icon_clicked()
        qapp.processEvents()
        assert overlay._scoreboard_armed_until == 0.0
        assert overlay.expanded is True
        assert overlay.width() == 390

        # Case 2: User ALREADY holds TAB in LoL (preserved via MA_NOACTIVATE) -> transparent grab without focus loss.
        monkeypatch.setattr(ov, "_is_bare_tab_pressed", lambda: True)
        monkeypatch.setattr(ov, "_is_game_foreground", lambda: True)
        overlay._scan_scoreboard_augments()
        assert overlay.mmr_aug_busy is True
        assert overlay._scoreboard_opacity_hidden is True
        assert overlay.windowOpacity() == 0.0
        # Completion restores opacity cleanly
        overlay._on_mmr_action("scan_scoreboard", {"ok": True, "matched_count": 3, "note": "ok"})
        assert overlay.mmr_aug_busy is False
        assert overlay._scoreboard_opacity_hidden is False
        assert overlay.windowOpacity() == 1.0

        # Case 3: panel_found=False shows explicit TAB prompt to user.
        overlay._on_mmr_action("scan_scoreboard", {"ok": False, "panel_found": False, "error": "not found"})
        assert overlay.mmr_action_error is True
        assert "TAB" in overlay.mmr_action_note
        assert "未识别到记分板" in overlay.mmr_action_note

        # Case 4: No game window on Windows -> immediately prompts user to enter game & press TAB.
        monkeypatch.setattr(ov, "_is_bare_tab_pressed", lambda: False)
        monkeypatch.setattr(ov, "_find_game_hwnd", lambda: 0)
        prev_scans = scanned["count"]
        overlay._scan_scoreboard_augments()
        assert scanned["count"] == prev_scans
        assert overlay.mmr_action_error is True
        assert "TAB" in overlay.mmr_action_note
    finally:
        overlay.close()
        qapp.processEvents()


def test_is_bare_tab_pressed_excludes_alt_ctrl_win(monkeypatch) -> None:
    """Bare TAB returns True; Alt/Ctrl/Win + TAB must all be excluded."""

    import scripts.desktop_overlay as ov

    monkeypatch.setattr(ov.os, "name", "nt")
    pressed: set[int] = set()

    class FakeUser32:
        @staticmethod
        def GetAsyncKeyState(vk: int) -> int:
            # Signed 16-bit negative value matches real Win32 c_short when key is held.
            return -32768 if vk in pressed else 0

    monkeypatch.setattr(ov, "_configure_win32_user32", lambda: FakeUser32())

    # Neither TAB nor modifiers pressed
    assert ov._is_bare_tab_pressed() is False

    # Bare TAB only -> True
    pressed.add(0x09)
    assert ov._is_bare_tab_pressed() is True

    # Alt + TAB -> False
    pressed.add(0x12)
    assert ov._is_bare_tab_pressed() is False
    pressed.remove(0x12)

    # Ctrl + TAB -> False
    pressed.add(0x11)
    assert ov._is_bare_tab_pressed() is False
    pressed.remove(0x11)

    # Left Win + TAB -> False
    pressed.add(0x5B)
    assert ov._is_bare_tab_pressed() is False
    pressed.remove(0x5B)

    # Right Win + TAB -> False
    pressed.add(0x5C)
    assert ov._is_bare_tab_pressed() is False
    pressed.remove(0x5C)

    # Back to bare TAB -> True
    assert ov._is_bare_tab_pressed() is True


def test_is_lol_game_hwnd_rejects_lcu_lobby_and_browser_windows(monkeypatch) -> None:
    """Only the actual in-game League of Legends window counts as the game foreground."""

    import scripts.desktop_overlay as ov

    monkeypatch.setattr(ov.os, "name", "nt")
    windows = {
        101: ("RCLIENT", "League of Legends", r"d:\wegameapps\英雄联盟\leagueclient\leagueclientux.exe"),
        102: ("RCLIENT", "英雄联盟", r"d:\wegameapps\英雄联盟\leagueclient\leagueclientux.exe"),
        103: ("Chrome_WidgetWin_1", "英雄联盟", r"c:\program files\google\chrome\application\chrome.exe"),
        104: ("RiotWindowClass", "League of Legends (TM) Client", r"d:\wegameapps\英雄联盟\game\league of legends.exe"),
        105: ("CustomClass", "Localized LoL", r"d:\wegameapps\英雄联盟\game\league of legends.exe"),
    }

    class FakeUser32:
        @staticmethod
        def GetClassNameW(hwnd: int, buf, _size: int) -> int:
            cls = windows[hwnd][0]
            buf.value = cls
            return len(cls)

        @staticmethod
        def GetWindowTextLengthW(hwnd: int) -> int:
            return len(windows[hwnd][1])

        @staticmethod
        def GetWindowTextW(hwnd: int, buf, _size: int) -> int:
            title = windows[hwnd][1]
            buf.value = title
            return len(title)

    monkeypatch.setattr(ov, "_configure_win32_user32", lambda: FakeUser32())
    monkeypatch.setattr(ov, "_hwnd_process_image", lambda hwnd: windows[hwnd][2])

    assert ov._is_lol_game_hwnd(101) is False
    assert ov._is_lol_game_hwnd(102) is False
    assert ov._is_lol_game_hwnd(103) is False
    assert ov._is_lol_game_hwnd(104) is True
    assert ov._is_lol_game_hwnd(105) is True


def test_passive_tab_auto_capture_024s_flow(qapp, tmp_path, monkeypatch) -> None:
    """In-game foreground bare TAB held >= 0.24s silently captures; <0.24s, non-foreground,
    non-in-game, modifiers, and cooldown windows must NOT trigger."""

    import scripts.desktop_overlay as ov

    monkeypatch.setattr(ov.os, "name", "nt")
    overlay = ov.FloatingOverlay(tmp_path, "http://127.0.0.1:19999", start_expanded=False)
    overlay._poll.stop()
    overlay._top_timer.stop()
    overlay._f9_timer.stop()
    overlay._tab_timer.stop()
    overlay._hotkey_timer.stop()
    qapp.processEvents()

    try:
        clock = {"now": 100.0}
        state = {"fg": True, "bare_tab": False}
        calls = {"scan": 0, "mmr": 0}

        monkeypatch.setattr(ov.time, "monotonic", lambda: clock["now"])
        monkeypatch.setattr(ov, "_is_game_foreground", lambda: state["fg"])
        monkeypatch.setattr(ov, "_is_bare_tab_pressed", lambda: state["bare_tab"])
        monkeypatch.setattr(overlay._api, "scan_scoreboard", lambda: calls.__setitem__("scan", calls["scan"] + 1))
        monkeypatch.setattr(
            overlay._api, "get_mmr", lambda refresh=False: calls.__setitem__("mmr", calls["mmr"] + 1)
        )
        # Execute delayed singleShot(70, scan_scoreboard) synchronously in test
        monkeypatch.setattr(ov.QTimer, "singleShot", staticmethod(lambda ms, cb: cb() if ms <= 100 else None))

        def hold_tab(duration: float, step: float = 0.08) -> None:
            state["bare_tab"] = True
            t_end = clock["now"] + duration + 1e-6
            while clock["now"] <= t_end:
                overlay._poll_tab_scoreboard()
                clock["now"] += step

        # 1. ChampSelect (not in-game): holding TAB 0.40s must NOT trigger.
        overlay.snap = {"lcu": {"connected": True, "phase": "ChampSelect", "in_game": False}, "augment_icon_count": 50}
        hold_tab(0.40)
        assert calls["scan"] == 0
        state["bare_tab"] = False
        overlay._poll_tab_scoreboard()

        # 2. InProgress, but game NOT foreground: holding TAB 0.40s must NOT trigger.
        overlay.snap = {"lcu": {"connected": True, "phase": "InProgress", "in_game": True}, "augment_icon_count": 50}
        state["fg"] = False
        hold_tab(0.40)
        assert calls["scan"] == 0

        # 3. InProgress + foreground, but held < 0.24s (0.00 -> 0.08 -> 0.16 -> 0.23s then release): must NOT trigger.
        state["fg"] = True
        state["bare_tab"] = True
        for dt in (0.0, 0.08, 0.16, 0.23):
            clock["now"] = 200.0 + dt
            overlay._poll_tab_scoreboard()
        assert calls["scan"] == 0
        # Release TAB resets timer
        state["bare_tab"] = False
        clock["now"] = 200.30
        overlay._poll_tab_scoreboard()
        assert overlay._tab_hold_started == 0.0

        # 4. InProgress + foreground + bare TAB held >= 0.24s (collapsed icon): triggers silent capture!
        state["bare_tab"] = True
        clock["now"] = 210.00
        overlay._poll_tab_scoreboard()  # starts hold timer
        assert calls["scan"] == 0
        clock["now"] = 210.16
        overlay._poll_tab_scoreboard()  # 0.16s < 0.24s
        assert calls["scan"] == 0
        clock["now"] = 210.24
        overlay._poll_tab_scoreboard()  # 0.24s >= 0.24s -> triggers!
        assert calls["scan"] == 1
        assert overlay.mmr_aug_busy is True
        assert overlay._scoreboard_scan_passive is True

        # Passive failure stays completely silent (no red error banner).
        overlay._on_mmr_action("scan_scoreboard", {"ok": False, "panel_found": False, "error": "no panel"})
        assert overlay.mmr_aug_busy is False
        assert overlay.mmr_action_error is False
        assert overlay.mmr_action_note == ""

        # 5. Inside 4.0s cooldown (2.0s later): holding TAB 0.32s must NOT re-trigger.
        clock["now"] = 212.24
        hold_tab(0.32)
        assert calls["scan"] == 1

        # 6. After 4.0s cooldown with panel EXPANDED: hides via opacity 0.0 without stealing focus, then restores!
        overlay._apply_mode(True)
        qapp.processEvents()
        state["bare_tab"] = False
        clock["now"] = 215.00
        overlay._poll_tab_scoreboard()
        state["bare_tab"] = True
        clock["now"] = 215.00
        overlay._poll_tab_scoreboard()
        clock["now"] = 215.25
        overlay._poll_tab_scoreboard()
        assert calls["scan"] == 2
        assert overlay._scoreboard_opacity_hidden is True
        assert overlay.windowOpacity() == 0.0

        # Passive success restores opacity, shows subtle note, and refreshes MMR.
        mmr_before = calls["mmr"]
        overlay._on_mmr_action("scan_scoreboard", {"ok": True, "matched_count": 4})
        assert overlay.windowOpacity() == 1.0
        assert overlay.mmr_action_error is False
        assert "按 TAB 自动识别到 4 个海克斯" in overlay.mmr_action_note
        assert calls["mmr"] == mmr_before + 1

        # 7. LCU closed in-game (live_connected=True) and icon_count=0 still triggers with 30s retry cooldown.
        overlay._apply_mode(False)
        overlay.snap = {
            "lcu": {"connected": False, "live_connected": True, "phase": "InProgress", "in_game": True},
            "augment_icon_count": 0,
        }
        overlay.mmr_data = None
        overlay._tab_last_scan_mono = 0.0
        state["bare_tab"] = False
        clock["now"] = 300.00
        overlay._poll_tab_scoreboard()
        state["bare_tab"] = True
        clock["now"] = 300.00
        overlay._poll_tab_scoreboard()
        clock["now"] = 300.25
        overlay._poll_tab_scoreboard()
        assert calls["scan"] == 3
        overlay._on_mmr_action("scan_scoreboard", {"ok": False, "error": "syncing"})

        # 10s later (< 30s icon_count==0 cooldown): must NOT spam.
        state["bare_tab"] = False
        clock["now"] = 310.00
        overlay._poll_tab_scoreboard()
        hold_tab(0.32)
        assert calls["scan"] == 3
    finally:
        overlay.close()
        qapp.processEvents()
