"""Debug export writes the annotated strip and OCR log."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from src.data.models import Augment, AugmentMatch, OCRLine
from src.vision.debug_export import save_vision_debug
from src.vision.title_strip import CardCluster


def test_debug_export(tmp_path: Path) -> None:
    strip = Image.new("RGB", (300, 60), "white")
    processed = Image.new("RGB", (632, 152), "white")  # 2x + 16px border
    line = OCRLine("尤里咔", 0.8, ((10, 10), (110, 10), (110, 40), (10, 40)))
    cluster = CardCluster(
        index=0,
        text="尤里咔",
        confidence=0.8,
        x_min=10,
        x_max=110,
        y_min=10,
        y_max=40,
        x_center_ratio=0.2,
        lines=(line,),
    )
    augment = Augment(id=1030, name="尤里卡", rarity="prismatic")
    match = AugmentMatch(
        augment=augment,
        raw_text="尤里咔",
        confidence=0.8,
        match_score=0.9,
        x_center_ratio=0.2,
    )
    out = save_vision_debug(strip, processed, [cluster], [line], [match], output_dir=tmp_path)
    assert (out / "annotated_strip.png").exists()
    assert (out / "title_strip_raw.png").exists()
    assert (out / "title_strip_processed.png").exists()
    log = (out / "ocr_log.txt").read_text(encoding="utf-8")
    assert "cards=1" in log
    assert "尤里卡" in log
