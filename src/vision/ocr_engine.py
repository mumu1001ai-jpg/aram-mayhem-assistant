"""Local OCR wrapper around RapidOCR (ONNX Runtime, CPU-only)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from typing import Protocol

import cv2
import numpy as np
from PIL import Image, ImageEnhance, ImageFilter

from ..data.models import OCRLine

log = logging.getLogger(__name__)


class OCRError(RuntimeError):
    pass


class OCREngine(Protocol):
    def recognize(self, image: Image.Image) -> list[OCRLine]: ...


def _preprocess(image: Image.Image) -> Image.Image:
    if image.mode != "RGB":
        image = image.convert("RGB")
    width, height = image.size
    if width <= 0 or height <= 0:
        raise OCRError("OCR 输入图像为空")
    # Upscale small captures; downscale absurdly large ones to keep OCR fast.
    if width < 1100:
        scale = min(2.0, 1100 / max(1, width))
        image = image.resize((round(width * scale), round(height * scale)), Image.Resampling.LANCZOS)
    elif width > 2600:
        scale = 2600 / width
        image = image.resize((2600, round(height * scale)), Image.Resampling.LANCZOS)
    image = ImageEnhance.Contrast(image).enhance(1.18)
    image = ImageEnhance.Sharpness(image).enhance(1.35)
    return image.filter(ImageFilter.MedianFilter(size=3))


def _segment_line_crops(segment: Image.Image) -> list[tuple[Image.Image, int, int]]:
    """Crop a card segment into one image per text line (for wrapped titles)."""

    gray = np.asarray(segment.convert("L"))
    if gray.size == 0:
        return []
    rows = (gray < 128).sum(axis=1)
    active = rows > max(1, gray.shape[1] // 100)
    runs: list[tuple[int, int]] = []
    start = None
    for y, flag in enumerate(active):
        if flag and start is None:
            start = y
        elif not flag and start is not None:
            runs.append((start, y))
            start = None
    if start is not None:
        runs.append((start, gray.shape[0]))
    merged: list[tuple[int, int]] = []
    for start, end in runs:
        if merged and start - merged[-1][1] <= 3:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    result: list[tuple[Image.Image, int, int]] = []
    for start, end in merged:
        if end - start < 6:
            continue
        top = max(0, start - 4)
        bottom = min(gray.shape[0], end + 5)
        result.append((segment.crop((0, top, segment.width, bottom)), top, bottom))
    return result


def split_title_segments(processed: Image.Image, *, min_gap: int = 24, min_width: int = 30) -> list[tuple[int, int]]:
    """Find card-sized horizontal ink runs in a prepared title strip.

    The detector occasionally merges a wide 3/4-card strip into a single line.
    Splitting at large blank columns before OCR keeps each card independent
    while still handling one or two wrapped title lines.
    """

    gray = np.asarray(processed.convert("L"))
    if gray.size == 0:
        return []
    height, width = gray.shape
    binary = (gray < 128).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(binary, connectivity=8)
    for index in range(1, count):
        x, _y, w, h, _area = stats[index]
        # Card border lines are tall and very thin; remove them so they do not
        # bridge the gap between two cards.
        if h >= height * 0.60 and w <= max(8, width // 300):
            binary[labels == index] = 0
    columns = binary.sum(axis=0)
    active = columns > max(1, height // 80)
    runs: list[tuple[int, int]] = []
    start = None
    for x, flag in enumerate(active):
        if flag and start is None:
            start = x
        elif not flag and start is not None:
            runs.append((start, x))
            start = None
    if start is not None:
        runs.append((start, width))
    merged: list[tuple[int, int]] = []
    for start, end in runs:
        if merged and start - merged[-1][1] < min_gap:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return [(start, end) for start, end in merged if end - start >= min_width]


def preprocess_title_strip(image: Image.Image) -> Image.Image:
    """Make a high-contrast white-background title strip for OCR.

    The strip intentionally contains gaps between cards.  A global Otsu pass
    would be dragged by bright combat effects in those gaps, so this uses an
    HSV neutral/bright mask plus local adaptive thresholding.  The result is
    upscaled 2x and padded with white, which keeps small CJK strokes legible.
    """

    if image.mode != "RGB":
        image = image.convert("RGB")
    rgb = np.asarray(image)
    if rgb.size == 0:
        raise OCRError("OCR 输入图像为空")
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    value = hsv[:, :, 2]
    saturation = hsv[:, :, 1]
    # White and pale-gold title text is bright and mostly neutral.  Deep blue
    # card backgrounds and saturated spell effects fall outside this mask.
    mask = ((value >= 145) & (saturation <= 210)).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    upscaled = cv2.resize(rgb, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
    mask = cv2.resize(mask, (upscaled.shape[1], upscaled.shape[0]), interpolation=cv2.INTER_NEAREST)
    gray = cv2.cvtColor(upscaled, cv2.COLOR_RGB2GRAY)
    # Per-pixel local threshold; no global Otsu.
    binary = cv2.adaptiveThreshold(
        gray,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY,
        31,
        -6,
    )
    binary = cv2.bitwise_and(binary, mask)
    binary = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, np.ones((2, 2), np.uint8))
    # White background, black glyphs, 16px white safety border.
    output = 255 - binary
    output = cv2.copyMakeBorder(output, 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=255)
    return Image.fromarray(output, mode="L").convert("RGB")


class RapidOCREngine:
    """Lazily-initialized RapidOCR engine.

    Model loading takes a couple of seconds on first use, so the scanner thread
    creates it off the UI thread.
    """

    def __init__(self, *, min_confidence: float = 0.0) -> None:
        self.min_confidence = max(0.0, min(1.0, float(min_confidence)))
        self._engine = None
        self._lock = threading.RLock()
        self._load_error: str | None = None

    @property
    def loaded(self) -> bool:
        return self._engine is not None

    @property
    def load_error(self) -> str | None:
        return self._load_error

    def _ensure_engine(self):
        if self._engine is not None:
            return self._engine
        with self._lock:
            if self._engine is not None:
                return self._engine
            try:
                from rapidocr_onnxruntime import RapidOCR
            except Exception as exc:
                self._load_error = f"无法导入 rapidocr_onnxruntime: {exc}"
                raise OCRError(self._load_error) from exc
            try:
                try:
                    self._engine = RapidOCR(use_cls=False)
                except TypeError:  # older RapidOCR builds
                    self._engine = RapidOCR()
            except Exception as exc:
                self._load_error = f"OCR 模型初始化失败: {exc}"
                raise OCRError(self._load_error) from exc
            log.info("RapidOCR engine loaded")
            return self._engine

    def warmup(self) -> None:
        self._ensure_engine()

    def recognize(self, image: Image.Image) -> list[OCRLine]:
        engine = self._ensure_engine()
        processed = _preprocess(image)
        rgb = np.asarray(processed)
        bgr = np.ascontiguousarray(rgb[:, :, ::-1])
        try:
            with self._lock:
                result, _elapse = engine(bgr)
        except Exception as exc:
            raise OCRError(f"OCR 识别失败: {exc}") from exc
        lines: list[OCRLine] = []
        for row in result or []:
            try:
                box, text, score = row[0], row[1], row[2]
                confidence = float(score)
                if confidence < self.min_confidence:
                    continue
                cleaned = str(text).strip()
                if not cleaned:
                    continue
                points = tuple((float(point[0]), float(point[1])) for point in box)
                lines.append(OCRLine(text=cleaned, confidence=confidence, box=points))
            except (TypeError, ValueError, IndexError):
                log.debug("Ignoring malformed OCR row: %r", row)
        lines.sort(key=lambda line: (round(line.center_y / 24), line.center_x))
        return lines

    def recognize_strip(self, image: Image.Image) -> tuple[list[OCRLine], Image.Image]:
        """Recognize one horizontal title strip and return OCR lines + debug image.

        Boxes are mapped back to the original strip coordinates.  The OCR pass
        runs on the prepared white-background image with direction classifier
        disabled for speed.
        """

        if image.mode != "RGB":
            image = image.convert("RGB")
        processed = preprocess_title_strip(image)
        engine = self._ensure_engine()
        segments = split_title_segments(processed)
        lines: list[OCRLine] = []
        if 2 <= len(segments) <= 4:
            # Recognition-only batch: one detection-free pass over one crop per
            # card/line.  This is both faster and avoids the detector merging a
            # 4-card strip into one giant text box.
            crops: list[np.ndarray] = []
            crop_meta: list[tuple[float, float, float, float]] = []
            for start, end in segments:
                segment = processed.crop((start, 0, end, processed.height))
                for line_image, y0, y1 in _segment_line_crops(segment):
                    crops.append(np.ascontiguousarray(np.asarray(line_image)[:, :, ::-1]))
                    # Coordinates are in processed space; map back below.
                    crop_meta.append((float(start), float(end), float(y0), float(y1)))
            texts, _elapse = ([], 0.0)
            recognizer = getattr(engine, "text_recognizer", None)
            if crops and recognizer is not None:
                with self._lock:
                    texts, _elapse = recognizer(crops)
            if len(texts) == len(crop_meta):
                for (text, score), (x_min, x_max, y_min, y_max) in zip(texts, crop_meta):
                    confidence = float(score)
                    cleaned = str(text).strip()
                    if confidence < self.min_confidence or not cleaned:
                        continue
                    points = (
                        ((x_min - 16.0) / 2.0, (y_min - 16.0) / 2.0),
                        ((x_max - 16.0) / 2.0, (y_min - 16.0) / 2.0),
                        ((x_max - 16.0) / 2.0, (y_max - 16.0) / 2.0),
                        ((x_min - 16.0) / 2.0, (y_max - 16.0) / 2.0),
                    )
                    lines.append(OCRLine(text=cleaned, confidence=confidence, box=points))
                lines.sort(key=lambda line: (line.center_x, line.center_y))
                return lines, processed

        bgr = np.ascontiguousarray(np.asarray(processed)[:, :, ::-1])
        try:
            with self._lock:
                result, _elapse = engine(bgr)
        except Exception as exc:
            raise OCRError(f"OCR 识别失败: {exc}") from exc
        for row in result or []:
            try:
                box, text, score = row[0], row[1], row[2]
                confidence = float(score)
                if confidence < self.min_confidence:
                    continue
                cleaned = str(text).strip()
                if not cleaned:
                    continue
                # preprocess_title_strip: 2x cubic upscale + 16px border.
                points = tuple(
                    ((float(point[0]) - 16.0) / 2.0, (float(point[1]) - 16.0) / 2.0)
                    for point in box
                )
                lines.append(OCRLine(text=cleaned, confidence=confidence, box=points))
            except (TypeError, ValueError, IndexError):
                log.debug("Ignoring malformed OCR strip row: %r", row)
        lines.sort(key=lambda line: (line.center_x, line.center_y))
        return lines, processed


class StaticOCREngine:
    """Test/demo engine that returns predefined lines."""

    def __init__(self, lines: Sequence[OCRLine] | None = None) -> None:
        self.lines = list(lines or [])

    def recognize(self, image: Image.Image) -> list[OCRLine]:
        return list(self.lines)
