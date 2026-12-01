"""Augment card detection and the background scanning worker."""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from dataclasses import dataclass

from PIL import Image

from ..core.event_bus import EventBus
from ..core.events import Topics
from ..core.settings import SettingsManager, VisionSettings
from ..data.matcher import StatsMatcher
from ..data.models import AugmentMatch, OCRLine
from .capture import CaptureError, GameWindow, ScreenCapture
from .ocr_engine import OCREngine, OCRError

log = logging.getLogger(__name__)


@dataclass
class DetectionResult:
    matches: tuple[AugmentMatch, ...] = ()
    image_size: tuple[int, int] = (0, 0)
    ocr_lines: int = 0
    elapsed: float = 0.0
    unchanged: bool = False
    image_hash: str = ""
    window_title: str = ""
    captured_at: float = 0.0


@dataclass(frozen=True)
class VisionStatus:
    active: bool
    message: str
    matched: int = 0
    lines: int = 0
    updated_at: float = 0.0


def _line_bounds(line: OCRLine) -> tuple[float, float, float, float]:
    if not line.box:
        return (0.0, 0.0, 0.0, 0.0)
    xs = [point[0] for point in line.box]
    ys = [point[1] for point in line.box]
    return (min(xs), min(ys), max(xs), max(ys))


class AugmentDetector:
    """One detection pass: capture -> OCR -> fuzzy name matching."""

    def __init__(
        self,
        capture: ScreenCapture,
        ocr: OCREngine,
        matcher: StatsMatcher,
        vision: VisionSettings,
    ) -> None:
        self.capture = capture
        self.ocr = ocr
        self.matcher = matcher
        self.vision = vision
        self._last_hash = ""
        self._last_result: DetectionResult | None = None

    @staticmethod
    def image_hash(image: Image.Image) -> str:
        small = image.convert("L").resize((64, 36), Image.Resampling.BILINEAR)
        return hashlib.md5(small.tobytes(), usedforsecurity=False).hexdigest()

    def detect_once(self, *, force: bool = False) -> DetectionResult:
        started = time.perf_counter()
        image, window = self.capture.grab_game(tuple(self.vision.region))
        digest = self.image_hash(image)
        if not force and digest == self._last_hash and self._last_result is not None:
            return DetectionResult(
                matches=self._last_result.matches,
                image_size=image.size,
                ocr_lines=self._last_result.ocr_lines,
                elapsed=time.perf_counter() - started,
                unchanged=True,
                image_hash=digest,
                window_title=window.title,
                captured_at=time.time(),
            )
        lines = self.ocr.recognize(image)
        matches = self._match_lines(lines, window)
        result = DetectionResult(
            matches=tuple(matches),
            image_size=image.size,
            ocr_lines=len(lines),
            elapsed=time.perf_counter() - started,
            unchanged=False,
            image_hash=digest,
            window_title=window.title,
            captured_at=time.time(),
        )
        self._last_hash = digest
        if matches:
            self._last_result = result
        return result

    def _match_lines(self, lines: list[OCRLine], window: GameWindow) -> list[AugmentMatch]:
        min_conf = self.vision.ocr_min_confidence
        threshold = self.vision.match_threshold
        candidates = [line for line in lines if line.confidence >= min_conf]
        best: dict[int, AugmentMatch] = {}
        for index, line in enumerate(candidates):
            text_options: list[tuple[str, float]] = [(line.text, line.confidence)]
            # Titles can be split across two OCR boxes.  Combine with nearby
            # lines only when the first line did not already resolve.
            if self.matcher.match_augment(line.text, confidence=line.confidence) is None:
                x1, y1, x2, y2 = _line_bounds(line)
                height = max(1.0, y2 - y1)
                for other in candidates[index + 1 :]:
                    if other is line:
                        continue
                    ox1, oy1, ox2, _oy2 = _line_bounds(other)
                    gap = oy1 - y2
                    overlap = min(x2, ox2) - max(x1, ox1)
                    if -height * 0.4 <= gap <= height * 0.75 and overlap > 0.25 * (x2 - x1):
                        text_options.append(
                            (f"{line.text}{other.text}", min(line.confidence, other.confidence))
                        )
                    if gap > height:
                        break
            for text, confidence in text_options:
                found = self.matcher.augment_matcher.match(text)
                if not found or found[2] < threshold:
                    continue
                augment = self.matcher.repo.get_augment(found[0])
                if not augment:
                    continue
                x1, y1, x2, y2 = _line_bounds(line)
                center_x = (x1 + x2) / 2
                center_y = (y1 + y2) / 2
                match = AugmentMatch(
                    augment=augment,
                    raw_text=text,
                    confidence=float(confidence),
                    match_score=float(found[2]),
                    center_x=center_x,
                    center_y=center_y,
                )
                current = best.get(augment.id)
                if current is None or (match.confidence * match.match_score) > (
                    current.confidence * current.match_score
                ):
                    best[augment.id] = match
                break
        matches = list(best.values())
        matches.sort(key=lambda item: (round(item.center_y / 200), item.center_x))
        return matches


