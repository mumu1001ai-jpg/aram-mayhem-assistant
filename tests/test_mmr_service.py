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
                    mmr=base_mmr,
                    status="hidden",
                    status_label=f"隐藏·默认{base_mmr}",
                    confidence="low",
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
        # Hidden e1 defaults to 1500 -> (1500 + 1650) / 2 = 1575.0
        assert snap.enemy_team.average_mmr == 1575.0
        assert snap.enemy_team.valid_count == 2
        assert snap.mmr_diff == 125.0
        assert snap.balance_label == "我方优势"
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


def test_local_lcu_provider_rescues_puuid_detects_private_and_retries_small_page() -> None:
    from unittest.mock import MagicMock

    from src.mmr.provider import LocalLCUProvider

    # 1) Missing PUUID rescued by summoner_by_name + HTTP 200 privacy=PRIVATE -> hidden default 1500
    c1 = MagicMock()
    c1.summoner_by_name.return_value = {"puuid": "rescued-1", "gameName": "玩家甲", "tagLine": "CN1"}
    c1.ranked_stats.return_value = {}
    c1.match_history_raw.return_value = (200, {"privacy": "PRIVATE", "games": {"games": []}})
    p1, cacheable1 = LocalLCUProvider(c1).fetch_player(
        RosterMember(key="玩家甲#cn1", puuid="", riot_id="玩家甲#CN1", display_name="玩家甲#CN1"),
        sample_matches=30,
        base_mmr=1500,
    )
    assert cacheable1 is True
    assert p1.puuid == "rescued-1"
    assert p1.status == "hidden"
    assert p1.mmr == 1500
    assert p1.counts_for_average is True
    assert "PRIVATE" in p1.diagnostic

    # 2) HTTP 400 on end_index=49 retries end_index=19; HTTP 429 retries once
    calls: list[tuple[int, int]] = []

    def flaky_history(_puuid: str, beg_index: int = 0, end_index: int = 49):
        calls.append((beg_index, end_index))
        if len(calls) == 1:
            return 429, None
        if len(calls) == 2:
            return 400, None
        return 200, {
            "games": {
                "games": [
                    {"gameId": 1, "queueId": 2400, "gameMode": "KIWI", "gameDuration": 700, "participants": [{"participantId": 1, "stats": {"win": True}}]}
                ]
            }
        }

    c2 = MagicMock()
    c2.ranked_stats.return_value = {}
    c2.match_history_raw.side_effect = flaky_history
    p2, cacheable2 = LocalLCUProvider(c2).fetch_player(
        RosterMember(key="p2", puuid="p2", riot_id="乙#1", display_name="乙#1"),
        sample_matches=30,
        base_mmr=1500,
    )
    assert cacheable2 is True
    assert p2.status == "ok"
    assert p2.mayhem_games == 1
    assert calls == [(0, 49), (0, 49), (0, 19)]

    # 3) Riot ID lookup uses /alias/lookup (summoner_by_riot_id), and HTTP 200 empty games on 0..49 retries 0..19
    calls3: list[tuple[int, int]] = []

    def empty_then_ok(_puuid: str, beg_index: int = 0, end_index: int = 49):
        calls3.append((beg_index, end_index))
        if end_index == 49:
            return 200, {"games": {"games": []}}
        return 200, {
            "games": {
                "games": [
                    {"gameId": 9, "queueId": 2400, "gameMode": "KIWI", "gameDuration": 650, "participants": [{"participantId": 1, "stats": {"win": True}}]}
                ]
            }
        }

    c3 = MagicMock()
    c3.summoner_by_riot_id.return_value = {"puuid": "alias-puuid", "gameName": "国服玩家", "tagLine": "88888"}
    c3.ranked_stats.return_value = {}
    c3.match_history_raw.side_effect = empty_then_ok
    p3, cacheable3 = LocalLCUProvider(c3).fetch_player(
        RosterMember(key="国服玩家#88888", puuid="", riot_id="国服玩家 #88888", display_name="国服玩家#88888"),
        sample_matches=30,
        base_mmr=1500,
    )
    assert cacheable3 is True
    assert p3.puuid == "alias-puuid"
    assert p3.status == "ok"
    assert calls3 == [(0, 49), (0, 19)]
    c3.summoner_by_riot_id.assert_called_once_with("国服玩家", "88888")

    # 4) Transient 0-game empty response is NEVER cached into SQLite as no_sample
    c4 = MagicMock()
    c4.ranked_stats.return_value = {}
    c4.match_history_raw.return_value = (200, {"games": {"games": []}})
    p4, cacheable4 = LocalLCUProvider(c4).fetch_player(
        RosterMember(key="p4", puuid="p4", riot_id="丙#1", display_name="丙#1"),
        sample_matches=30,
        base_mmr=1500,
    )
    assert p4.status == "no_sample"
    assert cacheable4 is False


def test_mmr_tracker_uses_riot_id_cache_fallback_when_live_only(tmp_path: Path) -> None:
    cache = MMRCache(tmp_path / "mmr.sqlite3")
    tracker = MMRTracker(cache, sample_matches=30, concurrency=2, request_interval=0.0)
    try:
        cache.put(
            PlayerMMR(
                key="p1",
                puuid="p1",
                riot_id="已知玩家#CN1",
                display_name="已知玩家#CN1",
                mmr=1820,
                status="ok",
                status_label="海斗 14 场",
                confidence="medium",
                mayhem_games=14,
                mayhem_win_rate=0.57,
                updated_at=time.time(),
            ),
            sample_limit=30,
        )
        live_only_roster = RosterSnapshot(
            available=True,
            in_game=True,
            source="live_only",
            my_team=(
                RosterMember(
                    key="已知玩家#cn1",
                    puuid="",
                    riot_id="已知玩家#CN1",
                    display_name="已知玩家#CN1",
                    champion_name="亚索",
                    is_self=True,
                ),
            ),
        )
        snap = tracker.snapshot(live_only_roster, provider=None)
        assert snap.my_team.players[0].mmr == 1820
        assert snap.my_team.players[0].status == "cached"
        assert snap.my_team.players[0].puuid == "p1"
        assert snap.my_team.average_mmr == 1820.0
    finally:
        tracker.close()
