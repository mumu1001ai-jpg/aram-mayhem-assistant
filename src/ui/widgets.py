"""Small custom widgets shared by the overlay panels."""

from __future__ import annotations

import math
from typing import Any, ClassVar

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from ..data.models import RARITY_LABELS, TIER_LABELS, Champion
from .theme import COLORS, RARITY_COLORS, TIER_COLORS


def clear_layout(layout: Any) -> None:
    if layout is None:
        return
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            continue
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        child = item.layout()
        if child is not None:
            clear_layout(child)


def make_label(
    text: str,
    object_name: str = "",
    *,
    wrap: bool = False,
    align: Qt.AlignmentFlag | None = None,
) -> QLabel:
    label = QLabel(text)
    if object_name:
        label.setObjectName(object_name)
    label.setWordWrap(wrap)
    if align is not None:
        label.setAlignment(align)
    return label


class IconButton(QPushButton):
    def __init__(self, text: str, tooltip: str = "", *, size: int = 28) -> None:
        super().__init__(text)
        self.setObjectName("IconButton")
        self.setFixedSize(size, size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if tooltip:
            self.setToolTip(tooltip)


class StatusPill(QFrame):
    STATES: ClassVar[dict[str, tuple[str, str]]] = {
        "connected": (COLORS["green"], "已连接"),
        "waiting": (COLORS["gold"], "等待客户端"),
        "error": (COLORS["red"], "连接异常"),
        "busy": (COLORS["blue"], "同步中"),
        "off": (COLORS["muted2"], "离线"),
    }

    def __init__(self) -> None:
        super().__init__()
        self.setStyleSheet(
            f"QFrame {{ background: #101B2A; border: 1px solid {COLORS['border_soft']}; border-radius: 9px; }}"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(7, 3, 8, 3)
        layout.setSpacing(5)
        self._dot = QLabel()
        self._dot.setFixedSize(6, 6)
        self._text = QLabel("等待客户端")
        self._text.setStyleSheet(f"color: {COLORS['muted']}; font-size: 9px; border: none;")
        layout.addWidget(self._dot)
        layout.addWidget(self._text)
        self.setFixedHeight(22)
        self.set_state("waiting", "等待客户端")

    def set_state(self, state: str, text: str | None = None) -> None:
        color, default = self.STATES.get(state, (COLORS["muted2"], state))
        self._dot.setStyleSheet(f"background: {color}; border-radius: 3px; border: none;")
        self._text.setText(text or default)
        self._text.setStyleSheet(f"color: {color}; font-size: 9px; border: none; font-weight: 600;")


class TierBadge(QLabel):
    def __init__(self, tier: str = "T2", *, compact: bool = False) -> None:
        super().__init__()
        self._compact = compact
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.set_tier(tier)

    def set_tier(self, tier: str) -> None:
        color, background = TIER_COLORS.get(tier, TIER_COLORS["T2"])
        self.setText(tier)
        self.setToolTip(TIER_LABELS.get(tier, tier))
        self.setStyleSheet(
            f"background: {background}; color: {color}; border: 1px solid {color}66; "
            f"border-radius: 5px; font-size: 9px; font-weight: 700; padding: 2px 5px;"
        )
        self.setFixedHeight(18 if not self._compact else 16)


class RarityBadge(QLabel):
    def __init__(self, rarity: str = "gold") -> None:
        super().__init__()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.set_rarity(rarity)

    def set_rarity(self, rarity: str) -> None:
        color, background = RARITY_COLORS.get(rarity, ("#C3D0E0", "#1E2835"))
        self.setText(RARITY_LABELS.get(rarity, rarity))
        self.setStyleSheet(
            f"background: {background}; color: {color}; border: 1px solid {color}55; "
            "border-radius: 4px; font-size: 9px; padding: 1px 5px;"
        )
        self.setFixedHeight(17)


class TagChip(QLabel):
    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        color = COLORS["muted"]
        background = "#162337"
        border = "#283A52"
        if "首选" in text or "契合" in text:
            color = COLORS["green"]
            background = "#10281F"
            border = "#255B46"
        elif "样本" in text:
            color = "#D8B36A"
            background = "#2A2213"
            border = "#5A4928"
        elif "版本" in text or "T0" in text:
            color = COLORS["gold2"]
            background = "#2A2315"
            border = "#5C4B28"
        elif "偏低" in text or "避" in text:
            color = COLORS["red"]
            background = "#2A161B"
            border = "#5C2B34"
        elif "热门" in text:
            color = COLORS["blue"]
            background = "#15243A"
            border = "#2C4A72"
        self.setStyleSheet(
            f"background: {background}; color: {color}; border: 1px solid {border}; "
            "border-radius: 4px; font-size: 8px; padding: 1px 5px;"
        )
        self.setFixedHeight(16)


_AVATAR_COLORS = (
    ("#2C4A63", "#5B93B8"),
    ("#3A3454", "#8D7CC4"),
    ("#4A3629", "#C08B5C"),
    ("#263F44", "#59A99D"),
    ("#42303A", "#B77B91"),
    ("#2F3B54", "#7E96C7"),
)


class ChampionAvatar(QWidget):
    def __init__(self, champion: Champion | None = None, *, size: int = 48) -> None:
        super().__init__()
        self._champion = champion
        self._size = size
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_champion(self, champion: Champion | None) -> None:
        self._champion = champion
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(self._size, self._size)

    def paintEvent(self, event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(1.5, 1.5, self.width() - 3, self.height() - 3)
        champion = self._champion
        if champion is None:
            start, end = ("#1A2638", "#263A55")
            initial = "?"
            tier = "T3"
        else:
            start, end = _AVATAR_COLORS[abs(champion.id) % len(_AVATAR_COLORS)]
            initial = (champion.name or champion.alias or "?")[:1]
            tier = champion.tier
        gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
        gradient.setColorAt(0, QColor(start))
        gradient.setColorAt(1, QColor(end))
        painter.setBrush(gradient)
        ring_color = QColor(TIER_COLORS.get(tier, TIER_COLORS["T2"])[0])
        painter.setPen(QPen(ring_color, 1.6))
        painter.drawEllipse(rect)
        font = QFont(self.font())
        font.setPixelSize(max(13, int(self._size * 0.38)))
        font.setWeight(QFont.Weight.Bold)
        painter.setFont(font)
        painter.setPen(QColor(COLORS["text"]))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, initial)


class ScoreBar(QWidget):
    def __init__(self, value: float = 0.0, *, best: bool = False) -> None:
        super().__init__()
        self._value = max(0.0, min(100.0, float(value)))
        self._best = best
        self.setFixedHeight(5)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_value(self, value: float, best: bool | None = None) -> None:
        self._value = max(0.0, min(100.0, float(value)))
        if best is not None:
            self._best = best
        self.update()

    def paintEvent(self, event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        radius = self.height() / 2
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#1B2A40"))
        painter.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), radius, radius)
        width = self.width() * self._value / 100.0
        if width < 1:
            return
        gradient = QLinearGradient(0, 0, self.width(), 0)
        if self._best:
            gradient.setColorAt(0, QColor("#B58D45"))
            gradient.setColorAt(1, QColor("#F2D99C"))
        else:
            gradient.setColorAt(0, QColor("#3C8F9A"))
            gradient.setColorAt(1, QColor("#6FD3C2"))
        painter.setBrush(gradient)
        painter.drawRoundedRect(QRectF(0, 0, max(radius * 2, width), self.height()), radius, radius)


class ItemChip(QFrame):
    def __init__(self, item: Any, *, highlight: bool = False) -> None:
        super().__init__()
        self.setObjectName("ItemChip")
        border = COLORS["gold"] if highlight else COLORS["border_soft"]
        self.setStyleSheet(
            f"QFrame#ItemChip {{ background: #101B2A; border: 1px solid {border}; border-radius: 7px; }}"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(5, 4, 7, 4)
        layout.setSpacing(5)
        icon = QLabel()
        icon.setFixedSize(17, 17)
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setText((getattr(item, "name", "?") or "?")[:1])
        color = _AVATAR_COLORS[abs(hash(getattr(item, "id", ""))) % len(_AVATAR_COLORS)][1]
        icon.setStyleSheet(
            f"background: {color}; color: #0B111C; border-radius: 4px; font-size: 9px; font-weight: 700;"
        )
        full_name = getattr(item, "short_name", getattr(item, "name", str(item)))
        display_name = full_name if len(full_name) <= 6 else full_name[:5] + "…"
        name = QLabel(display_name)
        name.setToolTip(full_name)
        name.setStyleSheet("font-size: 9px; color: #DCE7F5;")
        layout.addWidget(icon)
        layout.addWidget(name)
        total = getattr(item, "total", 0) or 0
        types = getattr(item, "types", ()) or ()
        self.setToolTip(f"{getattr(item, 'name', '')}\n价格 {total} 金币\n标签：{', '.join(types) or '无'}")


class SectionHeader(QWidget):
    def __init__(self, title: str, right_text: str = "") -> None:
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        label = QLabel(title)
        label.setObjectName("SectionTitle")
        layout.addWidget(label)
        layout.addStretch(1)
        self.right = QLabel(right_text)
        self.right.setObjectName("Small")
        layout.addWidget(self.right)

    def set_right(self, text: str) -> None:
        self.right.setText(text)


class ClickableFrame(QFrame):
    clicked = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class Toast(QLabel):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("Toast")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        self.hide()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def show_message(self, text: str, timeout_ms: int = 2600) -> None:
        self.setText(text)
        self.adjustSize()
        parent = self.parentWidget()
        if parent:
            width = min(parent.width() - 36, max(180, self.sizeHint().width() + 24))
            self.setFixedWidth(width)
            self.adjustSize()
            x = (parent.width() - self.width()) // 2
            y = parent.height() - self.height() - 52
            self.move(max(12, x), max(12, y))
        self.show()
        self.raise_()
        self._timer.start(timeout_ms)


def add_shadow(widget: QWidget, *, blur: int = 28, y: int = 6, alpha: int = 150) -> None:
    effect = QGraphicsDropShadowEffect(widget)
    effect.setBlurRadius(blur)
    effect.setOffset(0, y)
    effect.setColor(QColor(0, 0, 0, alpha))
    widget.setGraphicsEffect(effect)


def hline() -> QFrame:
    line = QFrame()
    line.setObjectName("Divider")
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFixedHeight(1)
    return line


class Dot(QWidget):
    def __init__(self, color: str = COLORS["muted2"], size: int = 6) -> None:
        super().__init__()
        self._color = color
        self.setFixedSize(size, size)

    def set_color(self, color: str) -> None:
        self._color = color
        self.update()

    def paintEvent(self, event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self._color))
        painter.drawEllipse(QRectF(0, 0, self.width(), self.height()))


def draw_hex_badge(painter: QPainter, rect: QRectF, text: str = "海") -> None:
    path = QPainterPath()
    cx, cy = rect.center().x(), rect.center().y()
    radius = min(rect.width(), rect.height()) / 2
    for index in range(6):
        angle = math.radians(60 * index - 30)
        point = QPointF(cx + radius * math.cos(angle), cy + radius * math.sin(angle))
        if index == 0:
            path.moveTo(point)
        else:
            path.lineTo(point)
    path.closeSubpath()
    gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
    gradient.setColorAt(0, QColor("#D9B86C"))
    gradient.setColorAt(1, QColor("#8E6B2F"))
    painter.setPen(QPen(QColor("#F0D79A"), 1))
    painter.setBrush(gradient)
    painter.drawPath(path)
    font = QFont(painter.font())
    font.setPixelSize(max(10, int(radius * 0.9)))
    font.setWeight(QFont.Weight.Bold)
    painter.setFont(font)
    painter.setPen(QColor("#1A1408"))
    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
