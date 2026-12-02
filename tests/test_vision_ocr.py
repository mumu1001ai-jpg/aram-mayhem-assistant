"""Vision/OCR tests with fake and real local OCR.

The real-OCR test is opt-in because loading the ONNX models is slow:

    $env:RUN_OCR=1; python -m pytest tests/test_vision_ocr.py -q
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from src.core.settings import VisionSettings
from src.data.models import OCRLine
from src.vision.capture import GameWindow, ScreenCapture, WindowRect
from src.vision.ocr_engine import StaticOCREngine
from src.vision.scanner import AugmentDetector


class FakeCapture:
    def __init__(self, image: Image.Image, window: GameWindow) -> None:
        self.image = image
        self.window = window
        self.calls = 0

    def grab_game(self, region):
        self.calls += 1
        return self.image, self.window


class FakeOCR:
    def __init__(self, lines: list[OCRLine]) -> None:
        self.lines = lines
        self.calls = 0

    def recognize(self, image):
        self.calls += 1
        return list(self.lines)


def _window() -> GameWindow:
    return GameWindow(
        hwnd=1,
        title="League of Legends (TM) Client",
        class_name="RiotWindowClass",
        rect=WindowRect(100, 50, 1600, 900),
    )


def _lines() -> list[OCRLine]:
    return [
        OCRLine("命运之", 0.92, ((200, 200), (280, 200), (280, 235), (200, 235))),
        OCRLine("武器", 0.92, ((200, 236), (280, 236), (280, 270), (200, 270))),
        OCRLine("尤里卡", 0.88, ((520, 205), (600, 205), (600, 240), (520, 240))),
        OCRLine("泰坦的坚决", 0.35, ((820, 205), (940, 205), (940, 240), (820, 240))),
    ]


def test_crop_box_is_normalized() -> None:
    rect = WindowRect(100, 50, 1600, 900)
    assert rect.crop_box((0.1, 0.2, 0.5, 0.4)) == (260, 230, 1060, 590)


def test_grab_game_converts_bbox_to_width_height(monkeypatch) -> None:
    window = _window()
    monkeypatch.setattr("src.vision.capture.find_game_window", lambda: window)
    capture = ScreenCapture()
    captured: list[tuple[int, int, int, int]] = []

    def fake_grab(rect):
        captured.append(rect)
        return Image.new("RGB", (rect[2], rect[3]), "black")

    monkeypatch.setattr(capture, "grab", fake_grab)
    capture.grab_game_safe((0.1, 0.2, 0.5, 0.4))
    # safe_crop_box returns (left, top, right, bottom); grab() needs
    # (left, top, width, height), not the right/bottom as dimensions.
    assert captured == [(260, 230, 800, 360)]


def test_detector_matches_split_title(matcher, tmp_path) -> None:
    image = Image.new("RGB", (800, 450), "#111827")
    capture = FakeCapture(image, _window())
    ocr = FakeOCR(_lines())
    vision = VisionSettings(region=(0.1, 0.1, 0.8, 0.7), ocr_min_confidence=0.45, match_threshold=0.72)
    detector = AugmentDetector(capture, ocr, matcher, vision)

    result = detector.detect_once()
    assert {match.augment.id for match in result.matches} == {3081, 1030}
    assert result.unchanged is False
    assert ocr.calls == 1

    cached = detector.detect_once()
    assert cached.unchanged is True
    assert {match.augment.id for match in cached.matches} == {3081, 1030}
    assert ocr.calls == 1

    forced = detector.detect_once(force=True)
    assert forced.unchanged is False
    assert ocr.calls == 2


def test_static_ocr_engine_returns_lines() -> None:
    engine = StaticOCREngine(_lines())
    assert len(engine.recognize(Image.new("RGB", (20, 20)))) == 4


@pytest.mark.skipif(os.environ.get("RUN_OCR") != "1", reason="set RUN_OCR=1 to load RapidOCR models")
def test_rapidocr_reads_simulated_cards(matcher) -> None:
    pytest.importorskip("rapidocr_onnxruntime")
    from src.vision.ocr_engine import RapidOCREngine

    image = make_simulated_cards()
    image_path = Path(__file__).parent / "fixtures" / "simulated_cards.png"
    image_path.parent.mkdir(parents=True, exist_ok=True)
    image.save(image_path)
    engine = RapidOCREngine(min_confidence=0.2)
    lines = engine.recognize(image)
    assert lines, "OCR returned no text"
    matches = matcher.match_augment_lines(lines, min_confidence=0.2, threshold=0.68)
    found = {match.augment.name for match in matches}
    assert len(found & {"命运之武器", "尤里卡", "泰坦的坚决"}) >= 2, (found, [line.text for line in lines])


def make_simulated_cards() -> Image.Image:
    """Draw a simplified three-card augment screen for OCR smoke testing."""

    image = Image.new("RGB", (1200, 500), "#0A101A")
    draw = ImageDraw.Draw(image)
    font_path = None
    for candidate in (
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
    ):
        if Path(candidate).exists():
            font_path = candidate
            break
    if font_path is None:
        pytest.skip("No CJK font available for simulated cards")
    title_font = ImageFont.truetype(font_path, 34)
    small_font = ImageFont.truetype(font_path, 18)
    cards = [
        ("命运之武器", "黄金", "#D9B86C"),
        ("尤里卡", "棱彩", "#B18CFF"),
        ("泰坦的坚决", "棱彩", "#B18CFF"),
    ]
    for index, (name, rarity, color) in enumerate(cards):
        left = 70 + index * 360
        top = 100
        draw.rounded_rectangle((left, top, left + 300, top + 280), radius=18, fill="#151F2E", outline=color, width=3)
        draw.rounded_rectangle((left + 18, top + 18, left + 90, top + 46), radius=6, fill=color)
        draw.text((left + 30, top + 20), rarity, font=small_font, fill="#0B111C")
        draw.text((left + 24, top + 80), name, font=title_font, fill="#F2F6FC")
        draw.text((left + 24, top + 150), "海克斯强化", font=small_font, fill="#8CA2BF")
        draw.text((left + 24, top + 190), "点击选择", font=small_font, fill="#6F87A6")
    return image
