"""Local OCR wrapper around RapidOCR (ONNX Runtime, CPU-only)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from typing import Protocol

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


class StaticOCREngine:
    """Test/demo engine that returns predefined lines."""

    def __init__(self, lines: Sequence[OCRLine] | None = None) -> None:
        self.lines = list(lines or [])

    def recognize(self, image: Image.Image) -> list[OCRLine]:
        return list(self.lines)
