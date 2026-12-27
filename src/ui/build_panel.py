"""Build, boots, Destiny item and skill-order panel."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..data.models import (
    Champion,
    ChampionBuild,
    CoreBuild,
    DatasetMeta,
    DestinyBuild,
    ItemRef,
)
from .theme import COLORS
from .widgets import (
    ChampionAvatar,
    ItemChip,
    SectionHeader,
    TierBadge,
    clear_layout,
    make_label,
)

_SKILL_COLORS = {
    "Q": "#5B9BFF",
    "W": "#5BD2C0",
    "E": "#B18CFF",
    "R": "#D9B86C",
}


def _pct(value: float, digits: int = 1) -> str:
    return f"{value * 100:.{digits}f}%"


class BuildPanel(QWidget):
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
        self.show_waiting()

    def show_waiting(self, message: str = "选人后会展示海斗出装与加点") -> None:
        clear_layout(self.layout)
        card = QFrame()
        card.setObjectName("Card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(18, 24, 18, 22)
        card_layout.setSpacing(8)
        card_layout.addWidget(
            make_label("出装与加点", "EmptyTitle", align=Qt.AlignmentFlag.AlignCenter)
        )
        card_layout.addWidget(
            make_label(
                message,
                "Muted",
                wrap=True,
                align=Qt.AlignmentFlag.AlignCenter,
            )
        )
        self.layout.addWidget(card)
        self.layout.addStretch(1)

    def set_data(
        self,
        champion: Champion | None,
        build: ChampionBuild | None,
        meta: DatasetMeta | None = None,
    ) -> None:
        clear_layout(self.layout)
        if champion is None:
            self.show_waiting("还没有识别到你的英雄，进入选人阶段后自动更新。")
            return
        self.layout.addWidget(self._hero_header(champion, meta))
        if build is None:
            self.layout.addWidget(make_label("该英雄暂无本地出装数据。", "Muted", wrap=True))
        else:
            self.layout.addWidget(self._items_section("出门装", "按定位推荐，非胜率结论", build.starting_items))
            self.layout.addWidget(self._core_section(build.core_builds))
            self.layout.addWidget(self._loadout_section(build))
            self.layout.addWidget(self._destiny_section(build.destiny))
            self.layout.addWidget(self._skill_section(build))
            self.layout.addWidget(self._notes(build, meta))
        self.layout.addStretch(1)
        self.scroll.verticalScrollBar().setValue(0)

    def _hero_header(self, champion: Champion, meta: DatasetMeta | None) -> QFrame:
        card = QFrame()
        card.setObjectName("HeroCard")
        layout = QHBoxLayout(card)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(10)
        layout.addWidget(ChampionAvatar(champion, size=42))
        info = QVBoxLayout()
        info.setSpacing(1)
        row = QHBoxLayout()
        row.setSpacing(6)
        name = make_label(champion.name, "White")
        name.setStyleSheet("font-size: 16px; font-weight: 700;")
        row.addWidget(name)
        row.addWidget(TierBadge(champion.tier))
        row.addStretch(1)
        info.addLayout(row)
        info.addWidget(make_label(f"{champion.title} · 海斗胜率 {_pct(champion.win_rate)}", "Small"))
        layout.addLayout(info, 1)
        if meta:
            badge = make_label(meta.patch, "Gold")
            badge.setToolTip(f"{meta.source} · {meta.license}")
            layout.addWidget(badge)
        return card

    def _items_section(self, title: str, note: str, items: tuple[ItemRef, ...]) -> QWidget:
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(SectionHeader(title, note))
        if not items:
            layout.addWidget(make_label("暂无推荐", "Small"))
            return holder
        row = QHBoxLayout()
        row.setSpacing(6)
        for item in items:
            chip = ItemChip(item, highlight=True)
            chip.setMaximumWidth(160)
            row.addWidget(chip)
        row.addStretch(1)
        layout.addLayout(row)
        return holder

    def _core_section(self, cores: tuple[CoreBuild, ...]) -> QWidget:
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(SectionHeader("核心三件套", "统计样本 · 按胜率与出场排序"))
        if not cores:
            layout.addWidget(make_label("暂无三件套样本", "Small"))
            return holder
        for index, core in enumerate(cores, 1):
            container = QFrame()
            container.setObjectName("Row")
            row_layout = QVBoxLayout(container)
            row_layout.setContentsMargins(8, 6, 8, 6)
            row_layout.setSpacing(3)
            meta_row = QHBoxLayout()
            meta_row.setSpacing(6)
            prefix = "首选" if index == 1 else f"方案 {index}"
            prefix_label = make_label(prefix, "Gold" if index == 1 else "Small")
            prefix_label.setStyleSheet(
                "font-size: 10px; font-weight: 700; color: #F0D79A;"
                if index == 1
                else "font-size: 10px; color: #8CA2BF;"
            )
            meta_row.addWidget(prefix_label)
            meta_row.addStretch(1)
            meta_row.addWidget(make_label(f"{_pct(core.win_rate)} 胜率", "Rate"))
            meta_row.addWidget(make_label(f"{core.games:,} 局", "Small"))
            if core.pick_rate is not None:
                meta_row.addWidget(make_label(f"选取 {_pct(core.pick_rate)}", "Small"))
            row_layout.addLayout(meta_row)
            items_row = QHBoxLayout()
            items_row.setSpacing(3)
            for item_index, item in enumerate(core.items):
                if item_index:
                    arrow = make_label("→", "Small")
                    arrow.setFixedWidth(10)
                    items_row.addWidget(arrow)
                chip = ItemChip(item, highlight=index == 1)
                chip.setMaximumWidth(128)
                items_row.addWidget(chip)
            items_row.addStretch(1)
            row_layout.addLayout(items_row)
            layout.addWidget(container)
        return holder

    def _loadout_section(self, build: ChampionBuild) -> QWidget:
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(SectionHeader("鞋子与召唤师技能", "按定位 / 样本最高组合"))
        row = QHBoxLayout()
        row.setSpacing(6)
        for item in build.boots:
            chip = ItemChip(item, highlight=True)
            chip.setMaximumWidth(150)
            row.addWidget(chip)
        row.addStretch(1)
        layout.addLayout(row)
        if build.spells:
            spells = QHBoxLayout()
            spells.setSpacing(6)
            for spell in build.spells:
                chip = QLabel(spell)
                chip.setStyleSheet(
                    "background: #15243A; color: #CFE0F7; border: 1px solid #2C4A72; "
                    "border-radius: 6px; padding: 3px 9px; font-size: 10px;"
                )
                spells.addWidget(chip)
            spells.addStretch(1)
            layout.addLayout(spells)
        return holder

    def _destiny_section(self, destiny: DestinyBuild | None) -> QWidget:
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(SectionHeader("命运之武器", "首件传说装备参考"))
        frame = QFrame()
        frame.setStyleSheet(
            "QFrame { background: #171F2C; border: 1px solid #6B5428; border-radius: 10px; }"
        )
        inner = QVBoxLayout(frame)
        inner.setContentsMargins(9, 7, 9, 7)
        inner.setSpacing(5)
        if destiny is None:
            inner.addWidget(
                make_label("该英雄暂无达标的命运之武器装备样本（每组至少 1000 局）。", "Muted", wrap=True)
            )
            layout.addWidget(frame)
            return holder
        meta = QHBoxLayout()
        meta.addWidget(make_label("命运之武器", "Gold"))
        meta.addStretch(1)
        meta.addWidget(make_label(f"{_pct(destiny.win_rate)} 胜率", "Rate"))
        meta.addWidget(make_label(f"{destiny.games:,} 局", "Small"))
        inner.addLayout(meta)
        items = QHBoxLayout()
        items.setSpacing(5)
        for item in destiny.items:
            chip = ItemChip(item, highlight=True)
            chip.setMaximumWidth(160)
            items.addWidget(chip)
        items.addStretch(1)
        inner.addLayout(items)
        if destiny.note:
            inner.addWidget(make_label(destiny.note, "Small", wrap=True))
        layout.addWidget(frame)
        return holder

    def _skill_section(self, build: ChampionBuild) -> QWidget:
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(SectionHeader("技能加点", "通用模板，非海斗统计数据"))
        row = QHBoxLayout()
        row.setSpacing(6)
        priority = list(build.skill_priority) or ["Q", "W", "E"]
        for index, skill in enumerate(priority):
            if index:
                arrow = make_label("›", "Small")
                arrow.setStyleSheet("font-size: 16px; color: #5C748F;")
                row.addWidget(arrow)
            label = QLabel(skill)
            label.setFixedSize(28, 28)
            color = _SKILL_COLORS.get(skill, COLORS["muted"])
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setStyleSheet(
                f"background: {color}22; color: {color}; border: 1px solid {color}77; "
                "border-radius: 7px; font-size: 13px; font-weight: 700;"
            )
            row.addWidget(label)
        row.addSpacing(8)
        r_label = QLabel("R")
        r_label.setFixedSize(28, 28)
        r_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        r_label.setStyleSheet(
            f"background: {_SKILL_COLORS['R']}22; color: {_SKILL_COLORS['R']}; "
            f"border: 1px solid {_SKILL_COLORS['R']}77; border-radius: 7px; "
            "font-size: 13px; font-weight: 700;"
        )
        row.addWidget(r_label)
        row.addWidget(make_label("6 / 11 / 16 级", "Small"))
        row.addStretch(1)
        layout.addLayout(row)
        if build.skill_note:
            layout.addWidget(make_label(build.skill_note, "Small", wrap=True))
        return holder

    def _notes(self, build: ChampionBuild, meta: DatasetMeta | None) -> QWidget:
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(make_label(build.notes, "Small", wrap=True))
        if meta:
            note = make_label(
                f"来源 {meta.source} · {meta.license} · 统计样本不是全服数据；"
                "命运之武器为持有者首件传说装备参考。",
                "Small",
                wrap=True,
            )
            note.setToolTip(meta.source_url)
            layout.addWidget(note)
        return holder
