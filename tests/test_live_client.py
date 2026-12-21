"""Fixture tests for Riot Live Client Data reader and champ-select live fallback."""

from __future__ import annotations

from pathlib import Path

import pytest
import requests

from src.data.matcher import StatsMatcher
from src.data.models import ChampSelectState, ItemRef
from src.data.store import StatsRepository
from src.lcu.listener import parse_champ_select
from src.lcu.live_client import (
    LiveClientReader,
    _extract_raw_champion_candidates,
    champ_select_live_snapshot,
    parse_live_game,
    parse_playerlist,
)

SEED_PATH = Path(__file__).resolve().parents[1] / "data" / "seed_16.23.json"


def _sample_allgamedata() -> dict:
    return {
        "activePlayer": {
            "riotId": "DemoPlayer#CN1",
            "summonerName": "DemoPlayer",
            "currentGold": 1150.5,
            "level": 9,
            "championStats": {
                "attackDamage": 145.0,
                "abilityPower": 0.0,
                "armor": 68.0,
                "magicResist": 42.0,
                "maxHealth": 1620.0,
                "attackSpeed": 1.35,
                "critChance": 0.5,
                "abilityHaste": 15.0,
            },
        },
        "gameData": {
            "gameMode": "KIWI",
            "gameTime": 420.2,
            "mapNumber": 12,
        },
        "allPlayers": [
            {
                "championName": "疾风剑豪",
                "rawChampionName": "game_character_displayname_Yasuo",
                "riotId": "DemoPlayer#CN1",
                "summonerName": "DemoPlayer",
                "team": "ORDER",
                "level": 9,
                "isDead": False,
                "respawnTimer": 0.0,
                "scores": {"kills": 5, "deaths": 2, "assists": 6, "creepScore": 40},
                "summonerSpells": {
                    "summonerSpellOne": {"displayName": "闪现"},
                    "summonerSpellTwo": {"rawDisplayName": "GeneratedTip_SummonerSpell_SummonerSnowball_DisplayName"},
                },
                "items": [
                    {"itemID": 3006, "displayName": "狂战士胫甲", "count": 1, "price": 1100, "slot": 0, "consumable": False},
                    {"itemID": 3031, "displayName": "无尽之刃", "count": 1, "price": 3400, "slot": 1, "consumable": False},
                ],
            },
            {
                "championName": "九尾妖狐",
                "rawChampionName": "game_character_displayname_Ahri",
                "riotId": "Ally1#CN1",
                "team": "ORDER",
                "level": 9,
                "scores": {"kills": 3, "deaths": 3, "assists": 8},
                "items": [
                    {"itemID": 4645, "displayName": "影焰", "count": 1, "price": 3200, "slot": 0},
                ],
            },
            {
                "championName": "黑暗之女",
                "rawChampionName": "game_character_displayname_Annie",
                "riotId": "Enemy1#CN1",
                "team": "CHAOS",
                "level": 10,
                "scores": {"kills": 8, "deaths": 1, "assists": 4},
                "summonerSpells": {
                    "summonerSpellOne": {"displayName": "闪现"},
                    "summonerSpellTwo": {"displayName": "引燃"},
                },
                "items": [
                    {"itemID": 4645, "displayName": "影焰", "count": 1, "price": 3200, "slot": 0},
                    {"itemID": 2003, "displayName": "生命药水", "count": 1, "price": 50, "slot": 5, "consumable": True},
                ],
            },
        ],
    }