class AugmentScanner(threading.Thread):
    """Background thread that scans only while a game is in progress."""

    def __init__(
        self,
        detector: AugmentDetector,
        bus: EventBus,
        settings: SettingsManager,
    ) -> None:
        super().__init__(name="augment-scanner", daemon=True)
        self.detector = detector
        self.bus = bus
        self.settings = settings
        self._stop_event = threading.Event()
        self._active_event = threading.Event()
        self._wake_event = threading.Event()
        self._active = False
        self._last_publish_at = 0.0
        self._last_message = ""

    @property
    def active(self) -> bool:
        return self._active_event.is_set()

    def start(self) -> None:
        if self.is_alive():
            return
        self._stop_event.clear()
        super().start()

    def stop(self) -> None:
        self._stop_event.set()
        self._active_event.clear()
        self._wake_event.set()
        if self.is_alive() and self is not threading.current_thread():
            self.join(timeout=3.0)

    def activate(self) -> None:
        if not self.settings.settings.vision.enabled:
            self._publish(False, "视觉识别已在设置中关闭")
            return
        self._active_event.set()
        self._wake_event.set()

    def deactivate(self) -> None:
        self._active_event.clear()
        self._publish(False, "对局结束，已停止识别")

    def trigger_scan(self) -> None:
        self._last_publish_at = 0.0
        self._wake_event.set()

    def _publish(self, active: bool, message: str, *, matched: int = 0, lines: int = 0) -> None:
        self._last_message = message
        self._active = active
        self.bus.publish(
            Topics.VISION_STATUS,
            VisionStatus(active=active, message=message, matched=matched, lines=lines, updated_at=time.time()),
        )

    def run(self) -> None:
        vision = self.settings.settings.vision
        while not self._stop_event.is_set():
            if not self._active_event.is_set():
                self._stop_event.wait(0.4)
                continue
            try:
                self._publish(True, "正在识别海克斯卡片…")
                result = self.detector.detect_once(force=self._wake_event.is_set())
                self._wake_event.clear()
                if result.unchanged:
                    self._stop_event.wait(0.2)
                    continue
                min_matches = max(1, int(vision.min_matches))
                if len(result.matches) >= min_matches:
                    count = len(result.matches)
                    names = " / ".join(match.augment.name for match in result.matches[:4])
                    self._publish(
                        True,
                        f"识别到 {count} 个海克斯：{names}",
                        matched=count,
                        lines=result.ocr_lines,
                    )
                    self.bus.publish(Topics.AUGMENTS_DETECTED, result)
                    self._last_publish_at = time.monotonic()
                    # Animations constantly change pixels; don't OCR every frame.
                    cooldown = max(0.0, float(vision.cooldown))
                    deadline = time.monotonic() + cooldown
                    while not self._stop_event.is_set() and not self._wake_event.is_set():
                        if not self._active_event.is_set() or time.monotonic() >= deadline:
                            break
                        self._stop_event.wait(0.2)
                else:
                    found = len(result.matches)
                    detail = (
                        f"匹配到 {found} 张，低于最低 {min_matches} 张；请调整识别区域"
                        if found
                        else f"未匹配到海克斯卡片（OCR {result.ocr_lines} 行），请调整识别区域"
                    )
                    self._publish(True, detail, matched=found, lines=result.ocr_lines)
            except CaptureError as exc:
                self._publish(True, str(exc))
                self._stop_event.wait(2.0)
            except OCRError as exc:
                log.warning("OCR error: %s", exc)
                self._publish(True, str(exc))
                self._stop_event.wait(3.0)
            except Exception:
                log.exception("Augment scanner failed")
                self._publish(True, "识别线程异常，请查看日志")
                self._stop_event.wait(3.0)
            self._wake_event.wait(max(0.5, float(vision.interval)))
            self._wake_event.clear()
