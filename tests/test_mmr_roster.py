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
