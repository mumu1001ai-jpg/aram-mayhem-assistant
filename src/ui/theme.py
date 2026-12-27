"""Dark, compact visual language for the overlay."""

from __future__ import annotations

COLORS = {
    "bg": "#0A111D",
    "bg2": "#0E1726",
    "surface": "#121D2E",
    "surface2": "#17243A",
    "surface3": "#1D2D45",
    "border": "#263A55",
    "border_soft": "#1E2F47",
    "text": "#E8F0FB",
    "muted": "#8CA2BF",
    "muted2": "#6F87A6",
    "gold": "#D9B86C",
    "gold2": "#F0D79A",
    "teal": "#5BD2C0",
    "blue": "#6EA8FF",
    "purple": "#B18CFF",
    "red": "#FF7185",
    "green": "#62D19A",
    "silver": "#B9C6D8",
}

TIER_COLORS = {
    "T0": ("#D9B86C", "#2A2315"),
    "T1": ("#6FE0C8", "#112924"),
    "T2": ("#8FB2DE", "#152238"),
    "T3": ("#9AA8BA", "#1B2330"),
}

RARITY_COLORS = {
    "prismatic": ("#C7A6FF", "#271D3D"),
    "gold": ("#E7C678", "#2C2515"),
    "silver": ("#C3D0E0", "#1E2835"),
}


