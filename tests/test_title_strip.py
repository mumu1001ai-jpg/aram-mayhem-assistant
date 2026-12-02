"""Tests for the horizontal title-strip OCR pipeline and 3/4-card clustering."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from src.data.models import OCRLine
from src.vision.capture import WindowRect
from src.vision.title_strip import cluster_title_lines


def test_safe_area_is_centered_on_ultrawide() -> None:
    rect = WindowRect(0, 0, 2560, 1080)
    left, top, right, bottom = rect.safe_crop_box((0.0, 0.0, 1.0, 1.0))
    assert (right - left, bottom - top) == (1920, 1080)
    assert left == 320


def _line(text: str, x: int, y: int, width: int = 120, height: int = 30) -> OCRLine:
    return OCRLine(
        text=text,
        confidence=0.9,
        box=((x, y), (x + width, y), (x + width, y + height), (x, y + height)),
    )


def _three_card_lines() -> list[OCRLine]:
    return [
        _line("命运之武汽", 30, 40),
        _line("尤里咔", 370, 40),
        _line("泰坦的坚绝", 720, 40),
    ]


def _four_card_lines() -> list[OCRLine]:
    return [
        _line("命运之", 20, 35),
        _line("武器", 20, 70),
        _line("尤里咔", 280, 40),
        _line("泰坦的坚绝", 530, 40),
        _line("歌利亚巨入", 790, 40),
    ]


def _closed_names(matcher, clusters):
    names = []
    for cluster in clusters:
        found = matcher.match_augment_closed(cluster.text, confidence=0.9, threshold=0.65)
        if found:
            names.append(found.augment.name)
    return names


def test_cluster_three_cards(matcher) -> None:
    clusters = cluster_title_lines(_three_card_lines(), 1000, gap_ratio=0.025)
    assert len(clusters) == 3
    assert _closed_names(matcher, clusters) == ["命运之武器", "尤里卡", "泰坦的坚决"]
    assert all(0.0 <= item.x_center_ratio <= 1.0 for item in clusters)


def test_cluster_four_cards_and_wrapped_title(matcher) -> None:
    clusters = cluster_title_lines(_four_card_lines(), 1000, gap_ratio=0.025)
    assert len(clusters) == 4
    assert clusters[0].text == "命运之武器"
    assert _closed_names(matcher, clusters) == [
        "命运之武器",
        "尤里卡",
        "泰坦的坚决",
        "歌利亚巨人",
    ]


def test_cluster_timing_is_fast(matcher) -> None:
    started = time.perf_counter()
    for _ in range(20):
        clusters = cluster_title_lines(_four_card_lines(), 1000, gap_ratio=0.025)
        _closed_names(matcher, clusters)
    assert time.perf_counter() - started < 0.25


def _font(size: int):
    for candidate in (
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
    ):
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    pytest.skip("No CJK font available for simulated cards")


def _make_cards(count: int, path: Path) -> None:
    width = 1600 if count == 4 else 1200
    image = Image.new("RGB", (width, 500), "#0A101A")
    draw = ImageDraw.Draw(image)
    names = [("命运之", "武器"), ("尤里咔",), ("泰坦的坚绝",), ("歌利亚巨入",)]
    spacing = 390 if count == 4 else 360
    left0 = 30 if count == 4 else 70
    title = _font(34)
    small = _font(18)
    for index, lines in enumerate(names[:count]):
        left = left0 + index * spacing
        draw.rounded_rectangle((left, 85, left + 320, 390), radius=18, fill="#151F2E", outline="#D9B86C", width=3)
        draw.text((left + 26, 110), "海克斯强化", font=small, fill="#D9B86C")
        for line_index, text in enumerate(lines):
            draw.text((left + 24, 175 + line_index * 44), text, font=title, fill="#F2F6FC")
        draw.text((left + 24, 300), "描述文字", font=small, fill="#8CA2BF")
    for x in range(0, width, 80):
        draw.ellipse((x, 20, x + 40, 55), fill="#6B88B0")
    image.save(path)


@pytest.mark.skipif(os.environ.get("RUN_OCR") != "1", reason="set RUN_OCR=1 to load RapidOCR models")
@pytest.mark.parametrize("count", [3, 4])
def test_real_ocr_three_and_four_cards(matcher, tmp_path: Path, count: int) -> None:
    pytest.importorskip("rapidocr_onnxruntime")
    pytest.importorskip("cv2")
    from src.vision.ocr_engine import RapidOCREngine

    path = tmp_path / f"cards-{count}.png"
    _make_cards(count, path)
    image = Image.open(path).convert("RGB")
    strip = image.crop((0, 150, image.width, 270))
    engine = RapidOCREngine(min_confidence=0.2)
    # Warm the model, then measure a full second frame.
    engine.recognize_strip(strip)
    started = time.perf_counter()
    lines, processed = engine.recognize_strip(strip)
    elapsed = time.perf_counter() - started
    clusters = cluster_title_lines(lines, strip.width, gap_ratio=0.025)
    names = _closed_names(matcher, clusters)
    assert len(clusters) == count, (clusters, names)
    assert names == ["命运之武器", "尤里卡", "泰坦的坚决", "歌利亚巨人"][:count]
    assert processed.width > strip.width
    assert elapsed < 1.0, elapsed