def test_parse_live_game_maps_champions_items_and_self(repo: StatsRepository, matcher: StatsMatcher) -> None:
    def champ_lookup(name: str):
        c = matcher.champion_matcher.by_name(name)
        return (c.id, c.name) if c else None

    def item_lookup(iid: str) -> ItemRef | None:
        item = repo.get_item(iid)
        return None if item.name == item.id and item.total == 0 else item

    snap = parse_live_game(
        _sample_allgamedata(),
        champion_lookup=champ_lookup,
        item_lookup=item_lookup,
        now=1000.0,
    )
    assert snap.available is True
    assert snap.in_game is True
    assert snap.source == "live_client"
    assert snap.game_mode == "KIWI"
    assert snap.current_gold == 1150.5
    assert snap.active_stats is not None
    assert snap.active_stats.crit_chance == 0.5
    assert snap.self_player is not None
    assert snap.self_player.champion_id == 157
    assert snap.self_player.champion_name == "亚索"
    assert snap.self_player.summoner_spells == ("闪现", "标记")
    assert len(snap.my_team.players) == 2
    assert len(snap.enemy_team.players) == 1
    enemy = snap.enemy_team.players[0]
    assert enemy.champion_id == 1
    assert enemy.champion_name == "安妮"
    assert enemy.kda_label == "8/1/4"
    # Consumables are excluded from item_gold
    assert enemy.item_gold == 3200
    assert enemy.items[0].name == "影焰"


def test_parse_playerlist_only_fallback(matcher: StatsMatcher) -> None:
    players = _sample_allgamedata()["allPlayers"]
    snap = parse_playerlist(
        players,
        summoner_hint="DemoPlayer#CN1",
        champion_lookup=lambda n: (c.id, c.name) if (c := matcher.champion_matcher.by_name(n)) else None,
    )
    assert snap.available is True
    assert snap.self_player is not None
    assert snap.self_player.champion_id == 157
    assert len(snap.enemy_team.players) == 1


def test_champ_select_never_fabricates_hidden_enemies() -> None:
    session = {
        "localPlayerCellId": 1,
        "myTeam": [
            {"cellId": 0, "championId": 103},
            {"cellId": 1, "championId": 157},
        ],
        "theirTeam": [
            {"cellId": 5, "championId": 0},
            {"cellId": 6, "championId": 0},
            {"cellId": 7, "championId": 0},
            {"cellId": 8, "championId": 0},
            {"cellId": 9, "championId": 0},
        ],
        "benchChampions": [],
    }
    state = parse_champ_select(session)
    assert state.ally_champion_ids == (103, 157)
    assert state.enemy_champion_ids == ()

    live = champ_select_live_snapshot(
        state,
        champion_by_id=lambda cid: ({103: ("阿狸", "Ahri"), 157: ("亚索", "Yasuo")}.get(cid)),
    )
    assert live.available is True
    assert live.in_game is False
    assert live.source == "lcu_champ_select"
    assert len(live.my_team.players) == 2
    assert live.enemy_team.players == ()
    assert live.enemy_team.hidden_count == 5


class _FakeResponse:
    def __init__(self, status_code: int, payload=None) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class _FakeSession:
    def __init__(self, handler) -> None:
        self.handler = handler
        self.calls: list[str] = []
        self.trust_env = True
        self.verify = True

    def get(self, url: str, **kwargs):
        self.calls.append(url)
        return self.handler(url, kwargs)

    def close(self) -> None:
        pass