def build_stylesheet(font_family: str = "Microsoft YaHei UI") -> str:
    return f"""
    * {{
        font-family: "{font_family}", "Microsoft YaHei", "Segoe UI", sans-serif;
        color: {COLORS["text"]};
        outline: none;
    }}
    QWidget#Root {{
        background: transparent;
    }}
    QFrame#Shell {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
            stop:0 #0D1727, stop:0.55 #0B1422, stop:1 #101B2C);
        border: 1px solid #2A405E;
        border-radius: 16px;
    }}
    QFrame#Header {{
        background: transparent;
        border: none;
    }}
    QLabel#BrandTitle {{
        font-size: 16px;
        font-weight: 700;
        color: {COLORS["text"]};
    }}
    QLabel#BrandSub {{
        font-size: 9px;
        color: {COLORS["muted2"]};
    }}
    QLabel#PhaseLabel {{
        font-size: 10px;
        color: {COLORS["muted"]};
    }}
    QLabel#SectionTitle {{
        font-size: 12px;
        font-weight: 700;
        color: {COLORS["text"]};
    }}
    QLabel#Eyebrow {{
        font-size: 9px;
        font-weight: 700;
        color: {COLORS["muted2"]};
    }}
    QLabel#Muted {{
        color: {COLORS["muted"]};
        font-size: 11px;
    }}
    QLabel#Small {{
        color: {COLORS["muted"]};
        font-size: 10px;
    }}
    QLabel#HeroName {{
        font-size: 18px;
        font-weight: 700;
    }}
    QLabel#HeroTitle {{
        font-size: 10px;
        color: {COLORS["muted"]};
    }}
    QLabel#BigRate {{
        font-size: 22px;
        font-weight: 700;
        color: {COLORS["gold2"]};
    }}
    QLabel#Rate {{
        font-size: 13px;
        font-weight: 700;
    }}
    QLabel#DeltaPos {{
        font-size: 10px;
        font-weight: 700;
        color: {COLORS["green"]};
    }}
    QLabel#DeltaNeg {{
        font-size: 10px;
        font-weight: 700;
        color: {COLORS["red"]};
    }}
    QLabel#White {{
        color: {COLORS["text"]};
    }}
    QLabel#Gold {{
        color: {COLORS["gold"]};
    }}
    QLabel#Teal {{
        color: {COLORS["teal"]};
    }}
    QFrame#Card {{
        background: #111C2C;
        border: 1px solid {COLORS["border_soft"]};
        border-radius: 12px;
    }}
    QFrame#CardBest {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
            stop:0 #1D2432, stop:0.5 #171F2C, stop:1 #222433);
        border: 1px solid {COLORS["gold"]};
        border-radius: 12px;
    }}
    QFrame#HeroCard {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
            stop:0 #172844, stop:0.55 #121F33, stop:1 #101A2A);
        border: 1px solid #2A4262;
        border-radius: 14px;
    }}
    QFrame#Row {{
        background: #101B2A;
        border: 1px solid #1C2C43;
        border-radius: 10px;
    }}
    QFrame#Row:hover {{
        background: #142238;
        border: 1px solid #2A4262;
    }}
    QFrame#Divider {{
        background: {COLORS["border_soft"]};
        max-height: 1px;
        min-height: 1px;
        border: none;
    }}
    QPushButton#Tab {{
        background: transparent;
        border: none;
        border-bottom: 2px solid transparent;
        color: {COLORS["muted"]};
        font-size: 12px;
        font-weight: 600;
        padding: 8px 12px 7px 12px;
    }}
    QPushButton#Tab:hover {{
        color: {COLORS["text"]};
    }}
    QPushButton#Tab:checked {{
        color: {COLORS["gold2"]};
        border-bottom: 2px solid {COLORS["gold"]};
    }}
    QPushButton#IconButton {{
        background: transparent;
        border: 1px solid transparent;
        border-radius: 8px;
        color: {COLORS["muted"]};
        font-size: 13px;
        font-weight: 700;
    }}
    QPushButton#IconButton:hover {{
        background: #1B2A40;
        border: 1px solid #2A405E;
        color: {COLORS["text"]};
    }}
    QPushButton#GoldButton {{
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #D9B86C, stop:1 #E8CF96);
        border: none;
        border-radius: 8px;
        color: #1B160A;
        font-size: 11px;
        font-weight: 700;
        padding: 8px 14px;
    }}
    QPushButton#GoldButton:hover {{
        background: #F0D79A;
    }}
    QPushButton#GhostButton {{
        background: #152236;
        border: 1px solid #2A405E;
        border-radius: 8px;
        color: {COLORS["text"]};
        font-size: 11px;
        padding: 7px 12px;
    }}
    QPushButton#GhostButton:hover {{
        background: #1C2E47;
        border-color: #3A567A;
    }}
    QPushButton#LinkButton {{
        background: transparent;
        border: none;
        color: {COLORS["muted"]};
        font-size: 10px;
        text-align: left;
        padding: 0;
    }}
    QPushButton#LinkButton:hover {{
        color: {COLORS["gold2"]};
    }}
    QScrollArea {{
        background: transparent;
        border: none;
    }}
    QScrollArea > QWidget > QWidget {{
        background: transparent;
    }}
    QScrollBar:vertical {{
        background: transparent;
        width: 6px;
        margin: 2px 0 2px 0;
    }}
    QScrollBar::handle:vertical {{
        background: #2B405D;
        min-height: 28px;
        border-radius: 3px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: #3A567A;
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0;
    }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: transparent;
    }}
    QToolTip {{
        background: #152236;
        color: {COLORS["text"]};
        border: 1px solid #345071;
        padding: 5px 7px;
        border-radius: 5px;
        font-size: 10px;
    }}
    QMenu {{
        background: #101B2A;
        border: 1px solid #2A405E;
        border-radius: 8px;
        padding: 5px;
    }}
    QMenu::item {{
        padding: 7px 24px 7px 12px;
        border-radius: 5px;
        color: {COLORS["text"]};
        font-size: 11px;
    }}
    QMenu::item:selected {{
        background: #1D2E47;
    }}
    QMenu::separator {{
        height: 1px;
        background: #263A55;
        margin: 4px 8px;
    }}
    QLabel#Toast {{
        background: #1B2A40;
        border: 1px solid #3A567A;
        border-radius: 8px;
        color: {COLORS["text"]};
        font-size: 11px;
        padding: 8px 12px;
    }}
    QLabel#Banner {{
        background: #2A2113;
        border: 1px solid #6B5428;
        border-radius: 8px;
        color: #E8CF96;
        font-size: 10px;
        padding: 7px 9px;
    }}
    QLabel#EmptyTitle {{
        font-size: 14px;
        font-weight: 700;
        color: {COLORS["text"]};
    }}
    """
