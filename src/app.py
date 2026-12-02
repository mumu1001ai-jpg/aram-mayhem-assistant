"""Application controller: wires LCU, vision, data and the Qt overlay."""

from __future__ import annotations

import logging
import time
from argparse import Namespace
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication

from .core.event_bus import EventBus
from .core.events import Topics
from .core.hotkeys import GlobalHotkeys
from .core.paths import PROJECT_ROOT
from .core.settings import SettingsManager
from .data.fetcher import DataError, DataService
from .data.matcher import StatsMatcher
from .data.models import (
    AugmentEvaluation,
    AugmentMatch,
    ChampionSummary,
    ChampSelectState,
    DatasetMeta,
)
from .data.scoring import recommendation_score, tags_for_candidate
from .lcu.listener import LCUListener, LCUStatus, PhaseEvent
from .ui.overlay_window import OverlayWindow
from .vision.capture import ScreenCapture, enable_dpi_awareness
from .vision.ocr_engine import RapidOCREngine
from .vision.scanner import AugmentDetector, AugmentScanner, DetectionResult, VisionStatus

log = logging.getLogger(__name__)


class QtBridge(QObject):
    event = Signal(str, object)
    hotkey = Signal(str)


def _global_evaluations(matches: list[AugmentMatch]) -> list[AugmentEvaluation]:
    evaluations: list[AugmentEvaluation] = []
    for match in matches:
        augment = match.augment
        score = recommendation_score(augment.win_rate)
        evaluations.append(
            AugmentEvaluation(
                augment=augment,
                champion_stats=None,
                adjusted_win_rate=augment.win_rate,
                delta=0.0,
                pick_rate=augment.pick_rate,
                score=score,
                tier=augment.tier,
                tags=tags_for_candidate(
                    delta=0.0,
                    global_tier=augment.tier,
                    games=augment.games,
                    low_sample=augment.games < 3000,
                    pick_rate=augment.pick_rate,
                    is_best=False,
                ),
            )
        )
    evaluations.sort(key=lambda item: (item.score, item.games), reverse=True)
    final = []
    for index, evaluation in enumerate(evaluations):
        tags = list(evaluation.tags)
        if index == 0 and "首选" not in tags:
            tags.insert(0, "首选")
        final.append(
            AugmentEvaluation(
                augment=evaluation.augment,
                champion_stats=evaluation.champion_stats,
                adjusted_win_rate=evaluation.adjusted_win_rate,
                delta=evaluation.delta,
                pick_rate=evaluation.pick_rate,
                score=evaluation.score,
                tier=evaluation.tier,
                tags=tuple(tags),
                rank=index + 1,
                is_best=index == 0,
            )
        )
    return final