def test_live_client_reader_rate_limit_proxy_bypass_and_fallback() -> None:
    payload = _sample_allgamedata()
    session = _FakeSession(lambda url, _kw: _FakeResponse(200, payload))
    reader = LiveClientReader(timeout=0.5, min_interval=1.0, session=session)
    # Loopback must bypass system proxies.
    assert session.trust_env is False

    first = reader.fetch()
    second = reader.fetch()
    assert first.available is True
    assert second is first
    # Throttled: at most 1 request within min_interval
    assert len(session.calls) == 1

    # Fallback to playerlist when allgamedata returns 404
    def playerlist_only(url: str, _kw):
        if url.endswith("/allgamedata"):
            return _FakeResponse(404)
        return _FakeResponse(200, payload["allPlayers"])

    fb_session = _FakeSession(playerlist_only)
    fb_reader = LiveClientReader(timeout=0.5, min_interval=1.0, session=fb_session)
    snap = fb_reader.fetch(summoner_hint="DemoPlayer#CN1")
    assert snap.available is True
    assert len(fb_session.calls) == 2

    # Connection error degrades cleanly without raising
    def conn_refused(_url: str, _kw):
        raise requests.ConnectionError("refused")

    down_reader = LiveClientReader(timeout=0.5, min_interval=1.0, session=_FakeSession(conn_refused))
    down = down_reader.fetch()
    assert down.available is False
    assert down.in_game is False
    assert down.source == "none"

    # Transient timeout preserves fresh cached snapshot as stale=True
    state_flag = {"fail": False}

    def flaky(url: str, _kw):
        if state_flag["fail"]:
            raise requests.Timeout("timed out")
        return _FakeResponse(200, payload)

    flaky_reader = LiveClientReader(timeout=0.5, min_interval=1.0, session=_FakeSession(flaky))
    ok_snap = flaky_reader.fetch()
    assert ok_snap.available is True
    state_flag["fail"] = True
    stale_snap = flaky_reader.fetch(force=True)
    assert stale_snap.available is True
    assert stale_snap.stale is True
    assert "超时" in stale_snap.error


def test_champ_select_revealed_enemies_are_preserved() -> None:
    state = ChampSelectState(
        my_champion_id=157,
        ally_champion_ids=(157, 103),
        enemy_champion_ids=(54, 222),
        phase="ChampSelect",
    )
    live = champ_select_live_snapshot(state)
    assert len(live.enemy_team.players) == 2
    assert live.enemy_team.hidden_count == 3


def test_aatrox_character_name_format_never_misresolves_to_nami(tmp_path: Path) -> None:
    """Regression: Character_Aatrox_Name must resolve to Aatrox (266), never Nami (267)."""
    if not SEED_PATH.exists():
        pytest.skip("bundled seed_16.23.json not available")
    repo = StatsRepository(tmp_path / "seed.sqlite3")
    try:
        repo.import_json_file(SEED_PATH)
        matcher = StatsMatcher(repo)

        def exact_lookup(name: str):
            champ = matcher.champion_matcher.by_exact(name)
            return (champ.id, champ.name) if champ else None

        # Reserved tokens like "Name" / "Skin" must never be emitted or matched.
        assert _extract_raw_champion_candidates("Character_Aatrox_Name") == ("Aatrox",)
        assert _extract_raw_champion_candidates("game_character_skin_displayname_Aatrox_3") == ("Aatrox",)
        assert matcher.champion_matcher.by_exact("Name") is None
        assert matcher.champion_matcher.by_exact("Skin") is None

        # Verify ALL 173 champions across every Riot rawChampionName & localized format.
        for champ in repo.champions():
            for raw_fmt, disp in (
                (f"game_character_displayname_{champ.alias}", champ.name),
                (f"Character_{champ.alias}_Name", champ.title or champ.name),
                (f"game_character_skin_displayname_{champ.alias}_2", f"{champ.title} {champ.name}"),
                ("", f"{champ.title} {champ.name}"),
            ):
                snap = parse_playerlist(
                    [
                        {
                            "championName": disp,
                            "rawChampionName": raw_fmt,
                            "riotId": "Test#1",
                            "team": "ORDER",
                            "level": 6,
                            "scores": {},
                            "items": [],
                        }
                    ],
                    summoner_hint="Test#1",
                    champion_lookup=exact_lookup,
                )
                assert snap.self_player is not None
                assert snap.self_player.champion_id == champ.id, (
                    f"Mismatch for {champ.alias}/{champ.name} with raw={raw_fmt!r}, disp={disp!r}: "
                    f"got {snap.self_player.champion_id} ({snap.self_player.champion_name})"
                )
    finally:
        repo.close()


