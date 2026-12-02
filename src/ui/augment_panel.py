"""In-game augment choice panel."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..data.models import AugmentEvaluation, Champion, DatasetMeta
from ..vision.scanner import VisionStatus
from .theme import COLORS
from .widgets import (
    ChampionAvatar,
    RarityBadge,
    ScoreBar,
    SectionHeader,
    TagChip,
    TierBadge,
    clear_layout,
    make_label,
)


def _pct(value: float, digits: int = 1) -> str:
    return f"{value * 100:.{digits}f}%"


class AugmentPanel(QWidget):
    rescan_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.content = QWidget()
        self.layout = QVBoxLayout(self.content)
        self.layout.setContentsMargins(14, 12, 14, 12)
        self.layout.setSpacing(10)
        self.layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.scroll.setWidget(self.content)
        outer.addWidget(self.scroll)
        self._status = VisionStatus(active=False, message="等待对局")
        self.status_host = self._status_bar()
        outer.addWidget(self.status_host)
        self.set_waiting()

    def set_waiting(self, message: str = "进入对局后自动识别海克斯卡片") -> None:
        clear_layout(self.layout)
        header = SectionHeader("海克斯选择", "识别待机")
        self.layout.addWidget(header)
        card = QFrame()
        card.setObjectName("Card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(18, 24, 18, 22)
        card_layout.setSpacing(9)
        title = make_label("等待海克斯出现", "EmptyTitle", align=Qt.AlignmentFlag.AlignCenter)
        body = make_label(
            f"{message}\n\n"
            "识别范围是游戏窗口中央区域。\n"
            "建议使用无边框/窗口化模式，并在设置中校准区域。",
            "Muted",
            wrap=True,
            align=Qt.AlignmentFlag.AlignCenter,
        )
        button = QPushButton("立即识别")
        button.setObjectName("GoldButton")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(self.rescan_requested.emit)
        card_layout.addWidget(title)
        card_layout.addWidget(body)
        card_layout.addWidget(button, 0, Qt.AlignmentFlag.AlignCenter)
        self.layout.addWidget(card)
        self.layout.addStretch(1)

    def set_status(self, status: VisionStatus) -> None:
        self._status = status
        if hasattr(self, "_status_dot"):
            color = COLORS["teal"] if status.active else COLORS["muted2"]
            self._status_dot.setStyleSheet(f"background: {color}; border-radius: 3px;")
            self._status_label.setText(status.message or "识别待机")

    def set_data(
        self,
        champion: Champion | None,
        evaluations: list[AugmentEvaluation],
        *,
        meta: DatasetMeta | None = None,
        status: VisionStatus | None = None,
        raw_matches: int = 0,
    ) -> None:
        if status is not None:
            self._status = status
        clear_layout(self.layout)
        self.layout.addWidget(self._champion_strip(champion, evaluations, meta))
        if not evaluations:
            self.layout.addWidget(self._empty_detection(raw_matches))
            self.layout.addStretch(1)
        else:
            header = SectionHeader(f"本局 {len(evaluations)} 选一", f"{len(evaluations)} 张 · 按推荐度排序")
            self.layout.addWidget(header)
            for evaluation in evaluations:
                self.layout.addWidget(self._candidate_card(evaluation, champion))
            self.layout.addWidget(self._legend(meta))
            self.layout.addStretch(1)
        self.scroll.verticalScrollBar().setValue(0)

    def _champion_strip(
        self,
        champion: Champion | None,
        evaluations: list[AugmentEvaluation],
        meta: DatasetMeta | None,
    ) -> QFrame:
        frame = QFrame()
        frame.setObjectName("Row")
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(9, 7, 10, 7)
        layout.setSpacing(8)
        layout.addWidget(ChampionAvatar(champion, size=32))
        body = QVBoxLayout()
        body.setSpacing(1)
        title = champion.name if champion else "当前英雄未知"
        body.addWidget(make_label(title, "White"))
        if champion:
            body.addWidget(
                make_label(
                    f"{champion.title} · 英雄胜率 {_pct(champion.win_rate)} · {champion.tier}",
                    "Small",
                )
            )
        else:
            body.addWidget(make_label("按全服海克斯数据排序", "Small"))
        layout.addLayout(body, 1)
        if meta:
            badge = make_label(meta.patch, "Gold")
            badge.setToolTip(f"{meta.source} · {meta.license}")
            layout.addWidget(badge)
        return frame

    def _empty_detection(self, raw_matches: int) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 20, 18, 18)
        layout.setSpacing(7)
        title = make_label("尚未匹配到卡片", "EmptyTitle", align=Qt.AlignmentFlag.AlignCenter)
        body = make_label(
            "自动识别没有找到足够的海克斯名称。\n"
            "可以按 Ctrl+Shift+R 立即重试，或在设置中扩大识别区域。",
            "Muted",
            wrap=True,
            align=Qt.AlignmentFlag.AlignCenter,
        )
        button = QPushButton("重新识别")
        button.setObjectName("GhostButton")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(self.rescan_requested.emit)
        layout.addWidget(title)
        layout.addWidget(body)
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignCenter)
        return card

    def _candidate_card(self, evaluation: AugmentEvaluation, champion: Champion | None) -> QFrame:
        card = QFrame()
        card.setObjectName("CardBest" if evaluation.is_best else "Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(11, 9, 11, 9)
        layout.setSpacing(5)
        top = QHBoxLayout()
        top.setSpacing(7)
        rank = QLabel(str(evaluation.rank or 1))
        rank.setFixedSize(24, 24)
        rank.setAlignment(Qt.AlignmentFlag.AlignCenter)
        rank_color = COLORS["gold2"] if evaluation.is_best else COLORS["muted"]
        rank_bg = "#2A2315" if evaluation.is_best else "#162337"
        rank.setStyleSheet(
            f"background: {rank_bg}; color: {rank_color}; border: 1px solid "
            f"{'#6A5528' if evaluation.is_best else '#2A405E'}; border-radius: 12px; "
            "font-size: 10px; font-weight: 700;"
        )
        top.addWidget(rank)
        name = make_label(evaluation.augment.name, "White")
        name.setStyleSheet("font-size: 13px; font-weight: 700;")
        top.addWidget(name)
        top.addWidget(RarityBadge(evaluation.augment.rarity))
        top.addWidget(TierBadge(evaluation.tier))
        top.addStretch(1)
        score = make_label(f"{evaluation.score:.0f}", "Gold")
        score.setStyleSheet("font-size: 18px; font-weight: 700; color: #F0D79A;")
        score.setToolTip("综合推荐分：英雄样本 + 全服样本平滑后的 0-100 分")
        top.addWidget(score)
        score_unit = make_label("/100", "Small")
        top.addWidget(score_unit)
        layout.addLayout(top)

        stats = QHBoxLayout()
        stats.setSpacing(6)
        rate = make_label(f"胜率 {evaluation.win_rate_label}", "Rate")
        stats.addWidget(rate)
        delta_color = "DeltaPos" if evaluation.delta >= 0 else "DeltaNeg"
        stats.addWidget(make_label(f"差值 {evaluation.delta_label}", delta_color))
        stats.addWidget(make_label(f"选取 {evaluation.pick_rate_label}", "Small"))
        stats.addWidget(make_label(f"样本 {evaluation.games:,}", "Small"))
        stats.addStretch(1)
        if not evaluation.champion_stats:
            stats.addWidget(make_label("全服数据", "Small"))
        elif evaluation.low_sample:
            stats.addWidget(make_label("低样本", "Small"))
        layout.addLayout(stats)
        layout.addWidget(ScoreBar(evaluation.score, best=evaluation.is_best))
        if evaluation.tags:
            tags = QHBoxLayout()
            tags.setSpacing(4)
            for tag in evaluation.tags:
                tags.addWidget(TagChip(tag))
            tags.addStretch(1)
            layout.addLayout(tags)
        card.setToolTip(
            f"{evaluation.augment.name} · {evaluation.augment.rarity_label}\n"
            f"英雄专属样本：{evaluation.games:,}\n"
            f"综合胜率：{evaluation.win_rate_label}\n"
            f"推荐分：{evaluation.score:.1f}/100\n"
            "推荐分经过样本平滑，不能等同于因果收益。"
        )
        return card

    def _legend(self, meta: DatasetMeta | None) -> QWidget:
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(1)
        note = "推荐分 = 英雄专属胜率（向全服收缩）+ 全服强度；样本少的组合会被压低。"
        layout.addWidget(make_label(note, "Small", wrap=True))
        if meta:
            layout.addWidget(
                make_label(
                    f"数据 {meta.patch} · {meta.updated_label} · 统计样本，非全服数据",
                    "Small",
                    wrap=True,
                )
            )
        return holder

    def _status_bar(self) -> QWidget:
        holder = QFrame()
        holder.setObjectName("Row")
        layout = QHBoxLayout(holder)
        layout.setContentsMargins(9, 5, 9, 5)
        layout.setSpacing(6)
        dot_color = COLORS["teal"] if self._status.active else COLORS["muted2"]
        dot = QLabel()
        dot.setFixedSize(6, 6)
        dot.setStyleSheet(f"background: {dot_color}; border-radius: 3px;")
        layout.addWidget(dot)
        label = make_label(self._status.message or "识别待机", "Small")
        label.setWordWrap(True)
        layout.addWidget(label, 1)
        button = QPushButton("重新识别")
        button.setObjectName("LinkButton")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(self.rescan_requested.emit)
        layout.addWidget(button)
        self._status_dot = dot
        self._status_label = label
        return holder
