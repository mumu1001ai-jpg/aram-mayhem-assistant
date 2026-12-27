"""Official LCU augment icon cache and inner-circle OpenCV template index.

Downloads augment artwork directly from the running League client via read-only
LCU endpoints (``cherry-augments.json`` -> ``augmentSmallIconPath`` /
``iconPath``).  No external CDN is touched unless the caller explicitly enables
``allow_cdn=True`` as a fallback when LCU is unavailable.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import requests

from ..lcu.connector import LCUClient
from ..lcu.live_client import _normalize_augment_rarity

log = logging.getLogger(__name__)

CDRAGON_BASE = "https://raw.communitydragon.org/latest/plugins/rcp-be-lol-game-data/global/default"
CDRAGON_AUGMENTS_URL = f"{CDRAGON_BASE}/v1/cherry-augments.json"
TEMPLATE_SIZE = 32


def _build_inner_mask(size: int = TEMPLATE_SIZE, radius_ratio: float = 0.36) -> np.ndarray:
    """Circular center mask dropping outer silver/gold/prismatic border frames."""

    yy, xx = np.ogrid[:size, :size]
    center = (size - 1) / 2.0
    dist_sq = (xx - center) ** 2 + (yy - center) ** 2
    radius = size * radius_ratio
    return (dist_sq <= radius * radius).astype(np.uint8) * 255


_INNER_MASK_32 = _build_inner_mask(TEMPLATE_SIZE, 0.36)
_INNER_BOOL_32 = _INNER_MASK_32 > 0


def _normalize_icon_path(raw_path: str) -> str:
    text = str(raw_path or "").strip()
    if not text:
        return ""
    if text.startswith("/lol-game-data/assets/"):
        return text
    if text.lower().startswith("lol-game-data/assets/"):
        return "/" + text
    if text.lower().startswith("/assets/"):
        return "/lol-game-data/assets" + text
    if text.lower().startswith("assets/"):
        return "/lol-game-data/assets/" + text
    return text if text.startswith("/") else "/lol-game-data/assets/" + text


def _cdragon_url(icon_path: str) -> str:
    clean = _normalize_icon_path(icon_path)
    if clean.startswith("/lol-game-data/assets/"):
        rel = clean[len("/lol-game-data/assets/") :].lower()
    else:
        rel = clean.lstrip("/").lower()
    return f"{CDRAGON_BASE}/{rel}"


def _compute_feature(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return ``(normalized_gray_vec, normalized_rgb_vec, hsv_hist)`` on masked center."""

    resized = cv2.resize(rgb, (TEMPLATE_SIZE, TEMPLATE_SIZE), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(resized, cv2.COLOR_RGB2GRAY).astype(np.float32)
    g_vals = gray[_INNER_BOOL_32]
    g_vals = g_vals - float(g_vals.mean())
    g_norm = float(np.linalg.norm(g_vals))
    gray_vec = g_vals / g_norm if g_norm > 1e-5 else np.zeros_like(g_vals)

    rgb_f = resized.astype(np.float32)[_INNER_BOOL_32].reshape(-1)
    rgb_f = rgb_f - float(rgb_f.mean())
    r_norm = float(np.linalg.norm(rgb_f))
    rgb_vec = rgb_f / r_norm if r_norm > 1e-5 else np.zeros_like(rgb_f)

    hsv = cv2.cvtColor(resized, cv2.COLOR_RGB2HSV)
    hist = cv2.calcHist([hsv], [0, 1], _INNER_MASK_32, [16, 8], [0, 180, 0, 256])
    cv2.normalize(hist, hist)
    return gray_vec, rgb_vec, hist.astype(np.float32)


def _decode_png_rgb(raw: bytes) -> np.ndarray | None:
    if not raw:
        return None
    buf = np.frombuffer(raw, dtype=np.uint8)
    decoded = cv2.imdecode(buf, cv2.IMREAD_UNCHANGED)
    if decoded is None or decoded.size == 0:
        return None
    if decoded.ndim == 2:
        return cv2.cvtColor(decoded, cv2.COLOR_GRAY2RGB)
    if decoded.shape[2] == 4:
        alpha = decoded[:, :, 3:4].astype(np.float32) / 255.0
        bgr = decoded[:, :, :3].astype(np.float32)
        bg = np.full_like(bgr, 22.0)  # Dark scoreboard background composite
        comp = np.clip(bgr * alpha + bg * (1.0 - alpha), 0, 255).astype(np.uint8)
        return cv2.cvtColor(comp, cv2.COLOR_BGR2RGB)
    return cv2.cvtColor(decoded[:, :, :3], cv2.COLOR_BGR2RGB)


@dataclass(frozen=True)
class IconEntry:
    id: int
    name: str
    rarity: str
    gray_vec: np.ndarray
    rgb_vec: np.ndarray
    hsv_hist: np.ndarray


@dataclass(frozen=True)
class IconMatch:
    id: int
    name: str
    rarity: str
    score: float
    margin: float


class AugmentIconCache:
    """Thread-safe disk cache + in-memory masked-circle matcher for augment icons."""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = Path(cache_dir)
        self.manifest_path = self.cache_dir / "index.json"
        self._lock = threading.RLock()
        self._syncing = False
        self._last_sync_at = 0.0
        self._last_error = ""
        self._manifest_mtime = 0.0
        self._entries: list[IconEntry] = []
        self._gray_matrix: np.ndarray | None = None
        self._rgb_matrix: np.ndarray | None = None
        self._load_index()

    def count(self) -> int:
        with self._lock:
            return len(self._entries)

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "count": len(self._entries),
                "syncing": self._syncing,
                "last_sync_at": self._last_sync_at,
                "last_error": self._last_error,
                "cache_dir": str(self.cache_dir),
            }

    def add_in_memory_icon(self, augment_id: int, name: str, rarity: str, rgb: np.ndarray) -> None:
        """Register an icon directly (useful in unit tests and custom fixtures)."""

        gray_vec, rgb_vec, hist = _compute_feature(rgb)
        with self._lock:
            self._entries = [e for e in self._entries if e.id != augment_id]
            self._entries.append(
                IconEntry(
                    id=int(augment_id),
                    name=str(name),
                    rarity=_normalize_augment_rarity(rarity) or str(rarity or "gold"),
                    gray_vec=gray_vec,
                    rgb_vec=rgb_vec,
                    hsv_hist=hist,
                )
            )
            self._rebuild_matrices_locked()

    def _rebuild_matrices_locked(self) -> None:
        if not self._entries:
            self._gray_matrix = None
            self._rgb_matrix = None
            return
        self._gray_matrix = np.vstack([e.gray_vec for e in self._entries])
        self._rgb_matrix = np.vstack([e.rgb_vec for e in self._entries])

    def _load_index(self, *, force: bool = False) -> None:
        if not self.manifest_path.exists():
            return
        try:
            mtime = self.manifest_path.stat().st_mtime
            if not force and mtime == self._manifest_mtime and self._entries:
                return
            meta = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            if not isinstance(meta, dict):
                return
            items = meta.get("items") or []
            if not isinstance(items, list):
                return
            entries: list[IconEntry] = []
            for row in items:
                if not isinstance(row, dict):
                    continue
                try:
                    aid = int(row.get("id") or 0)
                except (TypeError, ValueError):
                    continue
                png_path = self.cache_dir / f"{aid}.png"
                if aid <= 0 or not png_path.exists():
                    continue
                rgb = _decode_png_rgb(png_path.read_bytes())
                if rgb is None:
                    continue
                g_vec, r_vec, hist = _compute_feature(rgb)
                entries.append(
                    IconEntry(
                        id=aid,
                        name=str(row.get("name") or f"海克斯 {aid}"),
                        rarity=_normalize_augment_rarity(row.get("rarity")) or "gold",
                        gray_vec=g_vec,
                        rgb_vec=r_vec,
                        hsv_hist=hist,
                    )
                )
            with self._lock:
                self._entries = entries
                self._manifest_mtime = mtime
                self._rebuild_matrices_locked()
        except Exception as exc:
            log.debug("Could not load augment icon cache: %s", exc)

    def match_patch(
        self,
        patch_rgb: np.ndarray,
        *,
        min_score: float = 0.72,
        min_margin: float = 0.045,
    ) -> tuple[IconMatch | None, float]:
        """Match one candidate icon crop against cached official augment icons."""

        if patch_rgb is None or patch_rgb.size == 0 or patch_rgb.shape[0] < 14 or patch_rgb.shape[1] < 14:
            return None, 0.0
        self._load_index()
        with self._lock:
            entries = list(self._entries)
            gray_mat = self._gray_matrix
            rgb_mat = self._rgb_matrix
        if not entries or gray_mat is None or rgb_mat is None:
            return None, 0.0

        g_vec, r_vec, hist = _compute_feature(patch_rgb)
        if not np.any(g_vec):
            return None, 0.0

        gray_scores = gray_mat @ g_vec
        rgb_scores = rgb_mat @ r_vec
        base_scores = 0.55 * gray_scores + 0.45 * rgb_scores

        # Re-rank top 6 candidates with HSV histogram correlation for robustness.
        top_k = min(6, len(entries))
        cand_indices = np.argpartition(base_scores, -top_k)[-top_k:]
        scored: list[tuple[float, IconEntry]] = []
        for idx in cand_indices:
            entry = entries[int(idx)]
            h_corr = float(cv2.compareHist(hist, entry.hsv_hist, cv2.HISTCMP_CORREL))
            h_corr = max(0.0, min(1.0, (h_corr + 1.0) * 0.5))
            combined = 0.78 * float(base_scores[int(idx)]) + 0.22 * h_corr
            scored.append((combined, entry))

        scored.sort(key=lambda item: item[0], reverse=True)
        best_score, best_entry = scored[0]
        second_score = scored[1][0] if len(scored) >= 2 else 0.0
        margin = best_score - second_score
        if best_score < min_score or (len(scored) >= 2 and margin < min_margin):
            return None, round(best_score, 3)
        return (
            IconMatch(
                id=best_entry.id,
                name=best_entry.name,
                rarity=best_entry.rarity,
                score=round(best_score, 3),
                margin=round(margin, 3),
            ),
            round(best_score, 3),
        )

    def sync(
        self,
        client: LCUClient | None,
        *,
        allow_cdn: bool = False,
        max_icons: int = 360,
    ) -> dict[str, Any]:
        """Synchronize official augment icon PNGs from LCU (or optional CDragon CDN)."""

        with self._lock:
            if self._syncing:
                return {"ok": True, "syncing": True, "count": len(self._entries), "downloaded": 0}
            self._syncing = True
            self._last_error = ""

        downloaded = 0
        kept: list[dict[str, Any]] = []
        source = "lcu" if client is not None else ("cdragon" if allow_cdn else "none")
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            rows: list[dict[str, Any]] = []
            if client is not None:
                rows = client.cherry_augments()
            if not rows and allow_cdn:
                source = "cdragon"
                resp = requests.get(CDRAGON_AUGMENTS_URL, timeout=15.0)
                if resp.ok:
                    parsed = resp.json()
                    if isinstance(parsed, list):
                        rows = parsed
            if not rows:
                msg = "未连接到客户端且未启用 CDN 回退，暂无法同步海克斯图标"
                with self._lock:
                    self._last_error = msg
                return {"ok": False, "error": msg, "count": self.count(), "downloaded": 0, "source": source}

            session: requests.Session | None = requests.Session() if allow_cdn else None
            try:
                for row in rows[:max_icons]:
                    if not isinstance(row, dict):
                        continue
                    try:
                        aid = int(row.get("id") or 0)
                    except (TypeError, ValueError):
                        continue
                    if aid <= 0:
                        continue
                    name = str(row.get("nameTRA") or row.get("name") or f"海克斯 {aid}").strip()
                    rarity = _normalize_augment_rarity(row.get("rarity")) or "gold"
                    raw_icon = str(
                        row.get("augmentSmallIconPath") or row.get("iconPath") or ""
                    ).strip()
                    if not raw_icon:
                        continue
                    png_path = self.cache_dir / f"{aid}.png"
                    if not png_path.exists():
                        raw_bytes: bytes | None = None
                        if client is not None:
                            try:
                                raw_bytes = client.get_bytes(_normalize_icon_path(raw_icon), timeout=3.0)
                            except Exception:
                                raw_bytes = None
                        if not raw_bytes and allow_cdn and session is not None:
                            try:
                                img_resp = session.get(_cdragon_url(raw_icon), timeout=8.0)
                                if img_resp.ok and img_resp.content:
                                    raw_bytes = bytes(img_resp.content)
                            except requests.RequestException:
                                raw_bytes = None
                        if raw_bytes and _decode_png_rgb(raw_bytes) is not None:
                            fd, tmp_name = tempfile.mkstemp(prefix=f"{aid}-", suffix=".png", dir=str(self.cache_dir))
                            try:
                                with os.fdopen(fd, "wb") as handle:
                                    handle.write(raw_bytes)
                                os.replace(tmp_name, png_path)
                                downloaded += 1
                            finally:
                                if os.path.exists(tmp_name):
                                    os.unlink(tmp_name)
                    if png_path.exists():
                        kept.append({"id": aid, "name": name, "rarity": rarity, "icon_path": raw_icon})
            finally:
                if session is not None:
                    session.close()

            manifest = {"updated_at": time.time(), "source": source, "items": kept}
            fd, tmp_idx = tempfile.mkstemp(prefix="index-", suffix=".json", dir=str(self.cache_dir))
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    json.dump(manifest, handle, ensure_ascii=False)
                os.replace(tmp_idx, self.manifest_path)
            finally:
                if os.path.exists(tmp_idx):
                    os.unlink(tmp_idx)

            self._load_index(force=True)
            with self._lock:
                self._last_sync_at = time.time()
                total = len(self._entries)
            return {"ok": total > 0, "count": total, "downloaded": downloaded, "source": source}
        except Exception as exc:
            log.debug("Augment icon sync failed: %s", exc, exc_info=True)
            with self._lock:
                self._last_error = str(exc)
            return {"ok": False, "error": str(exc), "count": self.count(), "downloaded": downloaded, "source": source}
        finally:
            with self._lock:
                self._syncing = False
