"""Unit tests for LCU + Live Client MMR roster merging."""

from __future__ import annotations

from src.data.models import LiveGameSnapshot, PlayerSnapshot, TeamSnapshot
from src.lcu.mmr_roster import build_mmr_roster


def test_build_mmr_roster_merges_lcu_puuids_with_chaos_red_side_live_players() -> None:
    gameflow = {
        "gameData": {
            "gameId": 998877,
            "gameMode": "KIWI",
            "queue": {"id": 2400},
            "teamOne": [
                {"puuid": "en-1", "riotId": "敌方一号#CN1", "championId": 103},
                {"puuid": "en-2", "riotId": "敌方二号#CN1", "championId": 222},
            ],
            "teamTwo": [
                {"puuid": "me-1", "riotId": "我方大佬#CN1", "championId": 157},
                {"puuid": "al-2", "riotId": "队友二号#CN1", "championId": 54},
            ],
        }
    }
    live = LiveGameSnapshot(
        available=True,
        in_game=True,
        source="live_client",
        game_mode="KIWI",
        self_player=PlayerSnapshot(
            champion_id=157,
            champion_name="亚索",
            riot_id="我方大佬#CN1",
            team="CHAOS",
            is_self=True,
        ),
        my_team=TeamSnapshot(
            team_id="CHAOS",
            is_enemy=False,
            players=(
                PlayerSnapshot(champion_id=157, champion_name="亚索", riot_id="我方大佬#CN1", team="CHAOS", is_self=True),
                PlayerSnapshot(champion_id=54, champion_name="墨菲特", riot_id="队友二号#CN1", team="CHAOS"),
            ),
        ),
        enemy_team=TeamSnapshot(
            team_id="ORDER",
            is_enemy=True,
            players=(
                PlayerSnapshot(champion_id=103, champion_name="阿狸", riot_id="敌方一号#CN1", team="ORDER", is_enemy=True),
                PlayerSnapshot(champion_id=222, champion_name="金克丝", riot_id="敌方二号#CN1", team="ORDER", is_enemy=True),
            ),
        ),
    )

    roster = build_mmr_roster(gameflow, None, live, phase="InProgress", self_puuid="me-1")
    assert roster.available is True
    assert roster.source == "live_and_lcu"
    assert roster.enemy_hidden_count == 0
    assert [m.puuid for m in roster.my_team] == ["me-1", "al-2"]
    assert roster.my_team[0].is_self is True
    assert roster.my_team[0].champion_name == "亚索"
    assert [m.puuid for m in roster.enemy_team] == ["en-1", "en-2"]
    assert all(m.is_enemy for m in roster.enemy_team)


def test_build_mmr_roster_champ_select_never_fabricates_hidden_enemies() -> None:
    champ_select = {
        "localPlayerCellId": 1,
        "myTeam": [
            {"cellId": 0, "puuid": "ally-0", "gameName": "队友甲", "tagLine": "CN1", "championId": 103},
            {"cellId": 1, "puuid": "self-1", "gameName": "本人", "tagLine": "CN1", "championId": 157},
        ],
        "theirTeam": [
            {"cellId": 5, "championId": 0},
            {"cellId": 6, "championId": 0},
            {"cellId": 7, "championId": 0},
            {"cellId": 8, "championId": 0},
            {"cellId": 9, "championId": 0},
        ],
    }
    roster = build_mmr_roster(
        {"gameData": {"gameMode": "KIWI", "queue": {"id": 2400}}},
        champ_select,
        None,
        phase="ChampSelect",
        self_puuid="self-1",
        champion_by_id=lambda cid: {103: ("阿狸", "Ahri"), 157: ("亚索", "Yasuo")}.get(cid),
    )
    assert roster.available is True
    assert roster.in_game is False
    assert roster.source == "lcu_champ_select"
    assert len(roster.my_team) == 2
    assert roster.my_team[1].is_self is True
    assert roster.enemy_team == ()
    assert roster.enemy_hidden_count == 5


