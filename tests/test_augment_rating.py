"""Tests for ARAM: Mayhem match augment total/average scoring and MVP ranking."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.dsh_service import VERSION, _match_mmr_json
from src.data.matcher import StatsMatcher
from src.data.models import (
    AugmentSnapshot,
    MatchMMRSnapshot,
    PlayerMMR,
    TeamMMRSummary,
)
from src.data.store import StatsRepository
from src.lcu.mmr_roster import RosterMember
from src.mmr.augment_rating import enrich_match_mmr_with_augments

SEED_PATH = Path(__file__).resolve().parents[1] / "data" / "seed_16.23.json"


def _make_player(key: str, name: str, cid: int, cname: str, *, is_enemy: bool, is_self: bool = False) -> PlayerMMR:
    return PlayerMMR(
        key=key,
        display_name=name,
        champion_id=cid,
        champion_name=cname,
        is_enemy=is_enemy,
        is_self=is_self,
        mmr=1800,
        status="ok",
        status_label="已估算",
        confidence="medium",
    )


def _make_snapshot(
    my_players: tuple[PlayerMMR, ...],
    enemy_players: tuple[PlayerMMR, ...],
    *,
    in_game: bool = True,
) -> MatchMMRSnapshot:
    return MatchMMRSnapshot(
        available=True,
        in_game=in_game,
        source="live_and_lcu" if in_game else "lcu_champ_select",
        my_team=TeamMMRSummary(
            team_id="ORDER",
            is_enemy=False,
            players=my_players,
            average_mmr=1800.0,
            valid_count=len(my_players),
            total_count=len(my_players),
        ),
        enemy_team=TeamMMRSummary(
            team_id="CHAOS",
            is_enemy=True,
            players=enemy_players,
            average_mmr=1800.0,
            valid_count=len(enemy_players),
            total_count=len(enemy_players),
        ),
    )


def test_enrich_match_mmr_scores_ranks_and_crowns_mvp(tmp_path: Path) -> None:
    if not SEED_PATH.exists():
        pytest.skip("bundled seed_16.23.json not available")
    repo = StatsRepository(tmp_path / "seed.sqlite3")
    try:
        repo.import_json_file(SEED_PATH)
        matcher = StatsMatcher(repo)

        # Pick two real champions with populated augment recommendations.
        champs = [c for c in repo.champions() if (s := matcher.champion_summary(c.id, top_n=5)) and len(s.top_augments) >= 3]
        assert len(champs) >= 2
        c1, c2 = champs[0], champs[1]
        s1 = matcher.champion_summary(c1.id, top_n=10)
        s2 = matcher.champion_summary(c2.id, top_n=10)
        assert s1 is not None and s2 is not None

        # c1 gets top 2 augments (unequal count vs c2's 3 weaker augments -> avg still wins!)
        c1_best = s1.top_augments[0].augment
        c1_second = s1.top_augments[1].augment
        all_augs = repo.augments()
        weak_augs = sorted(all_augs, key=lambda a: a.win_rate)[:3]

        p_me = _make_player("p1", "我方大哥#CN1", c1.id, c1.name, is_enemy=False, is_self=True)
        p_ally = _make_player("p2", "未知海克斯队友#CN1", c2.id, c2.name, is_enemy=False)
        p_en1 = _make_player("e1", "敌方低配#CN1", c2.id, c2.name, is_enemy=True)
        p_en2 = _make_player("e2", "敌方暂未选#CN1", c1.id, c1.name, is_enemy=True)

        snap = _make_snapshot((p_me, p_ally), (p_en1, p_en2), in_game=True)
        roster = (
            RosterMember(
                key="p1",
                display_name=p_me.display_name,
                champion_id=c1.id,
                champion_name=c1.name,
                augments=(
                    AugmentSnapshot(id=c1_best.id, name=c1_best.name, rarity=c1_best.rarity),
                    AugmentSnapshot(id=c1_second.id, name=c1_second.name, rarity=c1_second.rarity),
                ),
            ),
            RosterMember(
                key="p2",
                display_name=p_ally.display_name,
                champion_id=c2.id,
                champion_name=c2.name,
                augments=(AugmentSnapshot(id=999999, name="未知测试海克斯", rarity="gold"),),
            ),
            RosterMember(
                key="e1",
                display_name=p_en1.display_name,
                champion_id=c2.id,
                champion_name=c2.name,
                is_enemy=True,
                augments=tuple(AugmentSnapshot(id=a.id, name=a.name, rarity=a.rarity) for a in weak_augs),
            ),
            RosterMember(
                key="e2",
                display_name=p_en2.display_name,
                champion_id=c1.id,
                champion_name=c1.name,
                is_enemy=True,
                augments=(),
            ),
        )

        out = enrich_match_mmr_with_augments(snap, roster, repo, matcher)
        assert out.augment_status == "partial"
        assert out.augment_best_key == "p1"
        assert out.augment_best_name == "我方大哥#CN1"
        assert out.augment_best_champion == c1.name

        me_out = out.my_team.players[0]
        ally_out = out.my_team.players[1]
        en1_out = out.enemy_team.players[0]
        en2_out = out.enemy_team.players[1]

        assert me_out.is_best_augment is True
        assert me_out.augment_rank == 1
        assert len(me_out.augments) == 2
        assert me_out.augment_total_score == pytest.approx(sum(a.score for a in me_out.augments), abs=0.2)
        assert me_out.augment_avg_score is not None
        assert me_out.augment_avg_score > (en1_out.augment_avg_score or 0.0)

        # Unknown augment falls back to neutral 50.0 with no champion sample flag.
        assert ally_out.augments[0].score == 50.0
        assert ally_out.augments[0].has_champion_sample is False
        assert en2_out.augment_avg_score is None
        assert en2_out.augment_rank == 0

        # Team totals, averages, valid counts, and diff match arithmetic expectations.
        assert out.my_team.augment_valid_count == 2
        assert out.enemy_team.augment_valid_count == 1
        expected_my_avg = round(((me_out.augment_avg_score or 0.0) + (ally_out.augment_avg_score or 0.0)) / 2, 1)
        assert out.my_team.augment_avg_score == expected_my_avg
        assert out.augment_diff == round(expected_my_avg - (en1_out.augment_avg_score or 0.0), 1)

        # Full coverage switches status to "ok" and serializes cleanly.
        roster_full = (
            roster[0],
            roster[1],
            roster[2],
            RosterMember(
                key="e2",
                display_name=p_en2.display_name,
                champion_id=c1.id,
                champion_name=c1.name,
                is_enemy=True,
                augments=(AugmentSnapshot(id=weak_augs[0].id, name=weak_augs[0].name, rarity=weak_augs[0].rarity),),
            ),
        )
        full_out = enrich_match_mmr_with_augments(snap, roster_full, repo, matcher)
        assert full_out.augment_status == "ok"

        payload = _match_mmr_json(full_out)
        package_version = json.loads((SEED_PATH.parents[1] / "package.json").read_text(encoding="utf-8"))["version"]
        assert VERSION == package_version
        assert payload["augment_status"] == "ok"
        assert payload["augment_best_key"] == "p1"
        assert payload["augment_best_delta_label"]
        assert payload["my_team"]["players"][0]["is_best_augment"] is True
        assert len(payload["my_team"]["players"][0]["augments"]) == 2
    finally:
        repo.close()


def test_enrich_match_mmr_honest_status_without_augments(repo: StatsRepository, matcher: StatsMatcher) -> None:
    p1 = _make_player("p1", "玩家A#CN1", 157, "亚索", is_enemy=False, is_self=True)
    p2 = _make_player("e1", "敌方B#CN1", 1, "安妮", is_enemy=True)
    roster = (
        RosterMember(key="p1", display_name=p1.display_name, champion_id=157, champion_name="亚索"),
        RosterMember(key="e1", display_name=p2.display_name, champion_id=1, champion_name="安妮", is_enemy=True),
    )

    in_game_out = enrich_match_mmr_with_augments(_make_snapshot((p1,), (p2,), in_game=True), roster, repo, matcher)
    assert in_game_out.augment_status == "unavailable"
    assert in_game_out.augment_diff is None
    assert in_game_out.augment_best_key == ""
    assert "未公开" in in_game_out.augment_note

    cs_out = enrich_match_mmr_with_augments(_make_snapshot((p1,), (p2,), in_game=False), roster, repo, matcher)
    assert cs_out.augment_status == "champ_select"
    assert "选人" in cs_out.augment_note


def test_enrich_match_mmr_tie_breaks_by_total_score(repo: StatsRepository, matcher: StatsMatcher) -> None:
    p1 = _make_player("p1", "单个未知#CN1", 157, "亚索", is_enemy=False, is_self=True)
    p2 = _make_player("p2", "两个未知#CN1", 1, "安妮", is_enemy=True)
    roster = (
        RosterMember(
            key="p1",
            display_name=p1.display_name,
            champion_id=157,
            augments=(AugmentSnapshot(id=990001, name="未知甲", rarity="gold"),),
        ),
        RosterMember(
            key="p2",
            display_name=p2.display_name,
            champion_id=1,
            is_enemy=True,
            augments=(
                AugmentSnapshot(id=990002, name="未知乙", rarity="gold"),
                AugmentSnapshot(id=990003, name="未知丙", rarity="gold"),
            ),
        ),
    )
    out = enrich_match_mmr_with_augments(_make_snapshot((p1,), (p2,), in_game=True), roster, repo, matcher)
    # Both average 50.0, so 2-augment total 100.0 beats 1-augment total 50.0.
    assert out.augment_best_key == "p2"
    assert out.enemy_team.players[0].is_best_augment is True
    assert out.enemy_team.players[0].augment_rank == 1
    assert out.my_team.players[0].augment_rank == 2
