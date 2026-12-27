"""Unit tests for the isolated MMR SQLite cache."""

from __future__ import annotations

import time
from pathlib import Path

from src.data.models import PlayerMMR
from src.mmr.cache import MMRCache


def test_mmr_cache_respects_ttl_shorter_hidden_ttl_and_skips_errors(tmp_path: Path) -> None:
    cache = MMRCache(tmp_path / "mmr_cache.sqlite3")
    try:
        now = time.time()
        ok_player = PlayerMMR(
            key="p1",
            puuid="p1",
            riot_id="玩家甲#1001",
            display_name="玩家甲#1001",
            mmr=1785,
            status="ok",
            status_label="海斗 16 场",
            confidence="high",
            rank_label="翡翠IV",
            mayhem_games=16,
            mayhem_win_rate=0.625,
            updated_at=now,
        )
        cache.put(ok_player, sample_limit=30)

        hit = cache.get("p1", ttl_seconds=1800, sample_limit=30, now=now + 600)
        assert hit is not None
        assert hit["mmr"] == 1785
        # Expired beyond TTL
        assert cache.get("p1", ttl_seconds=1800, sample_limit=30, now=now + 1900) is None
        # Requesting larger sample window invalidates smaller cache
        assert cache.get("p1", ttl_seconds=1800, sample_limit=45, now=now + 10) is None

        # Hidden entries with mmr=1500 use a capped 5-minute TTL
        hidden_player = PlayerMMR(key="p2", puuid="p2", mmr=1500, status="hidden", status_label="隐藏·默认1500", updated_at=now)
        cache.put(hidden_player, sample_limit=30)
        assert cache.get("p2", ttl_seconds=1800, sample_limit=30, now=now + 120) is not None
        assert cache.get("p2", ttl_seconds=1800, sample_limit=30, now=now + 360) is None

        # Legacy hidden entries with mmr=None are invalidated immediately so they upgrade to 1500
        legacy_hidden = PlayerMMR(key="p_old", puuid="p_old", mmr=None, status="hidden", status_label="战绩隐藏", updated_at=now)
        cache.put(legacy_hidden, sample_limit=30)
        assert cache.get("p_old", ttl_seconds=1800, sample_limit=30, now=now + 5) is None

        # Errors must never be cached
        err_player = PlayerMMR(key="p3", puuid="p3", status="error", status_label="查询失败", updated_at=now)
        cache.put(err_player, sample_limit=30)
        assert cache.get("p3", ttl_seconds=1800, sample_limit=30, now=now + 1) is None

        # Fallback lookup by normalized Riot ID (works even when LCU is temporarily closed in game)
        by_rid = cache.get_by_riot_id("玩家甲 # 1001", ttl_seconds=1800, sample_limit=30, now=now + 60)
        assert by_rid is not None
        assert by_rid["mmr"] == 1785
        assert by_rid["puuid"] == "p1"
    finally:
        cache.close()
