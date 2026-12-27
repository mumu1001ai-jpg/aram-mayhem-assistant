"""Champ-select panel: my champion and the ARAM bench comparison."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLayout,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..data.models import (
    ChampionSummary,
    ChampSelectState,
    DatasetMeta,
)
from .widgets import (
    ChampionAvatar,
    ClickableFrame,
    ScoreBar,
    SectionHeader,
    TierBadge,
    clear_layout,
    make_label,
)


def _pct(value: float, digits: int = 1) -> str:
    return f"{value * 100:.{digits}f}%"


class ChampPanel(QWidget):
    bench_selected = Signal(int)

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
        self.layout.setSpacing(11)
        self.layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.scroll.setWidget(self.content)
        outer.addWidget(self.scroll)
        self.show_waiting()

    def show_waiting(self, message: str = "等待进入选人阶段") -> None:
        clear_layout(self.layout)
        card = QFrame()
        card.setObjectName("Card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(18, 24, 18, 24)
        card_layout.setSpacing(8)
        title = make_label("选人阶段", "EmptyTitle", align=Qt.AlignmentFlag.AlignCenter)
        subtitle = make_label(
            f"{message}\n连接客户端后会自动读取你的英雄与备战席。",
            "Muted",
            wrap=True,
            align=Qt.AlignmentFlag.AlignCenter,
        )
        card_layout.addWidget(title)
        card_layout.addWidget(subtitle)
        self.layout.addWidget(card)
        self.layout.addStretch(1)

    def set_state(
        self,
        state: ChampSelectState,
        my_summary: ChampionSummary | None,
        bench_summaries: list[ChampionSummary | None],
        meta: DatasetMeta | None = None,
    ) -> None:
        clear_layout(self.layout)
        if not state.is_mayhem:
            banner = make_label(
                f"当前队列：{state.queue_name or state.mode_label}。以下海斗数据仅供参考。",
                "Banner",
                wrap=True,
            )
            self.layout.addWidget(banner)

        self.layout.addWidget(self._hero_card(state, my_summary))

        header = SectionHeader("备战席", f"{len(bench_summaries)} 位可选")
        self.layout.addWidget(header)
        if not bench_summaries:
            self.layout.addWidget(
                make_label("备战席暂未开放，或当前模式没有换人机制。", "Muted", wrap=True)
            )
        else:
            for summary in bench_summaries:
                self.layout.addWidget(self._bench_row(summary, my_summary))

        self.layout.addWidget(self._footnote(state, meta))
        self.layout.addStretch(1)
        self.scroll.verticalScrollBar().setValue(0)

    def _hero_card(self, state: ChampSelectState, summary: ChampionSummary | None) -> QFrame:
        card = QFrame()
        card.setObjectName("HeroCard")
        card.setMinimumHeight(132)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(13, 12, 13, 11)
        layout.setSpacing(9)
        top = QHBoxLayout()
        top.setSpacing(11)
        champion = summary.champion if summary else None
        avatar = ChampionAvatar(champion, size=56)
        top.addWidget(avatar)
        info = QVBoxLayout()
        info.setSpacing(2)
        eyebrow = make_label("我的英雄", "Eyebrow")
        info.addWidget(eyebrow)
        name_row = QHBoxLayout()
        name_row.setSpacing(7)
        name = champion.name if champion else ("未识别到英雄" if state.my_champion_id == 0 else f"英雄 {state.my_champion_id}")
        name_label = make_label(name, "HeroName")
        name_row.addWidget(name_label)
        if summary:
            name_row.addWidget(TierBadge(summary.champion.tier))
        name_row.addStretch(1)
        info.addLayout(name_row)
        subtitle = champion.title if champion else state.mode_label
        info.addWidget(make_label(subtitle, "HeroTitle"))
        if summary:
            style = make_label(f"推荐取向 · {summary.style_label}", "Small")
            info.addWidget(style)
        top.addLayout(info, 1)
        if summary:
            rate_box = QVBoxLayout()
            rate_box.setSpacing(0)
            rate_box.setAlignment(Qt.AlignmentFlag.AlignRight)
            rate = make_label(_pct(summary.champion.win_rate), "BigRate", align=Qt.AlignmentFlag.AlignRight)
            rate_box.addWidget(rate)
            rank = make_label(
                f"胜率 · 第 {summary.champion.rank} 名", "Small", align=Qt.AlignmentFlag.AlignRight
            )
            rate_box.addWidget(rank)
            top.addLayout(rate_box)
        layout.addLayout(top)
        if summary:
            bar = ScoreBar(summary.champion.win_rate * 100, best=summary.champion.tier in ("T0", "T1"))
            layout.addWidget(bar)
            bottom = QHBoxLayout()
            bottom.setSpacing(6)
            bottom.addWidget(make_label(f"选取率 {summary.champion.pick_rate * 100:.2f}%", "Small"))
            bottom.addWidget(make_label("·", "Small"))
            bottom.addWidget(make_label(f"样本 {summary.champion.games:,}", "Small"))
            bottom.addStretch(1)
            if summary.top_augments:
                bottom.addWidget(make_label(f"优先：{summary.top_augments[0].augment.name}", "Gold"))
            layout.addLayout(bottom)
        else:
            layout.addWidget(
                make_label("该英雄暂无本地统计，仍可在海克斯阶段使用全服数据。", "Small", wrap=True)
            )
        return card

    def _bench_row(self, summary: ChampionSummary | None, my_summary: ChampionSummary | None) -> ClickableFrame:
        row = ClickableFrame()
        row.setObjectName("Row")
        row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(9, 7, 10, 7)
        layout.setSpacing(8)
        champion = summary.champion if summary else None
        layout.addWidget(ChampionAvatar(champion, size=32))
        body = QVBoxLayout()
        body.setSpacing(1)
        title = QHBoxLayout()
        title.setSpacing(6)
        name = make_label(champion.name if champion else "未知英雄", "White")
        name.setStyleSheet("font-size: 12px; font-weight: 600;")
        title.addWidget(name)
        if champion:
            title.addWidget(TierBadge(champion.tier))
        title.addStretch(1)
        body.addLayout(title)
        if summary and summary.top_augments:
            hint = make_label(f"首选 {summary.top_augments[0].augment.name}", "Small")
        else:
            hint = make_label("暂无英雄样本", "Small")
        body.addWidget(hint)
        layout.addLayout(body, 1)
        right = QVBoxLayout()
        right.setSpacing(1)
        right.setAlignment(Qt.AlignmentFlag.AlignRight)
        rate_text = _pct(champion.win_rate) if champion else "--"
        right.addWidget(make_label(rate_text, "Rate", align=Qt.AlignmentFlag.AlignRight))
        if champion and my_summary and my_summary.champion.id != champion.id:
            delta = champion.win_rate - my_summary.champion.win_rate
            label = f"{delta * 100:+.1f} vs 我的英雄"
            delta_label = make_label(label, "DeltaPos" if delta >= 0 else "DeltaNeg", align=Qt.AlignmentFlag.AlignRight)
            right.addWidget(delta_label)
        else:
            right.addWidget(make_label("海斗胜率", "Small", align=Qt.AlignmentFlag.AlignRight))
        layout.addLayout(right)
        if summary:
            tips = "\n".join(
                f"{idx}. {item.augment.name} · {_pct(item.adjusted_win_rate)}"
                for idx, item in enumerate(summary.top_augments[:3], 1)
            )
            row.setToolTip(f"{champion.display_name if champion else ''}\n推荐海克斯：\n{tips}\n点击查看该英雄出装")
            row.clicked.connect(lambda cid=champion.id: self.bench_selected.emit(cid))
        return row

    def _footnote(self, state: ChampSelectState, meta: DatasetMeta | None) -> QWidget:
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(2)
        if meta:
            text = (
                f"数据：{meta.badge} · {meta.updated_label} · "
                f"样本 {meta.matches / 10000:.0f} 万局"
            )
            note = make_label(text, "Small", wrap=True)
            note.setToolTip(
                f"来源：{meta.source}\n协议：{meta.license}\n"
                f"统计样本，非全服数据；胜率与选取是相关关系。"
            )
            layout.addWidget(note)
        if state.queue_name:
            layout.addWidget(
                make_label(f"队列 {state.queue_id or '--'} · {state.queue_name}", "Small", wrap=True)
            )
        return holder