def test_self_identification_handles_tag_mismatch_red_side_and_champion_fallback(
    matcher: StatsMatcher,
) -> None:
    def exact_lookup(name: str):
        champ = matcher.champion_matcher.by_exact(name)
        return (champ.id, champ.name) if champ else None

    # 1) activePlayer has #tag while allPlayers only has base summonerName, and self is on CHAOS (red side).
    payload = {
        "activePlayer": {
            "riotId": "国服玩家 #88888",
            "summonerName": "国服玩家#88888",
            "currentGold": 1500.0,
        },
        "gameData": {"gameMode": "KIWI", "gameTime": 240.0, "mapNumber": 12},
        "allPlayers": [
            {
                "championName": "安妮",
                "rawChampionName": "game_character_displayname_Annie",
                "summonerName": "对面中单",
                "team": "ORDER",
                "level": 8,
                "scores": {"kills": 2, "deaths": 1, "assists": 3},
                "items": [],
            },
            {
                "championName": "亚索",
                "rawChampionName": "Character_Yasuo_Name",
                "summonerName": "国服玩家",
                "team": "CHAOS",
                "level": 8,
                "scores": {"kills": 4, "deaths": 2, "assists": 5},
                "items": [{"itemID": 3031, "displayName": "无尽之刃", "price": 3500, "slot": 0}],
            },
        ],
    }
    snap = parse_live_game(payload, champion_lookup=exact_lookup)
    assert snap.self_player is not None
    assert snap.self_player.champion_id == 157
    assert snap.my_team.team_id == "CHAOS"
    assert snap.enemy_team.team_id == "ORDER"
    assert snap.enemy_team.players[0].champion_id == 1

    # 2) Complete name mismatch falls back cleanly to LCU my_champion_id_hint.
    payload_no_name = {
        "activePlayer": {"currentGold": 900.0},
        "gameData": {"gameMode": "KIWI", "gameTime": 180.0, "mapNumber": 12},
        "allPlayers": payload["allPlayers"],
    }
    snap_fallback = parse_live_game(
        payload_no_name,
        my_champion_id_hint=157,
        champion_lookup=exact_lookup,
    )
    assert snap_fallback.self_player is not None
    assert snap_fallback.self_player.champion_id == 157
    assert snap_fallback.my_team.team_id == "CHAOS"


def test_parse_live_game_extracts_latest_self_death_event(matcher: StatsMatcher) -> None:
    def exact_lookup(name: str):
        champ = matcher.champion_matcher.by_exact(name)
        return (champ.id, champ.name) if champ else None

    payload = _sample_allgamedata()
    payload["allPlayers"].append(
        {
            "championName": "卡牌大师",
            "rawChampionName": "Character_TwistedFate_Name",
            "riotId": "Enemy2#CN1",
            "summonerName": "Enemy2",
            "team": "CHAOS",
            "level": 10,
            "scores": {"kills": 4, "deaths": 2, "assists": 7},
            "items": [{"itemID": 3118, "displayName": "残疫", "price": 2700, "slot": 0}],
        }
    )
    payload["events"] = {
        "Events": [
            {
                "EventID": 1,
                "EventName": "ChampionKill",
                "EventTime": 120.5,
                "KillerName": "Enemy2",
                "VictimName": "DemoPlayer",
                "Assisters": [],
            },
            {
                "EventID": 4,
                "EventName": "ChampionKill",
                "EventTime": 260.0,
                "KillerName": "DemoPlayer#CN1",
                "VictimName": "Enemy1#CN1",
                "Assisters": ["Ally1#CN1"],
            },
            {
                "EventID": 7,
                "EventName": "ChampionKill",
                "EventTime": 385.4,
                "KillerName": "Enemy1",
                "VictimName": "DemoPlayer",
                "Assisters": ["Enemy2#CN1"],
            },
        ]
    }
    snap = parse_live_game(payload, champion_lookup=exact_lookup)
    assert snap.last_death_event is not None
    assert snap.last_death_event.event_id == 7
    assert snap.last_death_event.event_time == 385.4
    assert snap.last_death_event.killer_champion_name == "安妮"
    assert len(snap.last_death_event.assister_names) == 1


