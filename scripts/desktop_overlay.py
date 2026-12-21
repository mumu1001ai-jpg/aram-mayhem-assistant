"""Always-on-top desktop icon for the DSH ARAM: Mayhem plugin.

Collapsed: a 68 px hex icon. Click to expand into a compact overlay with
champion, recommended augments and build data. The window is independent of
the DSH page; it polls the local service at 127.0.0.1:8123.
"""

from __future__ import annotations

import argparse
import ctypes
import html
import json
import logging
import math
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any
from urllib.parse import quote

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QLockFile,
    QParallelAnimationGroup,
    QPoint,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _enable_dpi_awareness() -> None:
    """DPI-aware coordinates without importing the optional OCR/Pillow stack."""
    if os.name != "nt":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


log = logging.getLogger("aram-overlay")


class _KbdLlHookStruct(ctypes.Structure):
    _fields_ = [
        ("vkCode", ctypes.c_uint32),
        ("scanCode", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


_WH_KEYBOARD_LL = 13
_WM_KEYDOWN = 0x0100
_WM_KEYUP = 0x0101
_WM_SYSKEYDOWN = 0x0104
_WM_SYSKEYUP = 0x0105

TIER_COLORS = {"T0": "#D9B86C", "T1": "#5BD2C0", "T2": "#7FA6D9", "T3": "#8895A8"}
TIER_BG = {"T0": "#2A2315", "T1": "#112924", "T2": "#152238", "T3": "#1B2330"}
RARITY = {
    "prismatic": {
        "fill": "qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #5CE1E6, stop:0.5 #B388FF, stop:1 #FFD166)",
        "color": "#1A1408",
        "border": "#F0D79A",
    },
    "gold": {"fill": "#2A2315", "color": "#E8C77A", "border": "#C8AA6E"},
    "silver": {"fill": "#202733", "color": "#D7DEE8", "border": "#AEBACB"},
}
COLORS = {
    "bg": "#0A111D",
    "surface": "#111C2C",
    "surface2": "#17243A",
    "border": "#263A55",
    "text": "#E8F0FB",
    "muted": "#8CA2BF",
    "gold": "#D9B86C",
    "gold2": "#F0D79A",
    "teal": "#5BD2C0",
    "red": "#FF7185",
    "green": "#62D19A",
}

STYLE = f"""
* {{
  font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif;
  color: {COLORS["text"]};
}}
QWidget#Root {{ background: transparent; }}
QFrame#Shell {{
  background: qlineargradient(x1:0,y1:0,x2:1,y2:1,
    stop:0 #0D1727, stop:0.55 #0B1422, stop:1 #101B2C);
  border: 1px solid #2A405E;
  border-radius: 16px;
}}
QFrame#Card {{
  background: #111C2C;
  border: 1px solid #1E2F47;
  border-radius: 11px;
}}
QFrame#Row {{
  background: #101B2A;
  border: 1px solid #1C2C43;
  border-radius: 9px;
}}
QFrame#Row:hover {{
  background: #142238;
  border: 1px solid #2A4262;
}}
QLabel#Title {{ font-size: 16px; font-weight: 700; }}
QLabel#Sub {{ font-size: 9px; color: {COLORS["muted"]}; }}
QLabel#Muted {{ color: {COLORS["muted"]}; font-size: 10px; }}
QLabel#HeroName {{ font-size: 18px; font-weight: 700; }}
QLabel#HeroTitle {{ font-size: 10px; color: {COLORS["muted"]}; }}
QLabel#BigRate {{ font-size: 24px; font-weight: 700; color: {COLORS["gold2"]}; }}
QLabel#Section {{ font-size: 12px; font-weight: 700; }}
QLabel#Toast {{
  background: #1B2A40; border: 1px solid #3A567A; border-radius: 7px;
  padding: 6px 9px; font-size: 10px;
}}
QPushButton#Tab {{
  background: transparent; border: none;
  border-bottom: 2px solid transparent;
  color: {COLORS["muted"]}; padding: 7px 7px 6px; font-size: 11px;
}}
QPushButton#Tab:checked {{
  color: {COLORS["gold2"]}; border-bottom: 2px solid {COLORS["gold"]};
}}
QPushButton#Icon {{
  background: transparent; border: 1px solid transparent;
  border-radius: 7px; color: {COLORS["muted"]}; font-size: 14px; font-weight: 700;
}}
QPushButton#Icon:hover {{ background: #1B2A40; border: 1px solid #2A405E; }}
QPushButton#Gold {{
  background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #D9B86C, stop:1 #E8CF96);
  border: none; border-radius: 8px; color: #1B160A;
  font-size: 11px; font-weight: 700; padding: 7px 12px;
}}
QPushButton#Ghost {{
  background: #152236; border: 1px solid #2A405E; border-radius: 8px;
  color: {COLORS["text"]}; font-size: 11px; padding: 6px 10px;
}}
QPushButton#Link {{
  background: transparent; border: none; color: {COLORS["muted"]};
  font-size: 10px; padding: 0; text-align: left;
}}
QLineEdit {{
  background: #101B2A; border: 1px solid #2A405E; border-radius: 7px;
  padding: 5px 8px; font-size: 11px; color: {COLORS["text"]};
}}
QCheckBox {{ font-size: 10px; color: {COLORS["muted"]}; spacing: 4px; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 6px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #2B405D; min-height: 24px; border-radius: 3px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QToolTip {{
  background: #152236; color: {COLORS["text"]}; border: 1px solid #345071;
  padding: 4px 6px; font-size: 10px;
}}
"""


def _pct(value: Any, digits: int = 1) -> str:
    try:
        return f"{float(value) * 100:.{digits}f}%"
    except (TypeError, ValueError):
        return "--"


def _num(value: Any) -> str:
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return "--"


def _clear(layout: QVBoxLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            continue
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        child = item.layout()
        if child is not None:
            _clear(child)


def _label(text: str, name: str = "Muted", *, wrap: bool = False, align: Any = None) -> QLabel:
    label = QLabel(str(text))
    label.setObjectName(name)
    label.setWordWrap(wrap)
    if align is not None:
        label.setAlignment(align)
    return label


def _tier_badge(tier: str) -> QLabel:
    color = TIER_COLORS.get(tier, TIER_COLORS["T2"])
    bg = TIER_BG.get(tier, TIER_BG["T2"])
    badge = QLabel(tier or "T2")
    badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
    badge.setFixedHeight(17)
    badge.setStyleSheet(
        f"background: {bg}; color: {color}; border: 1px solid {color}66; "
        "border-radius: 4px; font-size: 9px; font-weight: 700; padding: 1px 4px;"
    )
    return badge


def _chip(text: str, color: str | None = None) -> QLabel:
    chip = QLabel(str(text))
    color = color or COLORS["muted"]
    chip.setStyleSheet(
        f"background: {color}14; color: {color}; border: 1px solid {color}44; "
        "border-radius: 4px; font-size: 9px; padding: 1px 5px;"
    )
    return chip


class ElideLabel(QLabel):
    """Single-line label that elides with ``...`` so long Riot IDs never widen the panel."""

    def __init__(self, text: str = "", object_name: str = "") -> None:
        super().__init__("")
        self._full_text = str(text or "")
        if object_name:
            self.setObjectName(object_name)
        self.setMinimumWidth(0)
        if self._full_text:
            self.setToolTip(self._full_text)

    def set_full_text(self, text: str) -> None:
        self._full_text = str(text or "")
        self.setToolTip(self._full_text)
        self._apply_elide()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_elide()

    def _apply_elide(self) -> None:
        width = self.width()
        if width <= 4:
            self.setText(self._full_text)
            return
        elided = self.fontMetrics().elidedText(self._full_text, Qt.TextElideMode.ElideRight, width)
        self.setText(elided)


def _rarity_badge(rarity: str, label: str) -> QLabel:
    """In-game augment rarity accents: silver, gold, prismatic."""
    theme = RARITY.get(str(rarity), RARITY["gold"])
    badge = QLabel(label or str(rarity or "?"))
    badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
    badge.setStyleSheet(
        f"background: {theme['fill']}; color: {theme['color']}; "
        f"border: 1px solid {theme['border']}; border-radius: 4px; "
        "font-size: 9px; font-weight: 700; padding: 1px 5px;"
    )
    return badge


def _avatar(name: str, tier: str = "T2", size: int = 40) -> QLabel:
    palette = ["#365E7A", "#64518F", "#8B6038", "#34736B", "#7D4E60"]
    color = palette[sum(ord(ch) for ch in (name or "?")) % len(palette)]
    label = QLabel((name or "?")[:1])
    label.setFixedSize(size, size)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setStyleSheet(
        f"background: {color}; color: white; border: 2px solid {TIER_COLORS.get(tier, '#7FA6D9')}; "
        f"border-radius: {size // 2}px; font-size: {max(12, int(size * 0.38))}px; font-weight: 700;"
    )
    return label


class DragHeader(QFrame):
    def __init__(self, window: FloatingOverlay) -> None:
        super().__init__()
        self._window = window
        self._origin: QPoint | None = None
        self._window_origin: QPoint | None = None

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = event.globalPosition().toPoint()
            self._window_origin = self._window.pos()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._origin is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._window.move(self._window_origin + event.globalPosition().toPoint() - self._origin)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._origin = None
        self._window_origin = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._window.collapse()
        super().mouseDoubleClickEvent(event)


class IconWidget(QWidget):
    clicked = Signal()

    def __init__(self, overlay: FloatingOverlay) -> None:
        super().__init__()
        self._overlay = overlay
        self._press: QPoint | None = None
        self._origin: QPoint | None = None
        self._moved = False
        self.setFixedSize(68, 68)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("海斗助手 · 点击展开")

    def set_status(self, connected: bool, phase: str = "") -> None:
        self._connected = connected
        self._phase = phase
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(5, 5, 58, 58)
        path = QPainterPath()
        cx, cy, radius = rect.center().x(), rect.center().y(), 27
        for index in range(6):
            angle = math.radians(60 * index - 30)
            point = QPoint(int(cx + radius * math.cos(angle)), int(cy + radius * math.sin(angle)))
            if index == 0:
                path.moveTo(point)
            else:
                path.lineTo(point)
        path.closeSubpath()
        gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
        gradient.setColorAt(0, QColor("#E9D39A"))
        gradient.setColorAt(1, QColor("#A87A32"))
        painter.setPen(QPen(QColor("#3A2D16"), 1.5))
        painter.setBrush(gradient)
        painter.drawPath(path)
        painter.setPen(QColor("#1A1408"))
        font = QFont(self.font())
        font.setPixelSize(24)
        font.setWeight(QFont.Weight.Bold)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "海")
        connected = getattr(self, "_connected", False)
        painter.setPen(QPen(QColor("#0A111D"), 2))
        painter.setBrush(QColor(COLORS["green"] if connected else COLORS["red"]))
        painter.drawEllipse(QRectF(50, 50, 12, 12))
        painter.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.globalPosition().toPoint()
            self._origin = self._overlay.pos()
            self._moved = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._press is not None and event.buttons() & Qt.MouseButton.LeftButton:
            delta = event.globalPosition().toPoint() - self._press
            if abs(delta.x()) + abs(delta.y()) > 3:
                self._moved = True
                self._overlay.move(self._origin + delta)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if not self._moved:
                self.clicked.emit()
            else:
                self._overlay._on_icon_drag_release()
            self._press = None
        super().mouseReleaseEvent(event)


class BenchRow(QFrame):
    clicked = Signal(int)

    def __init__(self, summary: dict[str, Any], my: dict[str, Any] | None, active: bool) -> None:
        super().__init__()
        self._cid = int(summary["champion"]["id"])
        self.setObjectName("Row")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if active:
            self.setStyleSheet("QFrame#Row { border: 1px solid #D9B86C; background: #17243A; border-radius: 9px; }")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(7)
        c = summary["champion"]
        layout.addWidget(_avatar(c.get("name", ""), c.get("tier", "T2"), 30))
        body = QVBoxLayout()
        body.setSpacing(1)
        title = QHBoxLayout()
        title.setSpacing(4)
        title.addWidget(_label(c.get("name", ""), "Section"))
        title.addWidget(_tier_badge(c.get("tier", "T2")))
        title.addStretch(1)
        body.addLayout(title)
        aug = (summary.get("top_augments") or [{}])[0].get("augment", {}).get("name")
        body.addWidget(_label(f"首选 {aug}" if aug else "暂无英雄样本", "Muted"))
        layout.addLayout(body, 1)
        right = QVBoxLayout()
        right.setSpacing(1)
        rate = QLabel(c.get("win_rate_label", "--"))
        rate.setStyleSheet("font-size: 13px; font-weight: 700;")
        rate.setAlignment(Qt.AlignmentFlag.AlignRight)
        right.addWidget(rate)
        if my:
            try:
                delta = float(c.get("win_rate", 0)) - float(my["champion"].get("win_rate", 0))
                text = f"{delta * 100:+.1f} vs 我的"
                color = COLORS["green"] if delta >= 0 else COLORS["red"]
            except (TypeError, ValueError):
                text = "海斗胜率"
                color = COLORS["muted"]
        else:
            text = "海斗胜率"
            color = COLORS["muted"]
        delta_label = QLabel(text)
        delta_label.setStyleSheet(f"font-size: 9px; color: {color};")
        delta_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        right.addWidget(delta_label)
        layout.addLayout(right)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._cid)
        super().mouseReleaseEvent(event)


class FloatingOverlay(QWidget):
    def __init__(
        self,
        root: Path,
        api: str,
        *,
        start_expanded: bool = False,
        persist_pref: bool = False,
    ) -> None:
        super().__init__()
        self.root = root
        self.api_base = api.rstrip("/")
        self.persist_pref = persist_pref
        self.snap: dict[str, Any] | None = None
        self.live_data: dict[str, Any] | None = None
        self.mmr_data: dict[str, Any] | None = None
        self.mmr_error = ""
        self.mmr_copied_note = ""
        self.scan: dict[str, Any] | None = None
        self.preview: dict[str, Any] | None = None
        self.service_error = ""
        self.scan_error = ""
        self.tab = "champ"
        self.expanded = False
        self.scanning = False
        self._scan_restore_state: tuple[bool, QPoint, QSize] | None = None
        self._expanded_at = 0.0
        self._signature: Any = None
        self._search_busy = False
        self._peeked = False
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._hide_peek)
        self._icon_animation: QParallelAnimationGroup | None = None
        self._state_path = root / "config" / "overlay_state.json"
        self._pid_path = root / "data" / "cache" / "overlay.pid"
        self._lock_path = root / "data" / "cache" / "overlay.lock"
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        self._pid_path.parent.mkdir(parents=True, exist_ok=True)
        self.setWindowTitle("海斗助手")
        self.setObjectName("Root")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setStyleSheet(STYLE)
        self.setWindowIcon(_make_icon())
        self._api = ApiClient(self.api_base, self)
        self._api.snapshot_ready.connect(self._on_snapshot)
        self._api.snapshot_failed.connect(self._on_snapshot_error)
        self._api.live_ready.connect(self._on_live)
        self._api.mmr_ready.connect(self._on_mmr)
        self._api.mmr_failed.connect(self._on_mmr_error)
        self._api.scan_ready.connect(self._on_scan)
        self._api.scan_failed.connect(self._on_scan_error)
        self._api.champion_ready.connect(self._on_champion)
        self._api.request_failed.connect(self._on_request_error)

        self.stack = QStackedWidget()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.stack.addWidget(self._build_icon_page())
        self.stack.addWidget(self._build_panel_page())
        outer.addWidget(self.stack)
        self._restore_position()
        self._apply_mode(False, start_expanded)
        self._poll = QTimer(self)
        self._poll.setInterval(2200)
        self._poll.timeout.connect(self._poll_service)
        self._poll.start()
        # Some games (including League's borderless fullscreen window) are
        # themselves WS_EX_TOPMOST and can end up above a Qt tool window when
        # they regain focus. Re-assert topmost without activating our window.
        self._top_timer = QTimer(self)
        self._top_timer.setInterval(1200)
        self._top_timer.timeout.connect(self._raise_topmost)
        self._top_timer.start()
        self._f9_down = False
        self._f9_timer = QTimer(self)
        self._f9_timer.setInterval(80)
        self._f9_timer.timeout.connect(self._poll_f9)
        self._f9_timer.start()
        self._wake_enabled = False
        self._wake_hotkey = "Shift+Z"
        self._wake_mods: set[str] = {"shift"}
        self._wake_vk = 0x5A
        self._wake_down = False
        self._scan_hotkey = "Shift+X"
        self._scan_mods: set[str] = {"shift"}
        self._scan_vk = 0x58
        self._scan_down = False
        self._hotkey_mtime = 0.0
        self._hotkey_timer = QTimer(self)
        self._hotkey_timer.setInterval(1500)
        self._hotkey_timer.timeout.connect(self._reload_hotkey_config)
        self._hotkey_timer.start()
        self._wake_timer = QTimer(self)
        self._wake_timer.setInterval(80)
        self._wake_timer.timeout.connect(self._poll_wake_hotkey)
        self._keyboard_hook = None
        self._keyboard_hook_proc = None
        self._registered_hotkeys: dict[int, str] = {}
        self._registered_signature: tuple[Any, ...] | None = None
        self._reload_hotkey_config(force=True)
        QTimer.singleShot(100, self._sync_hotkey_registration)
        QTimer.singleShot(120, self._api.get_snapshot)
        if start_expanded:
            QTimer.singleShot(200, self.expand)

    # ------------------------------------------------------------------- UI
    def _build_icon_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("Root")
        layout = QHBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.icon = IconWidget(self)
        self.icon.clicked.connect(self.expand)
        layout.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignCenter)
        self.scan_label = QLabel("扫描中…")
        self.scan_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.scan_label.setStyleSheet(
            "background: #101B2C; color: #E9D39A; border: 1px solid #C98B2B; "
            "border-radius: 8px; padding: 8px 12px; font-size: 12px; font-weight: 600;"
        )
        self.scan_label.hide()
        layout.addWidget(self.scan_label, 1, Qt.AlignmentFlag.AlignVCenter)
        return page

    def _build_panel_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("Root")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        self.shell = QFrame()
        self.shell.setObjectName("Shell")
        shadow = QGraphicsDropShadowEffect(self.shell)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 5)
        shadow.setColor(QColor(0, 0, 0, 150))
        self.shell.setGraphicsEffect(shadow)
        layout.addWidget(self.shell)
        body = QVBoxLayout(self.shell)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        header = DragHeader(self)
        header.setFixedHeight(48)
        head = QHBoxLayout(header)
        head.setContentsMargins(12, 6, 8, 4)
        head.setSpacing(7)
        mark = QLabel("海")
        mark.setFixedSize(26, 26)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setStyleSheet(
            "background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #E9D39A, stop:1 #A87A32); "
            "color: #1A1408; border-radius: 7px; font-weight: 700;"
        )
        head.addWidget(mark)
        title_box = QVBoxLayout()
        title_box.setSpacing(0)
        title = _label("海斗助手", "Title")
        title_box.addWidget(title)
        self.phase_label = _label("等待客户端", "Sub")
        title_box.addWidget(self.phase_label)
        head.addLayout(title_box)
        head.addStretch(1)
        self.collapse_btn = QPushButton("收起")
        self.collapse_btn.setObjectName("Icon")
        self.collapse_btn.setFixedSize(38, 24)
        self.collapse_btn.setStyleSheet("font-size: 10px; font-weight: 600;")
        self.collapse_btn.setToolTip("缩小为屏幕图标（Esc）")
        self.collapse_btn.clicked.connect(self.collapse)
        head.addWidget(self.collapse_btn)
        close = QPushButton("✕")
        close.setObjectName("Icon")
        close.setFixedSize(24, 24)
        close.setToolTip("退出")
        close.clicked.connect(self.close)
        head.addWidget(close)
        for child in header.findChildren(QLabel):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        body.addWidget(header)

        tabs = QFrame()
        tab_layout = QHBoxLayout(tabs)
        tab_layout.setContentsMargins(9, 0, 9, 0)
        tab_layout.setSpacing(2)
        self.tab_group = QButtonGroup(self)
        self.tab_buttons: list[QPushButton] = []
        for index, (key, text) in enumerate(
            (
                ("champ", "英雄"),
                ("augment", "推荐海克斯"),
                ("build", "出装"),
                ("live", "对局"),
                ("mmr", "隐藏分"),
            )
        ):
            button = QPushButton(text)
            button.setObjectName("Tab")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda checked=False, k=key: self._select_tab(k))
            self.tab_group.addButton(button, index)
            self.tab_buttons.append(button)
            tab_layout.addWidget(button)
        tab_layout.addStretch(1)
        body.addWidget(tabs)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.content = QWidget()
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(11, 8, 11, 8)
        self.content_layout.setSpacing(8)
        self.scroll.setWidget(self.content)
        body.addWidget(self.scroll, 1)

        self.footer = QLabel("")
        self.footer.setObjectName("Muted")
        self.footer.setContentsMargins(12, 4, 12, 8)
        self.footer.setWordWrap(True)
        body.addWidget(self.footer)
        self._select_tab("champ")
        return page

    # --------------------------------------------------------------- window
    def _apply_mode(self, expanded: bool, start_expanded: bool = False) -> None:
        self.expanded = expanded
        if expanded:
            self._expanded_at = time.monotonic()
            self._hide_timer.stop()
            if self._icon_animation is not None:
                self._icon_animation.stop()
                self._icon_animation = None
            self.setWindowOpacity(1.0)
            self.stack.setCurrentIndex(1)
            self.setMinimumSize(350, 480)
            self.setMaximumSize(500, 900)
            self.resize(390, 620)
            self._clamp_to_screen()
            self._raise_topmost()
            self._api.get_snapshot()
            if self.tab == "mmr":
                self._api.get_mmr()
            else:
                self._api.get_live(self._preview_champion_id())
            self._rebuild(force=True)
        else:
            self.stack.setCurrentIndex(0)
            self.setMinimumSize(68, 68)
            self.setMaximumSize(68, 68)
            self.resize(68, 68)
            self._hide_timer.stop()
            self._peeked = True
            self._snap_icon(peek=True, animate=False)
            self.setWindowOpacity(0.62)
            self._raise_topmost()

    def _edge_x(self, peek: bool) -> int:
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return self.x()
        area = screen.availableGeometry()
        if peek:
            # Keep only 30% of the icon on screen; the rest stays outside the
            # right edge until the mouse enters the visible sliver.
            ratio = 0.70
            visible = max(18, round(self.width() * (1.0 - ratio)))
            return area.right() - visible
        return area.right() - self.width() + 1

    def _snap_right(self) -> None:
        """Backward-compatible alias for the half-hidden right edge."""

        self._snap_icon(peek=True, animate=False)

    def _snap_icon(self, *, peek: bool, animate: bool) -> None:
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        target_x = self._edge_x(peek)
        target_y = self.y()
        target_y = max(area.top() + 12, min(target_y, area.bottom() - self.height() - 12))
        target = QPoint(target_x, target_y)
        self._peeked = peek
        if not animate or not self.isVisible():
            self.move(target)
            self.setWindowOpacity(0.62 if peek else 1.0)
            return
        if self._icon_animation is not None:
            self._icon_animation.stop()
        group = QParallelAnimationGroup(self)
        move = QPropertyAnimation(self, b"pos", group)
        move.setDuration(180)
        move.setStartValue(self.pos())
        move.setEndValue(target)
        move.setEasingCurve(QEasingCurve.Type.OutCubic)
        fade = QPropertyAnimation(self, b"windowOpacity", group)
        fade.setDuration(180)
        fade.setStartValue(float(self.windowOpacity()))
        fade.setEndValue(0.62 if peek else 1.0)
        fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        group.addAnimation(move)
        group.addAnimation(fade)
        group.finished.connect(lambda: setattr(self, "_icon_animation", None))
        self._icon_animation = group
        group.start()

    def _reveal_icon(self) -> None:
        if self.expanded:
            return
        self._hide_timer.stop()
        self._snap_icon(peek=False, animate=True)

    def _hide_peek(self) -> None:
        if self.expanded or self.underMouse():
            return
        self._snap_icon(peek=True, animate=True)

    def _startup_peek(self) -> None:
        """Show the icon fully for a moment when it first launches."""
        if self.expanded:
            return
        self._snap_icon(peek=False, animate=True)
        QTimer.singleShot(1800, self._startup_settle)

    def _startup_settle(self) -> None:
        if not self.expanded and not self.underMouse():
            self._snap_icon(peek=True, animate=True)

    def enterEvent(self, event):
        self._hide_timer.stop()
        if not self.expanded:
            self._reveal_icon()
        super().enterEvent(event)

    def leaveEvent(self, event):
        if not self.expanded:
            self._hide_timer.start(400)
        super().leaveEvent(event)

    def _on_icon_drag_release(self) -> None:
        if self.expanded:
            return
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        if self.x() + self.width() >= area.right() - 20 or self.x() <= area.left() + 20:
            self._snap_icon(peek=True, animate=True)
        else:
            self._peeked = False
            self.setWindowOpacity(1.0)
        self._save_position()

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self._raise_topmost)

    def _raise_topmost(self) -> None:
        if os.name != "nt":
            return
        try:
            hwnd = int(self.winId())
            # HWND_TOPMOST + SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
            ctypes.windll.user32.SetWindowPos(
                hwnd, -1, 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0010
            )
        except (OSError, ValueError):
            pass

    def changeEvent(self, event):
        # Clicking into the game (or any other app) should get the overlay out
        # of the way: collapse to the 68 px icon automatically.
        if (
            event.type() == QEvent.Type.WindowDeactivate
            and self.expanded
            and time.monotonic() - self._expanded_at > 0.35
        ):
            QTimer.singleShot(80, self._collapse_if_inactive)
        super().changeEvent(event)

    def _collapse_if_inactive(self) -> None:
        if self.expanded and not self.isActiveWindow():
            self.collapse()

    def expand(self) -> None:
        if self.expanded:
            return
        self._apply_mode(True)
        self.raise_()
        self.activateWindow()
    def collapse(self) -> None:
        if not self.expanded:
            return
        self._apply_mode(False)
        self._save_position()

    def toggle(self) -> None:
        self.collapse() if self.expanded else self.expand()

    def _clamp_to_screen(self) -> None:
        screen = QApplication.primaryScreen()
        if not screen:
            return
        available = screen.availableGeometry()
        x = max(available.left(), min(self.x(), available.right() - self.width()))
        y = max(available.top(), min(self.y(), available.bottom() - self.height()))
        self.move(x, y)

    def _restore_position(self) -> None:
        x = y = None
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                x, y = data.get("x"), data.get("y")
        except (OSError, ValueError):
            pass
        screen = QApplication.primaryScreen()
        available = screen.availableGeometry() if screen else None
        if (
            isinstance(x, int)
            and isinstance(y, int)
            and available is not None
            and available.intersects(QRectF(x, y, 68, 68).toRect())
        ):
            self.move(max(available.left(), min(x, available.right() - 68)),
                      max(available.top(), min(y, available.bottom() - 68)))
            return
        if available is not None:
            self.move(available.right() - 90, available.top() + 26)
        else:
            self.move(80, 80)

    def _save_position(self) -> None:
        try:
            self._state_path.write_text(
                json.dumps({"x": self.x(), "y": self.y()}, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:
            pass

    def closeEvent(self, event):
        self._save_position()
        self._poll.stop()
        self._wake_timer.stop()
        if self._keyboard_hook:
            try:
                ctypes.windll.user32.UnhookWindowsHookEx(self._keyboard_hook)
            except OSError:
                pass
            self._keyboard_hook = None
            self._keyboard_hook_proc = None
        if self.persist_pref:
            try:
                pref = self.root / "config" / "overlay_pref.json"
                pref.parent.mkdir(parents=True, exist_ok=True)
                pref.write_text(json.dumps({"enabled": False}, ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass
        try:
            self._pid_path.unlink()
        except OSError:
            pass
        event.accept()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self.expanded:
            self.collapse()
        else:
            super().keyPressEvent(event)

    # ---------------------------------------------------------------- events
    def _preview_champion_id(self) -> int | None:
        if not self.preview:
            return None
        try:
            cid = int((self.preview.get("champion") or {}).get("id") or 0)
            return cid if cid > 0 else None
        except (TypeError, ValueError):
            return None

    def _poll_service(self) -> None:
        self._api.get_snapshot()
        if self.expanded:
            if self.tab == "mmr":
                self._api.get_mmr()
            else:
                self._api.get_live(self._preview_champion_id())

    def _on_live(self, data: dict[str, Any]) -> None:
        self.live_data = data
        self._rebuild()

    def _on_mmr(self, data: dict[str, Any]) -> None:
        self.mmr_data = data
        self.mmr_error = ""
        self._rebuild()

    def _on_mmr_error(self, message: str) -> None:
        self.mmr_error = message
        self._rebuild(force=True)

    def _on_snapshot(self, data: dict[str, Any]) -> None:
        self.snap = data
        self.service_error = ""
        lcu = data.get("lcu") or {}
        self.icon.set_status(bool(lcu.get("connected")), str(lcu.get("phase", "")))
        phase = {
            "ChampSelect": "选人阶段", "InProgress": "对局中", "Reconnect": "重连中",
            "Lobby": "大厅", "None": "空闲", "Disconnected": "等待客户端",
        }.get(str(lcu.get("phase") or "Disconnected"), str(lcu.get("phase") or ""))
        self.phase_label.setText(
            f"{lcu.get('summoner') or 'LCU'} · {phase}" if lcu.get("connected") else "等待英雄联盟客户端"
        )
        self._refresh_preview()
        self._rebuild()

    def _on_snapshot_error(self, message: str) -> None:
        self.service_error = message
        self.icon.set_status(False)
        self.phase_label.setText("本地服务未连接")
        self._rebuild(force=True)

    def _on_scan(self, data: dict[str, Any]) -> None:
        self.scanning = False
        self._restore_after_scan()
        self._rebuild(force=True)
        if not data.get("ok"):
            self.scan_error = str(data.get("error") or "识别失败")
            self.scan = None
        else:
            self.scan = data
            self.scan_error = ""
        self._rebuild(force=True)

    def _on_scan_error(self, message: str) -> None:
        self.scanning = False
        self._restore_after_scan()
        self.scan_error = message
        self._rebuild(force=True)

    def _restore_after_scan(self) -> None:
        if self._scan_restore_state is None:
            return
        was_expanded, position, size = self._scan_restore_state
        self._scan_restore_state = None
        self.scan_label.hide()
        self.setMinimumSize(0, 0)
        self.setMaximumSize(16777215, 16777215)
        if was_expanded:
            self.expanded = False
            self._apply_mode(True)
            self.resize(size)
            self.move(position)
        else:
            self._apply_mode(False)
            self.resize(size)
            self.move(position)
        self.show()
        self.raise_()
        self._raise_topmost()

    def _enter_scan_mode(self) -> None:
        """Hide the panel, show a compact scanning icon, and keep it visible."""

        if self._scan_restore_state is not None:
            return
        self._scan_restore_state = (self.expanded, self.pos(), self.size())
        self.expanded = False
        self._hide_timer.stop()
        self.stack.setCurrentIndex(0)
        self.scan_label.setText("扫描中…")
        self.scan_label.show()
        self.setMinimumSize(0, 0)
        self.setMaximumSize(420, 90)
        self.resize(220, 68)
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            # Keep the scanning pill above the augment title strip.
            self.move(
                area.left() + max(8, (area.width() - self.width()) // 2),
                area.top() + 24,
            )
        self.setWindowOpacity(1.0)
        self.show()
        self.raise_()
        self._raise_topmost()

    def _on_champion(self, data: dict[str, Any]) -> None:
        self._search_busy = False
        self.preview = data.get("summary")
        self.tab = "champ"
        self._select_tab("champ")
        self._rebuild(force=True)

    def _on_request_error(self, message: str) -> None:
        self._search_busy = False
        self.scan_error = message
        self._rebuild(force=True)

    def _refresh_preview(self) -> None:
        if not self.preview:
            return
        cid = self.preview.get("champion", {}).get("id")
        for summary in (self.snap or {}).get("bench", []):
            if summary.get("champion", {}).get("id") == cid:
                self.preview = summary
                return
        if (self.snap or {}).get("my_champion", {}).get("champion", {}).get("id") == cid:
            self.preview = (self.snap or {}).get("my_champion")
            return

    def _active(self) -> dict[str, Any] | None:
        return self.preview or (self.snap or {}).get("my_champion")

    def _signature_now(self) -> Any:
        snap = self.snap or {}
        lcu = snap.get("lcu") or {}
        my = snap.get("my_champion") or {}
        live = (self.live_data or {}).get("live") or {}
        rec = (self.live_data or {}).get("recommendation") or {}
        mmr = (self.mmr_data or {}).get("mmr") or {}
        return (
            self.expanded,
            self.tab,
            self.service_error,
            self.scan_error,
            self.mmr_error,
            self.mmr_copied_note,
            self.scan.get("at") if self.scan else None,
            self.scanning,
            lcu.get("connected"),
            lcu.get("phase"),
            (my.get("champion") or {}).get("id"),
            tuple(item.get("champion", {}).get("id") for item in snap.get("bench", [])),
            (self.preview or {}).get("champion", {}).get("id"),
            (snap.get("meta") or {}).get("patch"),
            live.get("available"),
            live.get("source"),
            int((live.get("current_gold") or 0) // 50),
            tuple(
                (p.get("champion_id"), len(p.get("items") or []), p.get("kda_label"))
                for p in ((live.get("enemy_team") or {}).get("players") or [])
            ),
            rec.get("champion_id"),
            rec.get("detected_role"),
            rec.get("recommended_route"),
            ((rec.get("last_death") or {}).get("dominant_label")),
            tuple(item.get("id") for item in (rec.get("next_items") or [])),
            tuple(item.get("id") for item in (rec.get("quick_components") or [])),
            mmr.get("available"),
            mmr.get("loading"),
            mmr.get("progress_done"),
            mmr.get("progress_total"),
            mmr.get("mmr_diff"),
            int(float(mmr.get("refresh_cooldown_left") or 0)),
            mmr.get("augment_status"),
            mmr.get("augment_diff"),
            mmr.get("augment_best_key"),
            mmr.get("augment_best_avg"),
            (
                (mmr.get("my_team") or {}).get("augment_total_score"),
                (mmr.get("my_team") or {}).get("augment_avg_score"),
                (mmr.get("enemy_team") or {}).get("augment_total_score"),
                (mmr.get("enemy_team") or {}).get("augment_avg_score"),
            ),
            tuple(
                (
                    p.get("key"),
                    p.get("status"),
                    p.get("mmr"),
                    p.get("display_name"),
                    p.get("champion_name"),
                    p.get("augment_avg_score"),
                    p.get("is_best_augment"),
                    tuple((a.get("id"), a.get("score")) for a in (p.get("augments") or [])),
                )
                for team in (mmr.get("my_team") or {}, mmr.get("enemy_team") or {})
                for p in (team.get("players") or [])
            ),
        )

    def _select_tab(self, key: str) -> None:
        self.tab = key
        for button, (tab_key, _) in zip(
            self.tab_buttons,
            (("champ", ""), ("augment", ""), ("build", ""), ("live", ""), ("mmr", "")),
        ):
            button.setChecked(tab_key == key)
        if key in ("build", "live") and self.expanded:
            self._api.get_live(self._preview_champion_id())
        elif key == "mmr" and self.expanded:
            self._api.get_mmr()
        self._rebuild(force=True)

    def _rebuild(self, force: bool = False) -> None:
        if not self.expanded:
            return
        signature = self._signature_now()
        if not force and signature == self._signature:
            return
        self._signature = signature
        _clear(self.content_layout)
        if self.service_error:
            self._service_error_view()
        elif self.snap is None:
            self.content_layout.addWidget(_label("正在连接本地服务…", "Muted", wrap=True))
        elif self.tab == "champ":
            self._champ_view()
        elif self.tab == "augment":
            self._augment_view()
        elif self.tab == "live":
            self._live_view()
        elif self.tab == "mmr":
            self._mmr_view()
        else:
            self._build_view()
        meta = (self.snap or {}).get("meta") or {}
        self.footer.setText(
            f"{meta.get('patch', '--')} · {meta.get('source', '--')} · {meta.get('license', '--')}"
            + ("  ·  桌面图标" if self.expanded else "")
        )
        self.content_layout.addStretch(1)

    def _service_error_view(self) -> None:
        card = QFrame()
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 14, 12, 14)
        layout.setSpacing(6)
        layout.addWidget(_label("本地服务未连接", "Section", align=Qt.AlignmentFlag.AlignCenter))
        layout.addWidget(_label(self.service_error, "Muted", wrap=True, align=Qt.AlignmentFlag.AlignCenter))
        button = QPushButton("重试")
        button.setObjectName("Ghost")
        button.clicked.connect(self._api.get_snapshot)
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignCenter)
        self.content_layout.addWidget(card)

    def _champ_view(self) -> None:
        snap = self.snap or {}
        my = snap.get("my_champion")
        active = self._active()
        if active:
            self.content_layout.addWidget(self._hero_card(active, bool(self.preview)))
        else:
            empty = QFrame()
            empty.setObjectName("Card")
            layout = QVBoxLayout(empty)
            layout.setContentsMargins(12, 16, 12, 16)
            layout.addWidget(_label("等待英雄", "Section", align=Qt.AlignmentFlag.AlignCenter))
            layout.addWidget(_label("连接客户端后自动读取你的英雄；也可以搜索英雄名或 ID。", "Muted", wrap=True, align=Qt.AlignmentFlag.AlignCenter))
            self.content_layout.addWidget(empty)

        search = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("搜索英雄，如 亚索 / 157")
        self.search_input.returnPressed.connect(self._search_champion)
        search.addWidget(self.search_input, 1)
        button = QPushButton("查询")
        button.setObjectName("Ghost")
        button.clicked.connect(self._search_champion)
        search.addWidget(button)
        self.content_layout.addLayout(search)

        bench = snap.get("bench") or []
        if bench:
            self.content_layout.addWidget(_label(f"备战席 · {len(bench)} 位", "Section"))
            for item in bench:
                row = BenchRow(item, my, bool(self.preview and self.preview.get("champion", {}).get("id") == item.get("champion", {}).get("id")))
                row.clicked.connect(self._preview_bench)
                self.content_layout.addWidget(row)
        else:
            self.content_layout.addWidget(_label("暂无备战席数据；进入海克斯大乱斗选人阶段后显示。", "Muted", wrap=True))
        self.content_layout.addWidget(_label("统计为部分对局样本，相关不等于因果。", "Muted", wrap=True))

    def _hero_card(self, summary: dict[str, Any], preview: bool) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(11, 10, 11, 10)
        layout.setSpacing(7)
        c = summary["champion"]
        top = QHBoxLayout()
        top.setSpacing(9)
        top.addWidget(_avatar(c.get("name", ""), c.get("tier", "T2"), 44))
        info = QVBoxLayout()
        info.setSpacing(1)
        row = QHBoxLayout()
        row.setSpacing(5)
        row.addWidget(_label(c.get("name", ""), "HeroName"))
        row.addWidget(_tier_badge(c.get("tier", "T2")))
        row.addStretch(1)
        info.addLayout(row)
        info.addWidget(_label(f"{c.get('title', '')} · {summary.get('style_label', '均衡强化')}", "HeroTitle"))
        if preview:
            btn = QPushButton("返回我的英雄")
            btn.setObjectName("Link")
            btn.clicked.connect(self._reset_preview)
            info.addWidget(btn)
        top.addLayout(info, 1)
        rate = QVBoxLayout()
        rate.setSpacing(0)
        value = QLabel(c.get("win_rate_label", "--"))
        value.setObjectName("BigRate")
        value.setAlignment(Qt.AlignmentFlag.AlignRight)
        rate.addWidget(value)
        rank = QLabel(f"第 {c.get('rank', '--')} 名")
        rank.setObjectName("Muted")
        rank.setAlignment(Qt.AlignmentFlag.AlignRight)
        rate.addWidget(rank)
        top.addLayout(rate)
        layout.addLayout(top)
        metrics = QHBoxLayout()
        metrics.setSpacing(12)
        for text, label in (
            (c.get("pick_rate_label", "--"), "选取率"),
            (_num(c.get("games")), "样本"),
            (c.get("tier", "--"), "评级"),
        ):
            box = QVBoxLayout()
            box.setSpacing(0)
            v = QLabel(str(text))
            v.setStyleSheet("font-size: 12px; font-weight: 700;")
            box.addWidget(v)
            box.addWidget(_label(label, "Muted"))
            metrics.addLayout(box)
        metrics.addStretch(1)
        layout.addLayout(metrics)
        return card

    def _augment_view(self) -> None:
        active = self._active()
        if not active:
            self.content_layout.addWidget(_label("先选择英雄，再查看推荐海克斯。", "Muted", wrap=True))
            return
        c = active["champion"]
        header = QFrame()
        header.setObjectName("Card")
        layout = QHBoxLayout(header)
        layout.setContentsMargins(9, 7, 9, 7)
        layout.setSpacing(7)
        layout.addWidget(_avatar(c.get("name", ""), c.get("tier", "T2"), 30))
        info = QVBoxLayout()
        info.setSpacing(1)
        info.addWidget(_label(c.get("name", ""), "Section"))
        info.addWidget(_label(f"当前英雄 · 胜率 {c.get('win_rate_label', '--')} · {c.get('tier', '--')}", "Muted"))
        layout.addLayout(info, 1)
        button = QPushButton("扫描中…" if self.scanning else "扫描当前海克斯")
        button.setObjectName("Gold")
        button.setEnabled(not self.scanning)
        button.clicked.connect(self._scan)
        layout.addWidget(button)
        self.content_layout.addWidget(header)
        if self.scan_error:
            self.content_layout.addWidget(_label(self.scan_error, "Muted", wrap=True))
        if self.scanning:
            self.content_layout.addWidget(_label("正在识别游戏窗口中的卡片…", "Muted", wrap=True))
        if self.scan and self.scan.get("evaluations"):
            self.content_layout.addWidget(_label("本局识别", "Section"))
            for item in self.scan["evaluations"]:
                self.content_layout.addWidget(self._augment_card(item))
        recommendations = active.get("top_augments") or []
        self.content_layout.addWidget(_label(f"版本推荐 · {len(recommendations)} 个", "Section"))
        for item in recommendations:
            self.content_layout.addWidget(self._augment_card(item))
        if not recommendations:
            self.content_layout.addWidget(_label("该英雄暂无足够样本。", "Muted", wrap=True))
        self.content_layout.addWidget(_label("推荐分 = 英雄专属胜率（向全服收缩）+ 全服强度；低样本会被压低。", "Muted", wrap=True))

    def _augment_card(self, item: dict[str, Any]) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        best = bool(item.get("is_best"))
        if best:
            card.setStyleSheet("QFrame#Card { border: 1px solid #D9B86C; background: #1A1F2B; border-radius: 10px; }")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(9, 7, 9, 7)
        layout.setSpacing(4)
        c = item.get("augment") or {}
        top = QHBoxLayout()
        top.setSpacing(5)
        rank = QLabel(str(item.get("rank", "")))
        rank.setFixedSize(20, 20)
        rank.setAlignment(Qt.AlignmentFlag.AlignCenter)
        rank.setStyleSheet(
            f"background: {TIER_BG.get(item.get('tier', 'T2'), '#152238')}; "
            f"color: {TIER_COLORS.get(item.get('tier', 'T2'), '#7FA6D9')}; "
            "border-radius: 10px; font-size: 9px; font-weight: 700;"
        )
        top.addWidget(rank)
        top.addWidget(_label(c.get("name", ""), "Section"))
        top.addWidget(_rarity_badge(c.get("rarity", "gold"), c.get("rarity_label", "")))
        top.addWidget(_tier_badge(item.get("tier", "T2")))
        top.addStretch(1)
        score = QLabel(str(round(float(item.get("score", 0)))))
        score.setStyleSheet("font-size: 17px; font-weight: 700; color: #F0D79A;")
        top.addWidget(score)
        layout.addLayout(top)
        metrics = QHBoxLayout()
        metrics.setSpacing(8)
        metrics.addWidget(_label(f"胜率 {item.get('win_rate_label', '--')}", "Muted"))
        delta = item.get("delta", 0)
        try:
            delta_color = COLORS["green"] if float(delta) >= 0 else COLORS["red"]
        except (TypeError, ValueError):
            delta_color = COLORS["muted"]
        d = QLabel(f"差值 {item.get('delta_label', '--')}pp")
        d.setStyleSheet(f"font-size: 9px; color: {delta_color};")
        metrics.addWidget(d)
        metrics.addWidget(_label(f"选取 {item.get('pick_rate_label', '--')}", "Muted"))
        metrics.addWidget(_label(f"样本 {_num(item.get('games'))}", "Muted"))
        metrics.addStretch(1)
        layout.addLayout(metrics)
        tags = item.get("tags") or []
        if tags:
            tag_row = QHBoxLayout()
            tag_row.setSpacing(3)
            for tag in tags[:4]:
                tag_row.addWidget(_chip(str(tag), COLORS["gold2"] if "首选" in str(tag) else COLORS["muted"]))
            tag_row.addStretch(1)
            layout.addLayout(tag_row)
        return card

    def _build_view(self) -> None:
        active = self._active()
        rec = (self.live_data or {}).get("recommendation")
        if rec and (
            not self.preview
            or int(rec.get("champion_id") or 0) == int((self.preview.get("champion") or {}).get("id") or 0)
        ):
            self._live_build_card(rec)
        elif ((self.live_data or {}).get("live") or {}).get("in_game") and not self.preview:
            self.content_layout.addWidget(
                _label("已进入对局，正在定位己方英雄以生成实时出装…", "Muted", wrap=True)
            )
        if not active:
            if not rec:
                self.content_layout.addWidget(_label("先选择英雄，再查看出装。", "Muted", wrap=True))
            return
        c = active["champion"]
        build = active.get("build")
        if not build:
            self.content_layout.addWidget(_label(f"{c.get('name', '')} 暂无出装数据。", "Muted", wrap=True))
            return
        self.content_layout.addWidget(_label(f"{c.get('name', '')} · {c.get('tier', '')} · {c.get('win_rate_label', '')}", "Section"))
        self._item_section("出门装", build.get("starting_items") or [])
        self.content_layout.addWidget(_label("核心三件套", "Section"))
        for index, core in enumerate(build.get("core_builds") or [], 1):
            card = QFrame()
            card.setObjectName("Card")
            layout = QVBoxLayout(card)
            layout.setContentsMargins(8, 6, 8, 6)
            layout.setSpacing(3)
            head = QHBoxLayout()
            head.addWidget(_label("首选" if index == 1 else f"方案 {index}", "Section"))
            head.addStretch(1)
            head.addWidget(_label(f"{core.get('win_rate_label', '--')} 胜率", "Muted"))
            head.addWidget(_label(f"{_num(core.get('games'))} 局", "Muted"))
            layout.addLayout(head)
            names = " → ".join(item.get("name", "") for item in core.get("items") or [])
            layout.addWidget(_label(names, "HeroTitle", wrap=True))
            self.content_layout.addWidget(card)
        self._item_section("鞋子", build.get("boots") or [])
        if build.get("spells"):
            self.content_layout.addWidget(_label("召唤师技能： " + " + ".join(build.get("spells") or []), "Muted", wrap=True))
        destiny = build.get("destiny")
        self.content_layout.addWidget(_label("命运之武器", "Section"))
        if destiny:
            names = " / ".join(item.get("name", "") for item in destiny.get("items") or [])
            self.content_layout.addWidget(_label(f"{names} · {destiny.get('win_rate_label', '--')} · {_num(destiny.get('games'))} 局", "Muted", wrap=True))
        else:
            self.content_layout.addWidget(_label("暂无达标样本", "Muted"))
        skill = " → ".join(build.get("skill_priority") or []) or "暂无"
        self.content_layout.addWidget(_label(f"加点：{skill}（通用模板）", "Muted", wrap=True))
        if build.get("notes"):
            self.content_layout.addWidget(_label(build["notes"], "Muted", wrap=True))

    def _live_build_card(self, rec: dict[str, Any]) -> None:
        card = QFrame()
        card.setObjectName("Card")
        card.setStyleSheet("QFrame#Card { border: 1px solid #C8AA6E88; background: #142033; border-radius: 11px; }")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(9, 8, 9, 8)
        layout.setSpacing(5)
        head = QHBoxLayout()
        head.setSpacing(5)
        head.addWidget(_label("本局动态建议", "Section"))
        if rec.get("detected_role_label"):
            head.addWidget(_chip(rec["detected_role_label"], COLORS["teal"]))
        head.addWidget(_chip(rec.get("recommended_route_label") or "常规", COLORS["gold2"]))
        gold = float(rec.get("current_gold") or 0)
        if gold > 0:
            head.addWidget(_chip(f"{int(gold):,}G", COLORS["green"]))
        head.addStretch(1)
        layout.addLayout(head)

        if rec.get("route_reason"):
            layout.addWidget(_label(rec["route_reason"], "Muted", wrap=True))

        last_death = rec.get("last_death") or {}
        if last_death.get("available"):
            dtype = str(last_death.get("dominant_type") or "")
            accent = (
                "#6C9EFF"
                if dtype == "magic"
                else ("#F09B4F" if dtype == "physical" else ("#E8EEF7" if dtype == "true" else COLORS["gold2"]))
            )
            dbox = QFrame()
            dbox.setObjectName("DeathRecapBox")
            dbox.setStyleSheet(
                f"QFrame#DeathRecapBox {{ border: 1px solid {accent}; background: #101A2B; border-radius: 8px; }}"
            )
            dlay = QVBoxLayout(dbox)
            dlay.setContentsMargins(8, 6, 8, 6)
            dlay.setSpacing(3)
            src_tag = (
                "左侧面板OCR"
                if str(last_death.get("source") or "") in ("ocr_left_panel", "hybrid")
                else "击杀归因"
            )
            dtop = QHBoxLayout()
            dtop.setSpacing(5)
            dtitle = _label(f"上次死亡：{last_death.get('dominant_label', '伤害分析')}", "Section", wrap=True)
            dtitle.setStyleSheet(f"font-size: 10.5px; font-weight: 700; color: {accent};")
            dtop.addWidget(dtitle, 1)
            dtop.addWidget(_chip(src_tag, accent))
            dlay.addLayout(dtop)
            rec_items = last_death.get("recommended_item_names") or []
            focus_line = (
                f"针对推荐：优先补【{' / '.join(rec_items)}】"
                if rec_items
                else str(last_death.get("recommended_focus") or "")
            )
            if last_death.get("killer_champion_name"):
                focus_line += f"（击杀：{last_death['killer_champion_name']}）"
            flbl = _label(focus_line, "Muted", wrap=True)
            flbl.setStyleSheet(f"font-size: 10px; color: {COLORS['text']};")
            dlay.addWidget(flbl)
            layout.addWidget(dbox)

        ctx = rec.get("context") or {}
        if ctx.get("threat_pattern_label"):
            p_color = (
                COLORS["red"]
                if ctx.get("threat_pattern") == "multi_carry"
                else (COLORS["gold2"] if ctx.get("threat_pattern") == "single_carry" else COLORS["green"])
            )
            strat_text = f"策略：{ctx['threat_pattern_label']}"
            if ctx.get("strategy_advice"):
                strat_text += f" — {ctx['strategy_advice']}"
            strat_lbl = _label(strat_text, "Muted", wrap=True)
            strat_lbl.setStyleSheet(f"font-size: 10px; color: {p_color};")
            layout.addWidget(strat_lbl)

        badges = ctx.get("threat_badges") or []
        if badges:
            brow = QHBoxLayout()
            brow.setSpacing(4)
            for badge in badges[:3]:
                brow.addWidget(_chip(str(badge), COLORS["teal"]))
            brow.addStretch(1)
            layout.addLayout(brow)

        filtered_alerts = [
            a for a in (rec.get("alerts") or []) if not (last_death.get("available") and a.get("title") == "上次阵亡伤害复盘")
        ]
        for alert in filtered_alerts[:2]:
            color = COLORS["gold2"] if alert.get("level") == "warn" else COLORS["teal"]
            lbl = _label(f"• {alert.get('title', '')}：{alert.get('detail', '')}", "Muted", wrap=True)
            lbl.setStyleSheet(f"font-size: 10px; color: {color};")
            layout.addWidget(lbl)

        comps = rec.get("quick_components") or []
        if comps:
            layout.addWidget(_label("急需小件", "Section"))
            for item in comps[:2]:
                suffix = " · 可买" if item.get("affordable") else ""
                reasons = "；".join(item.get("reasons") or [])
                row = _label(f"{item.get('name', '')}（{item.get('price', 0)}G{suffix}）：{reasons}", "Muted", wrap=True)
                if item.get("affordable"):
                    row.setStyleSheet(f"font-size: 10px; color: {COLORS['green']};")
                layout.addWidget(row)

        if not rec.get("boots_owned") and (rec.get("boots") or []):
            boot = rec["boots"][0]
            reasons = "；".join(boot.get("reasons") or [])
            layout.addWidget(_label(f"鞋子：{boot.get('name', '')}（{reasons}）", "Muted", wrap=True))

        next_items = rec.get("next_items") or []
        if next_items:
            layout.addWidget(_label("下一步推荐", "Section"))
            for idx, item in enumerate(next_items[:3], 1):
                suffix = " · 可买" if item.get("affordable") else ""
                reasons = "；".join(item.get("reasons") or [])
                layout.addWidget(
                    _label(
                        f"{idx}. [{item.get('role', '核心')}] {item.get('name', '')}（{item.get('price', 0)}G{suffix}）· {reasons}",
                        "HeroTitle",
                        wrap=True,
                    )
                )
        self.content_layout.addWidget(card)

    def _live_view(self) -> None:
        live = (self.live_data or {}).get("live") or {}
        rec = (self.live_data or {}).get("recommendation") or {}
        if not live.get("available"):
            card = QFrame()
            card.setObjectName("Card")
            layout = QVBoxLayout(card)
            layout.setContentsMargins(12, 14, 12, 14)
            layout.setSpacing(5)
            layout.addWidget(_label("等待选人或对局", "Section", align=Qt.AlignmentFlag.AlignCenter))
            layout.addWidget(
                _label(
                    live.get("error") or "进入对局后将只读展示敌我英雄与实时装备；选人阶段读取 LCU 已公开数据。",
                    "Muted",
                    wrap=True,
                    align=Qt.AlignmentFlag.AlignCenter,
                )
            )
            self.content_layout.addWidget(card)
            return

        ctx = rec.get("context") or {}
        threat_map = {int(t.get("champion_id") or 0): t for t in (ctx.get("enemy_threats") or [])}
        if ctx.get("enemy_known_count"):
            ad_p = round(float(ctx.get("enemy_ad_share") or 0.5) * 100)
            ap_p = max(0, 100 - ad_p)
            self.content_layout.addWidget(_label(f"敌方伤害构成：物理 {ad_p}% / 法术 {ap_p}%", "Section"))
        badges = ctx.get("threat_badges") or []
        if badges:
            row = QHBoxLayout()
            row.setSpacing(4)
            for badge in badges[:4]:
                row.addWidget(_chip(str(badge), COLORS["gold2"]))
            row.addStretch(1)
            self.content_layout.addLayout(row)

        def render_team(title: str, team: dict[str, Any], *, is_enemy: bool) -> None:
            players = team.get("players") or []
            hidden = int(team.get("hidden_count") or 0)
            self.content_layout.addWidget(
                _label(f"{title}（{len(players)} 位" + (f" · {hidden} 位未公开" if hidden else "") + "）", "Section")
            )
            if not players:
                self.content_layout.addWidget(
                    _label(
                        "敌方英雄尚未在客户端公开，不伪造数据。" if hidden else "暂无数据。",
                        "Muted",
                        wrap=True,
                    )
                )
                return
            for p in players:
                card = QFrame()
                card.setObjectName("Card")
                t = threat_map.get(int(p.get("champion_id") or 0)) if is_enemy else None
                if is_enemy and t and float(t.get("threat_weight") or 1.0) >= 1.25:
                    card.setStyleSheet("QFrame#Card { border: 1px solid #D9B86C; background: #192130; border-radius: 9px; }")
                lay = QVBoxLayout(card)
                lay.setContentsMargins(8, 6, 8, 6)
                lay.setSpacing(3)
                top = QHBoxLayout()
                top.setSpacing(5)
                name = str(p.get("champion_name") or "未知") + (" [我]" if p.get("is_self") else "")
                top.addWidget(_label(name, "Section"))
                if t and t.get("detected_style_label"):
                    top.addWidget(_chip(t["detected_style_label"], COLORS["red"] if t.get("off_meta") else COLORS["muted"]))
                top.addStretch(1)
                top.addWidget(_label(f"Lv.{p.get('level', 1)} · {p.get('kda_label', '0/0/0')}", "Muted"))
                lay.addLayout(top)
                items = [i.get("name", "") for i in (p.get("items") or []) if not i.get("consumable")]
                spells = " / ".join(p.get("summoner_spells") or [])
                line = " + ".join(items) if items else "暂无可见装备"
                if spells:
                    line = f"[{spells}] {line}"
                lay.addWidget(_label(line, "Muted", wrap=True))
                self.content_layout.addWidget(card)

        render_team("敌方阵容与装备", live.get("enemy_team") or {}, is_enemy=True)
        render_team("己方阵容与装备", live.get("my_team") or {}, is_enemy=False)
        self.content_layout.addWidget(_label("仅读取客户端已公开信息（≤1次/秒）。", "Muted", wrap=True))

    def _refresh_mmr(self) -> None:
        self._api.get_mmr(refresh=True)

    def _copy_riot_id(self, text: str) -> None:
        if not text:
            return
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        self.mmr_copied_note = f"已复制 ID：{text}"
        self._rebuild(force=True)
        QTimer.singleShot(1800, self._clear_mmr_copied)

    def _clear_mmr_copied(self) -> None:
        if self.mmr_copied_note:
            self.mmr_copied_note = ""
            self._rebuild(force=True)

    @staticmethod
    def _mmr_color(score: int | None) -> str:
        if score is None:
            return COLORS["muted"]
        if score >= 2400:
            return "#C58BFF"
        if score >= 2000:
            return COLORS["gold2"]
        if score >= 1700:
            return COLORS["teal"]
        if score >= 1400:
            return COLORS["text"]
        return COLORS["muted"]

    def _mmr_view(self) -> None:
        mmr = (self.mmr_data or {}).get("mmr") or {}
        if self.mmr_error and not mmr.get("available"):
            card = QFrame()
            card.setObjectName("Card")
            lay = QVBoxLayout(card)
            lay.setContentsMargins(12, 14, 12, 14)
            lay.setSpacing(6)
            lay.addWidget(_label("隐藏分查询暂不可用", "Section", align=Qt.AlignmentFlag.AlignCenter))
            lay.addWidget(_label(self.mmr_error, "Muted", wrap=True, align=Qt.AlignmentFlag.AlignCenter))
            btn = QPushButton("重试")
            btn.setObjectName("Ghost")
            btn.clicked.connect(self._refresh_mmr)
            lay.addWidget(btn, 0, Qt.AlignmentFlag.AlignCenter)
            self.content_layout.addWidget(card)
            return

        if not self.mmr_data:
            card = QFrame()
            card.setObjectName("Card")
            lay = QVBoxLayout(card)
            lay.setContentsMargins(12, 16, 12, 16)
            lay.addWidget(_label("正在读取对局隐藏分…", "Muted", wrap=True, align=Qt.AlignmentFlag.AlignCenter))
            self.content_layout.addWidget(card)
            return

        if not mmr.get("available"):
            card = QFrame()
            card.setObjectName("Card")
            lay = QVBoxLayout(card)
            lay.setContentsMargins(12, 14, 12, 14)
            lay.setSpacing(5)
            lay.addWidget(_label("等待选人或对局", "Section", align=Qt.AlignmentFlag.AlignCenter))
            lay.addWidget(
                _label(
                    mmr.get("error") or "进入选人或海克斯大乱斗对局后，自动估算双方预估隐藏分与均值。",
                    "Muted",
                    wrap=True,
                    align=Qt.AlignmentFlag.AlignCenter,
                )
            )
            btn = QPushButton("刷新")
            btn.setObjectName("Ghost")
            btn.clicked.connect(self._refresh_mmr)
            lay.addWidget(btn, 0, Qt.AlignmentFlag.AlignCenter)
            self.content_layout.addWidget(card)
            return

        my_team = mmr.get("my_team") or {}
        enemy_team = mmr.get("enemy_team") or {}
        my_avg = my_team.get("average_mmr")
        en_avg = enemy_team.get("average_mmr")
        diff = mmr.get("mmr_diff")
        balance = str(mmr.get("balance_label") or "样本不足")
        loading = bool(mmr.get("loading"))
        prog_done = int(mmr.get("progress_done") or 0)
        prog_total = int(mmr.get("progress_total") or 0)
        cooldown = float(mmr.get("refresh_cooldown_left") or 0.0)

        # ---- Top summary card (fits strictly inside 390px overlay) ----
        summary = QFrame()
        summary.setObjectName("Card")
        summary.setStyleSheet("QFrame#Card { border: 1px solid #C8AA6E66; background: #131F32; border-radius: 11px; }")
        slay = QVBoxLayout(summary)
        slay.setContentsMargins(9, 8, 9, 8)
        slay.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(5)
        head.addWidget(_label("预估隐藏分", "Section"))
        if loading:
            head.addWidget(_chip(f"查询中 {prog_done}/{prog_total}", COLORS["teal"]))
        elif cooldown > 0:
            head.addWidget(_chip(f"冷却 {int(cooldown + 0.9)}s", COLORS["gold2"]))
        else:
            head.addWidget(_chip("仅海斗", COLORS["gold2"]))
        head.addStretch(1)
        refresh_btn = QPushButton("刷新中" if loading else "刷新")
        refresh_btn.setObjectName("Ghost")
        refresh_btn.setEnabled(not loading and cooldown <= 0)
        refresh_btn.setStyleSheet("padding: 3px 9px; font-size: 10px;")
        refresh_btn.clicked.connect(self._refresh_mmr)
        head.addWidget(refresh_btn)
        slay.addLayout(head)

        cmp_row = QHBoxLayout()
        cmp_row.setSpacing(4)

        def avg_box(title: str, avg_val: Any, valid: int, total: int, color: str, align: Any) -> QVBoxLayout:
            box = QVBoxLayout()
            box.setSpacing(0)
            t = QLabel(title)
            t.setObjectName("Sub")
            t.setAlignment(align)
            box.addWidget(t)
            v = QLabel(f"{round(float(avg_val)):,}" if avg_val is not None else "--")
            v.setStyleSheet(f"font-size: 19px; font-weight: 700; color: {color};")
            v.setAlignment(align)
            box.addWidget(v)
            cnt = QLabel(f"有效 {valid}/{total} 人")
            cnt.setStyleSheet(f"font-size: 9px; color: {COLORS['muted']};")
            cnt.setAlignment(align)
            box.addWidget(cnt)
            return box

        cmp_row.addLayout(
            avg_box(
                "己方均值",
                my_avg,
                int(my_team.get("valid_count") or 0),
                int(my_team.get("total_count") or 0),
                COLORS["teal"],
                Qt.AlignmentFlag.AlignLeft,
            ),
            1,
        )

        mid_box = QVBoxLayout()
        mid_box.setSpacing(2)
        if my_avg is not None and en_avg is not None:
            d_disp = round(float(my_avg)) - round(float(en_avg))
            d_color = COLORS["green"] if d_disp >= 45 else (COLORS["red"] if d_disp <= -45 else COLORS["gold2"])
            diff_text = f"{d_disp:+d}"
        elif diff is not None:
            d_val = float(diff)
            d_color = COLORS["green"] if d_val >= 45 else (COLORS["red"] if d_val <= -45 else COLORS["gold2"])
            diff_text = f"{d_val:+.0f}"
        else:
            d_color = COLORS["muted"]
            diff_text = "VS"
        pill = QLabel(diff_text)
        pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pill.setStyleSheet(
            f"background: {d_color}18; color: {d_color}; border: 1px solid {d_color}66; "
            "border-radius: 6px; font-size: 11px; font-weight: 700; padding: 2px 8px;"
        )
        mid_box.addWidget(pill, 0, Qt.AlignmentFlag.AlignCenter)
        blbl = QLabel(balance)
        blbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        blbl.setStyleSheet(f"font-size: 9px; color: {d_color}; font-weight: 600;")
        mid_box.addWidget(blbl)
        cmp_row.addLayout(mid_box, 1)

        cmp_row.addLayout(
            avg_box(
                "敌方均值",
                en_avg,
                int(enemy_team.get("valid_count") or 0),
                int(enemy_team.get("total_count") or 0),
                COLORS["red"],
                Qt.AlignmentFlag.AlignRight,
            ),
            1,
        )
        slay.addLayout(cmp_row)

        # Dual-color proportional average bar
        bar = QFrame()
        bar.setFixedHeight(6)
        bar.setStyleSheet("background: #1B2A40; border-radius: 3px;")
        bar_lay = QHBoxLayout(bar)
        bar_lay.setContentsMargins(0, 0, 0, 0)
        bar_lay.setSpacing(1)
        if my_avg is not None and en_avg is not None:
            left_w = max(20, min(80, round(50 + float(diff or 0) * 0.12)))
            right_w = max(20, 100 - left_w)
            seg_l = QFrame()
            seg_l.setStyleSheet(f"background: {COLORS['teal']}; border-radius: 3px;")
            seg_r = QFrame()
            seg_r.setStyleSheet(f"background: {COLORS['red']}; border-radius: 3px;")
            bar_lay.addWidget(seg_l, left_w)
            bar_lay.addWidget(seg_r, right_w)
        slay.addWidget(bar)

        if self.mmr_copied_note:
            note_lbl = _label(self.mmr_copied_note, "Muted", wrap=True)
            note_lbl.setStyleSheet(f"font-size: 9px; color: {COLORS['green']};")
            slay.addWidget(note_lbl)
        elif mmr.get("note"):
            note_lbl = _label(mmr["note"], "Muted", wrap=True)
            note_lbl.setStyleSheet(f"font-size: 9px; color: {COLORS['muted']};")
            slay.addWidget(note_lbl)

        self.content_layout.addWidget(summary)

        # ---- Match augment rating banner (compact, fits strictly inside 390px) ----
        aug_status = str(mmr.get("augment_status") or "unavailable")
        aug_note = str(mmr.get("augment_note") or "")
        if aug_status in ("ok", "partial"):
            aug_card = QFrame()
            aug_card.setObjectName("Card")
            aug_card.setStyleSheet(
                "QFrame#Card { border: 1px solid #C8AA6E55; background: #121E30; border-radius: 10px; }"
            )
            alay = QVBoxLayout(aug_card)
            alay.setContentsMargins(9, 7, 9, 7)
            alay.setSpacing(5)

            ahead = QHBoxLayout()
            ahead.setSpacing(5)
            ahead.addWidget(_label("本局海克斯总评", "Section"))
            my_av_cnt = int(my_team.get("augment_valid_count") or 0)
            en_av_cnt = int(enemy_team.get("augment_valid_count") or 0)
            all_tot = int(my_team.get("total_count") or 0) + int(enemy_team.get("total_count") or 0)
            if aug_status == "ok":
                ahead.addWidget(_chip("全员", COLORS["green"]))
            else:
                ahead.addWidget(_chip(f"部分 {my_av_cnt + en_av_cnt}/{all_tot}", COLORS["teal"]))
            ahead.addStretch(1)
            ahead.addWidget(_label("0–100 / 个", "Muted"))
            alay.addLayout(ahead)

            acmp = QHBoxLayout()
            acmp.setSpacing(4)

            def aug_team_box(
                title: str,
                avg_val: Any,
                total_val: Any,
                valid_cnt: int,
                color: str,
                align: Any,
            ) -> QVBoxLayout:
                box = QVBoxLayout()
                box.setSpacing(0)
                t = QLabel(title)
                t.setObjectName("Sub")
                t.setAlignment(align)
                box.addWidget(t)
                v = QLabel(f"均 {float(avg_val):.1f}" if avg_val is not None else "--")
                v.setStyleSheet(f"font-size: 14px; font-weight: 700; color: {color};")
                v.setAlignment(align)
                box.addWidget(v)
                sub = QLabel(f"总 {round(float(total_val or 0))} · {valid_cnt}人")
                sub.setStyleSheet(f"font-size: 9px; color: {COLORS['muted']};")
                sub.setAlignment(align)
                box.addWidget(sub)
                return box

            my_aug_avg = my_team.get("augment_avg_score")
            en_aug_avg = enemy_team.get("augment_avg_score")
            acmp.addLayout(
                aug_team_box(
                    "己方海克斯",
                    my_aug_avg,
                    my_team.get("augment_total_score"),
                    my_av_cnt,
                    COLORS["teal"],
                    Qt.AlignmentFlag.AlignLeft,
                ),
                1,
            )

            amid = QVBoxLayout()
            amid.setSpacing(2)
            aug_diff = mmr.get("augment_diff")
            if my_aug_avg is not None and en_aug_avg is not None:
                ad_val = round(float(my_aug_avg), 1) - round(float(en_aug_avg), 1)
                ad_color = COLORS["green"] if ad_val >= 2.0 else (COLORS["red"] if ad_val <= -2.0 else COLORS["gold2"])
                ad_text = f"{ad_val:+.1f}"
                ad_desc = "己方更契合" if ad_val >= 2.0 else ("敌方更契合" if ad_val <= -2.0 else "契合相当")
            elif aug_diff is not None:
                ad_val = float(aug_diff)
                ad_color = COLORS["green"] if ad_val >= 2.0 else (COLORS["red"] if ad_val <= -2.0 else COLORS["gold2"])
                ad_text = f"{ad_val:+.1f}"
                ad_desc = "己方更契合" if ad_val >= 2.0 else ("敌方更契合" if ad_val <= -2.0 else "契合相当")
            else:
                ad_color = COLORS["muted"]
                ad_text = "VS"
                ad_desc = "待对比"
            apill = QLabel(ad_text)
            apill.setAlignment(Qt.AlignmentFlag.AlignCenter)
            apill.setStyleSheet(
                f"background: {ad_color}18; color: {ad_color}; border: 1px solid {ad_color}66; "
                "border-radius: 6px; font-size: 10.5px; font-weight: 700; padding: 1px 7px;"
            )
            amid.addWidget(apill, 0, Qt.AlignmentFlag.AlignCenter)
            albl_desc = QLabel(ad_desc)
            albl_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
            albl_desc.setStyleSheet(f"font-size: 9px; color: {ad_color}; font-weight: 600;")
            amid.addWidget(albl_desc)
            acmp.addLayout(amid, 1)

            acmp.addLayout(
                aug_team_box(
                    "敌方海克斯",
                    en_aug_avg,
                    enemy_team.get("augment_total_score"),
                    en_av_cnt,
                    COLORS["red"],
                    Qt.AlignmentFlag.AlignRight,
                ),
                1,
            )
            alay.addLayout(acmp)

            best_name = str(mmr.get("augment_best_name") or "")
            best_avg = mmr.get("augment_best_avg")
            if best_name and best_avg is not None:
                best_champ = str(mmr.get("augment_best_champion") or "")
                best_total = float(mmr.get("augment_best_total") or 0.0)
                best_delta = float(mmr.get("augment_best_delta") or 0.0)
                best_dlabel = str(mmr.get("augment_best_delta_label") or "±0.0")
                d_col = COLORS["green"] if best_delta > 0.0005 else (COLORS["red"] if best_delta < -0.0005 else COLORS["muted"])
                mvp_box = QFrame()
                mvp_box.setObjectName("AugMvpBox")
                mvp_box.setStyleSheet(
                    "QFrame#AugMvpBox { border: 1px solid #D9B86C66; background: #211D15; border-radius: 7px; }"
                )
                mlay = QHBoxLayout(mvp_box)
                mlay.setContentsMargins(7, 4, 7, 4)
                champ_html = f"<span style='color:{COLORS['muted']};'>（{html.escape(best_champ)}）</span>" if best_champ else ""
                mvp_lbl = QLabel(
                    f"<span style='color:{COLORS['gold2']};font-weight:700;'>★ 最匹配</span> "
                    f"<span style='color:{COLORS['text']};font-weight:700;'>{html.escape(best_name)}</span>"
                    f"{champ_html}"
                    f"<span style='color:{COLORS['muted']};'> · </span>"
                    f"<span style='color:{COLORS['gold2']};font-weight:700;'>均 {float(best_avg):.1f}</span>"
                    f"<span style='color:{COLORS['muted']};'> 总 {round(best_total)} </span>"
                    f"<span style='color:{d_col};'>{html.escape(best_dlabel)}pp</span>"
                )
                mvp_lbl.setTextFormat(Qt.TextFormat.RichText)
                mvp_lbl.setWordWrap(True)
                mvp_lbl.setStyleSheet("font-size: 9.5px;")
                mlay.addWidget(mvp_lbl, 1)
                alay.addWidget(mvp_box)
            self.content_layout.addWidget(aug_card)
        elif aug_note:
            aug_hint = _label(aug_note, "Muted", wrap=True)
            aug_hint.setStyleSheet(f"font-size: 9px; color: {COLORS['muted']}; padding: 1px 4px;")
            self.content_layout.addWidget(aug_hint)

        aug_rarity_colors = {
            "prismatic": "#B388FF",
            "gold": "#E8C77A",
            "silver": "#C5CFD9",
        }

        def render_mmr_team(title: str, team: dict[str, Any], *, is_enemy: bool) -> None:
            players = team.get("players") or []
            hidden = int(team.get("hidden_count") or 0)
            avg_val = team.get("average_mmr")
            valid_c = int(team.get("valid_count") or 0)
            total_c = int(team.get("total_count") or 0)
            sec_row = QHBoxLayout()
            sec_row.setSpacing(4)
            sec_row.addWidget(_label(title, "Section"))
            avg_str = f"均值 {round(float(avg_val)):,}（{valid_c}/{total_c}）" if avg_val is not None else f"均值 --（{valid_c}/{total_c}）"
            sec_row.addStretch(1)
            albl = _label(avg_str, "Muted")
            albl.setStyleSheet(f"font-size: 9.5px; color: {COLORS['red'] if is_enemy else COLORS['teal']}; font-weight: 600;")
            sec_row.addWidget(albl)
            self.content_layout.addLayout(sec_row)

            if not players:
                self.content_layout.addWidget(
                    _label(
                        "敌方身份尚未公开（不伪造数据），进入对局加载后自动读取。" if hidden else "暂无玩家数据。",
                        "Muted",
                        wrap=True,
                    )
                )
                return

            for p in players:
                row_card = QFrame()
                row_card.setObjectName("Row")
                is_best_aug = bool(p.get("is_best_augment"))
                if p.get("is_self"):
                    row_card.setStyleSheet("QFrame#Row { border: 1px solid #D9B86C; background: #182334; border-radius: 9px; }")
                elif is_best_aug:
                    row_card.setStyleSheet("QFrame#Row { border: 1px solid #D9B86C99; background: #1B2130; border-radius: 9px; }")
                rlay = QVBoxLayout(row_card)
                rlay.setContentsMargins(7, 5, 7, 5)
                rlay.setSpacing(2)

                # Line 1: avatar + Game ID (elided) + [我] + [★最匹配] + MMR score
                top = QHBoxLayout()
                top.setSpacing(5)
                cname = str(p.get("champion_name") or "")
                top.addWidget(_avatar(cname or str(p.get("display_name") or "?"), "T0" if (p.get("is_self") or is_best_aug) else "T2", 22))
                display_id = str(p.get("display_name") or p.get("riot_id") or p.get("summoner_name") or "未知玩家")
                id_lbl = ElideLabel(display_id)
                id_lbl.setStyleSheet("font-size: 11px; font-weight: 700;")
                id_lbl.setToolTip(f"{display_id}\n点击复制 ID")
                id_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
                id_lbl.mousePressEvent = (lambda _ev, rid=display_id: self._copy_riot_id(rid))  # type: ignore[method-assign]
                top.addWidget(id_lbl, 1)
                if p.get("is_self"):
                    top.addWidget(_chip("我", COLORS["gold2"]))
                if is_best_aug:
                    top.addWidget(_chip("★最匹配", COLORS["gold2"]))
                mmr_val = p.get("mmr")
                counts = bool(p.get("counts_for_average"))
                score_text = f"{int(mmr_val):,}" if (counts and mmr_val is not None) else "--"
                score_lbl = QLabel(score_text)
                score_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                score_lbl.setStyleSheet(
                    f"font-size: 14px; font-weight: 700; color: {self._mmr_color(mmr_val if counts else None)};"
                )
                top.addWidget(score_lbl)
                rlay.addLayout(top)

                # Line 2: Champion · Rank · Mayhem WR/Games + status/confidence chip
                bot = QHBoxLayout()
                bot.setSpacing(4)
                status = str(p.get("status") or "pending")
                rank_text = str(p.get("rank_label") or "无排位")
                games = int(p.get("mayhem_games") or 0)
                wr_lbl = str(p.get("mayhem_win_rate_label") or "--")
                parts = []
                if cname:
                    parts.append(cname)
                if rank_text and rank_text != "--":
                    parts.append(rank_text)
                if counts and games > 0:
                    parts.append(f"{wr_lbl}·{games}场")
                elif status == "hidden":
                    parts.append("战绩隐藏")
                elif status == "no_sample":
                    parts.append("无海斗样本")
                elif status == "pending":
                    parts.append("查询中…")
                elif status == "error":
                    parts.append(str(p.get("status_label") or "查询失败"))
                elif status == "unrevealed":
                    parts.append(str(p.get("status_label") or "未关联身份"))
                detail_text = " · ".join(parts) if parts else "--"
                detail_lbl = ElideLabel(detail_text)
                detail_lbl.setStyleSheet(f"font-size: 9px; color: {COLORS['muted']};")
                bot.addWidget(detail_lbl, 1)

                tooltip_lines: list[str] = []
                if counts:
                    conf = str(p.get("confidence") or "low")
                    conf_map = {"high": ("高", COLORS["green"]), "medium": ("中", COLORS["teal"]), "low": ("低", COLORS["gold2"])}
                    c_text, c_col = conf_map.get(conf, ("低", COLORS["muted"]))
                    if p.get("mmr_low") is not None and p.get("mmr_high") is not None:
                        tooltip_lines.append(
                            f"{display_id}\n估算：{int(mmr_val):,}（区间 {int(p['mmr_low']):,}–{int(p['mmr_high']):,}）\n"
                            f"段位：{rank_text}（锚点 {p.get('rank_anchor', 1500)}）\n"
                            f"近 {games} 场海斗：{p.get('mayhem_wins', 0)}胜 {p.get('mayhem_losses', 0)}负（{wr_lbl}）"
                        )
                    bot.addWidget(_chip(c_text, c_col))
                elif status == "hidden":
                    bot.addWidget(_chip("隐藏", COLORS["red"]))
                elif status == "no_sample":
                    bot.addWidget(_chip("无样本", COLORS["muted"]))
                elif status == "error":
                    bot.addWidget(_chip("失败", COLORS["red"]))
                rlay.addLayout(bot)

                # Line 3: Current-match revealed augments (rarity colored) + total/avg score
                p_augs = p.get("augments") or []
                if p_augs:
                    aug_row = QHBoxLayout()
                    aug_row.setSpacing(5)
                    aug_parts = []
                    tip_augs = []
                    for aug in p_augs:
                        ararity = str(aug.get("rarity") or "gold")
                        acol = aug_rarity_colors.get(ararity, "#E8C77A")
                        aname = str(aug.get("name") or "")
                        aug_parts.append(f"<span style='color:{acol};'>{html.escape(aname)}</span>")
                        atier = str(aug.get("tier") or "--")
                        ascore = float(aug.get("score") or 0.0)
                        adelta = str(aug.get("delta_label") or "±0.0")
                        alabel = str(aug.get("rarity_label") or "黄金")
                        tip_augs.append(f"· [{alabel}] {aname} · {atier} · {ascore:.1f}分（{adelta}pp）")
                    sep = "<span style='color:#5B708E;'> · </span>"
                    aug_lbl = QLabel(sep.join(aug_parts))
                    aug_lbl.setTextFormat(Qt.TextFormat.RichText)
                    aug_lbl.setWordWrap(True)
                    aug_lbl.setStyleSheet("font-size: 9px;")
                    aug_row.addWidget(aug_lbl, 1)

                    a_tot = float(p.get("augment_total_score") or 0.0)
                    a_avg = p.get("augment_avg_score")
                    a_score_txt = f"总{round(a_tot)}·均{float(a_avg):.1f}" if a_avg is not None else f"总{round(a_tot)}"
                    a_score_lbl = QLabel(a_score_txt)
                    a_score_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
                    a_score_lbl.setStyleSheet(
                        f"font-size: 9px; font-weight: 700; color: {COLORS['gold2'] if is_best_aug else COLORS['text']};"
                    )
                    aug_row.addWidget(a_score_lbl)
                    rlay.addLayout(aug_row)

                    a_dlabel = str(p.get("augment_delta_label") or "±0.0")
                    a_rank = int(p.get("augment_rank") or 0)
                    rank_tag = f"第 {a_rank} 名 · " if a_rank > 0 else ""
                    tooltip_lines.append(
                        f"海克斯总评：{rank_tag}总 {a_tot:.1f} · 均 {float(a_avg or 0.0):.1f}（{a_dlabel}pp）\n"
                        + "\n".join(tip_augs)
                    )

                if tooltip_lines:
                    row_card.setToolTip("\n\n".join(tooltip_lines))
                self.content_layout.addWidget(row_card)

            if is_enemy and hidden > 0:
                self.content_layout.addWidget(
                    _label(f"另有 {hidden} 位敌方未公开，不计入均值。", "Muted", wrap=True)
                )

        render_mmr_team("敌方隐藏分", enemy_team, is_enemy=True)
        render_mmr_team("己方隐藏分", my_team, is_enemy=False)

    def _item_section(self, title: str, items: list[dict[str, Any]]) -> None:
        self.content_layout.addWidget(_label(title, "Section"))
        row = QHBoxLayout()
        row.setSpacing(5)
        for item in items:
            chip = _chip(item.get("name", ""), COLORS["teal"])
            chip.setToolTip(item.get("name", ""))
            row.addWidget(chip)
        row.addStretch(1)
        self.content_layout.addLayout(row)

    # --------------------------------------------------------------- actions
    def _scan(self, *, debug: bool = False) -> None:
        if self.scanning:
            return
        active = self._active()
        champion = (active or {}).get("champion", {}).get("id")
        if not champion:
            my = (self.snap or {}).get("my_champion") or {}
            champion = my.get("champion", {}).get("id")
        self.scanning = True
        self.scan_error = ""
        self._rebuild(force=True)
        # Hide the panel behind a compact "扫描中…" icon so the OCR capture
        # cannot see the client, while keeping the client visibly on screen.
        self._enter_scan_mode()
        QTimer.singleShot(80, lambda: self._api.scan(champion, debug=debug))
        QTimer.singleShot(15000, self._restore_after_scan)

    def _poll_f9(self) -> None:
        if os.name != "nt":
            return
        try:
            down = bool(ctypes.windll.user32.GetAsyncKeyState(0x78) & 0x8000)
        except OSError:
            return
        if down and not self._f9_down:
            self._scan(debug=True)
        self._f9_down = down

    def _reload_hotkey_config(self, *, force: bool = False) -> None:
        path = self.root / "config" / "settings.json"
        try:
            mtime = path.stat().st_mtime
            if not force and mtime == self._hotkey_mtime:
                return
            self._hotkey_mtime = mtime
            raw = json.loads(path.read_text(encoding="utf-8"))
            hotkeys = raw.get("hotkeys") if isinstance(raw, dict) else {}
            if not isinstance(hotkeys, dict):
                hotkeys = {}
            self._wake_enabled = bool(hotkeys.get("wake_overlay_enabled", False))
            self._wake_hotkey = str(hotkeys.get("wake_overlay", "Shift+Z") or "Shift+Z")
            self._scan_hotkey = str(hotkeys.get("scan_augments_hotkey", "Shift+X") or "Shift+X")
            mods, vk = self._parse_hotkey(self._wake_hotkey)
            self._wake_mods = mods
            self._wake_vk = vk
            mods, vk = self._parse_hotkey(self._scan_hotkey)
            self._scan_mods = mods
            self._scan_vk = vk
            if not self._wake_enabled:
                self._wake_down = False
                self._scan_down = False
        except (OSError, ValueError, TypeError):
            log.debug("could not read wake hotkey config", exc_info=True)
        self._sync_hotkey_registration()

    def _sync_hotkey_registration(self) -> None:
        if os.name != "nt":
            return
        signature = (
            self._wake_enabled,
            self._wake_hotkey,
            self._scan_hotkey,
            int(self.winId()) if self.isVisible() else 0,
        )
        if signature == self._registered_signature:
            return
        self._registered_signature = signature
        user32 = ctypes.windll.user32
        hwnd = int(self.winId())
        for hotkey_id in list(self._registered_hotkeys):
            try:
                user32.UnregisterHotKey(hwnd, hotkey_id)
            except OSError:
                pass
        self._registered_hotkeys.clear()
        if not self._wake_enabled or not hwnd:
            self._wake_timer.stop()
            return
        mod_bits = {"alt": 0x0001, "ctrl": 0x0002, "shift": 0x0004, "win": 0x0008}
        jobs = (
            (0xA201, "wake", self._wake_mods, self._wake_vk),
            (0xA202, "scan", self._scan_mods, self._scan_vk),
        )
        success = 0
        for hotkey_id, action, mods, vk in jobs:
            flags = 0x4000  # MOD_NOREPEAT
            for name in mods:
                flags |= mod_bits.get(name, 0)
            if not mods or not vk:
                continue
            try:
                ok = bool(user32.RegisterHotKey(hwnd, hotkey_id, flags, vk))
            except OSError:
                ok = False
            if ok:
                self._registered_hotkeys[hotkey_id] = action
                success += 1
            else:
                log.warning("could not register hotkey %s", action)
        if success:
            self._wake_timer.stop()
            log.info("registered global hotkeys: %s", sorted(self._registered_hotkeys.values()))
        else:
            # Last-resort fallback for systems where RegisterHotKey is blocked.
            self._wake_timer.start()
            log.info("RegisterHotKey unavailable; polling fallback active")

    def nativeEvent(self, event_type, message):
        if event_type in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            try:
                msg = ctypes.cast(int(message), ctypes.POINTER(wintypes.MSG)).contents
                if msg.message == 0x0312:  # WM_HOTKEY
                    action = self._registered_hotkeys.get(int(msg.wParam))
                    if action == "wake":
                        self.wake_center()
                        return True, 0
                    if action == "scan":
                        self._trigger_scan_hotkey()
                        return True, 0
            except Exception:
                log.debug("native hotkey event handling failed", exc_info=True)
        return super().nativeEvent(event_type, message)

    @staticmethod
    def _parse_hotkey(value: str) -> tuple[set[str], int]:
        mods: set[str] = set()
        vk = 0
        names = {
            "ALT": "alt", "CTRL": "ctrl", "CONTROL": "ctrl",
            "SHIFT": "shift", "WIN": "win", "WINDOWS": "win",
        }
        for token in str(value).upper().replace(" ", "").split("+"):
            if token in names:
                mods.add(names[token])
            elif len(token) == 1 and token.isalnum():
                vk = ord(token)
            elif token.startswith("F") and token[1:].isdigit():
                number = int(token[1:])
                if 1 <= number <= 24:
                    vk = 0x70 + number - 1
        return mods, vk

    def _combo_pressed(self, mods: set[str], vk: int) -> bool:
        if not vk:
            return False
        try:
            u = ctypes.windll.user32
            alt = bool(u.GetAsyncKeyState(0x12) & 0x8000)
            ctrl = bool(u.GetAsyncKeyState(0x11) & 0x8000)
            shift = bool(u.GetAsyncKeyState(0x10) & 0x8000)
            win = bool(u.GetAsyncKeyState(0x5B) & 0x8000) or bool(u.GetAsyncKeyState(0x5C) & 0x8000)
            key = bool(u.GetAsyncKeyState(vk) & 0x8000)
        except OSError:
            return False
        expected = {"alt": alt, "ctrl": ctrl, "shift": shift, "win": win}
        if not all(expected[name] for name in mods):
            return False
        if any(value for name, value in expected.items() if name not in mods):
            return False
        return key

    def _install_keyboard_hook(self) -> None:
        if os.name != "nt" or self._keyboard_hook is not None:
            return
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            kernel32.GetModuleHandleW.restype = ctypes.c_void_p
            kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
            module = kernel32.GetModuleHandleW(None)
            proc_type = ctypes.WINFUNCTYPE(
                ctypes.c_ssize_t, ctypes.c_int, ctypes.c_size_t, ctypes.c_void_p
            )
            self._keyboard_hook_proc = proc_type(self._keyboard_proc)
            user32.SetWindowsHookExW.restype = ctypes.c_void_p
            user32.SetWindowsHookExW.argtypes = [
                ctypes.c_int, proc_type, ctypes.c_void_p, ctypes.c_uint32
            ]
            user32.CallNextHookEx.restype = ctypes.c_ssize_t
            user32.CallNextHookEx.argtypes = [
                ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t, ctypes.c_void_p
            ]
            user32.UnhookWindowsHookEx.restype = ctypes.c_bool
            user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
            self._keyboard_hook = user32.SetWindowsHookExW(
                _WH_KEYBOARD_LL, self._keyboard_hook_proc, module, 0
            )
        except Exception:
            self._keyboard_hook = None
        if self._keyboard_hook:
            self._wake_timer.stop()
            log.info("global keyboard hook installed")
        else:
            self._wake_timer.start()
            log.info("global keyboard hook unavailable; polling fallback active")

    def _keyboard_proc(self, n_code, w_param, l_param):
        try:
            if n_code == 0 and self._wake_enabled:
                data = ctypes.cast(l_param, ctypes.POINTER(_KbdLlHookStruct)).contents
                vk = int(data.vkCode)
                if w_param in (_WM_KEYDOWN, _WM_SYSKEYDOWN):
                    if (
                        vk == self._wake_vk
                        and not self._wake_down
                        and self._combo_pressed(self._wake_mods, self._wake_vk)
                    ):
                        self._wake_down = True
                        QTimer.singleShot(0, self.wake_center)
                    elif (
                        vk == self._scan_vk
                        and not self._scan_down
                        and self._combo_pressed(self._scan_mods, self._scan_vk)
                    ):
                        self._scan_down = True
                        QTimer.singleShot(0, self._trigger_scan_hotkey)
                elif w_param in (_WM_KEYUP, _WM_SYSKEYUP):
                    if vk == self._wake_vk:
                        self._wake_down = False
                    elif vk == self._scan_vk:
                        self._scan_down = False
        except Exception:
            log.debug("keyboard hook callback failed", exc_info=True)
        try:
            return ctypes.windll.user32.CallNextHookEx(
                self._keyboard_hook, n_code, w_param, l_param
            )
        except Exception:
            return 0

    def _trigger_scan_hotkey(self) -> None:
        if not self.expanded:
            self.wake_center()
        self._scan()

    def _poll_wake_hotkey(self) -> None:
        if os.name != "nt":
            return
        if not self._wake_enabled:
            self._wake_down = False
            self._scan_down = False
            return
        wake_down = self._combo_pressed(self._wake_mods, self._wake_vk)
        if wake_down and not self._wake_down:
            self.wake_center()
        self._wake_down = wake_down
        scan_down = self._combo_pressed(self._scan_mods, self._scan_vk)
        if scan_down and not self._scan_down:
            if not self.expanded:
                self.wake_center()
            self._scan()
        self._scan_down = scan_down

    def wake_center(self) -> None:
        """Wake the expanded panel and center it on the current screen."""

        self._hide_timer.stop()
        if self._icon_animation is not None:
            self._icon_animation.stop()
            self._icon_animation = None
        if not self.expanded:
            self._apply_mode(True)
        self.setWindowOpacity(1.0)
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            x = area.left() + max(0, (area.width() - self.width()) // 2)
            y = area.top() + max(0, (area.height() - self.height()) // 2)
            self.move(x, y)
        self.show()
        self.raise_()
        self._raise_topmost()
        try:
            ctypes.windll.user32.SetForegroundWindow(int(self.winId()))
        except (OSError, ValueError):
            pass
        self.activateWindow()

    def _search_champion(self) -> None:
        if self._search_busy:
            return
        query = self.search_input.text().strip() if hasattr(self, "search_input") else ""
        if not query:
            return
        self._search_busy = True
        self.scan_error = ""
        self._api.get_champion(query)

    def _preview_bench(self, champion_id: int) -> None:
        for item in (self.snap or {}).get("bench", []):
            if int(item.get("champion", {}).get("id", 0)) == int(champion_id):
                self.preview = item
                self._rebuild(force=True)
                return

    def _reset_preview(self) -> None:
        self.preview = None
        self._rebuild(force=True)


class ApiClient(QWidget):
    """Network helper; QWidget gives the signals an object in the GUI thread."""

    snapshot_ready = Signal(dict)
    snapshot_failed = Signal(str)
    live_ready = Signal(dict)
    mmr_ready = Signal(dict)
    mmr_failed = Signal(str)
    scan_ready = Signal(dict)
    scan_failed = Signal(str)
    champion_ready = Signal(dict)
    request_failed = Signal(str)

    def __init__(self, base: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.base = base
        self.manager = QNetworkAccessManager(self)
        self._snapshot_pending = False
        self._live_pending = False
        self._mmr_pending = False
        self._scan_pending = False

    def _request(self, path: str, method: str = "get", body: dict[str, Any] | None = None) -> QNetworkReply:
        request = QNetworkRequest(QUrl(self.base + path))
        request.setTransferTimeout(4000 if path != "/scan" else 180000)
        if method == "get":
            return self.manager.get(request)
        request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
        return self.manager.post(request, json.dumps(body or {}).encode("utf-8"))

    def get_snapshot(self) -> None:
        if self._snapshot_pending:
            return
        self._snapshot_pending = True
        reply = self._request("/snapshot")
        reply.finished.connect(lambda: self._snapshot_done(reply))

    def _snapshot_done(self, reply: QNetworkReply) -> None:
        self._snapshot_pending = False
        try:
            data = json.loads(bytes(reply.readAll()).decode("utf-8") or "{}")
            if reply.error() != QNetworkReply.NetworkError.NoError and not data:
                raise RuntimeError(reply.errorString() or "服务不可达")
            self.snapshot_ready.emit(data)
        except Exception as exc:
            self.snapshot_failed.emit(str(exc))
        finally:
            reply.deleteLater()

    def get_live(self, champion_id: int | None = None) -> None:
        if self._live_pending:
            return
        self._live_pending = True
        path = "/live?include_build=1"
        if champion_id:
            path += f"&champion={quote(str(champion_id))}"
        reply = self._request(path)
        reply.finished.connect(lambda: self._live_done(reply))

    def _live_done(self, reply: QNetworkReply) -> None:
        self._live_pending = False
        try:
            data = json.loads(bytes(reply.readAll()).decode("utf-8") or "{}")
            if reply.error() == QNetworkReply.NetworkError.NoError and data:
                self.live_ready.emit(data)
        except Exception:
            pass
        finally:
            reply.deleteLater()

    def get_mmr(self, *, refresh: bool = False) -> None:
        if self._mmr_pending:
            return
        self._mmr_pending = True
        if refresh:
            reply = self._request("/mmr/refresh", "post", {})
        else:
            reply = self._request("/mmr")
        reply.finished.connect(lambda: self._mmr_done(reply))

    def _mmr_done(self, reply: QNetworkReply) -> None:
        self._mmr_pending = False
        try:
            data = json.loads(bytes(reply.readAll()).decode("utf-8") or "{}")
            if reply.error() != QNetworkReply.NetworkError.NoError and not data:
                raise RuntimeError(reply.errorString() or "隐藏分接口不可达")
            self.mmr_ready.emit(data)
        except Exception as exc:
            self.mmr_failed.emit(str(exc))
        finally:
            reply.deleteLater()

    def scan(self, champion_id: int | None, *, debug: bool = False) -> None:
        if self._scan_pending:
            return
        self._scan_pending = True
        reply = self._request("/scan", "post", {"champion": champion_id, "debug": debug})
        reply.finished.connect(lambda: self._scan_done(reply))

    def _scan_done(self, reply: QNetworkReply) -> None:
        self._scan_pending = False
        try:
            data = json.loads(bytes(reply.readAll()).decode("utf-8") or "{}")
            if reply.error() != QNetworkReply.NetworkError.NoError and not data:
                raise RuntimeError(reply.errorString() or "扫描请求失败")
            self.scan_ready.emit(data)
        except Exception as exc:
            self.scan_failed.emit(str(exc))
        finally:
            reply.deleteLater()

    def get_champion(self, query: str) -> None:
        reply = self._request(f"/champion?champion={quote(str(query))}&top=5")
        reply.finished.connect(lambda: self._champion_done(reply))

    def _champion_done(self, reply: QNetworkReply) -> None:
        try:
            data = json.loads(bytes(reply.readAll()).decode("utf-8") or "{}")
            if not data.get("ok"):
                raise RuntimeError(data.get("error") or reply.errorString() or "未找到英雄")
            self.champion_ready.emit(data)
        except Exception as exc:
            self.request_failed.emit(str(exc))
        finally:
            reply.deleteLater()


def _make_icon() -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    cx, cy, radius = 32, 32, 26
    for index in range(6):
        angle = math.radians(60 * index - 30)
        point = QPoint(int(cx + radius * math.cos(angle)), int(cy + radius * math.sin(angle)))
        path.moveTo(point) if index == 0 else path.lineTo(point)
    path.closeSubpath()
    gradient = QLinearGradient(4, 4, 60, 60)
    gradient.setColorAt(0, QColor("#E9D39A"))
    gradient.setColorAt(1, QColor("#A87A32"))
    painter.setPen(QPen(QColor("#3A2D16"), 2))
    painter.setBrush(gradient)
    painter.drawPath(path)
    painter.setPen(QColor("#1A1408"))
    painter.setFont(QFont("Microsoft YaHei UI", 20, QFont.Weight.Bold))
    painter.drawText(QRectF(0, 0, 64, 64), Qt.AlignmentFlag.AlignCenter, "海")
    painter.end()
    return QIcon(pixmap)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ARAM: Mayhem desktop floating icon")
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--api", default="http://127.0.0.1:8123")
    parser.add_argument("--pid-file", default="")
    parser.add_argument("--expanded", action="store_true")
    parser.add_argument("--tab", choices=("champ", "augment", "build", "live", "mmr"), default="champ")
    parser.add_argument("--screenshot", default="")
    parser.add_argument("--quit-after", type=float, default=0.0)
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    root.joinpath("logs").mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=[logging.FileHandler(root / "logs" / "overlay.log", encoding="utf-8")],
    )
    _enable_dpi_awareness()
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    app.setQuitOnLastWindowClosed(False)
    (root / "data" / "cache").mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(root / "data" / "cache" / "overlay.lock"))
    lock.setStaleLockTime(30_000)
    if not lock.tryLock(100):
        log.info("another overlay instance is already running")
        return 0
    pid_path = Path(args.pid_file) if args.pid_file else root / "data" / "cache" / "overlay.pid"
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text(str(os.getpid()), encoding="utf-8")
    overlay = FloatingOverlay(
        root,
        args.api,
        start_expanded=args.expanded,
        persist_pref=bool(args.pid_file),
    )
    overlay.show()
    if not args.expanded:
        QTimer.singleShot(300, overlay._startup_peek)
    if args.tab != "champ":
        QTimer.singleShot(300, lambda: overlay._select_tab(args.tab))
    if args.screenshot:
        def capture() -> None:
            path = Path(args.screenshot)
            path.parent.mkdir(parents=True, exist_ok=True)
            overlay.grab().save(str(path))
            log.info("screenshot saved to %s", path)
        QTimer.singleShot(1800, capture)
    if args.quit_after:
        QTimer.singleShot(int(args.quit_after * 1000), overlay.close)
    try:
        result = app.exec()
    finally:
        try:
            pid_path.unlink()
        except OSError:
            pass
        lock.unlock()
    return int(result)


if __name__ == "__main__":
    raise SystemExit(main())
