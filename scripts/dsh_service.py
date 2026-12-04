"""Local HTTP service used by the DSH plugin.

The DSH page and agent tools both talk to this process.  It reuses the existing
statistics, LCU and OCR modules, but deliberately does not import any Qt code:
the desktop overlay is no longer required.

    python scripts/dsh_service.py --port 8123 --root <project>

Endpoints (all JSON, CORS enabled for the local DSH page):
    GET  /health
    GET  /meta
    GET  /snapshot
    GET  /champions?q=&limit=
    GET  /champion?champion=亚索&top=5
    GET  /augments?champion=157&augments=3081,1030&top=5
    GET  /build?champion=157
    POST /scan       {"champion": "亚索"}
    POST /refresh    {"url": "https://..."}
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse, urlsplit

import psutil
import requests
import urllib3

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.core.settings import SettingsManager
from src.data.fetcher import DataError, load_dataset_from_url
from src.data.matcher import StatsMatcher
from src.data.models import (
    Augment,
    AugmentEvaluation,
    AugmentMatch,
    Champion,
    ChampionBuild,
    ChampionSummary,
    DatasetMeta,
    ItemRef,
)
from src.data.scoring import recommendation_score, tags_for_candidate
from src.data.store import StatsRepository
from src.lcu.connector import LCUAuthError, LCUClient, LCUConnector, LCUError, QueueInfo
from src.lcu.listener import parse_champ_select, parse_queue_info

log = logging.getLogger("aram-dsh-service")
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

VERSION = "0.6.0"
IN_GAME_PHASES = {"InProgress", "Reconnect"}


class ServiceError(RuntimeError):
    pass


def _pct(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "--"
    return f"{value * 100:.{digits}f}%"


def _item_json(item: ItemRef) -> dict[str, Any]:
    return {"id": item.id, "name": item.name, "total": item.total, "types": list(item.types)}


def _build_json(build: ChampionBuild | None) -> dict[str, Any] | None:
    if build is None:
        return None
    return {
        "champion_id": build.champion_id,
        "starting_items": [_item_json(item) for item in build.starting_items],
        "core_builds": [
            {
                "items": [_item_json(item) for item in core.items],
                "games": core.games,
                "win_rate": core.win_rate,
                "win_rate_label": _pct(core.win_rate),
                "pick_rate": core.pick_rate,
                "pick_rate_label": _pct(core.pick_rate) if core.pick_rate is not None else None,
            }
            for core in build.core_builds
        ],
        "boots": [_item_json(item) for item in build.boots],
        "skill_priority": list(build.skill_priority),
        "skill_note": build.skill_note,
        "spells": list(build.spells),
        "destiny": None
        if build.destiny is None
        else {
            "items": [_item_json(item) for item in build.destiny.items],
            "games": build.destiny.games,
            "win_rate": build.destiny.win_rate,
            "win_rate_label": _pct(build.destiny.win_rate),
            "note": build.destiny.note,
        },
        "notes": build.notes,
    }


def _champion_json(champion: Champion) -> dict[str, Any]:
    return {
        "id": champion.id,
        "name": champion.name,
        "title": champion.title,
        "alias": champion.alias,
        "tags": list(champion.tags),
        "tier": champion.tier,
        "win_rate": champion.win_rate,
        "win_rate_label": champion.win_rate_label,
        "pick_rate": champion.pick_rate,
        "pick_rate_label": champion.pick_rate_label,
        "games": champion.games,
        "wins": champion.wins,
        "rank": champion.rank,
    }


def _augment_json(augment: Augment) -> dict[str, Any]:
    return {
        "id": augment.id,
        "name": augment.name,
        "rarity": augment.rarity,
        "rarity_label": augment.rarity_label,
        "tier": augment.tier,
        "win_rate": augment.win_rate,
        "win_rate_label": augment.win_rate_label,
        "pick_rate": augment.pick_rate,
        "pick_rate_label": augment.pick_rate_label,
        "games": augment.games,
        "wins": augment.wins,
        "description": augment.description,
        "tags": list(augment.tags),
    }


def _evaluation_json(evaluation: AugmentEvaluation) -> dict[str, Any]:
    stats = evaluation.champion_stats
    return {
        "augment": _augment_json(evaluation.augment),
        "champion_stats": None
        if stats is None
        else {
            "games": stats.games,
            "wins": stats.wins,
            "win_rate": stats.win_rate,
            "low_sample": stats.low_sample,
        },
        "adjusted_win_rate": evaluation.adjusted_win_rate,
        "win_rate_label": evaluation.win_rate_label,
        "delta": evaluation.delta,
        "delta_label": evaluation.delta_label,
        "pick_rate": evaluation.pick_rate,
        "pick_rate_label": evaluation.pick_rate_label,
        "score": round(evaluation.score, 1),
        "tier": evaluation.tier,
        "tags": list(evaluation.tags),
        "rank": evaluation.rank,
        "is_best": evaluation.is_best,
        "games": evaluation.games,
        "low_sample": evaluation.low_sample,
    }


def _summary_json(summary: ChampionSummary) -> dict[str, Any]:
    top_augments = []
    for index, item in enumerate(summary.top_augments):
        data = _evaluation_json(item)
        data["rank"] = index + 1
        data["is_best"] = index == 0
        if index == 0 and "首选" not in data["tags"]:
            data["tags"] = ["首选", *data["tags"]]
        top_augments.append(data)
    return {
        "champion": _champion_json(summary.champion),
        "top_augments": top_augments,
        "build": _build_json(summary.build),
        "style_label": summary.style_label,
    }


def _meta_json(meta: DatasetMeta) -> dict[str, Any]:
    return {
        **asdict(meta),
        "updated_label": meta.updated_label,
        "badge": meta.badge,
        "player_games": meta.player_games_safe,
    }


def _state_json(state: Any) -> dict[str, Any] | None:
    if state is None:
        return None
    return {
        "my_champion_id": state.my_champion_id,
        "bench_champion_ids": list(state.bench_champion_ids),
        "local_cell_id": state.local_cell_id,
        "phase": state.phase,
        "queue_id": state.queue_id,
        "queue_name": state.queue_name,
        "game_mode": state.game_mode,
        "is_aram": state.is_aram,
        "is_mayhem": state.is_mayhem,
        "mode_label": state.mode_label,
    }


class AramService:
    def __init__(
        self,
        root: Path,
        *,
        seed_path: Path | None = None,
        db_path: Path | None = None,
        stats_url: str = "",
        lcu_timeout: float = 3.0,
        api_base: str = "http://127.0.0.1:8123",
    ) -> None:
        self.root = Path(root).resolve()
        self.started_at = time.time()
        self.api_base = api_base.rstrip("/")
        self.seed_path = Path(seed_path) if seed_path else self.root / "data" / "seed_16.23.json"
        self.db_path = Path(db_path) if db_path else self.root / "data" / "cache" / "dsh_stats.sqlite3"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.overlay_script = self.root / "scripts" / "desktop_overlay.py"
        self.overlay_pid_path = self.root / "data" / "cache" / "overlay.pid"
        self.overlay_pref_path = self.root / "config" / "overlay_pref.json"
        self.settings = SettingsManager(self.root / "config" / "settings.json")
        self.stats_url = stats_url or self.settings.settings.data.stats_url
        self.repo = StatsRepository(self.db_path)
        self._data_error = ""
        self._ensure_data()
        self.matcher = StatsMatcher(self.repo)
        self.meta = self.repo.dataset_meta()
        self.epoch = 0
        self._summary_cache: dict[tuple[int, int, int], dict[str, Any]] = {}
        self.connector = LCUConnector(
            timeout=lcu_timeout,
            install_dir=self.settings.settings.lcu.install_dir or None,
        )
        self._client: LCUClient | None = None
        self._client_key: tuple[int, str] | None = None
        self._summoner_name = ""
        self._state = None
        self._queue = QueueInfo()
        self._live_champion = 0
        self._live_champion_at = 0.0
        self._lcu_lock = threading.RLock()
        self._scan_lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._ocr = None
        self._last_scan: dict[str, Any] | None = None

    def _ensure_data(self) -> None:
        try:
            if self.repo.is_empty() or (
                self.seed_path.exists() and self.repo.needs_import(self.seed_path)
            ):
                if not self.seed_path.exists():
                    raise ServiceError(f"找不到种子数据：{self.seed_path}")
                self.repo.import_json_file(self.seed_path)
            self.meta = self.repo.dataset_meta()
        except Exception as exc:
            self._data_error = str(exc)
            log.exception("Could not load statistics")
            self.meta = DatasetMeta(patch="--", label="未加载数据", source="未加载")

    # --------------------------------------------------------------- data views
    def _resolve_champion(self, query: str | int | None) -> Champion | None:
        if query is None or str(query).strip() == "":
            return None
        text = str(query).strip()
        try:
            champion = self.repo.get_champion(int(text))
            if champion:
                return champion
        except (TypeError, ValueError):
            pass
        found = self.matcher.champion_matcher.by_name(text)
        if found:
            return found
        matches = self.repo.find_champions(text)
        return matches[0] if matches else None

    def _summary(self, champion_id: int, top_n: int = 5) -> dict[str, Any] | None:
        if not champion_id:
            return None
        key = (self.epoch, int(champion_id), int(top_n))
        cached = self._summary_cache.get(key)
        if cached is not None:
            return cached
        summary = self.matcher.champion_summary(champion_id, top_n=top_n)
        if summary is None:
            return None
        data = _summary_json(summary)
        self._summary_cache[key] = data
        return data

    def _global_eval(self, matches: list[AugmentMatch]) -> list[AugmentEvaluation]:
        evaluations: list[AugmentEvaluation] = []
        for match in matches:
            augment = match.augment
            score = recommendation_score(augment.win_rate)
            evaluations.append(
                AugmentEvaluation(
                    augment=augment,
                    champion_stats=None,
                    adjusted_win_rate=augment.win_rate,
                    delta=0.0,
                    pick_rate=augment.pick_rate,
                    score=score,
                    tier=augment.tier,
                    tags=tags_for_candidate(
                        delta=0.0,
                        global_tier=augment.tier,
                        games=augment.games,
                        low_sample=augment.games < 3000,
                        pick_rate=augment.pick_rate,
                        is_best=False,
                    ),
                )
            )
        evaluations.sort(key=lambda item: (item.score, item.games), reverse=True)
        result = []
        for index, item in enumerate(evaluations):
            tags = list(item.tags)
            if index == 0 and "首选" not in tags:
                tags.insert(0, "首选")
            result.append(
                AugmentEvaluation(
                    augment=item.augment,
                    champion_stats=None,
                    adjusted_win_rate=item.adjusted_win_rate,
                    delta=item.delta,
                    pick_rate=item.pick_rate,
                    score=item.score,
                    tier=item.tier,
                    tags=tuple(tags),
                    rank=index + 1,
                    is_best=index == 0,
                )
            )
        return result

    def meta_json(self) -> dict[str, Any]:
        return {
            **_meta_json(self.meta),
            "counts": self.repo.counts(),
            "data_error": self._data_error,
            "server_version": VERSION,
        }

    # --------------------------------------------------------------------- LCU
    def _close_client(self) -> None:
        client = self._client
        self._client = None
        self._client_key = None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def _live_champion_id(self) -> int:
        """Resolve the current champion from the in-game Live Client Data API.

        LCU has no champion once champ select is over, so a service that starts
        during a game would otherwise show an empty overlay.
        """

        now = time.monotonic()
        if now - self._live_champion_at < 5.0:
            return self._live_champion
        self._live_champion_at = now
        found_id = 0
        try:
            response = requests.get(
                "https://127.0.0.1:2999/liveclientdata/allgamedata",
                timeout=2.5,
                verify=False,
            )
            response.raise_for_status()
            data = response.json()
            active = data.get("activePlayer") or {}
            active_name = active.get("summonerName") or active.get("riotId") or ""
            candidate = ""
            for player in data.get("allPlayers") or []:
                if player.get("summonerName") == active_name or player.get("riotId") == active_name:
                    candidate = str(player.get("championName") or "")
                    if not candidate:
                        raw = str(player.get("rawChampionName") or "")
                        candidate = raw.rsplit("_", 1)[-1]
                    break
            if candidate:
                champion = self.matcher.champion_matcher.by_name(candidate)
                if champion is None:
                    raw = candidate.rsplit("_", 1)[-1]
                    champion = self.matcher.champion_matcher.by_name(raw)
                if champion is not None:
                    found_id = champion.id
        except (requests.RequestException, ValueError, KeyError):
            found_id = 0
        self._live_champion = found_id
        return found_id

    def _lcu_snapshot(self) -> dict[str, Any]:
        with self._lcu_lock:
            try:
                credentials = self.connector.find()
            except Exception as exc:
                log.debug("LCU discovery failed: %s", exc)
                credentials = None
            if credentials is None:
                self._close_client()
                return {
                    "connected": False,
                    "phase": "Disconnected",
                    "summoner": "",
                    "queue_id": None,
                    "queue_name": "",
                    "is_aram": True,
                    "is_mayhem": False,
                    "in_game": False,
                    "mode_label": "等待客户端",
                    "error": "未找到英雄联盟客户端",
                    "champ_select": _state_json(self._state),
                }
            key = (credentials.port, credentials.token)
            if self._client is None or self._client_key != key:
                self._close_client()
                self._client = LCUClient(credentials, timeout=3.0)
                self._client_key = key
                self._summoner_name = ""
                try:
                    summoner = self._client.current_summoner() or {}
                    self._summoner_name = str(
                        summoner.get("displayName")
                        or summoner.get("gameName")
                        or summoner.get("summonerName")
                        or ""
                    )
                except LCUError:
                    pass
            assert self._client is not None
            try:
                phase = self._client.phase()
                session = self._client.gameflow_session()
                queue = parse_queue_info(session)
                if queue.queue_id or queue.queue_name or queue.game_mode:
                    self._queue = queue
                else:
                    queue = self._queue
                if phase == "ChampSelect":
                    select = self._client.champ_select_session()
                    self._state = parse_champ_select(select, phase=phase, queue=queue)
                elif self._state is None and self._queue.queue_id:
                    self._state = parse_champ_select(None, phase=phase, queue=queue)
                return {
                    "connected": True,
                    "phase": phase,
                    "summoner": self._summoner_name,
                    "queue_id": queue.queue_id,
                    "queue_name": queue.queue_name,
                    "is_aram": queue.is_aram,
                    "is_mayhem": queue.is_mayhem,
                    "in_game": phase in IN_GAME_PHASES,
                    "mode_label": self._state.mode_label if self._state else ("海克斯大乱斗" if queue.is_mayhem else "等待对局"),
                    "error": "",
                    "champ_select": _state_json(self._state),
                }
            except (LCUAuthError, LCUError) as exc:
                log.info("LCU request failed: %s", exc)
                self._close_client()
                self.connector.invalidate()
                return {
                    "connected": False,
                    "phase": "Disconnected",
                    "summoner": "",
                    "queue_id": None,
                    "queue_name": "",
                    "is_aram": True,
                    "is_mayhem": False,
                    "in_game": False,
                    "mode_label": "等待客户端",
                    "error": str(exc),
                    "champ_select": _state_json(self._state),
                }

    def lcu_config(self) -> dict[str, Any]:
        return {
            "ok": True,
            "install_dir": self.settings.settings.lcu.install_dir,
            "lcu": self._lcu_snapshot(),
        }

    def set_lcu_install_dir(self, value: str) -> dict[str, Any]:
        raw = str(value or "").strip().strip('"')
        path: Path | None = None
        if raw:
            path = Path(raw).expanduser()
            try:
                path = path.resolve()
            except OSError as exc:
                raise ServiceError(f"客户端路径无效：{exc}") from exc
            if not path.exists():
                raise ServiceError(f"客户端路径不存在：{path}")
            if path.is_file() and path.name.casefold() != "lockfile":
                raise ServiceError("请选择客户端安装目录，或直接选择其中的 lockfile 文件")
        self.settings.settings.lcu.install_dir = str(path) if path else ""
        self.settings.save()
        with self._lcu_lock:
            self._close_client()
            self._state = None
            self.connector = LCUConnector(
                timeout=self.settings.settings.lcu.request_timeout,
                install_dir=path,
            )
        return self.lcu_config()

    @staticmethod
    def pick_lcu_folder() -> str:
        """Open a native Windows folder picker and return the selected path."""

        if os.name != "nt":
            raise ServiceError("当前平台不支持原生目录选择，请手动填写客户端路径")
        script = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.Description = '选择英雄联盟客户端安装目录'
$dialog.ShowNewFolderButton = $false
$owner = New-Object System.Windows.Forms.Form
$owner.TopMost = $true
$owner.ShowInTaskbar = $false
$owner.Opacity = 0
$owner.StartPosition = 'CenterScreen'
$owner.Show()
try {
  $result = $dialog.ShowDialog($owner)
  if ($result -eq [System.Windows.Forms.DialogResult]::OK) {
    Write-Output $dialog.SelectedPath
  }
} finally {
  $owner.Close()
  $dialog.Dispose()
}
"""
        try:
            completed = subprocess.run(
                ["powershell.exe", "-NoProfile", "-STA", "-Command", script],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=180,
                creationflags=0x08000000 if os.name == "nt" else 0,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ServiceError("选择目录超时，请重试") from exc
        except OSError as exc:
            raise ServiceError(f"无法打开目录选择窗口：{exc}") from exc
        selected = completed.stdout.strip().strip('"')
        if completed.returncode != 0 and not selected:
            raise ServiceError((completed.stderr or "目录选择已取消").strip()[-300:])
        return selected

    def snapshot(self) -> dict[str, Any]:
        lcu = self._lcu_snapshot()
        state = self._state
        live_id = self._live_champion_id() if lcu.get("in_game") else 0
        my_id = (state.my_champion_id if state else 0) or live_id
        my_summary = self._summary(my_id, 5) if my_id else None
        if state and state.my_champion_id == 0 and live_id:
            # Keep the UI's champ-select state useful when the service starts
            # after champ select has already ended.
            lcu["champ_select"] = {**(_state_json(state) or {}), "my_champion_id": live_id}
        bench = []
        if state:
            for champion_id in state.bench_champion_ids:
                summary = self._summary(champion_id, 3)
                if summary:
                    bench.append(summary)
        return {
            "ok": not self._data_error,
            "server_version": VERSION,
            "server_time": time.time(),
            "meta": self.meta_json(),
            "lcu": lcu,
            "champ_select": _state_json(state),
            "my_champion": my_summary,
            "bench": bench,
            "last_scan": self._last_scan,
            "error": self._data_error,
        }

    # ------------------------------------------------------------------ queries
    def champion(self, query: str | int, top: int = 5) -> dict[str, Any] | None:
        champion = self._resolve_champion(query)
        if champion is None:
            return None
        summary = self._summary(champion.id, max(1, min(8, int(top))))
        return summary

    def champions(self, query: str = "", limit: int = 12) -> list[dict[str, Any]]:
        limit = max(1, min(30, int(limit)))
        if query.strip():
            champions = self.repo.find_champions(query.strip())
        else:
            champions = self.repo.champions()
        return [_champion_json(champion) for champion in champions[:limit]]

    def augments(
        self,
        query: str | int,
        *,
        augments: str = "",
        top: int = 5,
    ) -> list[dict[str, Any]] | None:
        champion = self._resolve_champion(query)
        if champion is None:
            return None
        top = max(1, min(10, int(top)))
        if augments.strip():
            ids: list[int] = []
            for token in re.split(r"[,，;；\s]+", augments.strip()):
                if not token:
                    continue
                try:
                    ids.append(int(token))
                    continue
                except ValueError:
                    pass
                found = self.matcher.match_augment(token)
                if found:
                    ids.append(found.augment.id)
            evaluations = self.matcher.evaluate_choices(champion.id, ids, top_n=top)
            return [_evaluation_json(item) for item in evaluations]
        summary = self.matcher.champion_summary(champion.id, top_n=top)
        return [_evaluation_json(item) for item in summary.top_augments] if summary else []

    def build(self, query: str | int) -> dict[str, Any] | None:
        champion = self._resolve_champion(query)
        if champion is None:
            return None
        return {
            "champion": _champion_json(champion),
            "build": _build_json(self.repo.get_build(champion.id)),
        }

    # -------------------------------------------------------------------- scan
    def scan(self, champion_query: str | int | None = None, *, debug: bool = False) -> dict[str, Any]:
        with self._scan_lock:
            try:
                from src.vision.capture import CaptureError, ScreenCapture
                from src.vision.ocr_engine import OCRError, RapidOCREngine
                from src.vision.scanner import AugmentDetector
            except Exception as exc:
                return {"ok": False, "error": f"OCR 依赖未安装：{exc}", "matches": [], "evaluations": []}

            champion = (
                self._resolve_champion(champion_query)
                if champion_query not in (None, "")
                else self._resolve_champion(
                    (self._state.my_champion_id if self._state else 0)
                    or self._live_champion_id()
                )
            )
            vision = self.settings.settings.vision
            capture = None
            try:
                # mss objects are thread-affine; HTTP requests may land on
                # different threads, so create and close one per scan.
                capture = ScreenCapture()
                if self._ocr is None:
                    self._ocr = RapidOCREngine(min_confidence=vision.ocr_min_confidence)
                detector = AugmentDetector(capture, self._ocr, self.matcher, vision)
                result = detector.detect_once(force=True, debug=debug)
                matches = list(result.matches)
                evaluations = (
                    self.matcher.evaluate_detected(champion.id, matches)
                    if champion is not None
                    else self._global_eval(matches)
                )
                payload = {
                    "ok": True,
                    "at": time.time(),
                    "champion": _champion_json(champion) if champion else None,
                    "matches": [
                        {
                            "id": match.augment.id,
                            "name": match.augment.name,
                            "rarity": match.augment.rarity,
                            "confidence": match.confidence,
                            "match_score": match.match_score,
                            "raw_text": match.raw_text,
                            "x_center_ratio": match.x_center_ratio,
                        }
                        for match in matches
                    ],
                    "evaluations": [_evaluation_json(item) for item in evaluations],
                    "card_count": result.card_count,
                    "stable": result.stable,
                    "ocr_texts": list(result.ocr_texts),
                    "ocr_lines": result.ocr_lines,
                    "elapsed": result.elapsed,
                    "image_size": list(result.image_size),
                    "window_title": result.window_title,
                }
                if not matches:
                    joined = " ".join(result.ocr_texts)
                    if any(marker in joined for marker in ("DSH", "海克斯卡片", "刷新", "MySQL", "MYSQL")):
                        payload["warning"] = (
                            "截图被 DSH 页面或其他窗口遮挡。点扫描后会倒计时 3 秒，"
                            "请在这 3 秒内切回游戏，让海克斯卡片保持可见。"
                        )
                    else:
                        payload["warning"] = (
                            "当前画面没有识别到海克斯卡片。请等三/四张卡片真正出现时再扫描；"
                            "如果卡片已经出现，请确认游戏是窗口化/无边框，并查看 debug_output 的标题带。"
                        )
                self._last_scan = payload
                return payload
            except (CaptureError, OCRError) as exc:
                return {"ok": False, "error": str(exc), "matches": [], "evaluations": []}
            except Exception as exc:
                log.exception("scan failed")
                return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "matches": [], "evaluations": []}
            finally:
                if capture is not None:
                    capture.close()

    # ----------------------------------------------------------------- refresh
    def refresh(self, url: str = "") -> dict[str, Any]:
        target = url.strip() or self.stats_url
        if not target:
            raise ServiceError("未配置数据源 URL")
        with self._refresh_lock:
            data, digest = load_dataset_from_url(target, timeout=45.0)
            meta = self.repo.import_dataset(data, seed_hash=digest)
            self.matcher.invalidate()
            self.epoch += 1
            self._summary_cache.clear()
            self.meta = meta
            self._data_error = ""
            return {**_meta_json(meta), "counts": self.repo.counts()}

    def sync_latest(self, *, accept_license: bool = False) -> dict[str, Any]:
        """Fetch the upstream AramHex snapshot, rebuild the seed and re-import.

        This is intentionally manual: the data is CC BY-NC 4.0 and the upstream
        snapshot changes irregularly, so the service must not silently download
        or replace the bundled seed in the background.
        """

        if not accept_license:
            raise ServiceError(
                "更新数据前需要确认数据许可：AramHex 数据为 CC BY-NC 4.0，"
                "必须署名、禁止商业使用。"
            )
        with self._refresh_lock:
            try:
                from scripts.sync_data import sync as sync_latest_data

                data = sync_latest_data(
                    out=self.seed_path,
                    db=None,
                    accept_license=True,
                    timeout=120.0,
                )
                digest = hashlib.sha256(self.seed_path.read_bytes()).hexdigest()
                meta = self.repo.import_dataset(data, seed_hash=digest)
                self.matcher.invalidate()
                self.epoch += 1
                self._summary_cache.clear()
                self.meta = meta
                self._data_error = ""
                return {**_meta_json(meta), "counts": self.repo.counts()}
            except ServiceError:
                raise
            except Exception as exc:
                log.exception("latest data sync failed")
                raise ServiceError(f"更新数据失败：{exc}") from exc

    def health(self) -> dict[str, Any]:
        return {
            "ok": not self._data_error,
            "service": "aram-mayhem-dsh",
            "version": VERSION,
            "pid": os.getpid(),
            "uptime": round(time.time() - self.started_at, 1),
            "patch": self.meta.patch,
            "counts": self.repo.counts(),
            "data_error": self._data_error,
            "seed": str(self.seed_path),
            "db": str(self.db_path),
            "overlay": self.overlay_status(),
            "features": {
                "ocr": bool(
                    importlib.util.find_spec("rapidocr_onnxruntime")
                    and importlib.util.find_spec("mss")
                    and importlib.util.find_spec("PIL")
                ),
                "overlay": bool(importlib.util.find_spec("PySide6")),
                "lcu": bool(importlib.util.find_spec("psutil") and importlib.util.find_spec("requests")),
            },
        }

    # --------------------------------------------------------------- overlay
    def overlay_enabled(self) -> bool:
        try:
            data = json.loads(self.overlay_pref_path.read_text(encoding="utf-8"))
            return bool(data.get("enabled", True))
        except (OSError, ValueError, TypeError):
            return True

    def _set_overlay_enabled(self, enabled: bool) -> None:
        try:
            self.overlay_pref_path.parent.mkdir(parents=True, exist_ok=True)
            self.overlay_pref_path.write_text(
                json.dumps({"enabled": bool(enabled)}, ensure_ascii=False),
                encoding="utf-8",
            )
        except OSError:
            log.warning("could not persist overlay preference", exc_info=True)

    def _overlay_pid(self) -> int | None:
        try:
            raw = self.overlay_pid_path.read_text(encoding="utf-8").strip()
            return int(raw) if raw else None
        except (OSError, ValueError):
            return None

    def overlay_status(self) -> dict[str, Any]:
        enabled = self.overlay_enabled()
        pid = self._overlay_pid()
        if pid:
            try:
                process = psutil.Process(pid)
                cmdline = " ".join(process.cmdline())
                if "desktop_overlay.py" in cmdline:
                    return {
                        "ok": True,
                        "enabled": enabled,
                        "running": True,
                        "pid": pid,
                        "wake_hotkey": self.settings.settings.hotkeys.wake_overlay_enabled,
                        "wake_hotkey_name": self.settings.settings.hotkeys.wake_overlay,
                        "scan_hotkey_name": self.settings.settings.hotkeys.scan_augments_hotkey,
                    }
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                pass
            try:
                self.overlay_pid_path.unlink()
            except OSError:
                pass
        return {
            "ok": True,
            "enabled": enabled,
            "running": False,
            "pid": None,
            "script": str(self.overlay_script),
            "pyside": bool(importlib.util.find_spec("PySide6")),
            "wake_hotkey": self.settings.settings.hotkeys.wake_overlay_enabled,
            "wake_hotkey_name": self.settings.settings.hotkeys.wake_overlay,
            "scan_hotkey_name": self.settings.settings.hotkeys.scan_augments_hotkey,
        }

    def set_wake_hotkey(self, enabled: bool) -> dict[str, Any]:
        self.settings.settings.hotkeys.wake_overlay_enabled = bool(enabled)
        self.settings.save()
        return self.overlay_status()

    def start_overlay(self, *, persist: bool = False) -> dict[str, Any]:
        if persist:
            self._set_overlay_enabled(True)
        if not persist and not self.overlay_enabled():
            return {**self.overlay_status(), "note": "桌面图标开关已关闭；打开开关后再启动"}
        status = self.overlay_status()
        if status.get("running"):
            return {**status, "note": "桌面图标已在运行"}
        if not self.overlay_script.exists():
            raise ServiceError(f"找不到桌面图标脚本：{self.overlay_script}")
        if importlib.util.find_spec("PySide6") is None:
            raise ServiceError("缺少 PySide6，无法启动桌面图标。请安装 requirements-dsh.txt。")
        flags = 0
        if os.name == "nt":
            flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        try:
            subprocess.Popen(
                [
                    sys.executable,
                    str(self.overlay_script),
                    "--root",
                    str(self.root),
                    "--api",
                    self.api_base,
                    "--pid-file",
                    str(self.overlay_pid_path),
                ],
                cwd=str(self.root),
                creationflags=flags,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
        except OSError as exc:
            raise ServiceError(f"启动桌面图标失败：{exc}") from exc
        deadline = time.time() + 8.0
        while time.time() < deadline:
            time.sleep(0.25)
            status = self.overlay_status()
            if status.get("running"):
                return {**status, "note": "桌面图标已启动"}
        return {**status, "note": "桌面图标启动超时，请查看 logs/overlay.log"}

    def stop_overlay(self, *, persist: bool = False) -> dict[str, Any]:
        if persist:
            self._set_overlay_enabled(False)
        status = self.overlay_status()
        pid = status.get("pid")
        if not pid:
            return {**status, "note": "桌面图标本来就没运行"}
        try:
            process = psutil.Process(int(pid))
            process.terminate()
            try:
                process.wait(timeout=2.0)
            except psutil.TimeoutExpired:
                process.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
        try:
            self.overlay_pid_path.unlink()
        except OSError:
            pass
        return {**self.overlay_status(), "note": "桌面图标已关闭"}


def _handler_for(service: AramService):
    class Handler(BaseHTTPRequestHandler):
        server_version = "AramMayhemDSH/0.2"

        def log_message(self, fmt: str, *args: Any) -> None:
            log.debug("%s - %s", self.client_address[0], fmt % args)

        def _allowed_origin(self) -> str:
            origin = self.headers.get("Origin", "")
            if not origin:
                return ""
            # Desktop Electron loads the SPA over file://; Chromium sends an
            # opaque "null" origin for those requests.  Local tools have no
            # credentials, so the wildcard is safe and keeps file:// pages
            # working alongside normal http://localhost pages.
            if origin == "null" or origin.startswith(("file://", "app://")):
                return "*"
            try:
                host = urlsplit(origin).hostname
            except ValueError:
                host = None
            if host not in ("127.0.0.1", "::1", "localhost"):
                log.warning("Rejected local-service CORS origin: %r", origin)
                return ""
            return origin

        def _cors_headers(self) -> None:
            origin = self._allowed_origin()
            if not origin:
                return
            self.send_header("Access-Control-Allow-Origin", origin)
            if origin != "*":
                self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Private-Network", "true")

        def _send(self, code: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._cors_headers()
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _body(self) -> dict[str, Any]:
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
            except ValueError:
                length = 0
            if length <= 0:
                return {}
            if length > 2 * 1024 * 1024:
                raise ServiceError("请求体过大")
            raw = self.rfile.read(length)
            try:
                value = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ServiceError(f"请求体不是有效 JSON：{exc}") from exc
            return value if isinstance(value, dict) else {}

        def do_OPTIONS(self) -> None:
            self.send_response(204)
            self._cors_headers()
            self.end_headers()

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            query = parse_qs(parsed.query)
            try:
                if path in ("/", "/health"):
                    return self._send(200, service.health())
                if path == "/meta":
                    return self._send(200, service.meta_json())
                if path == "/snapshot":
                    return self._send(200, service.snapshot())
                if path == "/champions":
                    return self._send(
                        200,
                        {
                            "ok": True,
                            "champions": service.champions(
                                (query.get("q") or [""])[0],
                                int((query.get("limit") or ["12"])[0]),
                            ),
                        },
                    )
                if path == "/champion":
                    champion = (query.get("champion") or query.get("name") or [""])[0]
                    top = int((query.get("top") or ["5"])[0])
                    data = service.champion(champion, top)
                    if data is None:
                        return self._send(404, {"ok": False, "error": f"未知英雄：{champion}"})
                    return self._send(200, {"ok": True, "summary": data})
                if path == "/augments":
                    champion = (query.get("champion") or query.get("name") or [""])[0]
                    augments = (query.get("augments") or query.get("ids") or query.get("names") or [""])[0]
                    top = int((query.get("top") or ["5"])[0])
                    data = service.augments(champion, augments=augments, top=top)
                    if data is None:
                        return self._send(404, {"ok": False, "error": f"未知英雄：{champion}"})
                    return self._send(200, {"ok": True, "evaluations": data})
                if path == "/build":
                    champion = (query.get("champion") or query.get("name") or [""])[0]
                    data = service.build(champion)
                    if data is None:
                        return self._send(404, {"ok": False, "error": f"未知英雄：{champion}"})
                    return self._send(200, {"ok": True, **data})
                if path == "/overlay/status":
                    return self._send(200, service.overlay_status())
                if path == "/lcu/config":
                    return self._send(200, service.lcu_config())
                return self._send(404, {"ok": False, "error": "not found"})
            except Exception as exc:
                log.exception("GET %s failed", path)
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})

        def do_POST(self) -> None:
            path = unquote(urlparse(self.path).path)
            try:
                body = self._body()
                if path == "/scan":
                    return self._send(200, service.scan(body.get("champion"), debug=bool(body.get("debug"))))
                if path == "/refresh":
                    return self._send(200, {"ok": True, "meta": service.refresh(str(body.get("url") or ""))})
                if path == "/sync-latest":
                    return self._send(
                        200,
                        {
                            "ok": True,
                            "meta": service.sync_latest(
                                accept_license=bool(body.get("accept_license"))
                            ),
                        },
                    )
                if path == "/overlay/start":
                    return self._send(200, service.start_overlay(persist=bool(body.get("persist"))))
                if path == "/overlay/stop":
                    return self._send(200, service.stop_overlay(persist=bool(body.get("persist"))))
                if path == "/overlay/hotkey":
                    return self._send(
                        200,
                        service.set_wake_hotkey(bool(body.get("enabled"))),
                    )
                if path == "/lcu/config":
                    return self._send(200, service.set_lcu_install_dir(str(body.get("path") or "")))
                if path == "/lcu/pick-folder":
                    return self._send(200, {"ok": True, "path": service.pick_lcu_folder()})
                return self._send(404, {"ok": False, "error": "not found"})
            except ServiceError as exc:
                return self._send(400, {"ok": False, "error": str(exc)})
            except DataError as exc:
                return self._send(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                log.exception("POST %s failed", path)
                return self._send(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ARAM: Mayhem local service for the DSH plugin")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8123)
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--seed", default="")
    parser.add_argument("--db", default="")
    parser.add_argument("--stats-url", default="")
    parser.add_argument("--log", default="")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    log_path = Path(args.log) if args.log else root / "logs" / "dsh-service.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(log_path, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )
    if args.host not in ("127.0.0.1", "localhost"):
        parser.error("服务只允许绑定 127.0.0.1（本地 DSH 页面）")

    service = AramService(
        root,
        seed_path=Path(args.seed) if args.seed else None,
        db_path=Path(args.db) if args.db else None,
        stats_url=args.stats_url,
        api_base=f"http://{args.host}:{args.port}",
    )
    server = ThreadingHTTPServer((args.host, args.port), _handler_for(service))
    server.daemon_threads = True
    print(f"[aram-dsh] serving http://{args.host}:{args.port} root={root}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        service.repo.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
