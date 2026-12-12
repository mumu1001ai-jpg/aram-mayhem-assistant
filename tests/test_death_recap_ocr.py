"""Unit tests for the adaptive left-screen Death Recap OCR & color analyzer."""

from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw

from src.data.models import OCRLine
from src.vision.death_recap import (
    analyze_death_recap_image,
    classify_box_damage_color,
    enhance_death_recap_for_ocr,
    locate_death_recap_roi,
    parse_death_recap_lines,
)
from src.vision.ocr_engine import StaticOCREngine


def _box(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


def test_enhance_death_recap_preserves_blue_magic_damage_digits() -> None:
    """Blue magic-damage text must remain bright under max(R,G,B)+CLAHE instead of darkening in grayscale."""
    canvas = np.full((120, 320, 3), (18, 24, 34), dtype=np.uint8)
    # Draw pure blue magic-damage stroke (R=55, G=115, B=245) and orange physical stroke (R=238, G=120, B=45)
    canvas[30:55, 40:120] = (55, 115, 245)
    canvas[70:95, 40:120] = (238, 120, 45)

    enhanced_img, scale = enhance_death_recap_for_ocr(canvas, invert_binary=False)
    arr = np.asarray(enhanced_img.convert("L"))
    sy0, sy1 = int(30 * scale), int(55 * scale)
    sx0, sx1 = int(40 * scale), int(120 * scale)
    assert float(arr[sy0:sy1, sx0:sx1].mean()) >= 180.0


def test_locate_death_recap_roi_finds_left_dark_hud_panel_on_gray_screen() -> None:
    """Adaptive ROI finder isolates the dark HUD panel with colored bars inside a gray-screen crop."""
    # Desaturated gray-screen 3D viewport background (~135 gray)
    img = Image.new("RGB", (600, 720), (132, 134, 138))
    draw = ImageDraw.Draw(img)
    # Left-side Death Recap dark container at (28, 140) -> (340, 470)
    draw.rectangle([28, 140, 340, 470], fill=(18, 24, 34))
    # Magic blue segment + Physical orange segment + white text bars
    draw.rectangle([50, 180, 210, 200], fill=(70, 135, 245))
    draw.rectangle([212, 180, 280, 200], fill=(235, 120, 45))
    draw.rectangle([50, 240, 180, 256], fill=(235, 240, 248))

    rgb = np.asarray(img)
    x0, y0, x1, y1 = locate_death_recap_roi(rgb)
    assert x0 <= 35 and y0 <= 145
    assert x1 >= 330 and y1 >= 460
    # Must crop away the empty bottom/right gray viewport
    assert (x1 - x0) * (y1 - y0) < 600 * 720 * 0.72


def test_parse_death_recap_explicit_percentages() -> None:
    lines = [
        OCRLine(text="死亡回放", confidence=0.95, box=_box(20, 20, 120, 44)),
        OCRLine(text="魔法伤害 74%", confidence=0.92, box=_box(20, 60, 180, 84)),
        OCRLine(text="物理伤害 18%", confidence=0.90, box=_box(20, 92, 180, 116)),
        OCRLine(text="真实伤害 8%", confidence=0.88, box=_box(20, 124, 170, 148)),
        OCRLine(text="被控制 2.3秒", confidence=0.89, box=_box(20, 158, 160, 180)),
    ]
    prof = parse_death_recap_lines(lines, enemy_names=("墨菲特", "拉克丝"))
    assert prof.available is True
    assert prof.dominant_type == "magic"
    assert abs(prof.magic_share - 0.74) < 0.02
    assert abs(prof.physical_share - 0.18) < 0.02
    assert abs(prof.true_share - 0.08) < 0.02
    assert prof.cc_duration == 2.3


def test_parse_death_recap_colored_damage_numbers_excludes_white_total_header() -> None:
    """White Total-Damage header (2120) must NOT be miscounted as True Damage when rows sum to 2120."""
    roi = np.full((300, 360, 3), (18, 24, 36), dtype=np.uint8)
    # White total header box: 2120
    roi[20:48, 30:130] = (242, 245, 250)
    # Blue magic row 1: 1180
    roi[75:102, 40:135] = (65, 130, 245)
    # Blue magic row 2: 520
    roi[125:152, 40:120] = (80, 125, 240)
    # Orange physical row 3: 420
    roi[175:202, 40:120] = (238, 122, 48)

    assert classify_box_damage_color(roi, _box(40, 75, 135, 102)) == "magic"
    assert classify_box_damage_color(roi, _box(40, 175, 120, 202)) == "physical"
    assert classify_box_damage_color(roi, _box(30, 20, 130, 48)) == "true"

    lines = [
        OCRLine(text="受到伤害", confidence=0.94, box=_box(140, 22, 240, 46)),
        OCRLine(text="2,120", confidence=0.93, box=_box(30, 20, 130, 48)),
        OCRLine(text="墨菲特", confidence=0.92, box=_box(145, 76, 225, 100)),
        OCRLine(text="1180", confidence=0.91, box=_box(40, 75, 135, 102)),
        OCRLine(text="520", confidence=0.90, box=_box(40, 125, 120, 152)),
        OCRLine(text="420", confidence=0.91, box=_box(40, 175, 120, 202)),
    ]
    prof = parse_death_recap_lines(lines, roi_rgb=roi, ocr_scale=1.0, enemy_names=("墨菲特", "金克丝"))
    assert prof.available is True
    assert prof.dominant_type == "magic"
    # Magic = (1180 + 520) / 2120 = ~80.2%, Physical = 420 / 2120 = ~19.8%, True = 0%
    assert prof.magic_share >= 0.72
    assert prof.true_share <= 0.05
    assert prof.killer_champion_name == "墨菲特"


def test_non_death_recap_hud_chat_returns_unavailable() -> None:
    """Random left-screen chat or KDA lines must never false-trigger a Death Recap profile."""
    img = Image.new("RGB", (400, 400), (95, 105, 110))
    ocr = StaticOCREngine(
        [
            OCRLine(text="05:42 亚索: 集合打团", confidence=0.92, box=_box(10, 300, 220, 324)),
            OCRLine(text="Lv.11 4/2/7", confidence=0.90, box=_box(10, 340, 140, 362)),
        ]
    )
    prof = analyze_death_recap_image(img, ocr, enemy_names=("安妮", "墨菲特"))
    assert prof.available is False
