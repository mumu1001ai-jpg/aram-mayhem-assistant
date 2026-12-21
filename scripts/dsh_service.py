"""Local HTTP service used by the DSH plugin.

The DSH page and agent tools both talk to this process.  It reuses the existing
statistics, LCU and OCR modules, but deliberately does not import any Qt code:
the desktop overlay is no longer required.

    python scripts/dsh_service.py --port 8123 --root <project>

Endpoints (all JSON, CORS enabled for the local DSH page):
    GET  /health
    GET  /meta
    GET  /snapshot
    GET  /live?include_build=0
    GET  /live/build?champion=&augments=&style=
    POST /live/build {"champion": "亚索", "augments": ["珠光护手"], "style": ""}
    GET  /mmr?refresh=0
    POST /mmr/refresh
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
from dataclasses import asdict, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse, urlsplit

import psutil

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.core.settings import SettingsManager
from src.data.build_recommender import recommend_build
from src.data.fetcher import DataError, load_dataset_from_url
from src.data.matcher import StatsMatcher
from src.data.models import (
    Augment,
    AugmentEvaluation,
    AugmentMatch,
    AugmentSnapshot,
    BuildRecommendation,
    Champion,
    ChampionBuild,
    ChampionSummary,
    DatasetMeta,
    DeathDamageProfile,
    DeathEventSummary,
    ItemRef,
    ItemSnapshot,
    LiveGameSnapshot,
    MatchMMRSnapshot,
    PlayerAugmentRating,
    PlayerMMR,
    PlayerSnapshot,
    RecommendedItem,
    TeamMMRSummary,
    TeamSnapshot,
)
from src.data.scoring import recommendation_score, tags_for_candidate
from src.data.store import StatsRepository
from src.lcu.connector import LCUAuthError, LCUClient, LCUConnector, LCUError, QueueInfo
from src.lcu.listener import parse_champ_select, parse_queue_info
from src.lcu.live_client import LiveClientReader, _normalize_augment_rarity, champ_select_live_snapshot
from src.lcu.mmr_roster import build_mmr_roster
from src.mmr.augment_rating import enrich_match_mmr_with_augments
from src.mmr.cache import MMRCache
from src.mmr.provider import LocalLCUProvider
from src.mmr.service import MMRTracker

log = logging.getLogger("aram-dsh-service")

VERSION = "0.8.1"
IN_GAME_PHASES = {"GameStart", "InProgress", "Reconnect"}
_IDLE_PHASES = {"None", "Lobby", "Matchmaking", "EndOfGame", "WaitingForStats"}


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
        "ally_champion_ids": list(getattr(state, "ally_champion_ids", ()) or ()),
        "enemy_champion_ids": list(getattr(state, "enemy_champion_ids", ()) or ()),
        "local_cell_id": state.local_cell_id,
        "phase": state.phase,
        "queue_id": state.queue_id,
        "queue_name": state.queue_name,
        "game_mode": state.game_mode,
        "is_aram": state.is_aram,
        "is_mayhem": state.is_mayhem,
        "mode_label": state.mode_label,
    }


def _item_snapshot_json(item: ItemSnapshot) -> dict[str, Any]:
    return {
        "id": item.id,
        "name": item.name,
        "count": item.count,
        "price": item.price,
        "slot": item.slot,
        "consumable": item.consumable,
        "types": list(item.types),
        "category": item.category,
    }


def _augment_snapshot_json(aug: AugmentSnapshot) -> dict[str, Any]:
    return {
        "id": aug.id,
        "name": aug.name,
        "raw_name": aug.raw_name,
        "rarity": aug.rarity,
    }


def _delta_pp_label(delta: float) -> str:
    if abs(delta) < 0.0005:
        return "±0.0"
    return f"{delta * 100:+.1f}"


def _player_augment_rating_json(rating: PlayerAugmentRating) -> dict[str, Any]:
    return {
        "id": rating.id,
        "name": rating.name,
        "rarity": rating.rarity,
        "rarity_label": rating.rarity_label,
        "tier": rating.tier,
        "score": round(rating.score, 1),
        "adjusted_win_rate": rating.adjusted_win_rate,
        "win_rate_label": _pct(rating.adjusted_win_rate),
        "delta": rating.delta,
        "delta_label": _delta_pp_label(rating.delta),
        "games": rating.games,
        "has_champion_sample": rating.has_champion_sample,
    }


def _player_snapshot_json(player: PlayerSnapshot) -> dict[str, Any]:
    return {
        "champion_id": player.champion_id,
        "champion_name": player.champion_name,
        "raw_champion_name": player.raw_champion_name,
        "summoner_name": player.summoner_name,
        "riot_id": player.riot_id,
        "team": player.team,
        "level": player.level,
        "kills": player.kills,
        "deaths": player.deaths,
        "assists": player.assists,
        "kda_label": player.kda_label,
        "creep_score": player.creep_score,
        "is_dead": player.is_dead,
        "respawn_timer": round(player.respawn_timer, 1),
        "summoner_spells": list(player.summoner_spells),
        "items": [_item_snapshot_json(item) for item in player.items],
        "augments": [_augment_snapshot_json(aug) for aug in player.augments],
        "item_gold": player.item_gold,
        "is_self": player.is_self,
        "is_enemy": player.is_enemy,
    }


def _team_snapshot_json(team: TeamSnapshot) -> dict[str, Any]:
    return {
        "team_id": team.team_id,
        "is_enemy": team.is_enemy,
        "players": [_player_snapshot_json(player) for player in team.players],
        "hidden_count": team.hidden_count,
    }


def _player_mmr_json(player: PlayerMMR) -> dict[str, Any]:
    return {
        "key": player.key,
        "puuid": player.puuid,
        "riot_id": player.riot_id,
        "summoner_name": player.summoner_name,
        "display_name": player.display_name,
        "champion_id": player.champion_id,
        "champion_name": player.champion_name,
        "team": player.team,
        "is_self": player.is_self,
        "is_enemy": player.is_enemy,
        "mmr": player.mmr,
        "mmr_low": player.mmr_low,
        "mmr_high": player.mmr_high,
        "sigma": player.sigma,
        "status": player.status,
        "status_label": player.status_label,
        "confidence": player.confidence,
        "rank_tier": player.rank_tier,
        "rank_division": player.rank_division,
        "rank_lp": player.rank_lp,
        "rank_label": player.rank_label,
        "rank_queue": player.rank_queue,
        "rank_anchor": player.rank_anchor,
        "mayhem_games": player.mayhem_games,
        "mayhem_wins": player.mayhem_wins,
        "mayhem_losses": player.mayhem_losses,
        "mayhem_win_rate": player.mayhem_win_rate,
        "mayhem_win_rate_label": _pct(player.mayhem_win_rate, 0) if player.mayhem_win_rate is not None else "--",
        "mayhem_streak": player.mayhem_streak,
        "counts_for_average": player.counts_for_average,
        "source": player.source,
        "updated_at": player.updated_at,
        "error": player.error,
        "augments": [_player_augment_rating_json(r) for r in player.augments],
        "augment_total_score": round(player.augment_total_score, 1),
        "augment_avg_score": round(player.augment_avg_score, 1) if player.augment_avg_score is not None else None,
        "augment_delta_avg": player.augment_delta_avg,
        "augment_delta_label": _delta_pp_label(player.augment_delta_avg),
        "augment_rank": player.augment_rank,
        "is_best_augment": player.is_best_augment,
    }


def _team_mmr_json(team: TeamMMRSummary) -> dict[str, Any]:
    return {
        "team_id": team.team_id,
        "is_enemy": team.is_enemy,
        "players": [_player_mmr_json(p) for p in team.players],
        "hidden_count": team.hidden_count,
        "average_mmr": team.average_mmr,
        "valid_count": team.valid_count,
        "total_count": team.total_count,
        "min_mmr": team.min_mmr,
        "max_mmr": team.max_mmr,
        "augment_total_score": round(team.augment_total_score, 1),
        "augment_avg_score": round(team.augment_avg_score, 1) if team.augment_avg_score is not None else None,
        "augment_valid_count": team.augment_valid_count,
    }


def _match_mmr_json(snap: MatchMMRSnapshot) -> dict[str, Any]:
    return {
        "available": snap.available,
        "in_game": snap.in_game,
        "source": snap.source,
        "game_mode": snap.game_mode,
        "queue_id": snap.queue_id,
        "game_id": snap.game_id,
        "my_team": _team_mmr_json(snap.my_team),
        "enemy_team": _team_mmr_json(snap.enemy_team),
        "mmr_diff": snap.mmr_diff,
        "balance_label": snap.balance_label,
        "augment_status": snap.augment_status,
        "augment_diff": round(snap.augment_diff, 1) if snap.augment_diff is not None else None,
        "augment_best_key": snap.augment_best_key,
        "augment_best_name": snap.augment_best_name,
        "augment_best_champion": snap.augment_best_champion,
        "augment_best_total": round(snap.augment_best_total, 1),
        "augment_best_avg": round(snap.augment_best_avg, 1) if snap.augment_best_avg is not None else None,
        "augment_best_delta": snap.augment_best_delta,
        "augment_best_delta_label": _delta_pp_label(snap.augment_best_delta),
        "augment_note": snap.augment_note,
        "progress_done": snap.progress_done,
        "progress_total": snap.progress_total,
        "loading": snap.loading,
        "updated_at": snap.updated_at,
        "refresh_cooldown_left": snap.refresh_cooldown_left,
        "note": snap.note,
        "error": snap.error,
    }


def _death_event_json(event: DeathEventSummary | None) -> dict[str, Any] | None:
    if event is None:
        return None
    return {
        "event_id": event.event_id,
        "event_time": round(event.event_time, 1),
        "killer_name": event.killer_name,
        "killer_champion_id": event.killer_champion_id,
        "killer_champion_name": event.killer_champion_name,
        "assister_names": list(event.assister_names),
        "assister_champion_ids": list(event.assister_champion_ids),
        "assister_champion_names": list(event.assister_champion_names),
    }


def _death_profile_json(profile: DeathDamageProfile | None) -> dict[str, Any] | None:
    if profile is None or not profile.available:
        return None
    return {
        "available": profile.available,
        "source": profile.source,
        "event_time": round(profile.event_time, 1),
        "physical_share": profile.physical_share,
        "magic_share": profile.magic_share,
        "true_share": profile.true_share,
        "total_damage": profile.total_damage,
        "cc_duration": profile.cc_duration,
        "dominant_type": profile.dominant_type,
        "dominant_label": profile.dominant_label,
        "killer_champion_name": profile.killer_champion_name,
        "assister_champion_names": list(profile.assister_champion_names),
        "recommended_focus": profile.recommended_focus,
        "recommended_item_names": list(profile.recommended_item_names),
        "confidence": profile.confidence,
    }


def _live_snapshot_json(snapshot: LiveGameSnapshot) -> dict[str, Any]:
    stats = snapshot.active_stats
    return {
        "available": snapshot.available,
        "in_game": snapshot.in_game,
        "source": snapshot.source,
        "game_mode": snapshot.game_mode,
        "game_time": round(snapshot.game_time, 1),
        "map_number": snapshot.map_number,
        "current_gold": round(snapshot.current_gold, 1),
        "active_stats": None if stats is None else asdict(stats),
        "self_player": None if snapshot.self_player is None else _player_snapshot_json(snapshot.self_player),
        "my_team": _team_snapshot_json(snapshot.my_team),
        "enemy_team": _team_snapshot_json(snapshot.enemy_team),
        "last_death_event": _death_event_json(snapshot.last_death_event),
        "death_recap_ocr": _death_profile_json(snapshot.death_recap_ocr),
        "updated_at": snapshot.updated_at,
        "stale": snapshot.stale,
        "error": snapshot.error,
    }


def _recommended_item_json(item: RecommendedItem) -> dict[str, Any]:
    return {
        "id": item.id,
        "name": item.name,
        "price": item.price,
        "role": item.role,
        "score": item.score,
        "priority": item.priority,
        "affordable": item.affordable,
        "owned": item.owned,
        "reasons": list(item.reasons),
        "counter_targets": list(item.counter_targets),
        "upgrade_to": list(item.upgrade_to),
        "types": list(item.types),
    }


def _build_recommendation_json(rec: BuildRecommendation | None) -> dict[str, Any] | None:
    if rec is None:
        return None
    ctx = rec.context
    return {
        "champion_id": rec.champion_id,
        "champion_name": rec.champion_name,
        "stage": rec.stage,
        "current_gold": rec.current_gold,
        "detected_role": rec.detected_role,
        "detected_role_label": rec.detected_role_label,
        "detected_style": rec.detected_style,
        "detected_style_label": rec.detected_style_label,
        "style_locked": rec.style_locked,
        "recommended_route": rec.recommended_route,
        "recommended_route_label": rec.recommended_route_label,
        "route_reason": rec.route_reason,
        "boots": [_recommended_item_json(item) for item in rec.boots],
        "boots_owned": rec.boots_owned,
        "quick_components": [_recommended_item_json(item) for item in rec.quick_components],
        "next_items": [_recommended_item_json(item) for item in rec.next_items],
        "alerts": [
            {"level": alert.level, "title": alert.title, "detail": alert.detail}
            for alert in rec.alerts
        ],
        "last_death": _death_profile_json(rec.last_death),
        "selected_augments": list(rec.selected_augments),
        "note": rec.note,
        "context": {
            "stage": ctx.stage,
            "threat_pattern": ctx.threat_pattern,
            "threat_pattern_label": ctx.threat_pattern_label,
            "strategy_advice": ctx.strategy_advice,
            "carry_threats": list(ctx.carry_threats),
            "enemy_known_count": ctx.enemy_known_count,
            "enemy_hidden_count": ctx.enemy_hidden_count,
            "enemy_ad_share": ctx.enemy_ad_share,
            "enemy_ap_share": ctx.enemy_ap_share,
            "enemy_tank_pressure": ctx.enemy_tank_pressure,
            "enemy_heal_pressure": ctx.enemy_heal_pressure,
            "enemy_shield_pressure": ctx.enemy_shield_pressure,
            "enemy_crit_pressure": ctx.enemy_crit_pressure,
            "enemy_as_pressure": ctx.enemy_as_pressure,
            "enemy_cc_pressure": ctx.enemy_cc_pressure,
            "enemy_burst_pressure": ctx.enemy_burst_pressure,
            "enemy_poke_pressure": ctx.enemy_poke_pressure,
            "ally_ad_share": ctx.ally_ad_share,
            "ally_ap_share": ctx.ally_ap_share,
            "ally_frontline_count": ctx.ally_frontline_count,
            "ally_anti_heal_carriers": list(ctx.ally_anti_heal_carriers),
            "ally_team_auras": list(ctx.ally_team_auras),
            "threat_badges": list(ctx.threat_badges),
            "enemy_threats": [
                {
                    "champion_id": threat.champion_id,
                    "champion_name": threat.champion_name,
                    "detected_style": threat.detected_style,
                    "detected_style_label": threat.detected_style_label,
                    "threat_weight": threat.threat_weight,
                    "item_gold": threat.item_gold,
                    "kda_label": threat.kda_label,
                    "off_meta": threat.off_meta,
                    "off_meta_note": threat.off_meta_note,
                    "tags": list(threat.tags),
                }
                for threat in ctx.enemy_threats
            ],
        },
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
        self._live_build_cache: dict[tuple[Any, ...], dict[str, Any]] = {}
        self.live_reader = LiveClientReader(timeout=0.8, min_interval=1.0)
        self.connector = LCUConnector(
            timeout=lcu_timeout,
            install_dir=self.settings.settings.lcu.install_dir or None,
        )
        self._client: LCUClient | None = None
        self._client_key: tuple[int, str] | None = None
        self._summoner_name = ""
        self._summoner_puuid = ""
        self._summoner_hints: tuple[str, ...] = ()
        self._gameflow_session: dict[str, Any] | None = None
        self._champ_select_session: dict[str, Any] | None = None
        self._state = None
        self._queue = QueueInfo()
        mmr_cfg = self.settings.settings.mmr
        self.mmr_cache_path = self.db_path.parent / "mmr_cache.sqlite3"
        self.mmr_tracker = MMRTracker(
            MMRCache(self.mmr_cache_path),
            sample_matches=mmr_cfg.sample_matches,
            base_mmr=mmr_cfg.base_mmr,
            cache_ttl_minutes=mmr_cfg.cache_ttl_minutes,
            concurrency=mmr_cfg.concurrency,
            request_interval=mmr_cfg.request_interval,
            refresh_cooldown_seconds=mmr_cfg.refresh_cooldown_seconds,
        )
        self._live_champion = 0
        self._live_champion_at = 0.0
        self._lcu_lock = threading.RLock()
        self._scan_lock = threading.Lock()
        self._refresh_lock = threading.Lock()
        self._ocr = None
        self._last_scan: dict[str, Any] | None = None
        self._death_recap_lock = threading.Lock()
        self._death_recap_busy = False
        self._death_recap_cache: DeathDamageProfile | None = None
        self._death_recap_key: tuple[int, int] = (0, 0)
        self._death_recap_tries = 0
        self._death_recap_last_try = 0.0
        self._cd_augments_lock = threading.Lock()
        self._cd_augments_loaded = False
        self._cd_augments_loaded_at = 0.0
        self._cd_augments_by_id: dict[int, tuple[int, str, str]] = {}
        self._cd_augments_by_name: dict[str, tuple[int, str, str]] = {}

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

    def _champion_lookup_tuple(self, name: str) -> tuple[int, str] | None:
        """Exact-only champion lookup for structured Live Client Data payloads."""

        champion = self.matcher.champion_matcher.by_exact(name)
        if champion is None:
            return None
        return champion.id, champion.name

    def _champion_by_id_tuple(self, champion_id: int) -> tuple[str, str] | None:
        champion = self.repo.get_champion(champion_id)
        if champion is None:
            return None
        return champion.name, champion.alias

    def _item_lookup(self, item_id: str) -> ItemRef | None:
        item = self.repo.get_item(item_id)
        if item.name == item.id and item.total == 0 and not item.types:
            return None
        return item

    def _ensure_cd_augments_loaded(self) -> None:
        with self._cd_augments_lock:
            now = time.monotonic()
            if self._cd_augments_loaded or (now - self._cd_augments_loaded_at) < 30.0:
                return
            with self._lcu_lock:
                client = self._client
            if client is None:
                return
            self._cd_augments_loaded_at = now
            try:
                rows = client.cherry_augments()
            except Exception:
                log.debug("Could not load LCU cherry-augments.json", exc_info=True)
                return
            by_id: dict[int, tuple[int, str, str]] = {}
            by_name: dict[str, tuple[int, str, str]] = {}
            for row in rows:
                if not isinstance(row, dict):
                    continue
                try:
                    aid = int(row.get("id") or 0)
                except (TypeError, ValueError):
                    continue
                if aid <= 0:
                    continue
                name = str(row.get("nameTRA") or row.get("name") or "").strip()
                rarity = _normalize_augment_rarity(row.get("rarity"))
                entry = (aid, name, rarity)
                by_id[aid] = entry
                if name:
                    by_name[name.casefold()] = entry
            if by_id:
                self._cd_augments_by_id = by_id
                self._cd_augments_by_name = by_name
                self._cd_augments_loaded = True

    def _augment_lookup(self, raw_id_or_name: int | str) -> tuple[int, str, str] | None:
        """Resolve an augment ID or name via local repo, matcher, then LCU cherry-augments cache."""

        if isinstance(raw_id_or_name, int) or (
            isinstance(raw_id_or_name, str) and raw_id_or_name.strip().isdigit()
        ):
            try:
                aid = int(raw_id_or_name)
            except (TypeError, ValueError):
                aid = 0
            if aid > 0:
                aug = self.repo.get_augment(aid)
                if aug is not None:
                    return aug.id, aug.name, aug.rarity
                self._ensure_cd_augments_loaded()
                return self._cd_augments_by_id.get(aid)
            return None

        text = str(raw_id_or_name or "").strip()
        if not text:
            return None
        matched = self.matcher.match_augment(text)
        if matched is not None and matched.match_score >= 0.78:
            return matched.augment.id, matched.augment.name, matched.augment.rarity
        self._ensure_cd_augments_loaded()
        return self._cd_augments_by_name.get(text.casefold())

    def _summoner_identity_hints(self) -> tuple[str, ...]:
        if self._summoner_hints:
            return self._summoner_hints
        return (self._summoner_name,) if self._summoner_name else ()

    def _live_champion_id(self) -> int:
        """Resolve the current champion from the in-game Live Client Data API."""

        now = time.monotonic()
        if now - self._live_champion_at < 2.0:
            return self._live_champion
        self._live_champion_at = now
        state = self._state
        snap = self.live_reader.fetch(
            summoner_hint=self._summoner_identity_hints(),
            my_champion_id_hint=state.my_champion_id if state else 0,
            champion_lookup=self._champion_lookup_tuple,
            item_lookup=self._item_lookup,
            augment_lookup=self._augment_lookup,
        )
        found_id = snap.self_player.champion_id if snap.available and snap.self_player else 0
        self._live_champion = found_id
        return found_id

    def live_snapshot(self, *, force: bool = False) -> LiveGameSnapshot:
        """Return merged read-only live match or champ-select team snapshot."""

        lcu = self._lcu_snapshot()
        phase = str(lcu.get("phase") or "")
        state = self._state

        # During ChampSelect, avoid unnecessary port 2999 timeout and read LCU teams.
        if phase == "ChampSelect" and state is not None:
            return champ_select_live_snapshot(
                state,
                champion_by_id=self._champion_by_id_tuple,
                summoner_name=self._summoner_name,
            )

        # In-game (including GameStart loading transition) or when LCU is disconnected:
        # query local Live Client Data (throttled to <= 1 req/s).
        if lcu.get("in_game") or not lcu.get("connected"):
            live_snap = self.live_reader.fetch(
                summoner_hint=self._summoner_identity_hints(),
                my_champion_id_hint=state.my_champion_id if state else 0,
                champion_lookup=self._champion_lookup_tuple,
                item_lookup=self._item_lookup,
                augment_lookup=self._augment_lookup,
                force=force,
            )
            if live_snap.available:
                if live_snap.self_player and live_snap.self_player.champion_id:
                    self._live_champion = live_snap.self_player.champion_id
                    self._live_champion_at = time.monotonic()
                return self._attach_death_recap_ocr(live_snap)
            # During GameStart loading before port 2999 comes up, keep champ-select
            # team info visible instead of flashing an empty state.
            if phase == "GameStart" and state is not None:
                return champ_select_live_snapshot(
                    state,
                    champion_by_id=self._champion_by_id_tuple,
                    summoner_name=self._summoner_name,
                )
            return live_snap

        return LiveGameSnapshot(
            available=False,
            in_game=False,
            source="none",
            updated_at=time.time(),
            error="当前未在选人或对局中",
        )

    def _attach_death_recap_ocr(self, snap: LiveGameSnapshot) -> LiveGameSnapshot:
        """Attach cached Left-Screen Death Recap OCR shares and schedule non-blocking capture while dead."""

        me = snap.self_player
        if not snap.in_game or me is None or (me.deaths <= 0 and snap.last_death_event is None):
            with self._death_recap_lock:
                self._death_recap_cache = None
                self._death_recap_key = (0, 0)
                self._death_recap_tries = 0
            return snap

        death_key = (me.champion_id, max(me.deaths, 1 if snap.last_death_event else 0))
        enemy_names = tuple(p.champion_name for p in snap.enemy_team.players if p.champion_name)
        should_spawn = False

        with self._death_recap_lock:
            if death_key != self._death_recap_key:
                self._death_recap_key = death_key
                self._death_recap_cache = None
                self._death_recap_tries = 0
            cached = self._death_recap_cache
            now_mono = time.monotonic()
            if (
                cached is None
                and me.is_dead
                and self.settings.settings.vision.enabled
                and not self._death_recap_busy
                and self._death_recap_tries < 3
                and (now_mono - self._death_recap_last_try) >= 2.2
            ):
                self._death_recap_busy = True
                self._death_recap_tries += 1
                self._death_recap_last_try = now_mono
                should_spawn = True

        if should_spawn:
            threading.Thread(
                target=self._run_death_recap_ocr_worker,
                args=(death_key, enemy_names),
                name="death-recap-ocr",
                daemon=True,
            ).start()

        return replace(snap, death_recap_ocr=cached) if cached is not None else snap

    def _run_death_recap_ocr_worker(
        self,
        expected_key: tuple[int, int],
        enemy_names: tuple[str, ...],
    ) -> None:
        acquired = self._scan_lock.acquire(blocking=False)
        if not acquired:
            with self._death_recap_lock:
                self._death_recap_busy = False
            return
        capture = None
        try:
            from src.vision.capture import CaptureError, ScreenCapture
            from src.vision.death_recap import capture_left_death_recap
            from src.vision.ocr_engine import OCRError, RapidOCREngine

            capture = ScreenCapture()
            if self._ocr is None:
                self._ocr = RapidOCREngine(min_confidence=self.settings.settings.vision.ocr_min_confidence)
            profile = capture_left_death_recap(capture, self._ocr, enemy_names=enemy_names)
            if profile.available:
                with self._death_recap_lock:
                    if self._death_recap_key == expected_key:
                        self._death_recap_cache = profile
                        self._live_build_cache.clear()
        except (CaptureError, OCRError) as exc:
            log.debug("Left death recap OCR skipped: %s", exc)
        except Exception:
            log.debug("Left death recap OCR failed", exc_info=True)
        finally:
            if capture is not None:
                capture.close()
            self._scan_lock.release()
            with self._death_recap_lock:
                self._death_recap_busy = False

    def _parse_augment_names(self, raw_augments: str | list[str] | tuple[str, ...] | None) -> tuple[str, ...]:
        if raw_augments is None:
            return ()
        tokens: list[str] = []
        if isinstance(raw_augments, (list, tuple)):
            tokens = [str(item).strip() for item in raw_augments if str(item).strip()]
        else:
            text = str(raw_augments).strip()
            if text:
                tokens = [tok.strip() for tok in re.split(r"[,，;；]+", text) if tok.strip()]
        names: list[str] = []
        for token in tokens:
            try:
                aug = self.repo.get_augment(int(token))
                if aug:
                    names.append(aug.name)
                    continue
            except ValueError:
                pass
            found = self.matcher.match_augment(token)
            names.append(found.augment.name if found else token)
        return tuple(dict.fromkeys(names))

    def _live_build_for_snapshot(
        self,
        snap: LiveGameSnapshot,
        *,
        champion: str | int | None = None,
        augments: str | list[str] | tuple[str, ...] | None = None,
        style: str = "",
    ) -> tuple[dict[str, Any] | None, int]:
        resolved = self._resolve_champion(champion) if champion not in (None, "") else None
        if resolved is not None:
            resolved_cid = resolved.id
        elif snap.self_player and snap.self_player.champion_id > 0:
            resolved_cid = snap.self_player.champion_id
        elif self._state and self._state.my_champion_id > 0:
            resolved_cid = self._state.my_champion_id
        else:
            resolved_cid = 0

        if resolved_cid <= 0:
            return None, 0

        augment_names = self._parse_augment_names(augments)
        style_key = str(style or "").strip()
        cache_key = (
            self.epoch,
            resolved_cid,
            snap.source,
            snap.in_game,
            int(snap.current_gold // 50),
            tuple(
                (p.champion_id, tuple((i.id, i.count) for i in p.items), p.kills, p.deaths, p.assists)
                for p in snap.my_team.players
            ),
            tuple(
                (p.champion_id, tuple((i.id, i.count) for i in p.items), p.kills, p.deaths, p.assists)
                for p in snap.enemy_team.players
            ),
            snap.enemy_team.hidden_count,
            snap.last_death_event.event_id if snap.last_death_event else -1,
            (
                round(snap.death_recap_ocr.physical_share, 2),
                round(snap.death_recap_ocr.magic_share, 2),
                round(snap.death_recap_ocr.true_share, 2),
            )
            if (snap.death_recap_ocr and snap.death_recap_ocr.available)
            else None,
            augment_names,
            style_key,
        )
        cached = self._live_build_cache.get(cache_key)
        if cached is not None:
            return cached, resolved_cid

        rec = recommend_build(
            snap,
            self.repo,
            champion_id=resolved_cid,
            selected_augments=augment_names,
            preferred_style=style_key or None,
        )
        payload = _build_recommendation_json(rec)
        if len(self._live_build_cache) > 64:
            self._live_build_cache.clear()
        if payload is not None:
            self._live_build_cache[cache_key] = payload
        return payload, resolved_cid

    def live(
        self,
        *,
        include_build: bool = False,
        champion: str | int | None = None,
        augments: str | list[str] | tuple[str, ...] | None = None,
        style: str = "",
        force: bool = False,
    ) -> dict[str, Any]:
        snap = self.live_snapshot(force=force)
        result: dict[str, Any] = {
            "ok": True,
            "server_time": time.time(),
            "live": _live_snapshot_json(snap),
        }
        if include_build:
            rec_json, resolved_cid = self._live_build_for_snapshot(
                snap,
                champion=champion,
                augments=augments,
                style=style,
            )
            result["recommendation"] = rec_json
            result["baseline_build"] = _build_json(self.repo.get_build(resolved_cid)) if resolved_cid else None
        return result

    def live_build(
        self,
        *,
        champion: str | int | None = None,
        augments: str | list[str] | tuple[str, ...] | None = None,
        style: str = "",
        force: bool = False,
    ) -> dict[str, Any]:
        return self.live(
            include_build=True,
            champion=champion,
            augments=augments,
            style=style,
            force=force,
        )

    def mmr(self, *, refresh: bool = False) -> dict[str, Any]:
        """Return read-only ARAM: Mayhem estimated MMR for both teams."""

        if not self.settings.settings.mmr.enabled:
            return {
                "ok": True,
                "server_time": time.time(),
                "mmr": _match_mmr_json(
                    MatchMMRSnapshot(available=False, error="隐藏分估算功能已在设置中关闭")
                ),
            }
        lcu = self._lcu_snapshot()
        phase = str(lcu.get("phase") or "")
        with self._lcu_lock:
            client = self._client
            gameflow = self._gameflow_session
            select = self._champ_select_session
            self_puuid = self._summoner_puuid
            self_hints = self._summoner_identity_hints()

        live_snap: LiveGameSnapshot | None = None
        if lcu.get("in_game") or not lcu.get("connected"):
            live_snap = self.live_reader.fetch(
                summoner_hint=self_hints,
                my_champion_id_hint=self._state.my_champion_id if self._state else 0,
                champion_lookup=self._champion_lookup_tuple,
                item_lookup=self._item_lookup,
                augment_lookup=self._augment_lookup,
            )

        roster = build_mmr_roster(
            gameflow,
            select,
            live_snap,
            phase=phase,
            self_puuid=self_puuid,
            self_hints=self_hints,
            champion_by_id=self._champion_by_id_tuple,
            augment_lookup=self._augment_lookup,
        )
        provider = LocalLCUProvider(client) if client is not None else None
        err = ""
        if not roster.available:
            err = str(lcu.get("error") or (live_snap.error if live_snap else "") or "当前未在选人或对局中")
        snap = self.mmr_tracker.snapshot(roster, provider, refresh=refresh, error=err)
        snap = enrich_match_mmr_with_augments(
            snap,
            (*roster.my_team, *roster.enemy_team),
            self.repo,
            self.matcher,
        )
        return {
            "ok": True,
            "server_time": time.time(),
            "mmr": _match_mmr_json(snap),
        }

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
                self._summoner_puuid = ""
                self._summoner_hints = ()
                self._gameflow_session = None
                self._champ_select_session = None
                try:
                    summoner = self._client.current_summoner() or {}
                    display_name = str(summoner.get("displayName") or "").strip()
                    game_name = str(summoner.get("gameName") or "").strip()
                    tag_line = str(summoner.get("tagLine") or "").strip()
                    raw_summoner = str(summoner.get("summonerName") or "").strip()
                    self._summoner_puuid = str(summoner.get("puuid") or "").strip()
                    self._summoner_name = display_name or game_name or raw_summoner
                    hints: list[str] = []
                    for candidate in (
                        f"{game_name}#{tag_line}" if game_name and tag_line else "",
                        display_name,
                        game_name,
                        raw_summoner,
                    ):
                        if candidate and candidate not in hints:
                            hints.append(candidate)
                    self._summoner_hints = tuple(hints)
                except LCUError:
                    pass
            assert self._client is not None
            try:
                phase = self._client.phase()
                session = self._client.gameflow_session()
                self._gameflow_session = session
                queue = parse_queue_info(session)
                if queue.queue_id or queue.queue_name or queue.game_mode:
                    self._queue = queue
                else:
                    queue = self._queue
                if phase == "ChampSelect":
                    select = self._client.champ_select_session()
                    self._champ_select_session = select
                    self._state = parse_champ_select(select, phase=phase, queue=queue)
                elif phase in _IDLE_PHASES:
                    self._champ_select_session = None
                    self._state = None
                    self._live_champion = 0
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
        in_game = bool(lcu.get("in_game"))
        live_id = self._live_champion_id() if (in_game or not lcu.get("connected")) else 0
        if in_game or (live_id and not (state and state.my_champion_id)):
            my_id = live_id or (state.my_champion_id if state else 0)
        else:
            my_id = (state.my_champion_id if state else 0) or live_id
        my_summary = self._summary(my_id, 5) if my_id else None
        if live_id and (state is None or state.my_champion_id != live_id):
            # Prefer real in-game champion over stale champ-select state.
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
            self._live_build_cache.clear()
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
                if path == "/live":
                    include_build = (query.get("include_build") or ["0"])[0].lower() in ("1", "true", "yes")
                    champion = (query.get("champion") or query.get("name") or [""])[0]
                    augments = (query.get("augments") or [""])[0]
                    style = (query.get("style") or [""])[0]
                    return self._send(
                        200,
                        service.live(
                            include_build=include_build,
                            champion=champion or None,
                            augments=augments,
                            style=style,
                        ),
                    )
                if path == "/live/build":
                    champion = (query.get("champion") or query.get("name") or [""])[0]
                    augments = (query.get("augments") or [""])[0]
                    style = (query.get("style") or [""])[0]
                    return self._send(
                        200,
                        service.live_build(
                            champion=champion or None,
                            augments=augments,
                            style=style,
                        ),
                    )
                if path == "/mmr":
                    refresh = (query.get("refresh") or ["0"])[0].lower() in ("1", "true", "yes")
                    return self._send(200, service.mmr(refresh=refresh))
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
                if path == "/live/build":
                    return self._send(
                        200,
                        service.live_build(
                            champion=body.get("champion"),
                            augments=body.get("augments"),
                            style=str(body.get("style") or ""),
                        ),
                    )
                if path == "/mmr/refresh":
                    return self._send(200, service.mmr(refresh=True))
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
        service.live_reader.close()
        service.mmr_tracker.close()
        service.repo.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