def test_parse_augments_list_slots_active_fallback_and_dedup(matcher: StatsMatcher) -> None:
    def exact_lookup(name: str):
        champ = matcher.champion_matcher.by_exact(name)
        return (champ.id, champ.name) if champ else None

    aug_table = {
        3081: (3081, "命运之武器", "prismatic"),
        1030: (1030, "歌利亚巨人", "gold"),
        2001: (2001, "测试银色", "silver"),
    }

    def aug_lookup(raw):
        if isinstance(raw, int) or (isinstance(raw, str) and raw.isdigit()):
            return aug_table.get(int(raw))
        if raw == "歌利亚巨人":
            return aug_table[1030]
        return None

    payload = _sample_allgamedata()
    # Self has augments only on activePlayer (fallback test)
    payload["activePlayer"]["augments"] = [
        {"id": 3081, "displayName": "命运之武器", "rarity": "kPrismatic"},
        "歌利亚巨人",
    ]
    # Ally has overlapping list + playerAugment1 (dedup test)
    payload["allPlayers"][1]["augments"] = [{"id": 3081, "rarity": "Prismatic"}]
    payload["allPlayers"][1]["playerAugment1"] = 3081
    payload["allPlayers"][1]["playerAugment2"] = 2001
    # Enemy has NO augment fields -> empty tuple (never fabricated)

    snap = parse_live_game(payload, champion_lookup=exact_lookup, augment_lookup=aug_lookup)
    assert snap.self_player is not None
    assert [(a.id, a.name, a.rarity) for a in snap.self_player.augments] == [
        (3081, "命运之武器", "prismatic"),
        (1030, "歌利亚巨人", "gold"),
    ]
    ally = next(p for p in snap.my_team.players if not p.is_self)
    assert [(a.id, a.name, a.rarity) for a in ally.augments] == [
        (3081, "命运之武器", "prismatic"),
        (2001, "测试银色", "silver"),
    ]
    assert snap.enemy_team.players[0].augments == ()


def test_mmr_roster_preserves_augments_from_live_and_lcu() -> None:
    from src.lcu.mmr_roster import build_mmr_roster

    aug_table = {
        3081: (3081, "命运之武器", "prismatic"),
        1030: (1030, "歌利亚巨人", "gold"),
    }
    live = parse_live_game(
        {
            **_sample_allgamedata(),
            "allPlayers": [
                {**_sample_allgamedata()["allPlayers"][0], "playerAugment1": 3081},
                _sample_allgamedata()["allPlayers"][1],
                _sample_allgamedata()["allPlayers"][2],
            ],
        },
        augment_lookup=lambda k: aug_table.get(int(k)) if isinstance(k, int) else None,
    )
    gameflow = {
        "gameData": {
            "gameMode": "KIWI",
            "gameId": 12345,
            "queue": {"id": 2400},
            "teamOne": [
                {"puuid": "p-self", "riotId": "DemoPlayer#CN1", "championId": 157, "playerAugment1": 1030},
                {"puuid": "p-ally", "riotId": "Ally1#CN1", "championId": 103, "playerAugment1": 1030},
            ],
            "teamTwo": [
                {"puuid": "p-en", "riotId": "Enemy1#CN1", "championId": 1},
            ],
        }
    }
    roster = build_mmr_roster(
        gameflow,
        None,
        live,
        phase="InProgress",
        self_puuid="p-self",
        augment_lookup=lambda k: aug_table.get(int(k)) if isinstance(k, int) else None,
    )
    # Live player's augments win for self; LCU augments fill ally when live omits them.
    assert roster.my_team[0].augments[0].id == 3081
    assert roster.my_team[1].augments[0].id == 1030
    assert roster.enemy_team[0].augments == ()
    # Loading fallback also preserves LCU augments.
    loading_roster = build_mmr_roster(
        gameflow,
        None,
        None,
        phase="GameStart",
        self_puuid="p-self",
        augment_lookup=lambda k: aug_table.get(int(k)) if isinstance(k, int) else None,
    )
    assert loading_roster.my_team[0].augments[0].id == 1030



