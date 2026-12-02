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
from .title_strip import CardCluster, cluster_title_lines

log = logging.getLogger(__name__)


@dataclass
class DetectionResult:
    matches: tuple[AugmentMatch, ...] = ()
    image_size: tuple[int, int] = (0, 0)
    ocr_lines: int = 0
    elapsed: float = 0.0
    unchanged: bool = False
    stable: bool = False
    card_count: int = 0
    ocr_texts: tuple[str, ...] = ()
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
        self._last_signature: tuple[tuple[int, ...], int] | None = None
        self._stable_count = 0
        self._last_clusters: list[CardCluster] = []

    @staticmethod
    def image_hash(image: Image.Image) -> str:
        small = image.convert("L").resize((64, 36), Image.Resampling.BILINEAR)
        return hashlib.md5(small.tobytes(), usedforsecurity=False).hexdigest()

    def detect_once(self, *, force: bool = False, require_stable: bool = False, debug: bool = False) -> DetectionResult:
        started = time.perf_counter()
        use_strip = (
            bool(getattr(self.vision, "augment_title_strip", None))
            and hasattr(self.ocr, "recognize_strip")
            and hasattr(self.capture, "grab_game_safe")
        )
        if use_strip:
            image, window = self.capture.grab_game_safe(tuple(self.vision.augment_title_strip))
        else:
            image, window = self.capture.grab_game(tuple(self.vision.region))
        digest = self.image_hash(image)
        if not force and digest == self._last_hash and self._last_result is not None:
            cached = self._last_result
            return DetectionResult(
                matches=cached.matches,
                image_size=image.size,
                ocr_lines=cached.ocr_lines,
                elapsed=time.perf_counter() - started,
                unchanged=True,
                stable=cached.stable,
                card_count=cached.card_count,
                ocr_texts=cached.ocr_texts,
                image_hash=digest,
                window_title=window.title,
                captured_at=time.time(),
            )

        if use_strip:
            lines, processed = self.ocr.recognize_strip(image)
            clusters = cluster_title_lines(
                lines,
                image.width,
                gap_ratio=float(getattr(self.vision, "card_merge_gap_ratio", 0.025)),
            )
            matches = self._match_clusters(clusters)
            self._last_clusters = clusters
            ocr_texts = tuple(item.text for item in clusters)
            image_size = image.size
            if debug or bool(getattr(self.vision, "debug_vision", False)):
                self._export_debug(image, processed, clusters, lines, matches)
        else:
            lines = self.ocr.recognize(image)
            matches = self._match_lines(lines, window)
            ocr_texts = tuple(line.text for line in lines)
            image_size = image.size
            self._last_clusters = []

        signature = (tuple(sorted(match.augment.id for match in matches)), len(matches))
        if signature == self._last_signature:
            self._stable_count += 1
        else:
            self._last_signature = signature
            self._stable_count = 1
        stable = self._stable_count >= 2

        result = DetectionResult(
            matches=tuple(matches),
            image_size=image_size,
            ocr_lines=len(lines),
            elapsed=time.perf_counter() - started,
            unchanged=False,
            stable=stable,
            card_count=len(matches),
            ocr_texts=ocr_texts,
            image_hash=digest,
            window_title=window.title,
            captured_at=time.time(),
        )
        self._last_hash = digest
        self._last_result = result
        return result

    def _match_clusters(self, clusters: list[CardCluster]) -> list[AugmentMatch]:
        threshold = float(getattr(self.vision, "ocr_closed_threshold", 0.65))
        matches: list[AugmentMatch] = []
        for cluster in clusters:
            found = self.matcher.match_augment_closed(
                cluster.text,
                confidence=cluster.confidence,
                threshold=threshold,
                center_x=cluster.center_x,
                center_y=(cluster.y_min + cluster.y_max) / 2,
            )
            if not found:
                continue
            matches.append(
                AugmentMatch(
                    augment=found.augment,
                    raw_text=cluster.text,
                    confidence=found.confidence,
                    match_score=found.match_score,
                    center_x=cluster.center_x,
                    center_y=found.center_y,
                    x_center_ratio=cluster.x_center_ratio,
                )
            )
        matches.sort(key=lambda item: item.x_center_ratio)
        return matches

    def _export_debug(
        self,
        strip: Image.Image,
        processed: Image.Image,
        clusters: list[CardCluster],
        lines: list[OCRLine],
        matches: list[AugmentMatch],
    ) -> None:
        try:
            from .debug_export import save_vision_debug

            fullscreen = None
            grab_fullscreen = getattr(self.capture, "grab_fullscreen", None)
            if callable(grab_fullscreen):
                try:
                    fullscreen = grab_fullscreen()
                except Exception:
                    fullscreen = None
            save_vision_debug(strip, processed, clusters, lines, matches, fullscreen=fullscreen)
        except Exception:
            log.debug("Could not export vision debug bundle", exc_info=True)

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
        self._last_published: tuple[int, ...] | None = None
        self._debug_once = False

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
        self._last_published = None
        self._active_event.set()
        self._wake_event.set()

    def deactivate(self) -> None:
        self._active_event.clear()
        self._last_published = None
        self._publish(False, "对局结束，已停止识别")

    def trigger_scan(self) -> None:
        self._last_publish_at = 0.0
        self._wake_event.set()

    def request_debug(self) -> None:
        self._debug_once = True
        self.trigger_scan()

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
                debug = self._debug_once
                self._debug_once = False
                result = self.detector.detect_once(
                    force=self._wake_event.is_set(),
                    require_stable=True,
                    debug=debug,
                )
                self._wake_event.clear()
                if result.unchanged:
                    self._stop_event.wait(0.2)
                    continue
                if result.matches and not result.stable:
                    self._publish(True, "识别到候选，等待下一帧确认…", matched=len(result.matches), lines=result.ocr_lines)
                    self._stop_event.wait(max(0.15, float(vision.interval)))
                    continue
                min_matches = max(1, int(vision.min_matches))
                signature = tuple(match.augment.id for match in result.matches)
                if len(result.matches) >= min_matches:
                    if signature == self._last_published:
                        self._stop_event.wait(max(0.15, float(vision.interval)))
                        continue
                    self._last_published = signature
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
                else:
                    found = len(result.matches)
                    if found == 0 and self._last_published != ():
                        self._last_published = ()
                        self.bus.publish(Topics.AUGMENTS_DETECTED, result)
                    detail = (
                        f"匹配到 {found} 张，低于最低 {min_matches} 张；请调整识别区域"
                        if found
                        else f"未匹配到海克斯卡片（OCR {result.ocr_lines} 行），等待卡片出现"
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
            self._wake_event.wait(max(0.15, float(vision.interval)))
            self._wake_event.clear()