def test_build_mmr_roster_normalizes_whitespace_around_tag() -> None:
    gameflow = {
        "gameData": {
            "gameId": 1001,
            "gameMode": "KIWI",
            "queue": {"id": 2400},
            "teamOne": [{"puuid": "p-space", "riotId": "国服玩家#88888", "championId": 157}],
            "teamTwo": [],
        }
    }
    live = LiveGameSnapshot(
        available=True,
        in_game=True,
        source="live_client",
        game_mode="KIWI",
        my_team=TeamSnapshot(
            team_id="ORDER",
            is_enemy=False,
            players=(PlayerSnapshot(champion_id=157, champion_name="亚索", riot_id="国服玩家\u3000# 88888", team="ORDER", is_self=True),),
        ),
    )
    roster = build_mmr_roster(gameflow, None, live, phase="InProgress", self_puuid="p-space")
    assert roster.my_team[0].puuid == "p-space"


def test_roster_signature_ignores_champion_rerolls_and_pairs_last_unmatched() -> None:
    # 1) Champion swap in ChampSelect must NOT change signature (keeps in-flight MMR lookups alive).
    cs1 = {
        "localPlayerCellId": 0,
        "myTeam": [
            {"cellId": 0, "puuid": "p1", "gameName": "甲", "tagLine": "1", "championId": 157},
            {"cellId": 1, "puuid": "p2", "gameName": "乙", "tagLine": "1", "championId": 103},
        ],
        "theirTeam": [],
    }
    cs2 = {
        "localPlayerCellId": 0,
        "myTeam": [
            {"cellId": 0, "puuid": "p1", "gameName": "甲", "tagLine": "1", "championId": 266},
            {"cellId": 1, "puuid": "p2", "gameName": "乙", "tagLine": "1", "championId": 54},
        ],
        "theirTeam": [],
    }
    r1 = build_mmr_roster(None, cs1, None, phase="ChampSelect", self_puuid="p1")
    r2 = build_mmr_roster(None, cs2, None, phase="ChampSelect", self_puuid="p1")
    assert r1.signature == r2.signature

    # 2) Same-team elimination matches the remaining player even if gameflow omitted name & championId=0.
    gameflow = {
        "gameData": {
            "gameId": 8080,
            "gameMode": "KIWI",
            "queue": {"id": 2400},
            "teamOne": [
                {"puuid": "a1", "riotId": "已知#1", "championId": 157},
                {"puuid": "a2", "championId": 0},
            ],
            "teamTwo": [
                {"puuid": "e1", "riotId": "敌1#1", "championId": 103},
                {"puuid": "e2", "championId": 0},
            ],
        }
    }
    live = LiveGameSnapshot(
        available=True,
        in_game=True,
        source="live_client",
        game_mode="KIWI",
        my_team=TeamSnapshot(
            team_id="ORDER",
            is_enemy=False,
            players=(
                PlayerSnapshot(champion_id=157, champion_name="亚索", riot_id="已知#1", team="ORDER", is_self=True),
                PlayerSnapshot(champion_id=54, champion_name="墨菲特", riot_id="无名队友#2", team="ORDER"),
            ),
        ),
        enemy_team=TeamSnapshot(
            team_id="CHAOS",
            is_enemy=True,
            players=(
                PlayerSnapshot(champion_id=103, champion_name="阿狸", riot_id="敌1#1", team="CHAOS", is_enemy=True),
                PlayerSnapshot(champion_id=1, champion_name="安妮", riot_id="无名对手#2", team="CHAOS", is_enemy=True),
            ),
        ),
    )
    merged = build_mmr_roster(gameflow, None, live, phase="InProgress", self_puuid="a1")
    assert [m.puuid for m in merged.my_team] == ["a1", "a2"]
    assert [m.puuid for m in merged.enemy_team] == ["e1", "e2"]
