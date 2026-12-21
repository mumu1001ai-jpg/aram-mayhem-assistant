"""Unit tests for MMRTracker async execution, caching, cooldown, and LCU 403 privacy handling."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from src.data.models import PlayerMMR
from src.lcu.connector import LCUAuthError, LCUClient, LCUCredentials
from src.lcu.mmr_roster import RosterMember, RosterSnapshot
from src.mmr.cache import MMRCache
from src.mmr.service import MMRTracker


class _FakeProvider:
    def __init__(self, scores: dict[str, int | None]) -> None:
        self.scores = scores
        self.calls: list[str] = []

    def fetch_player(self, member: RosterMember, *, sample_matches: int, base_mmr: int):
        self.calls.append(member.puuid)
        val = self.scores.get(member.puuid)
        if val is None:
            return (
                PlayerMMR(
                    key=member.key,
                    puuid=member.puuid,
                    display_name=member.display_name,
                    champion_id=member.champion_id,
                    champion_name=member.champion_name,
                    team=member.team,
                    is_self=member.is_self,
                    is_enemy=member.is_enemy,
                    mmr=None,
                    status="hidden",
                    status_label="战绩隐藏",
                    updated_at=time.time(),
                ),
                True,
            )
        return (
            PlayerMMR(
                key=member.key,
                puuid=member.puuid,
                display_name=member.display_name,
                champion_id=member.champion_id,
                champion_name=member.champion_name,
                team=member.team,
                is_self=member.is_self,
                is_enemy=member.is_enemy,
                mmr=val,
                status="ok",
                status_label="海斗 18 场",
                confidence="high",
                mayhem_games=18,
                mayhem_win_rate=0.61,
                updated_at=time.time(),
            ),
            True,
        )


def test_mmr_tracker_fetches_caches_excludes_hidden_and_respects_cooldown(tmp_path: Path) -> None:
    cache = MMRCache(tmp_path / "mmr.sqlite3")
    tracker = MMRTracker(
        cache,
        sample_matches=30,
        concurrency=2,
        request_interval=0.0,
        refresh_cooldown_seconds=10.0,
    )
    provider = _FakeProvider({"p1": 1800, "p2": 1600, "e1": None, "e2": 1650})
    roster = RosterSnapshot(
        available=True,
        in_game=True,
        source="live_and_lcu",
        game_id=42,
        my_team=(
            RosterMember(key="p1", puuid="p1", display_name="我#1", champion_name="亚索", team="ORDER", is_self=True),
            RosterMember(key="p2", puuid="p2", display_name="友#1", champion_name="墨菲特", team="ORDER"),
        ),
        enemy_team=(
            RosterMember(key="e1", puuid="e1", display_name="敌1#1", champion_name="阿狸", team="CHAOS", is_enemy=True),
            RosterMember(key="e2", puuid="e2", display_name="敌2#1", champion_name="金克丝", team="CHAOS", is_enemy=True),
        ),
    )

    try:
        first = tracker.snapshot(roster, provider)
        assert first.available is True
        assert first.loading is True

        # Wait briefly for background batch to complete
        deadline = time.time() + 3.0
        snap = first
        while snap.loading and time.time() < deadline:
            time.sleep(0.03)
            snap = tracker.snapshot(roster, provider)

        assert snap.loading is False
        assert snap.progress_done == 4
        assert snap.my_team.average_mmr == 1700.0
        assert snap.my_team.valid_count == 2
        assert snap.enemy_team.average_mmr == 1650.0
        assert snap.enemy_team.valid_count == 1  # hidden e1 excluded!
        assert snap.mmr_diff == 50.0
        assert snap.balance_label == "我方小优"
        assert len(provider.calls) == 4

        # Second call reuses in-memory/cache without hitting provider
        tracker.snapshot(roster, provider)
        assert len(provider.calls) == 4

        # First manual refresh triggers re-fetch; immediate second refresh hits cooldown
        ref1 = tracker.snapshot(roster, provider, refresh=True)
        assert ref1.loading is True
        ref2 = tracker.snapshot(roster, provider, refresh=True)
        assert ref2.refresh_cooldown_left > 0.0
    finally:
        tracker.close()


class _FakeResp:
    def __init__(self, status_code: int, payload=None) -> None:
        self.status_code = status_code
        self.content = b"{}" if payload is not None else b""
        self.ok = 200 <= status_code < 300
        self._payload = payload

    def json(self):
        return self._payload


def test_lcu_get_raw_treats_403_as_privacy_not_auth_failure() -> None:
    client = LCUClient(LCUCredentials(port=12345, token="secret"))
    try:
        client._session.request = lambda *a, **kw: _FakeResp(403)  # type: ignore[method-assign]
        code, data = client.match_history_raw("private-puuid")
        assert code == 403
        assert data is None

        client._session.request = lambda *a, **kw: _FakeResp(401)  # type: ignore[method-assign]
        with pytest.raises(LCUAuthError):
            client.match_history_raw("private-puuid")
    finally:
        client.close()
