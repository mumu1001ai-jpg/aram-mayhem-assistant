"""Unit tests for the pure ARAM: Mayhem (2400/KIWI) hidden MMR estimator."""

from __future__ import annotations

from src.data.models import PlayerMMR
from src.mmr.estimator import (
    MayhemMatchRecord,
    compute_balance,
    estimate_player_mmr,
    extract_mayhem_matches,
    parse_rank_info,
    summarize_team_mmr,
)


def test_parse_rank_info_supports_solo_flex_fallback_apex_and_unranked() -> None:
    solo_payload = {
        "queueMap": {
            "RANKED_SOLO_5x5": {"tier": "EMERALD", "division": "IV", "leaguePoints": 50, "wins": 60, "losses": 40},
            "RANKED_FLEX_SR": {"tier": "DIAMOND", "division": "I", "leaguePoints": 10},
        }
    }
    r_solo = parse_rank_info(solo_payload)
    assert r_solo.is_ranked is True
    assert r_solo.queue_type == "RANKED_SOLO_5x5"
    assert r_solo.label == "翡翠IV 50LP"
    # Emerald IV (2130) + LP (~31) + positive WR tilt (~+14)
    assert 2150 <= r_solo.anchor <= 2200

    flex_only_payload = {
        "queues": [
            {"queueType": "RANKED_SOLO_5x5", "tier": "NONE"},
            {"queueType": "RANKED_FLEX_SR", "tier": "GOLD", "division": "II", "leaguePoints": 0},
        ]
    }
    r_flex = parse_rank_info(flex_only_payload)
    assert r_flex.is_ranked is True
    assert r_flex.queue_type == "RANKED_FLEX_SR"
    # Gold II (1760) - Flex penalty (50) = 1710
    assert r_flex.anchor == 1710

    master_payload = {
        "queueMap": {"RANKED_SOLO_5x5": {"tier": "MASTER", "division": "I", "leaguePoints": 200}}
    }
    r_master = parse_rank_info(master_payload)
    assert r_master.label == "大师 200LP"
    assert r_master.anchor >= 2900

    r_none = parse_rank_info({})
    assert r_none.is_ranked is False
    assert r_none.label == "无排位"
    assert r_none.anchor == 1500


def test_extract_mayhem_matches_filters_strictly_to_2400_kiwi_and_excludes_remakes() -> None:
    puuid = "p-self-1"
    payload = {
        "games": {
            "games": [
                # Classic ARAM (450) -> MUST be excluded!
                {
                    "gameId": 100,
                    "queueId": 450,
                    "gameMode": "ARAM",
                    "gameDuration": 900,
                    "gameCreation": 1000,
                    "participants": [{"participantId": 1, "championId": 157, "stats": {"win": True}}],
                },
                # Ranked Solo (420) -> MUST be excluded!
                {
                    "gameId": 101,
                    "queueId": 420,
                    "gameMode": "CLASSIC",
                    "gameDuration": 1800,
                    "gameCreation": 2000,
                    "participants": [{"participantId": 1, "championId": 103, "stats": {"win": True}}],
                },
                # Mayhem remake (<210s) -> MUST be excluded!
                {
                    "gameId": 102,
                    "queueId": 2400,
                    "gameMode": "KIWI",
                    "gameDuration": 160,
                    "gameCreation": 3000,
                    "participants": [{"participantId": 1, "championId": 157, "stats": {"win": False}}],
                },
                # Valid Mayhem by queueId with 10-player participantIdentities
                {
                    "gameId": 103,
                    "queueId": 2400,
                    "gameMode": "ARAM",
                    "gameDuration": 820,
                    "gameCreation": 4000,
                    "participantIdentities": [
                        {"participantId": 2, "player": {"puuid": "other"}},
                        {"participantId": 7, "player": {"puuid": puuid}},
                    ],
                    "participants": [
                        {"participantId": 2, "championId": 1, "stats": {"win": False}},
                        {"participantId": 7, "championId": 157, "stats": {"win": True, "kills": 10}},
                    ],
                },
                # Duplicate gameId 103 -> deduplicated
                {
                    "gameId": 103,
                    "queueId": 2400,
                    "gameMode": "KIWI",
                    "gameDuration": 820,
                    "gameCreation": 4000,
                    "participants": [{"participantId": 1, "championId": 157, "stats": {"win": True}}],
                },
                # Valid Mayhem by gameMode KIWI with single participant summary
                {
                    "gameId": 104,
                    "queueId": 0,
                    "gameMode": "KIWI",
                    "gameDuration": 760,
                    "gameCreation": 5000,
                    "participants": [{"participantId": 1, "championId": 103, "stats": {"win": False}}],
                },
            ]
        }
    }
    matches = extract_mayhem_matches(payload, puuid=puuid, limit=30)
    assert [m.game_id for m in matches] == [104, 103]
    assert matches[0].win is False
    assert matches[1].win is True


