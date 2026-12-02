"""X-axis clustering for one horizontal augment-title strip."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..data.models import OCRLine

_PUNCT_RE = re.compile(r"[\s·•・:：,，.。!！?？/\\|()（）\[\]【】<>《》\"'“”‘’_\-—+=*#~`^%&;；]+")


def clean_ocr_text(text: str) -> str:
    return _PUNCT_RE.sub("", str(text or "")).strip()


def _bounds(line: OCRLine) -> tuple[float, float, float, float]:
    if not line.box:
        return (0.0, 0.0, 0.0, 0.0)
    xs = [point[0] for point in line.box]
    ys = [point[1] for point in line.box]
    return (min(xs), min(ys), max(xs), max(ys))


@dataclass(frozen=True)
class CardCluster:
    index: int
    text: str
    confidence: float
    x_min: float
    x_max: float
    y_min: float
    y_max: float
    x_center_ratio: float
    lines: tuple[OCRLine, ...] = field(default_factory=tuple)

    @property
    def center_x(self) -> float:
        return (self.x_min + self.x_max) / 2


def cluster_title_lines(
    lines: list[OCRLine],
    strip_width: float,
    *,
    gap_ratio: float = 0.025,
    min_text_chars: int = 2,
    max_cards: int = 4,
) -> list[CardCluster]:
    """Group OCR boxes into 2–4 card title clusters by X-axis proximity."""

    width = max(1.0, float(strip_width))
    gap_threshold = max(8.0, float(gap_ratio) * width)
    rows: list[tuple[OCRLine, str, tuple[float, float, float, float]]] = []
    for line in lines:
        text = clean_ocr_text(line.text)
        if len(text) < 1:
            continue
        box = _bounds(line)
        if box[2] <= box[0]:
            continue
        rows.append((line, text, box))
    rows.sort(key=lambda item: item[2][0])

    groups: list[list[tuple[OCRLine, str, tuple[float, float, float, float]]]] = []
    for row in rows:
        _line, _text, box = row
        if not groups:
            groups.append([row])
            continue
        current = groups[-1]
        cur_x_min = min(item[2][0] for item in current)
        cur_x_max = max(item[2][2] for item in current)
        overlap = min(cur_x_max, box[2]) - max(cur_x_min, box[0])
        gap = box[0] - cur_x_max
        if overlap > 0 or gap <= gap_threshold:
            current.append(row)
        else:
            groups.append([row])

    clusters: list[CardCluster] = []
    for group in groups:
        group.sort(key=lambda item: ((item[2][1] + item[2][3]) / 2, (item[2][0] + item[2][2]) / 2))
        text = "".join(item[1] for item in group)
        if len(text) < min_text_chars:
            continue
        x_min = min(item[2][0] for item in group)
        x_max = max(item[2][2] for item in group)
        y_min = min(item[2][1] for item in group)
        y_max = max(item[2][3] for item in group)
        conf = sum(item[0].confidence for item in group) / len(group)
        clusters.append(
            CardCluster(
                index=len(clusters),
                text=text,
                confidence=conf,
                x_min=x_min,
                x_max=x_max,
                y_min=y_min,
                y_max=y_max,
                x_center_ratio=max(0.0, min(1.0, ((x_min + x_max) / 2) / width)),
                lines=tuple(item[0] for item in group),
            )
        )

    if len(clusters) > max_cards:
        clusters = sorted(clusters, key=lambda item: (item.x_max - item.x_min) * item.confidence, reverse=True)[:max_cards]
        clusters.sort(key=lambda item: item.center_x)
        clusters = [
            CardCluster(
                index=index,
                text=item.text,
                confidence=item.confidence,
                x_min=item.x_min,
                x_max=item.x_max,
                y_min=item.y_min,
                y_max=item.y_max,
                x_center_ratio=item.x_center_ratio,
                lines=item.lines,
            )
            for index, item in enumerate(clusters)
        ]
    return clusters


def cluster_signature(clusters: list[CardCluster]) -> tuple[tuple[str, ...], int]:
    return (tuple(item.text for item in clusters), len(clusters))
