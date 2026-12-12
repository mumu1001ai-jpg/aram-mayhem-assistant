"""Adaptive left-screen Death Recap (死亡回放) damage breakdown OCR analyzer.

In League of Legends, the post-death damage summary appears on the left side of
the game window and encodes Physical (orange/red), Magic (blue/purple), and
True (white) damage via colored numbers, percentage labels, and a ring/bar
chart.  Because HUD scale, aspect ratio, and collapsed/expanded state vary
across setups, this module performs:

1. Adaptive ROI localization inside the broad left-screen search zone;
2. Multi-channel ``max(R, G, B)`` + CLAHE contrast enhancement (preserving blue
   magic-damage digits that standard RGB->Gray crushes) with a white-background
   adaptive-threshold fallback pass;
3. Three-cue damage share extraction combining explicit OCR percentages/labels,
   HSV-classified colored damage numbers (filtering out white Total-Damage
   headers), and UI chart color ratios.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable

import cv2
import numpy as np
from PIL import Image

from ..data.models import DeathDamageProfile, OCRLine
from .capture import ScreenCapture
from .ocr_engine import OCREngine

log = logging.getLogger(__name__)

# Broad left-screen search region (x, y, width, height in normalized client coords).
# Covers top-left through lower-mid-left across 16:9 and 21:9 setups while
# avoiding the bottom HUD bar / chat input line.
DEFAULT_LEFT_RECAP_REGION: tuple[float, float, float, float] = (0.00, 0.05, 0.45, 0.72)

_RECAP_ANCHOR_WORDS: tuple[str, ...] = (
    "死亡回放",
    "受到伤害",
    "总伤害",
    "物理伤害",
    "魔法伤害",
    "法术伤害",
    "真实伤害",
    "战斗时长",
    "战斗时间",
    "被控制",
    "控制时间",
    "击杀者",
    "伤害占比",
    "deathrecap",
)

_PHYS_KEYWORDS: tuple[str, ...] = ("物理伤害", "物理", "物伤")
_MAGIC_KEYWORDS: tuple[str, ...] = ("魔法伤害", "法术伤害", "魔法", "法术", "法伤", "魔伤")
_TRUE_KEYWORDS: tuple[str, ...] = ("真实伤害", "真实", "真伤")

_PCT_TOKEN_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*[%％]")
_LABELED_PCT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("physical", re.compile(r"(?:物理伤害|物理|物伤)[^\d%％]{0,6}(\d{1,3}(?:\.\d+)?)\s*[%％]")),
    ("physical", re.compile(r"(\d{1,3}(?:\.\d+)?)\s*[%％][^\d]{0,4}(?:物理伤害|物理|物伤)")),
    ("magic", re.compile(r"(?:魔法伤害|法术伤害|魔法|法术|法伤|魔伤)[^\d%％]{0,6}(\d{1,3}(?:\.\d+)?)\s*[%％]")),
    ("magic", re.compile(r"(\d{1,3}(?:\.\d+)?)\s*[%％][^\d]{0,4}(?:魔法伤害|法术伤害|魔法|法术|法伤|魔伤)")),
    ("true", re.compile(r"(?:真实伤害|真实|真伤)[^\d%％]{0,6}(\d{1,3}(?:\.\d+)?)\s*[%％]")),
    ("true", re.compile(r"(\d{1,3}(?:\.\d+)?)\s*[%％][^\d]{0,4}(?:真实伤害|真实|真伤)")),
)
_LABELED_NUM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("physical", re.compile(r"(?:物理伤害|物理|物伤)[:：\s]*(\d[\d,，]{1,5})(?!\s*[%％])")),
    ("magic", re.compile(r"(?:魔法伤害|法术伤害|魔法|法术|法伤|魔伤)[:：\s]*(\d[\d,，]{1,5})(?!\s*[%％])")),
    ("true", re.compile(r"(?:真实伤害|真实|真伤)[:：\s]*(\d[\d,，]{1,5})(?!\s*[%％])")),
)
_CC_DURATION_RE = re.compile(r"(?:控制|定身|眩晕|禁锢)[^\d]{0,6}(\d{1,2}(?:\.\d+)?)\s*(?:秒|s|S)")
_TIME_OR_KDA_RE = re.compile(r"\d+\s*[:/]\s*\d+")
_LEVEL_OR_SEC_RE = re.compile(r"(?:lv\.?\s*\d+|\d+\s*(?:级|秒|s|g|G|%)|[+-]\d+)", re.IGNORECASE)
_INT_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9:/._-])(\d{1,2}[,，]\d{3}|\d{2,5})(?![A-Za-z0-9:/%％._-])")


def _damage_type_from_text(text: str) -> str | None:
    cleaned = text.strip()
    if any(k in cleaned for k in _PHYS_KEYWORDS):
        return "physical"
    if any(k in cleaned for k in _MAGIC_KEYWORDS):
        return "magic"
    if any(k in cleaned for k in _TRUE_KEYWORDS):
        return "true"
    return None


def _dominant_summary(phys: float, magic: float, true_s: float) -> tuple[str, str]:
    p_pct = round(phys * 100)
    m_pct = round(magic * 100)
    t_pct = max(0, 100 - p_pct - m_pct) if true_s >= 0.03 else 0
    if t_pct == 0:
        m_pct = max(0, 100 - p_pct)

    if true_s >= 0.34 and true_s >= max(phys, magic) - 0.08:
        return "true", f"真实伤害突出（真伤 {t_pct}% / 物理 {p_pct}% / 魔法 {m_pct}%）"
    if phys >= 0.58 and phys - magic >= 0.14:
        extra = f" / 真伤 {t_pct}%" if t_pct >= 8 else ""
        return "physical", f"物理伤害最高（物理 {p_pct}% / 魔法 {m_pct}%{extra}）"
    if magic >= 0.58 and magic - phys >= 0.14:
        extra = f" / 真伤 {t_pct}%" if t_pct >= 8 else ""
        return "magic", f"魔法伤害最高（魔法 {m_pct}% / 物理 {p_pct}%{extra}）"
    extra = f" / 真伤 {t_pct}%" if t_pct >= 8 else ""
    return "mixed", f"物法混合伤害（物理 {p_pct}% / 魔法 {m_pct}%{extra}）"


def locate_death_recap_roi(rgb: np.ndarray) -> tuple[int, int, int, int]:
    """Adaptively locate the Death Recap panel bounding box inside a left-screen RGB crop."""

    h, w = rgb.shape[:2]
    if h < 80 or w < 80:
        return (0, 0, w, h)

    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    hue = hsv[:, :, 0]
    sat = hsv[:, :, 1]
    val = hsv[:, :, 2]

    # UI damage hues: warm orange/red (Physical) + cool blue/purple (Magic)
    phys_ui = (((hue <= 26) | (hue >= 164)) & (sat >= 75) & (val >= 120)).astype(np.uint8)
    magic_ui = ((hue >= 90) & (hue <= 156) & (sat >= 75) & (val >= 110)).astype(np.uint8)
    color_ui = phys_ui | magic_ui

    # Candidate dark HUD containers (close bright text/bar holes inside dark backgrounds first)
    dark_px = (val <= 88).astype(np.uint8) * 255
    close_k = cv2.getStructuringElement(cv2.MORPH_RECT, (max(18, w // 14), max(18, h // 16)))
    dark_containers = cv2.morphologyEx(dark_px, cv2.MORPH_CLOSE, close_k)

    num_labels, _labels, stats, _ = cv2.connectedComponentsWithStats(dark_containers, connectivity=8)
    best_box: tuple[int, int, int, int] | None = None
    best_score = 0.0
    total_area = float(w * h)

    for idx in range(1, num_labels):
        bx, by, bw, bh, area = (int(stats[idx, k]) for k in range(5))
        box_area = float(bw * bh)
        if box_area < total_area * 0.03 or box_area > total_area * 0.90:
            continue
        if bw < w * 0.18 or bh < h * 0.08:
            continue
        color_hits = int(color_ui[by : by + bh, bx : bx + bw].sum())
        if color_hits < 20:
            continue
        score = float(area) + color_hits * 4.0
        if score > best_score:
            best_score = score
            best_box = (bx, by, bw, bh)

    if best_box is None:
        return (0, 0, w, h)

    bx, by, bw, bh = best_box
    pad_x = max(12, int(w * 0.025))
    pad_y = max(12, int(h * 0.025))
    x0 = max(0, bx - pad_x)
    y0 = max(0, by - pad_y)
    x1 = min(w, bx + bw + pad_x)
    y1 = min(h, by + bh + pad_y)
    return (x0, y0, x1, y1)


def enhance_death_recap_for_ocr(
    rgb: np.ndarray,
    *,
    invert_binary: bool = False,
) -> tuple[Image.Image, float]:
    """Enhance colored digits & CJK labels on dark HUD panels for RapidOCR.

    Uses ``max(R, G, B)`` so pure blue/purple magic-damage numbers retain high
    luminance alongside orange physical and white true-damage numbers.
    Returns ``(prepared_pil_image, scale_factor)``.
    """

    _h, w = rgb.shape[:2]
    scale = 1.0
    work = rgb
    if w < 960:
        scale = min(2.4, 960.0 / max(1, w))
        work = cv2.resize(rgb, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    elif w > 2000:
        scale = 2000.0 / w
        work = cv2.resize(rgb, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)

    max_ch = np.max(work, axis=2)
    clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8))
    enhanced = clahe.apply(max_ch)

    if invert_binary:
        binary = cv2.adaptiveThreshold(
            enhanced,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            31,
            -7,
        )
        # Keep only bright glyphs against dark panel background
        bright_mask = (enhanced >= 118).astype(np.uint8) * 255
        binary = cv2.bitwise_and(binary, bright_mask)
        out = 255 - binary
        return Image.fromarray(out, mode="L").convert("RGB"), scale

    # Sharpen slightly while keeping smooth anti-aliased strokes for DBNet + CRNN
    blurred = cv2.GaussianBlur(enhanced, (0, 0), 1.0)
    sharpened = cv2.addWeighted(enhanced, 1.35, blurred, -0.35, 0)
    return Image.fromarray(sharpened, mode="L").convert("RGB"), scale


def classify_box_damage_color(
    rgb: np.ndarray,
    box: tuple[tuple[float, float], ...],
    *,
    scale: float = 1.0,
) -> str:
    """Classify foreground glyph color inside an OCR bounding box into damage type."""

    if not box or rgb.size == 0:
        return "unknown"
    h, w = rgb.shape[:2]
    xs = [pt[0] / max(0.01, scale) for pt in box]
    ys = [pt[1] / max(0.01, scale) for pt in box]
    x0 = max(0, int(min(xs)))
    y0 = max(0, int(min(ys)))
    x1 = min(w, round(max(xs)) + 1)
    y1 = min(h, round(max(ys)) + 1)
    if x1 - x0 < 3 or y1 - y0 < 3:
        return "unknown"

    patch = rgb[y0:y1, x0:x1]
    max_c = np.max(patch, axis=2)
    thresh = max(115.0, float(np.percentile(max_c, 68)))
    fg = patch[max_c >= thresh]
    if fg.shape[0] < 4:
        return "unknown"

    med_r = float(np.median(fg[:, 0]))
    med_g = float(np.median(fg[:, 1]))
    med_b = float(np.median(fg[:, 2]))

    # Convert median RGB to single-pixel HSV for hue inspection
    px_hsv = cv2.cvtColor(
        np.uint8([[[round(med_r), round(med_g), round(med_b)]]]),
        cv2.COLOR_RGB2HSV,
    )[0, 0]
    hue, sat, val = int(px_hsv[0]), int(px_hsv[1]), int(px_hsv[2])

    if val < 105:
        return "unknown"
    if sat >= 42:
        if hue <= 30 or hue >= 160 or (med_r - med_b >= 42 and med_r >= med_g):
            return "physical"
        if 82 <= hue <= 158 or (med_b - med_r >= 35):
            return "magic"
    if sat < 42 and val >= 165:
        return "true"
    if med_r - med_b >= 36:
        return "physical"
    if med_b - med_r >= 32:
        return "magic"
    return "true" if val >= 175 else "unknown"


def _measure_chart_color_shares(rgb: np.ndarray) -> tuple[float, float, int]:
    """Measure saturated Physical (orange/red) vs Magic (blue/purple) UI pixels."""

    if rgb.size == 0:
        return (0.0, 0.0, 0)
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    hue = hsv[:, :, 0]
    sat = hsv[:, :, 1]
    val = hsv[:, :, 2]

    phys_px = int((((hue <= 25) | (hue >= 165)) & (sat >= 95) & (val >= 130)).sum())
    magic_px = int(((hue >= 94) & (hue <= 154) & (sat >= 95) & (val >= 125)).sum())
    total_px = phys_px + magic_px
    if total_px < 45:
        return (0.0, 0.0, total_px)
    return (phys_px / total_px, magic_px / total_px, total_px)


def parse_death_recap_lines(
    lines: list[OCRLine],
    *,
    roi_rgb: np.ndarray | None = None,
    ocr_scale: float = 1.0,
    enemy_names: Iterable[str] = (),
) -> DeathDamageProfile:
    """Parse OCR lines (plus optional RGB patch for color classification) into a ``DeathDamageProfile``."""

    if not lines:
        return DeathDamageProfile(available=False, source="none")

    enemy_tokens = [str(n).strip() for n in enemy_names if str(n).strip()]
    joined_all = " ".join(line.text for line in lines)
    joined_norm = re.sub(r"\s+", "", joined_all).casefold()

    has_anchor_word = any(anchor in joined_norm for anchor in _RECAP_ANCHOR_WORDS)
    matched_enemies = [name for name in enemy_tokens if name in joined_all]

    cc_duration = 0.0
    cc_match = _CC_DURATION_RE.search(joined_all)
    if cc_match:
        try:
            cc_duration = round(float(cc_match.group(1)), 1)
        except ValueError:
            cc_duration = 0.0

    # ---- Cue 1: Explicit percentage values (matched per-line to prevent cross-line bleed) ----
    pct_buckets: dict[str, float] = {}
    for line in lines:
        for dtype, pattern in _LABELED_PCT_PATTERNS:
            m = pattern.search(line.text)
            if m:
                val = float(m.group(1))
                if 0.0 <= val <= 100.0:
                    pct_buckets[dtype] = max(pct_buckets.get(dtype, 0.0), val)

    # Also check per-line / neighbor-line percentages (e.g. box "物理伤害" next to box "68%")
    for idx, line in enumerate(lines):
        pct_matches = _PCT_TOKEN_RE.findall(line.text)
        if not pct_matches:
            continue
        dtype = _damage_type_from_text(line.text)
        if dtype is None:
            # Check immediate neighbor line vertically/horizontally close
            for j, other in enumerate(lines):
                if j == idx:
                    continue
                if abs(other.center_y - line.center_y) <= 36 * ocr_scale and abs(other.center_x - line.center_x) <= 220 * ocr_scale:
                    cand = _damage_type_from_text(other.text)
                    if cand is not None:
                        dtype = cand
                        break
        if dtype is None and roi_rgb is not None and line.box:
            col_type = classify_box_damage_color(roi_rgb, line.box, scale=ocr_scale)
            if col_type in ("physical", "magic", "true"):
                dtype = col_type
        if dtype is not None and dtype not in pct_buckets:
            val = float(pct_matches[0])
            if 0.0 <= val <= 100.0:
                pct_buckets[dtype] = val

    # ---- Cue 2: Labeled or Color-coded damage integers ----
    num_buckets: dict[str, float] = {"physical": 0.0, "magic": 0.0, "true": 0.0}
    raw_entries: list[tuple[str, int]] = []

    for line in lines:
        for dtype, pattern in _LABELED_NUM_PATTERNS:
            for m in pattern.finditer(line.text):
                val = int(m.group(1).replace(",", "").replace("，", ""))
                if 20 <= val <= 35000:
                    raw_entries.append((dtype, val))

    if not raw_entries:
        for line in lines:
            txt = line.text.strip()
            if not txt or _PCT_TOKEN_RE.search(txt) or _TIME_OR_KDA_RE.search(txt):
                continue
            stripped = _LEVEL_OR_SEC_RE.sub(" ", txt)
            nums = _INT_TOKEN_RE.findall(stripped)
            if not nums:
                continue
            dtype = _damage_type_from_text(txt)
            if dtype is None and roi_rgb is not None and line.box:
                col_type = classify_box_damage_color(roi_rgb, line.box, scale=ocr_scale)
                if col_type in ("physical", "magic", "true"):
                    dtype = col_type
            if dtype is None:
                continue
            for token in nums:
                val = int(token.replace(",", "").replace("，", ""))
                if 35 <= val <= 30000:
                    raw_entries.append((dtype, val))

    # Filter out a single white "Total Damage" header number if it roughly equals the sum of other entries
    if len(raw_entries) >= 3:
        white_vals = [v for dt, v in raw_entries if dt == "true"]
        colored_sum = sum(v for dt, v in raw_entries if dt in ("physical", "magic"))
        if white_vals and colored_sum > 0:
            max_white = max(white_vals)
            other_sum = sum(v for _dt, v in raw_entries) - max_white
            if other_sum >= 120 and 0.82 * other_sum <= max_white <= 1.18 * other_sum:
                removed = False
                filtered: list[tuple[str, int]] = []
                for dt, v in raw_entries:
                    if not removed and dt == "true" and v == max_white:
                        removed = True
                        continue
                    filtered.append((dt, v))
                raw_entries = filtered

    for dt, val in raw_entries:
        num_buckets[dt] += float(val)
    num_total = sum(num_buckets.values())

    # ---- Cue 3: UI pie/bar chart pixel ratio inside ROI ----
    chart_phys, chart_magic, chart_px = (
        _measure_chart_color_shares(roi_rgb) if roi_rgb is not None else (0.0, 0.0, 0)
    )

    # ---- Validity & Fusion ----
    pct_sum = sum(pct_buckets.values())
    has_strong_pct = (len(pct_buckets) >= 2 and 65.0 <= pct_sum <= 115.0) or (
        len(pct_buckets) == 1 and has_anchor_word and 50.0 <= pct_sum <= 100.0
    )
    has_strong_nums = len(raw_entries) >= 2 and num_total >= 180 and (
        has_anchor_word or bool(matched_enemies) or (num_buckets["physical"] > 0 and num_buckets["magic"] > 0)
    )
    has_anchor_chart = (has_anchor_word or len(matched_enemies) >= 1) and chart_px >= 120

    if not (has_strong_pct or has_strong_nums or has_anchor_chart):
        return DeathDamageProfile(available=False, source="none")

    if has_strong_pct:
        p_raw = pct_buckets.get("physical", 0.0)
        m_raw = pct_buckets.get("magic", 0.0)
        t_raw = pct_buckets.get("true", 0.0)
        if len(pct_buckets) == 1 and pct_sum < 100.0:
            rem = max(0.0, 100.0 - pct_sum)
            if "physical" not in pct_buckets and "magic" in pct_buckets:
                p_raw = rem
            elif "magic" not in pct_buckets and "physical" in pct_buckets:
                m_raw = rem
        denom = max(1.0, p_raw + m_raw + t_raw)
        phys_s, magic_s, true_s = p_raw / denom, m_raw / denom, t_raw / denom
        conf = 0.92 if len(pct_buckets) >= 2 else 0.78
    elif has_strong_nums:
        phys_s = num_buckets["physical"] / num_total
        magic_s = num_buckets["magic"] / num_total
        true_s = num_buckets["true"] / num_total
        if chart_px >= 140 and (phys_s + magic_s) > 0:
            # Gently blend chart ring/bar color ratio (25%) with OCR numbers (75%) for robustness
            non_true = max(0.0, 1.0 - true_s)
            phys_s = 0.75 * phys_s + 0.25 * (chart_phys * non_true)
            magic_s = 0.75 * magic_s + 0.25 * (chart_magic * non_true)
        conf = 0.85 if has_anchor_word else 0.75
    else:
        phys_s, magic_s, true_s = chart_phys, chart_magic, 0.0
        conf = 0.68

    norm = phys_s + magic_s + true_s
    if norm <= 0:
        return DeathDamageProfile(available=False, source="none")
    phys_s = round(phys_s / norm, 3)
    magic_s = round(magic_s / norm, 3)
    true_s = round(max(0.0, 1.0 - phys_s - magic_s), 3)

    dom_type, dom_label = _dominant_summary(phys_s, magic_s, true_s)
    return DeathDamageProfile(
        available=True,
        source="ocr_left_panel",
        physical_share=phys_s,
        magic_share=magic_s,
        true_share=true_s,
        total_damage=round(num_total) if num_total > 0 else 0,
        cc_duration=cc_duration,
        dominant_type=dom_type,
        dominant_label=dom_label,
        killer_champion_name=matched_enemies[0] if matched_enemies else "",
        assister_champion_names=tuple(matched_enemies[1:4]),
        confidence=round(conf, 2),
    )


def analyze_death_recap_image(
    image: Image.Image,
    ocr: OCREngine,
    *,
    enemy_names: Iterable[str] = (),
) -> DeathDamageProfile:
    """Adaptively locate, enhance, and OCR a left-screen capture for Death Recap shares."""

    if image.mode != "RGB":
        image = image.convert("RGB")
    full_rgb = np.asarray(image)
    if full_rgb.size == 0:
        return DeathDamageProfile(available=False, source="none")

    x0, y0, x1, y1 = locate_death_recap_roi(full_rgb)
    roi_rgb = full_rgb[y0:y1, x0:x1]

    # Pass 1: Multi-channel max(R,G,B) + CLAHE enhanced image
    enhanced_img, scale = enhance_death_recap_for_ocr(roi_rgb, invert_binary=False)
    lines = _recognize_raw(ocr, enhanced_img)
    profile = parse_death_recap_lines(
        lines,
        roi_rgb=roi_rgb,
        ocr_scale=scale,
        enemy_names=enemy_names,
    )
    if profile.available and profile.confidence >= 0.75:
        return profile

    # Pass 2 (Adaptive fallback): White-background adaptive-threshold binarization
    inv_img, inv_scale = enhance_death_recap_for_ocr(roi_rgb, invert_binary=True)
    inv_lines = _recognize_raw(ocr, inv_img)
    inv_profile = parse_death_recap_lines(
        inv_lines,
        roi_rgb=roi_rgb,
        ocr_scale=inv_scale,
        enemy_names=enemy_names,
    )
    if inv_profile.available and inv_profile.confidence > profile.confidence:
        return inv_profile
    return profile


def _recognize_raw(ocr: OCREngine, prepared: Image.Image) -> list[OCRLine]:
    """Run OCR without re-resizing ``prepared`` when ``RapidOCREngine`` is used, preserving box coordinates."""

    ensure_fn = getattr(ocr, "_ensure_engine", None)
    lock = getattr(ocr, "_lock", None)
    min_conf = float(getattr(ocr, "min_confidence", 0.35))
    if callable(ensure_fn) and lock is not None:
        engine = ensure_fn()
        rgb = np.asarray(prepared.convert("RGB"))
        bgr = np.ascontiguousarray(rgb[:, :, ::-1])
        with lock:
            result, _elapse = engine(bgr)
        parsed: list[OCRLine] = []
        for row in result or []:
            try:
                box, text, score = row[0], row[1], row[2]
                conf = float(score)
                cleaned = str(text).strip()
                if conf < min_conf * 0.8 or not cleaned:
                    continue
                pts = tuple((float(p[0]), float(p[1])) for p in box)
                parsed.append(OCRLine(text=cleaned, confidence=conf, box=pts))
            except (TypeError, ValueError, IndexError):
                continue
        parsed.sort(key=lambda line: (round(line.center_y / 22), line.center_x))
        return parsed
    return ocr.recognize(prepared)


def capture_left_death_recap(
    capture: ScreenCapture,
    ocr: OCREngine,
    *,
    region: tuple[float, float, float, float] = DEFAULT_LEFT_RECAP_REGION,
    enemy_names: Iterable[str] = (),
) -> DeathDamageProfile:
    """Grab the left-screen game region and run adaptive Death Recap analysis."""

    image, _window = capture.grab_game(region)
    return analyze_death_recap_image(image, ocr, enemy_names=enemy_names)