class AssistantApp(QObject):
    def __init__(self, app: QApplication, settings: SettingsManager, args: Namespace) -> None:
        super().__init__()
        self.app = app
        self.settings = settings
        self.args = args
        self.bus = EventBus()
        self.bridge = QtBridge()
        self.data = DataService(settings, self.bus)
        self.matcher: StatsMatcher = self.data.matcher
        self.window = OverlayWindow(settings, demo=bool(args.demo))
        self.listener: LCUListener | None = None
        self.scanner: AugmentScanner | None = None
        self.capture: ScreenCapture | None = None
        self.hotkeys = GlobalHotkeys()
        self._shortcuts: list[QShortcut] = []
        self.demo_mode = bool(args.demo or settings.settings.demo.enabled)
        self._state: ChampSelectState | None = None
        self._my_summary: ChampionSummary | None = None
        self._phase = "Disconnected"
        self._last_detection: DetectionResult | None = None
        self._last_vision_status = VisionStatus(active=False, message="等待对局")
        self._meta: DatasetMeta | None = None
        self._closed = False
        self._warned_mode = False
        self._bind_events()
        self._connect_window()

    # ------------------------------------------------------------------ setup
    def _bind_events(self) -> None:
        # Explicit queued connections are essential: LCU, OCR and refresh
        # workers emit these signals from background threads.
        self.bridge.event.connect(self._dispatch_event, Qt.ConnectionType.QueuedConnection)
        self.bridge.hotkey.connect(self._on_hotkey, Qt.ConnectionType.QueuedConnection)
        topics = (
            Topics.LCU_STATUS,
            Topics.LCU_PHASE,
            Topics.CHAMP_SELECT,
            Topics.GAME_STARTED,
            Topics.GAME_ENDED,
            Topics.DATA_READY,
            Topics.DATA_ERROR,
            Topics.DATA_REFRESHED,
            Topics.VISION_STATUS,
            Topics.AUGMENTS_DETECTED,
            Topics.UI_TOAST,
        )
        for topic in topics:
            self.bus.subscribe(topic, lambda payload, name=topic: self.bridge.event.emit(name, payload))

    def _connect_window(self) -> None:
        self.window.rescan_requested.connect(self.rescan)
        self.window.refresh_requested.connect(self.refresh_data)
        self.window.closed.connect(self._on_window_closed)
        self.window.mini_changed.connect(lambda _mini: None)

    def start(self) -> None:
        self.window.show()
        self.window.set_lcu_status(LCUStatus(connected=False, phase="Disconnected", message="等待客户端"))
        self._bootstrap_data()
        self._setup_scanner()
        self._setup_listener()
        self._setup_hotkeys()
        if self.demo_mode or self.args.screenshot:
            QTimer.singleShot(250, self._start_demo)
        if getattr(self.args, "debug_vision", False) and self.scanner is not None:
            QTimer.singleShot(1200, self.scanner.request_debug)
        if self.args.screenshot:
            QTimer.singleShot(2800, self._capture_screenshot)
            self.args.quit_after = max(3.2, float(self.args.quit_after or 0))
        if self.args.quit_after and self.args.quit_after > 0:
            QTimer.singleShot(int(self.args.quit_after * 1000), self._quit)
        self.app.aboutToQuit.connect(self._cleanup)

    def _bootstrap_data(self) -> None:
        try:
            meta = self.data.bootstrap()
            self._apply_meta(meta)
        except DataError as exc:
            log.error("Data bootstrap failed: %s", exc)
            self.window.set_meta(DatasetMeta(patch="--", label="未加载数据", source="未加载"))
            self.window.show_toast(f"统计数据加载失败：{exc}", timeout_ms=5000)
        except Exception:
            log.exception("Unexpected data bootstrap error")
            self.window.set_meta(DatasetMeta(patch="--", label="未加载数据", source="未加载"))
            self.window.show_toast("统计数据加载失败，请查看日志", timeout_ms=5000)

    def _setup_scanner(self) -> None:
        if not self.settings.settings.vision.enabled:
            self.window.set_vision_status(VisionStatus(False, "视觉识别已关闭"))
            return
        self.capture = ScreenCapture()
        ocr = RapidOCREngine(min_confidence=self.settings.settings.vision.ocr_min_confidence)
        detector = AugmentDetector(self.capture, ocr, self.matcher, self.settings.settings.vision)
        self.scanner = AugmentScanner(detector, self.bus, self.settings)
        self.scanner.start()
        self.window.set_vision_status(self._last_vision_status)

    def _setup_listener(self) -> None:
        if self.args.no_lcu or self.demo_mode or self.args.screenshot:
            return
        self.listener = LCUListener(self.settings, self.bus)
        self.listener.start()

    def _setup_hotkeys(self) -> None:
        cfg = self.settings.settings.hotkeys
        if not cfg.enabled:
            return
        mapping = {
            "toggle_visible": cfg.toggle_visible,
            "toggle_mini": cfg.toggle_mini,
            "rescan_augments": cfg.rescan_augments,
            "toggle_click_through": cfg.toggle_click_through,
            "debug_vision": cfg.debug_vision,
        }
        self.hotkeys.start()
        for name, combo in mapping.items():
            registered = False
            if self.hotkeys.available:
                registered = self.hotkeys.register(
                    name, combo, lambda n=name: self.bridge.hotkey.emit(n)
                )
            if not registered:
                shortcut = QShortcut(QKeySequence(combo), self.window)
                shortcut.activated.connect(lambda n=name: self._on_hotkey(n))
                self._shortcuts.append(shortcut)
                log.info("Registered fallback shortcut %s=%s", name, combo)

    # ----------------------------------------------------------------- events
    @Slot(str, object)
    def _dispatch_event(self, topic: str, payload: Any) -> None:
        try:
            if topic == Topics.DATA_READY:
                self._apply_meta(payload)
            elif topic == Topics.DATA_REFRESHED:
                self._apply_meta(payload)
                self._refresh_current_views()
            elif topic == Topics.DATA_ERROR:
                self.window.show_toast(f"数据更新失败：{payload}", timeout_ms=4500)
            elif topic == Topics.LCU_STATUS:
                if isinstance(payload, LCUStatus):
                    self.window.set_lcu_status(payload)
            elif topic == Topics.LCU_PHASE:
                if isinstance(payload, PhaseEvent):
                    self._phase = payload.phase
                    self.window.set_phase(payload.phase)
                    if payload.phase in ("Disconnected", "ChampSelect"):
                        self._deactivate_scanner()
            elif topic == Topics.CHAMP_SELECT:
                if isinstance(payload, ChampSelectState):
                    self._handle_champ_select(payload)
            elif topic == Topics.GAME_STARTED:
                self._handle_game_started(payload)
            elif topic == Topics.GAME_ENDED:
                self._handle_game_ended(payload)
            elif topic == Topics.VISION_STATUS:
                if isinstance(payload, VisionStatus):
                    self._last_vision_status = payload
                    self.window.set_vision_status(payload)
            elif topic == Topics.AUGMENTS_DETECTED:
                if isinstance(payload, DetectionResult):
                    self._handle_detection(payload)
            elif topic == Topics.UI_TOAST:
                self.window.show_toast(str(payload))
        except Exception:
            log.exception("Failed to handle event %s", topic)

    def _apply_meta(self, meta: DatasetMeta | None) -> None:
        if not isinstance(meta, DatasetMeta):
            return
        self._meta = meta
        self.window.set_meta(meta)

    def _refresh_current_views(self) -> None:
        if self._state is None:
            return
        self._refresh_champ_select_views(preserve_tab=True)

    def _refresh_champ_select_views(self, *, preserve_tab: bool = False) -> None:
        state = self._state
        if state is None:
            return
        current_tab = self.window.stack.currentIndex() if preserve_tab else None
        my_summary = self.matcher.champion_summary(state.my_champion_id) if state.my_champion_id else None
        bench = [self.matcher.champion_summary(cid) for cid in state.bench_champion_ids]
        self._my_summary = my_summary
        self.window.set_champ_select(state, my_summary, bench)
        if current_tab is not None:
            self.window._set_tab(current_tab)
        elif self._last_detection:
            self.window._set_tab(1)

    def _handle_champ_select(self, state: ChampSelectState) -> None:
        self._state = state
        my_summary = self.matcher.champion_summary(state.my_champion_id) if state.my_champion_id else None
        bench = [self.matcher.champion_summary(cid) for cid in state.bench_champion_ids]
        self._my_summary = my_summary
        self.window.set_champ_select(state, my_summary, bench)
        if not state.is_mayhem and state.queue_id is not None and not self._warned_mode:
            self._warned_mode = True
            self.window.show_toast(
                f"当前队列为 {state.queue_name or state.mode_label}，海斗统计仅供参考", timeout_ms=4200
            )

    def _handle_game_started(self, payload: Any) -> None:
        is_mayhem = True
        if isinstance(payload, dict):
            is_mayhem = bool(payload.get("is_mayhem", True))
        if self.scanner is not None and is_mayhem:
            self.scanner.activate()
            self.window.show_toast("对局开始，海克斯识别已就绪")
        elif self.scanner is not None:
            self.window.show_toast("当前队列不是海克斯大乱斗，识别未启动", timeout_ms=4200)

    def _handle_game_ended(self, payload: Any) -> None:
        self._deactivate_scanner()

    def _deactivate_scanner(self) -> None:
        if self.scanner is not None and self.scanner.active:
            self.scanner.deactivate()

    def _handle_detection(self, result: DetectionResult) -> None:
        self._last_detection = result
        matches = list(result.matches)
        if not matches:
            self.window.augment_panel.set_waiting("画面已回到对局，等待下一次海克斯出现")
            return
        champion = self._my_summary.champion if self._my_summary else None
        if champion is not None:
            evaluations = self.matcher.evaluate_detected(champion.id, matches)
        else:
            evaluations = _global_evaluations(matches)
        if not evaluations:
            self.window.show_toast("识别到卡片，但本地没有对应海克斯数据")
            return
        self.window.set_augments(
            champion,
            evaluations,
            status=self._last_vision_status,
            raw_matches=len(matches),
        )

    # ---------------------------------------------------------------- actions
    def rescan(self) -> None:
        if self.scanner is not None and self._phase in ("InProgress", "Reconnect"):
            self.scanner.trigger_scan()
            self.window.show_toast("正在重新识别…")
        else:
            self.window.show_toast("对局开始后可使用识别；当前不在对局中")

    def refresh_data(self) -> None:
        if not self.settings.settings.data.stats_url:
            self.window.show_toast("未配置 stats_url，无法在线刷新；可直接替换种子数据", timeout_ms=4200)
            return
        if self.data.refresh_async():
            self.window.show_toast("正在刷新统计数据…")
        else:
            self.window.show_toast("数据刷新已在进行中")

    @Slot(str)
    def _on_hotkey(self, name: str) -> None:
        if name == "toggle_visible":
            self.window.toggle_visibility()
        elif name == "toggle_mini":
            self.window.toggle_mini()
        elif name == "rescan_augments":
            self.rescan()
        elif name == "toggle_click_through":
            self.window.toggle_click_through()
        elif name == "debug_vision" and self.scanner is not None:
            self.scanner.request_debug()
            self.window.show_toast("正在导出 F9 视觉调试包…")

    # ------------------------------------------------------------------- demo
    def _start_demo(self) -> None:
        self.window.set_lcu_status(
            LCUStatus(connected=True, phase="ChampSelect", summoner_name="演示召唤师", message="演示模式")
        )
        state = ChampSelectState(
            my_champion_id=157,
            bench_champion_ids=(10, 103, 1, 64, 222, 145),
            local_cell_id=0,
            phase="ChampSelect",
            queue_id=2400,
            queue_name="海克斯大乱斗",
            game_mode="KIWI",
            is_aram=True,
            is_mayhem=True,
            mode_label="海克斯大乱斗",
            updated_at=time.time(),
        )
        self._phase = "ChampSelect"
        self.window.set_phase("ChampSelect")
        self._handle_champ_select(state)
        QTimer.singleShot(1100, self._demo_augments)

    def _demo_augments(self) -> None:
        self._phase = "InProgress"
        self.window.set_phase("InProgress")
        names = [
            (3081, "命运之武器"),
            (1030, "尤里卡"),
            (1001, "泰坦的坚决"),
            (1041, "歌利亚巨人"),
        ]
        matches = tuple(
            AugmentMatch(
                augment=self.matcher.repo.get_augment(aid),
                raw_text=name,
                confidence=0.94,
                match_score=1.0,
                center_x=200 + index * 260,
                center_y=500,
            )
            for index, (aid, name) in enumerate(names)
            if self.matcher.repo.get_augment(aid)
        )
        result = DetectionResult(
            matches=matches,
            image_size=(1600, 900),
            ocr_lines=12,
            elapsed=0.18,
            image_hash="demo",
            window_title="League of Legends (TM) Client",
            captured_at=time.time(),
        )
        status = VisionStatus(active=True, message="演示：识别到 4 个海克斯", matched=4, lines=12)
        self._last_vision_status = status
        self.window.set_vision_status(status)
        self._handle_detection(result)

    def _capture_screenshot(self) -> None:
        path = Path(self.args.screenshot)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            ok = self.window.grab().save(str(path))
            if ok:
                log.info("Screenshot saved to %s", path)
            else:
                log.warning("Could not save screenshot to %s", path)
        except Exception:
            log.exception("Screenshot failed")
        if not self.args.quit_after:
            self._quit()

    # ------------------------------------------------------------------ close
    def _on_window_closed(self) -> None:
        self._cleanup()
        self.app.quit()

    def _quit(self) -> None:
        self.window.close()

    def _cleanup(self) -> None:
        if self._closed:
            return
        self._closed = True
        log.info("Shutting down")
        if self.scanner is not None:
            self.scanner.stop()
        if self.listener is not None:
            self.listener.stop()
        self.hotkeys.stop()
        if self.capture is not None:
            self.capture.close()
        self.data.close()


def create_application(argv: list[str] | None = None) -> QApplication:
    app = QApplication.instance()
    if app is None:
        enable_dpi_awareness()
        app = QApplication(argv or [])
    app.setApplicationName("ARAM Mayhem Assistant")
    app.setOrganizationName("aram-mayhem-assistant")
    app.setQuitOnLastWindowClosed(False)
    return app
