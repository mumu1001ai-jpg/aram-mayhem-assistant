"""Frameless, always-on-top overlay window."""

from __future__ import annotations

import logging
import os
from typing import Any

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.paths import DEFAULT_SETTINGS_PATH, LOG_DIR
from ..core.settings import SettingsManager
from ..data.models import (
    AugmentEvaluation,
    Champion,
    ChampionSummary,
    ChampSelectState,
    DatasetMeta,
)
from ..lcu.listener import LCUStatus
from ..vision.scanner import VisionStatus
from .augment_panel import AugmentPanel
from .build_panel import BuildPanel
from .champ_panel import ChampPanel
from .theme import build_stylesheet
from .widgets import (
    IconButton,
    StatusPill,
    Toast,
    add_shadow,
    draw_hex_badge,
    make_label,
)

log = logging.getLogger(__name__)

_PHASE_LABELS = {
    "ChampSelect": "选人阶段",
    "GameStart": "正在进入对局",
    "InProgress": "对局中",
    "Reconnect": "重新连接",
    "WaitingForStats": "结算中",
    "EndOfGame": "对局结束",
    "Lobby": "大厅",
    "Matchmaking": "匹配中",
    "ReadyCheck": "确认对局",
    "TerminatedInError": "对局异常",
    "Disconnected": "等待客户端",
    "None": "空闲",
}


class BrandMark(QWidget):
    def __init__(self, size: int = 30) -> None:
        super().__init__()
        self.setFixedSize(size, size)

    def paintEvent(self, event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        draw_hex_badge(painter, QRectF(0, 0, self.width(), self.height()), "海")


class DragHeader(QFrame):
    def __init__(self, window: OverlayWindow) -> None:
        super().__init__()
        self._window = window
        self._drag_origin: QPoint | None = None
        self._window_origin: QPoint | None = None

    def mousePressEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = event.globalPosition().toPoint()
            self._window_origin = self._window.pos()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: Any) -> None:
        if self._drag_origin is not None and event.buttons() & Qt.MouseButton.LeftButton:
            delta = event.globalPosition().toPoint() - self._drag_origin
            self._window.move(self._window_origin + delta)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: Any) -> None:
        self._drag_origin = None
        self._window_origin = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._window.toggle_mini()
        super().mouseDoubleClickEvent(event)