def test_estimate_player_mmr_scales_shrinks_and_handles_hidden_or_zero_samples() -> None:
    unranked = parse_rank_info(None, base_mmr=1500)

    hidden = estimate_player_mmr(unranked, (), is_hidden=True)
    assert hidden["status"] == "hidden"
    assert hidden["mmr"] == 1500
    assert hidden["confidence"] == "low"
    assert "默认1500" in hidden["status_label"]

    no_sample = estimate_player_mmr(unranked, (), is_hidden=False, scanned_games=20)
    assert no_sample["status"] == "no_sample"
    assert no_sample["mmr"] is None
    assert "近20场无海斗" in no_sample["status_label"]
    assert no_sample["diagnostic"]

    # Tiny sample 2W-0L must NOT spike absurdly high
    two_wins = [MayhemMatchRecord(game_id=i, created_ms=i * 1000, duration_s=800, win=True) for i in (2, 1)]
    est_small = estimate_player_mmr(unranked, two_wins)
    assert est_small["confidence"] == "low"
    assert 1510 <= est_small["mmr"] <= 1620
    assert est_small["mmr_low"] < est_small["mmr"] < est_small["mmr_high"]

    # Balanced 15W-15L stays close to 1500
    balanced = [
        MayhemMatchRecord(game_id=i, created_ms=(30 - i) * 1000, duration_s=800, win=(i % 2 == 0))
        for i in range(30)
    ]
    est_even = estimate_player_mmr(unranked, balanced)
    assert est_even["confidence"] == "high"
    assert 1470 <= est_even["mmr"] <= 1530

    # Strong 22W-8L (73.3% WR) climbs strongly above 1500
    strong = [
        MayhemMatchRecord(game_id=i, created_ms=(30 - i) * 1000, duration_s=800, win=(i < 22))
        for i in range(30)
    ]
    est_strong = estimate_player_mmr(unranked, strong)
    assert est_strong["mmr"] >= 1650
    assert est_strong["mayhem_streak"] >= 5

    # Ranked Emerald player maintains high prior
    emerald = parse_rank_info({"queueMap": {"RANKED_SOLO_5x5": {"tier": "EMERALD", "division": "IV", "leaguePoints": 0}}})
    est_em = estimate_player_mmr(emerald, balanced)
    assert 1950 <= est_em["mmr"] <= 2070


def test_team_arithmetic_average_includes_hidden_default_and_excludes_no_sample() -> None:
    my_players = [
        PlayerMMR(key="a1", display_name="P1#1", mmr=1800, status="ok", is_self=True),
        PlayerMMR(key="a2", display_name="P2#1", mmr=1600, status="cached"),
        PlayerMMR(key="a3", display_name="P3#1", mmr=1500, status="hidden"),
        PlayerMMR(key="a4", display_name="P4#1", mmr=None, status="no_sample"),
        PlayerMMR(key="a5", display_name="P5#1", mmr=None, status="error"),
    ]
    enemy_players = [
        PlayerMMR(key="e1", display_name="E1#1", mmr=1500, status="ok", is_enemy=True),
        PlayerMMR(key="e2", display_name="E2#1", mmr=1700, status="ok", is_enemy=True),
    ]
    my_team = summarize_team_mmr("ORDER", my_players, is_enemy=False)
    enemy_team = summarize_team_mmr("CHAOS", enemy_players, is_enemy=True, hidden_count=3)

    # Hidden defaults to 1500 and counts in team average: (1800 + 1600 + 1500) / 3 = 1633.3
    assert my_team.average_mmr == 1633.3
    assert my_team.valid_count == 3
    assert my_team.total_count == 5
    # Valid ok/cached players sorted descending above hidden/no_sample/error
    assert [p.key for p in my_team.players[:2]] == ["a1", "a2"]

    assert enemy_team.average_mmr == 1600.0
    assert enemy_team.valid_count == 2
    assert enemy_team.total_count == 5

    diff, label = compute_balance(my_team, enemy_team)
    assert diff == 33.3
    assert label == "势均力敌"

    empty_team = summarize_team_mmr("CHAOS", [], is_enemy=True, hidden_count=5)
    assert empty_team.average_mmr is None
    diff2, label2 = compute_balance(my_team, empty_team)
    assert diff2 is None
    assert label2 == "样本不足"


def test_extract_mayhem_matches_falls_back_to_summoner_id_and_riot_id() -> None:
    payload = {
        "games": {
            "games": [
                {
                    "gameId": 201,
                    "queueId": 2400,
                    "gameMode": "KIWI",
                    "gameDuration": 720,
                    "participantIdentities": [
                        {"participantId": 1, "player": {"summonerId": 999, "gameName": "Other", "tagLine": "1"}},
                        {"participantId": 5, "player": {"summonerId": 12345, "gameName": "Alice", "tagLine": "CN1"}},
                    ],
                    "participants": [
                        {"participantId": 1, "stats": {"win": False}},
                        {"participantId": 5, "stats": {"win": True}},
                    ],
                },
                {
                    "gameId": 202,
                    "queueId": 2400,
                    "gameMode": "KIWI",
                    "gameDuration": 800,
                    "participantIdentities": [
                        {"participantId": 2, "player": {"gameName": "Alice", "tagLine": "CN1"}},
                        {"participantId": 3, "player": {"gameName": "Bob", "tagLine": "CN1"}},
                    ],
                    "participants": [
                        {"participantId": 2, "stats": {"win": False}},
                        {"participantId": 3, "stats": {"win": True}},
                    ],
                },
            ]
        }
    }
    matches = extract_mayhem_matches(payload, puuid="missing-in-payload", summoner_id=12345, riot_id="Alice#CN1")
    assert [m.game_id for m in matches] == [202, 201]
    assert matches[0].win is False
    assert matches[1].win is True
