"""Dedicated SQLite cache for player MMR estimates.

Kept strictly separate from ``dsh_stats.sqlite3`` so rebuilding the portable
champion/augment dataset never discards cached player lookups.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from ..data.models import PlayerMMR

_SCHEMA = """
CREATE TABLE IF NOT EXISTS player_mmr_cache (
    puuid TEXT PRIMARY KEY,
    riot_id_norm TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT '',
    sample_limit INTEGER NOT NULL DEFAULT 30,
    updated_at REAL NOT NULL
);
"""


def _norm_riot_id(value: str) -> str:
    text = str(value or "").replace("\u200b", "").replace("\ufeff", "").replace("\u3000", " ").strip().casefold()
    if not text:
        return ""
    if "#" in text:
        base, tag = text.split("#", 1)
        return f"{' '.join(base.split())}#{' '.join(tag.split())}"
    return " ".join(text.split())


def _serialize_player(player: PlayerMMR) -> str:
    return json.dumps(
        {
            "riot_id": player.riot_id,
            "summoner_name": player.summoner_name,
            "display_name": player.display_name,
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
            "mayhem_streak": player.mayhem_streak,
            "source": player.source,
            "updated_at": player.updated_at,
            "diagnostic": player.diagnostic,
        },
        ensure_ascii=False,
    )


class MMRCache:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=5.0)
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.executescript(_SCHEMA)
        # Lightweight additive migration for existing v0.8.x cache databases.
        cols = {row[1] for row in self._conn.execute("PRAGMA table_info(player_mmr_cache)").fetchall()}
        if "riot_id_norm" not in cols:
            self._conn.execute("ALTER TABLE player_mmr_cache ADD COLUMN riot_id_norm TEXT NOT NULL DEFAULT ''")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_player_mmr_riot_id ON player_mmr_cache(riot_id_norm)"
        )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    def _decode_row(
        self,
        row: tuple[Any, ...] | None,
        *,
        ttl_seconds: float,
        sample_limit: int,
        ts: float,
    ) -> dict[str, Any] | None:
        if row is None:
            return None
        puuid_col, payload_raw, status, cached_limit, updated_at = row
        if status == "error":
            return None
        effective_ttl = float(ttl_seconds)
        if status in ("hidden", "no_sample"):
            effective_ttl = min(effective_ttl, 300.0)
        if ts - float(updated_at) > effective_ttl:
            return None
        if int(cached_limit) < int(sample_limit):
            return None
        try:
            data = json.loads(payload_raw)
        except (TypeError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        # Upgrade legacy pre-v0.8.4 cached hidden rows (which stored mmr=None) immediately.
        if status == "hidden" and data.get("mmr") is None:
            return None
        if puuid_col and not data.get("puuid"):
            data["puuid"] = str(puuid_col)
        return data

    def get(
        self,
        puuid: str,
        *,
        ttl_seconds: float,
        sample_limit: int,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        key = str(puuid or "").strip()
        if not key:
            return None
        ts = time.time() if now is None else now
        with self._lock:
            row = self._conn.execute(
                "SELECT puuid, payload, status, sample_limit, updated_at FROM player_mmr_cache WHERE puuid = ?",
                (key,),
            ).fetchone()
        return self._decode_row(row, ttl_seconds=ttl_seconds, sample_limit=sample_limit, ts=ts)

    def get_by_riot_id(
        self,
        riot_id: str,
        *,
        ttl_seconds: float,
        sample_limit: int,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Fallback cache hit by Riot ID when LCU is temporarily unavailable (e.g. closed in game)."""

        norm = _norm_riot_id(riot_id)
        if not norm:
            return None
        ts = time.time() if now is None else now
        with self._lock:
            row = self._conn.execute(
                """
                SELECT puuid, payload, status, sample_limit, updated_at
                FROM player_mmr_cache
                WHERE riot_id_norm = ?
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (norm,),
            ).fetchone()
        return self._decode_row(row, ttl_seconds=ttl_seconds, sample_limit=sample_limit, ts=ts)

    def put(self, player: PlayerMMR, *, sample_limit: int) -> None:
        key = str(player.puuid or "").strip()
        if not key or player.status in ("pending", "error", "unrevealed"):
            return
        payload = _serialize_player(player)
        riot_norm = _norm_riot_id(player.riot_id or player.summoner_name or player.display_name)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO player_mmr_cache (puuid, riot_id_norm, payload, status, sample_limit, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(puuid) DO UPDATE SET
                    riot_id_norm = excluded.riot_id_norm,
                    payload = excluded.payload,
                    status = excluded.status,
                    sample_limit = excluded.sample_limit,
                    updated_at = excluded.updated_at
                """,
                (key, riot_norm, payload, player.status, int(sample_limit), float(player.updated_at or time.time())),
            )
            self._conn.commit()