class OverlayWindow(QWidget):
    rescan_requested = Signal()
    refresh_requested = Signal()
    closed = Signal()
    mini_changed = Signal(bool)

    def __init__(self, settings: SettingsManager, *, demo: bool = False) -> None:
        super().__init__()
        self.settings = settings
        self.demo = demo
        self._mini = False
        self._normal_size = (settings.settings.window.width, settings.settings.window.height)
        self._champ_state: ChampSelectState | None = None
        self._summaries: dict[int, ChampionSummary] = {}
        self._my_summary: ChampionSummary | None = None
        self._last_evaluations: list[AugmentEvaluation] = []
        self._meta: DatasetMeta | None = None
        self._toast = Toast(self)
        self._phase_text = "等待客户端"
        self._connected = False
        self.setWindowTitle("海斗助手 · ARAM Mayhem")
        self.setObjectName("Root")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setStyleSheet(build_stylesheet(settings.settings.ui.font_family))
        self.setWindowIcon(_make_icon())
        self._build_ui()
        self._apply_settings()
        self._restore_position()

    # ------------------------------------------------------------------- build
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(0)
        self.shell = QFrame()
        self.shell.setObjectName("Shell")
        add_shadow(self.shell, blur=30, y=6, alpha=160)
        root.addWidget(self.shell)

        shell_layout = QVBoxLayout(self.shell)
        shell_layout.setContentsMargins(0, 0, 0, 0)
        shell_layout.setSpacing(0)

        self.header = self._build_header()
        shell_layout.addWidget(self.header)

        self.mini_bar = self._build_mini_bar()
        self.mini_bar.hide()
        shell_layout.addWidget(self.mini_bar)

        self.tabs = self._build_tabs()
        shell_layout.addWidget(self.tabs)

        self.stack = QStackedWidget()
        self.champ_panel = ChampPanel()
        self.augment_panel = AugmentPanel()
        self.build_panel = BuildPanel()
        self.stack.addWidget(self.champ_panel)
        self.stack.addWidget(self.augment_panel)
        self.stack.addWidget(self.build_panel)
        shell_layout.addWidget(self.stack, 1)

        self.footer = self._build_footer()
        shell_layout.addWidget(self.footer)

        self.champ_panel.bench_selected.connect(self._preview_bench_build)
        self.augment_panel.rescan_requested.connect(self.rescan_requested.emit)
        self._set_tab(0)

    def _build_header(self) -> DragHeader:
        header = DragHeader(self)
        header.setObjectName("Header")
        header.setFixedHeight(58)
        layout = QHBoxLayout(header)
        layout.setContentsMargins(14, 8, 10, 7)
        layout.setSpacing(9)
        layout.addWidget(BrandMark(32))
        title_box = QVBoxLayout()
        title_box.setSpacing(0)
        title = make_label("海斗助手", "BrandTitle")
        subtitle = make_label("ARAM · MAYHEM", "BrandSub")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        layout.addLayout(title_box)
        layout.addStretch(1)
        self.status_pill = StatusPill()
        self.status_pill.setFixedHeight(22)
        layout.addWidget(self.status_pill)
        self.mini_button = IconButton("⌄", "折叠为迷你模式（Ctrl+Shift+M）", size=26)
        self.mini_button.clicked.connect(self.toggle_mini)
        self.opacity_button = IconButton("◐", "调整透明度", size=26)
        self.opacity_button.clicked.connect(self.cycle_opacity)
        self.settings_button = IconButton("⚙", "更多选项", size=26)
        self.settings_button.clicked.connect(self._show_menu)
        self.close_button = IconButton("✕", "退出助手", size=26)
        self.close_button.clicked.connect(self.close)
        for button in (self.mini_button, self.opacity_button, self.settings_button, self.close_button):
            layout.addWidget(button)
        return header

    def _build_mini_bar(self) -> QFrame:
        bar = DragHeader(self)
        bar.setObjectName("Header")
        bar.setFixedHeight(46)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(12, 5, 8, 5)
        layout.setSpacing(8)
        layout.addWidget(BrandMark(24))
        self.mini_title = make_label("海斗助手", "White")
        self.mini_title.setStyleSheet("font-size: 12px; font-weight: 700;")
        self.mini_detail = make_label("等待对局", "Muted")
        self.mini_detail.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.mini_title)
        layout.addWidget(self.mini_detail, 1)
        self.mini_expand = IconButton("⌃", "展开", size=26)
        self.mini_expand.clicked.connect(self.toggle_mini)
        layout.addWidget(self.mini_expand)
        return bar

    def _build_tabs(self) -> QWidget:
        holder = QFrame()
        holder.setObjectName("Header")
        holder.setFixedHeight(37)
        layout = QHBoxLayout(holder)
        layout.setContentsMargins(10, 0, 10, 0)
        layout.setSpacing(2)
        self.tab_group = QButtonGroup(self)
        self.tab_buttons: list[QPushButton] = []
        for index, text in enumerate(("选人", "海克斯", "出装")):
            button = QPushButton(text)
            button.setObjectName("Tab")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda checked=False, i=index: self._set_tab(i))
            self.tab_group.addButton(button, index)
            self.tab_buttons.append(button)
            layout.addWidget(button)
        layout.addStretch(1)
        return holder

    def _build_footer(self) -> QWidget:
        footer = QFrame()
        footer.setObjectName("Header")
        footer.setFixedHeight(31)
        layout = QHBoxLayout(footer)
        layout.setContentsMargins(14, 0, 10, 0)
        layout.setSpacing(6)
        self.data_button = QPushButton("数据加载中…")
        self.data_button.setObjectName("LinkButton")
        self.data_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.data_button.clicked.connect(self._show_data_info)
        layout.addWidget(self.data_button)
        layout.addStretch(1)
        self.footer_status = make_label("", "Small")
        layout.addWidget(self.footer_status)
        self.clickthrough_button = IconButton("⌖", "切换鼠标穿透（Ctrl+Shift+L）", size=22)
        self.clickthrough_button.clicked.connect(self.toggle_click_through)
        layout.addWidget(self.clickthrough_button)
        return footer

    # ---------------------------------------------------------------- settings
    def _apply_settings(self) -> None:
        cfg = self.settings.settings
        self.setWindowOpacity(cfg.window.opacity)
        self.set_window_always_on_top(cfg.window.always_on_top)
        self.resize(max(320, cfg.window.width), max(520, cfg.window.height))
        self.setMinimumSize(max(320, cfg.window.min_width), 520)
        self.setMaximumSize(16777215, 16777215)
        if cfg.window.click_through:
            QTimer.singleShot(300, lambda: self.set_click_through(True, save=False))
        if cfg.window.mini:
            QTimer.singleShot(0, lambda: self._set_mini(True, save=False))

    def _restore_position(self) -> None:
        cfg = self.settings.settings.window
        screen = QApplication.primaryScreen()
        available = screen.availableGeometry() if screen else None
        if available is not None and self.height() > available.height() - 24:
            self.resize(self.width(), max(520, available.height() - 24))
        if cfg.x is not None and cfg.y is not None and available is not None:
            target = QRect(cfg.x, cfg.y, self.width(), self.height())
            if available.intersects(target):
                x = max(available.left(), min(cfg.x, available.right() - self.width()))
                y = max(available.top(), min(cfg.y, available.bottom() - self.height()))
                self.move(x, y)
                return
        if available is not None:
            self.move(available.right() - self.width() - 24, available.top() + 24)
        else:
            self.move(60, 60)

    def set_window_always_on_top(self, enabled: bool) -> None:
        flags = self.windowFlags()
        if enabled:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        else:
            flags &= ~Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags | Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool)
        self.show()

    # ------------------------------------------------------------------- state
    def set_lcu_status(self, status: LCUStatus) -> None:
        self._connected = status.connected
        phase = _PHASE_LABELS.get(status.phase, status.phase or "未连接")
        self._phase_text = phase
        if status.connected:
            self.status_pill.set_state("connected", phase)
        else:
            self.status_pill.set_state("waiting", "等待客户端")
        if status.connected and status.summoner_name:
            self.footer_status.setText(status.summoner_name)
        elif status.message:
            self.footer_status.setText(status.message[:26])
        self._update_mini_detail()

    def set_phase(self, phase: str) -> None:
        label = _PHASE_LABELS.get(phase, phase)
        self._phase_text = label
        if self._connected:
            self.status_pill.set_state("connected", label)
        if phase == "ChampSelect":
            self._set_tab(0)
        elif phase in ("InProgress", "Reconnect"):
            self._set_tab(1)
        elif phase in ("EndOfGame", "WaitingForStats") and self._my_summary:
            self._set_tab(2)
        self.footer_status.setText(label)
        self._update_mini_detail()

    def set_meta(self, meta: DatasetMeta) -> None:
        self._meta = meta
        label = f"{meta.patch} · {meta.source}" if meta.source else f"数据 {meta.patch}"
        self.data_button.setText(label)
        self.data_button.setToolTip(
            f"{meta.label}\n来源：{meta.source}\n协议：{meta.license}\n"
            f"更新：{meta.updated_label}\n样本对局：{meta.matches:,}\n点击查看说明"
        )
        self.champ_panel.set_state(
            self._champ_state or ChampSelectState(),
            self._my_summary,
            [self._summaries.get(cid) for cid in (self._champ_state.bench_champion_ids if self._champ_state else ())],
            meta,
        ) if self._champ_state else None
        if self._my_summary and self._my_summary.build:
            self.build_panel.set_data(self._my_summary.champion, self._my_summary.build, meta)
        if self._last_evaluations:
            self.augment_panel.set_data(
                self._my_summary.champion if self._my_summary else None,
                self._last_evaluations,
                meta=meta,
                status=self._vision_status(),
            )

    def set_champ_select(
        self,
        state: ChampSelectState,
        my_summary: ChampionSummary | None,
        bench_summaries: list[ChampionSummary | None],
    ) -> None:
        self._champ_state = state
        self._my_summary = my_summary
        self._summaries = {summary.champion.id: summary for summary in bench_summaries if summary}
        self.champ_panel.set_state(state, my_summary, bench_summaries, self._meta)
        if my_summary and my_summary.build:
            self.build_panel.set_data(my_summary.champion, my_summary.build, self._meta)
        self._set_tab(0)
        self._update_mini_detail()

    def set_augments(
        self,
        champion: Champion | None,
        evaluations: list[AugmentEvaluation],
        *,
        status: VisionStatus | None = None,
        raw_matches: int = 0,
    ) -> None:
        self._last_evaluations = evaluations
        self.augment_panel.set_data(
            champion,
            evaluations,
            meta=self._meta,
            status=status,
            raw_matches=raw_matches,
        )
        self.tab_buttons[1].setText("海克斯 ●" if evaluations else "海克斯")
        if evaluations:
            self._set_tab(1)
        self._update_mini_detail()

    def set_vision_status(self, status: VisionStatus) -> None:
        self._vision_status_value = status
        self.footer_status.setText(status.message[:32])
        self.augment_panel.set_status(status)

    def _vision_status(self) -> VisionStatus:
        return getattr(self, "_vision_status_value", VisionStatus(active=False, message="等待对局"))

    def _preview_bench_build(self, champion_id: int) -> None:
        summary = self._summaries.get(champion_id)
        if not summary or not summary.build:
            return
        self.build_panel.set_data(summary.champion, summary.build, self._meta)
        self._set_tab(2)
        self.show_toast(f"预览 {summary.champion.name} 的出装与加点")

    # --------------------------------------------------------------------- tabs
    def _set_tab(self, index: int) -> None:
        index = max(0, min(2, index))
        if hasattr(self, "tab_buttons"):
            for idx, button in enumerate(self.tab_buttons):
                button.setChecked(idx == index)
        if hasattr(self, "stack"):
            self.stack.setCurrentIndex(index)

    # -------------------------------------------------------------------- mini
    def toggle_mini(self) -> None:
        self._set_mini(not self._mini)

    def _set_mini(self, enabled: bool, *, save: bool = True) -> None:
        if enabled == self._mini:
            return
        self._mini = enabled
        if enabled:
            self._normal_size = (self.width(), self.height())
            self.header.hide()
            self.tabs.hide()
            self.stack.hide()
            self.footer.hide()
            self.mini_bar.show()
            self.setMinimumSize(0, 0)
            self.setMaximumSize(360, 58)
            self.resize(360, 58)
            self.setFixedSize(360, 58)
        else:
            self.mini_bar.hide()
            self.header.show()
            self.tabs.show()
            self.stack.show()
            self.footer.show()
            self.setMinimumSize(360, 520)
            self.setMaximumSize(16777215, 16777215)
            self.resize(max(360, self._normal_size[0]), max(520, self._normal_size[1]))
        self.settings.settings.window.mini = enabled
        if save:
            self.settings.save()
        self.mini_changed.emit(enabled)
        self._update_mini_detail()

    def _update_mini_detail(self) -> None:
        if not hasattr(self, "mini_detail"):
            return
        if self._champ_state:
            name = self._my_summary.champion.name if self._my_summary else f"英雄 {self._champ_state.my_champion_id}"
            if self._last_evaluations:
                self.mini_title.setText(name)
                self.mini_detail.setText(f"首选 {self._last_evaluations[0].augment.name}")
            else:
                self.mini_title.setText(name)
                self.mini_detail.setText(self._phase_text)
        else:
            self.mini_title.setText("海斗助手")
            self.mini_detail.setText(self._phase_text)

    # --------------------------------------------------------------- appearance
    def cycle_opacity(self) -> None:
        steps = [1.0, 0.92, 0.82, 0.7]
        current = round(self.windowOpacity(), 2)
        try:
            index = steps.index(current)
        except ValueError:
            index = 0
        self.set_opacity(steps[(index + 1) % len(steps)])

    def set_opacity(self, value: float) -> None:
        value = max(0.35, min(1.0, float(value)))
        self.setWindowOpacity(value)
        self.settings.settings.window.opacity = value
        self.settings.save()
        self.show_toast(f"透明度 {int(value * 100)}%")

    def toggle_click_through(self) -> None:
        enabled = not self.settings.settings.window.click_through
        self.set_click_through(enabled)
        self.show_toast("鼠标穿透已开启，按 Ctrl+Shift+L 关闭" if enabled else "鼠标穿透已关闭")

    def set_click_through(self, enabled: bool, *, save: bool = True) -> None:
        self.settings.settings.window.click_through = enabled
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, enabled)
        if os.name == "nt":
            try:
                import ctypes

                hwnd = int(self.winId())
                user32 = ctypes.windll.user32
                gwl_exstyle = -20
                ws_ex_transparent = 0x00000020
                ws_ex_layered = 0x00080000
                style = user32.GetWindowLongW(hwnd, gwl_exstyle)
                if enabled:
                    style |= ws_ex_transparent | ws_ex_layered
                else:
                    style &= ~ws_ex_transparent
                user32.SetWindowLongW(hwnd, gwl_exstyle, style)
                self.setWindowOpacity(self.windowOpacity())
            except Exception:
                log.debug("Could not toggle click-through", exc_info=True)
        if save:
            self.settings.save()

    def toggle_visibility(self) -> None:
        if self.isVisible():
            self.hide()
        else:
            self.show()
            self.raise_()
            self.activateWindow()

    # -------------------------------------------------------------------- menu
    def _show_menu(self) -> None:
        menu = QMenu(self)
        action_scan = menu.addAction("立即识别海克斯")
        action_scan.triggered.connect(self.rescan_requested.emit)
        action_refresh = menu.addAction("刷新统计数据")
        action_refresh.triggered.connect(self.refresh_requested.emit)
        opacity_menu = menu.addMenu("透明度")
        for percent in (100, 92, 82, 70):
            action = opacity_menu.addAction(f"{percent}%")
            action.triggered.connect(lambda checked=False, value=percent / 100: self.set_opacity(value))
        menu.addSeparator()
        action_settings = menu.addAction("打开配置文件")
        action_settings.triggered.connect(lambda: self._open_path(DEFAULT_SETTINGS_PATH))
        action_logs = menu.addAction("打开日志目录")
        action_logs.triggered.connect(lambda: self._open_path(LOG_DIR))
        action_reset = menu.addAction("重置窗口位置")
        action_reset.triggered.connect(self.reset_position)
        menu.addSeparator()
        action_mini = menu.addAction("退出迷你模式" if self._mini else "切换迷你模式")
        action_mini.triggered.connect(self.toggle_mini)
        action_click = menu.addAction("关闭鼠标穿透" if self.settings.settings.window.click_through else "开启鼠标穿透")
        action_click.triggered.connect(self.toggle_click_through)
        menu.addSeparator()
        action_quit = menu.addAction("退出助手")
        action_quit.triggered.connect(self.close)
        menu.exec(self.settings_button.mapToGlobal(self.settings_button.rect().bottomLeft()))

    def _open_path(self, path: Any) -> None:
        try:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        except Exception as exc:
            self.show_toast(f"无法打开路径：{exc}")

    def reset_position(self) -> None:
        screen = QApplication.primaryScreen()
        if screen:
            available = screen.availableGeometry()
            self.move(available.right() - self.width() - 24, available.top() + 24)
            self.show_toast("窗口位置已重置")

    def _show_data_info(self) -> None:
        if not self._meta:
            self.show_toast("统计数据尚未加载")
            return
        self.show_toast(
            f"{self._meta.label} · {self._meta.source} · {self._meta.license} · "
            f"更新 {self._meta.updated_label}",
            timeout_ms=4200,
        )

    def show_toast(self, message: str, timeout_ms: int = 2600) -> None:
        self._toast.show_message(message, timeout_ms)

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        # Keep the overlay out of BitBlt/DWM captures so the OCR scanner only
        # sees the game, not our own recommendation panel.
        QTimer.singleShot(350, self._exclude_from_capture)

    def _exclude_from_capture(self) -> None:
        if os.name != "nt" or not self.settings.settings.ui.exclude_from_capture:
            return
        try:
            import ctypes

            hwnd = int(self.winId())
            # WDA_EXCLUDEFROMCAPTURE (Windows 10 2004+).
            ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, 0x00000011)
        except Exception:
            log.debug("Could not exclude overlay from capture", exc_info=True)

    # ------------------------------------------------------------------- close
    def closeEvent(self, event: Any) -> None:
        try:
            if not self._mini:
                self.settings.settings.window.width = self.width()
                self.settings.settings.window.height = self.height()
            self.settings.settings.window.x = self.x()
            self.settings.settings.window.y = self.y()
            self.settings.settings.window.opacity = round(self.windowOpacity(), 2)
            self.settings.save()
        except Exception:
            log.debug("Could not save window geometry", exc_info=True)
        self.closed.emit()
        event.accept()

    def keyPressEvent(self, event: Any) -> None:
        if event.key() == Qt.Key.Key_Escape and self._mini:
            self.toggle_mini()
        else:
            super().keyPressEvent(event)


def _make_icon() -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    draw_hex_badge(painter, QRectF(4, 4, 56, 56), "海")
    painter.end()
    return QIcon(pixmap)
