"""Read-only ``TAB`` scoreboard augment icon scanner (OpenCV template matching).

Reads pixel content strictly from the visible League of Legends window while
the player themselves holds ``TAB`` (zero memory reads, zero injection, zero
simulated keypresses).  Matches circular/hex icon slots against official LCU
augment icons downloaded from ``cherry-augments.json``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image

from ..data.models import AugmentSnapshot
from .augment_icons import AugmentIconCache
from .capture import ScreenCapture

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScoreboardRowMatch:
    side: str  # ally | enemy
    row_index: int  # 0..4 top to bottom
    augments: tuple[AugmentSnapshot, ...] = ()
    scores: tuple[float, ...] = ()


@dataclass(frozen=True)
class ScoreboardScanResult:
    ok: bool
    panel_found: bool = False
    detected_slots: int = 0
    matched_count: int = 0
    icon_count: int = 0
    rows: tuple[ScoreboardRowMatch, ...] = ()
    note: str = ""
    error: str = ""


def _classify_ring_rarity(patch_rgb: np.ndarray) -> str:
    """Infer silver / gold / prismatic tier from the outer ring around an icon."""

    h, w = patch_rgb.shape[:2]
    if h < 16 or w < 16:
        return "gold"
    yy, xx = np.ogrid[:h, :w]
    cy, cx = (h - 1) / 2.0, (w - 1) / 2.0
    norm_r = np.sqrt(((xx - cx) / max(1.0, w / 2.0)) ** 2 + ((yy - cy) / max(1.0, h / 2.0)) ** 2)
    ring = (norm_r >= 0.72) & (norm_r <= 0.98)
    pixels = patch_rgb[ring]
    if pixels.shape[0] < 8:
        return "gold"
    hsv = cv2.cvtColor(pixels.reshape(-1, 1, 3), cv2.COLOR_RGB2HSV).reshape(-1, 3)
    sat = hsv[:, 1]
    hue = hsv[:, 0]
    sat_ratio = float((sat >= 85).mean())
    if sat_ratio < 0.20:
        return "silver"
    purple_cyan = float((((hue >= 80) & (hue <= 165)) & (sat >= 70)).mean())
    if purple_cyan >= 0.16:
        return "prismatic"
    return "gold"


def _safe_16_9_bounds(w: int, h: int) -> tuple[int, int]:
    safe_w = min(w, round(h * 16 / 9))
    safe_left = (w - safe_w) // 2
    return safe_left, safe_w


def locate_scoreboard_panel(rgb: np.ndarray) -> tuple[int, int, int, int] | None:
    """Locate the centered dark translucent ``TAB`` scoreboard panel inside a game frame.

    Uses a 2-stage detector so both bright Howling Abyss snow and dark death
    greyscale screens work reliably:
      1. Margin-clipped adaptive HSV dark-panel connected components (two passes
         for opaque vs translucent snow-tinted backdrops).
      2. Centered 16:9 standard TAB scoreboard ROI verified by dark interior and
         balanced left/right icon-slot presence.
    """

    h, w = rgb.shape[:2]
    if h < 300 or w < 480:
        return None

    # Clip 5% outer margins so dark map borders / HUD bars cannot merge into the scoreboard box.
    mx = max(8, int(w * 0.05))
    my = max(8, int(h * 0.06))
    inner = rgb[my : h - my, mx : w - mx]
    ih, iw = inner.shape[:2]
    hsv = cv2.cvtColor(inner, cv2.COLOR_RGB2HSV)
    val = hsv[:, :, 2]
    sat = hsv[:, :, 1]

    kx = max(15, iw // 44)
    ky = max(11, ih // 44)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (kx, ky))
    cx = iw / 2.0

    for max_v, max_s in ((86, 145), (112, 175)):
        dark = ((val <= max_v) & (sat <= max_s)).astype(np.uint8) * 255
        closed = cv2.morphologyEx(dark, cv2.MORPH_CLOSE, kernel)
        num_labels, _labels, stats, _ = cv2.connectedComponentsWithStats(closed, connectivity=8)
        best_box: tuple[int, int, int, int] | None = None
        best_score = 0.0
        for idx in range(1, num_labels):
            bx, by, bw, bh, area = (int(stats[idx, k]) for k in range(5))
            if bw < iw * 0.42 or bw > iw * 0.98:
                continue
            if bh < ih * 0.26 or bh > ih * 0.90:
                continue
            box_cx = bx + bw / 2.0
            if abs(box_cx - cx) > iw * 0.14:
                continue
            fill_ratio = area / max(1.0, float(bw * bh))
            if fill_ratio < 0.42:
                continue
            score = float(bw * bh) * fill_ratio
            if score > best_score:
                best_score = score
                best_box = (mx + bx, my + by, mx + bx + bw, my + by + bh)
        if best_box is not None:
            return best_box

    # Stage 2 fallback: check standard centered 16:9 LoL TAB scoreboard region for structural slots.
    safe_left, safe_w = _safe_16_9_bounds(w, h)
    fx0 = safe_left + int(safe_w * 0.14)
    fx1 = safe_left + int(safe_w * 0.86)
    fy0 = int(h * 0.17)
    fy1 = int(h * 0.79)
    cand = rgb[fy0:fy1, fx0:fx1]
    if cand.size == 0:
        return None
    cand_hsv = cv2.cvtColor(cand, cv2.COLOR_RGB2HSV)
    # Require a genuinely dark translucent backdrop (rejects bright open-map frames).
    if float(np.median(cand_hsv[:, :, 2])) > 108.0:
        return None
    ch = cand.shape[0]
    body = cand[int(ch * 0.11) : int(ch * 0.92), :]
    bh, bw = body.shape[:2]
    row_h = max(1, bh // 5)
    left_slots = 0
    right_slots = 0
    for row_idx in range(5):
        ry0 = row_idx * row_h
        ry1 = bh if row_idx == 4 else (row_idx + 1) * row_h
        left_slots += len(_extract_row_slot_boxes(body[ry0:ry1, : bw // 2]))
        right_slots += len(_extract_row_slot_boxes(body[ry0:ry1, bw // 2 :]))
    if left_slots >= 3 and right_slots >= 3:
        return (fx0, fy0, fx1, fy1)
    return None


def _extract_row_slot_boxes(row_rgb: np.ndarray) -> list[tuple[int, int, int, int]]:
    """Find candidate square/circular icon slots inside one scoreboard player row."""

    rh, rw = row_rgb.shape[:2]
    if rh < 24 or rw < 80:
        return []
    gray = cv2.cvtColor(row_rgb, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(gray, 45, 130)
    dil = cv2.dilate(edges, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)), iterations=1)
    contours, _ = cv2.findContours(dil, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)

    min_sz = max(16, int(rh * 0.28))
    max_sz = max(min_sz + 4, int(rh * 0.96))
    candidates: list[tuple[int, int, int, int, float]] = []
    for cnt in contours:
        x, y, bw, bh = cv2.boundingRect(cnt)
        if bw < min_sz or bh < min_sz or bw > max_sz or bh > max_sz:
            continue
        aspect = bw / max(1.0, float(bh))
        if not (0.76 <= aspect <= 1.32):
            continue
        # Filter flat empty boxes with almost zero visual detail.
        patch_std = float(gray[y : y + bh, x : x + bw].std())
        if patch_std < 18.0:
            continue
        candidates.append((x, y, x + bw, y + bh, float(bw * bh)))

    # NMS deduplication (keep tighter inner square when nested)
    candidates.sort(key=lambda item: item[4], reverse=True)
    kept: list[tuple[int, int, int, int]] = []
    for x0, y0, x1, y1, _area in candidates:
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        overlap = False
        for kx0, ky0, kx1, ky1 in kept:
            ix0, iy0 = max(x0, kx0), max(y0, ky0)
            ix1, iy1 = min(x1, kx1), min(y1, ky1)
            inter = max(0, ix1 - ix0) * max(0, iy1 - iy0)
            min_area = max(1, min((x1 - x0) * (y1 - y0), (kx1 - kx0) * (ky1 - ky0)))
            if inter / min_area >= 0.45 or (kx0 <= cx <= kx1 and ky0 <= cy <= ky1):
                overlap = True
                break
        if not overlap:
            kept.append((x0, y0, x1, y1))

    kept.sort(key=lambda box: (box[0], box[1]))
    return kept


def scan_scoreboard_image(
    image: Image.Image,
    icon_cache: AugmentIconCache,
    *,
    min_score: float = 0.72,
    min_margin: float = 0.045,
) -> ScoreboardScanResult:
    """Analyze a captured game frame for visible ``TAB`` scoreboard augment icons."""

    icon_count = icon_cache.count()
    if icon_count <= 0:
        return ScoreboardScanResult(
            ok=False,
            icon_count=0,
            error="海克斯图标库尚未同步，请连接客户端后点「扫记分板」或同步图标。",
        )

    rgb = np.asarray(image.convert("RGB"))
    panel_box = locate_scoreboard_panel(rgb)
    if panel_box is None:
        return ScoreboardScanResult(
            ok=False,
            panel_found=False,
            icon_count=icon_count,
            error="未识别到记分板：请先切回游戏并按住 TAB 键（约 0.3 秒）打开记分板，插件会自动抓取。",
        )

    px0, py0, px1, py1 = panel_box
    panel = rgb[py0:py1, px0:px1]
    ph, _pw = panel.shape[:2]
    # Trim scoreboard header (~11%) and footer (~8%).
    body_y0 = int(ph * 0.11)
    body_y1 = int(ph * 0.92)
    body = panel[body_y0:body_y1, :]
    bh, bw = body.shape[:2]
    mid_x = bw // 2
    row_h = max(1, bh // 5)

    rows_out: list[ScoreboardRowMatch] = []
    detected_slots = 0
    matched_count = 0

    for side, col_rgb in (("ally", body[:, :mid_x]), ("enemy", body[:, mid_x:])):
        for row_idx in range(5):
            ry0 = row_idx * row_h
            ry1 = bh if row_idx == 4 else (row_idx + 1) * row_h
            row_crop = col_rgb[ry0:ry1, :]
            boxes = _extract_row_slot_boxes(row_crop)
            detected_slots += len(boxes)

            row_augs: list[AugmentSnapshot] = []
            row_scores: list[float] = []
            seen_ids: set[int] = set()
            for x0, y0, x1, y1 in boxes:
                patch = row_crop[y0:y1, x0:x1]
                match, _raw = icon_cache.match_patch(
                    patch,
                    min_score=min_score,
                    min_margin=min_margin,
                )
                if match is None or match.id in seen_ids:
                    continue
                seen_ids.add(match.id)
                rarity = match.rarity or _classify_ring_rarity(patch)
                row_augs.append(
                    AugmentSnapshot(
                        id=match.id,
                        name=match.name,
                        raw_name=match.name,
                        rarity=rarity,
                    )
                )
                row_scores.append(match.score)
                if len(row_augs) >= 6:
                    break

            matched_count += len(row_augs)
            rows_out.append(
                ScoreboardRowMatch(
                    side=side,
                    row_index=row_idx,
                    augments=tuple(row_augs),
                    scores=tuple(row_scores),
                )
            )

    if matched_count == 0:
        return ScoreboardScanResult(
            ok=False,
            panel_found=True,
            detected_slots=detected_slots,
            matched_count=0,
            icon_count=icon_count,
            rows=tuple(rows_out),
            error=f"已检测到记分板（{detected_slots} 个图标槽），但未匹配到高置信海克斯；请确认分辨率/缩放或改用手动录入。",
        )

    return ScoreboardScanResult(
        ok=True,
        panel_found=True,
        detected_slots=detected_slots,
        matched_count=matched_count,
        icon_count=icon_count,
        rows=tuple(rows_out),
        note=f"记分板识别完成：在 {detected_slots} 个图标槽中匹配到 {matched_count} 个海克斯。",
    )


def capture_and_scan_scoreboard(
    capture: ScreenCapture,
    icon_cache: AugmentIconCache,
    *,
    min_score: float = 0.72,
    min_margin: float = 0.045,
) -> ScoreboardScanResult:
    """Grab the live game window and scan the visible ``TAB`` scoreboard."""

    image, _window = capture.grab_game((0.0, 0.0, 1.0, 1.0))
    return scan_scoreboard_image(
        image,
        icon_cache,
        min_score=min_score,
        min_margin=min_margin,
    )
