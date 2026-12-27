"""Tests for multi-channel ARAM: Mayhem augment acquisition (v0.8.3)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import cv2
import numpy as np
from PIL import Image

from scripts.dsh_service import VERSION, AramService
from src.data.models import AugmentSnapshot
from src.lcu.live_client import parse_live_game
from src.lcu.mmr_roster import RosterMember, RosterSnapshot
from src.mmr.augment_store import MatchAugmentStore, extract_postgame_augments
from src.vision.augment_icons import AugmentIconCache
from src.vision.scoreboard_augments import scan_scoreboard_image


def _draw_distinct_icon(kind: str, border_bgr: tuple[int, int, int], size: int = 64) -> np.ndarray:
    """Create a distinct high-contrast circular RGB icon with a colored border ring."""

    canvas = np.full((size, size, 3), (24, 28, 38), dtype=np.uint8)
    c = size // 2
    # Outer tier frame ring
    cv2.circle(canvas, (c, c), int(size * 0.46), border_bgr, thickness=max(3, size // 12))
    # Inner distinct geometric artwork (completely different luminance & color)
    if kind == "cross":
        cv2.line(canvas, (c, 16), (c, size - 16), (255, 220, 80), 8)
        cv2.line(canvas, (16, c), (size - 16, c), (255, 220, 80), 8)
    elif kind == "diamond":
        pts = np.array([[c, 14], [size - 14, c], [c, size - 14], [14, c]], dtype=np.int32)
        cv2.fillPoly(canvas, [pts], (220, 90, 255))
    elif kind == "bars":
        cv2.rectangle(canvas, (16, 18), (size - 16, 26), (70, 230, 255), -1)
        cv2.rectangle(canvas, (16, 38), (size - 16, 46), (70, 230, 255), -1)
    else:
        cv2.circle(canvas, (c, c), 10, (90, 200, 90), -1)
    return cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)


def test_extract_postgame_augments_match_detail_and_eog() -> None:
    lookup = {
        3081: (3081, "命运之武器", "prismatic"),
        1030: (1030, "歌利亚巨人", "gold"),
    }
    detail = {
        "gameId": 998877,
        "gameMode": "KIWI",
        "queueId": 2400,
        "participantIdentities": [
            {"participantId": 1, "player": {"puuid": "p-1", "gameName": "Alice", "tagLine": "CN1"}},
            {"participantId": 2, "player": {"puuid": "p-2", "gameName": "Bob", "tagLine": "CN1"}},
        ],
        "participants": [
            {"participantId": 1, "teamId": 100, "championId": 157, "stats": {"playerAugment1": 3081, "playerAugment2": 1030}},
            {"participantId": 2, "teamId": 200, "championId": 1, "stats": {"playerAugment1": 1030}},
        ],
    }
    rep = extract_postgame_augments(detail, augment_lookup=lambda k: lookup.get(int(k)) if isinstance(k, int) else None)
    assert rep.game_id == 998877
    assert rep.has_augments is True
    assert [(a.id, a.name) for a in rep.participants[0].augments] == [(3081, "命运之武器"), (1030, "歌利亚巨人")]
    assert rep.participants[1].riot_id == "Bob#CN1"

    eog = {
        "gameId": 5566,
        "gameMode": "KIWI",
        "teams": [
            {
                "teamId": 100,
                "players": [
                    {"puuid": "p-1", "riotIdGameName": "Alice", "riotIdTagLine": "CN1", "championId": 157, "stats": {"PLAYER_AUGMENT_1": 3081}},
                ],
            }
        ],
    }
    eog_rep = extract_postgame_augments(eog, augment_lookup=lambda k: lookup.get(int(k)) if isinstance(k, int) else None)
    assert eog_rep.game_id == 5566
    assert eog_rep.participants[0].augments[0].id == 3081


def test_match_augment_store_priority_override_and_reset() -> None:
    store = MatchAugmentStore()
    a1 = AugmentSnapshot(id=1, name="甲", rarity="gold")
    a2 = AugmentSnapshot(id=2, name="乙", rarity="prismatic")
    a3 = AugmentSnapshot(id=3, name="丙", rarity="silver")
    m1 = RosterMember(key="p1", display_name="P1")
    m2 = RosterMember(key="p2", display_name="P2")

    store.record("game:1", "p1", (a1,), source="scoreboard_cv", confidence=0.82, mode="merge_if_higher")
    # Higher priority manual replaces scoreboard_cv
    store.record("game:1", "p1", (a2,), source="manual", mode="replace")
    # Lower priority scoreboard_cv does NOT overwrite manual
    store.record("game:1", "p1", (a3,), source="scoreboard_cv", mode="merge_if_higher")
    store.record("game:1", "p1", (a3,), source="manual", mode="add")
    resolved, srcs = store.resolve_for_match("game:1", (m1, m2))
    assert [a.id for a in resolved["p1"].augments] == [2, 3]
    assert resolved["p1"].source == "manual"
    assert srcs == ["manual"]

    # New match clears previous match's entries automatically
    resolved_new, srcs_new = store.resolve_for_match("game:2", (m1, m2))
    assert resolved_new == {}
    assert srcs_new == []


def test_live_client_extracts_augment_events_and_schema_keys() -> None:
    payload = {
        "activePlayer": {"riotId": "Me#1", "currentGold": 500.0},
        "gameData": {"gameMode": "KIWI", "gameTime": 200.0, "mapNumber": 12},
        "allPlayers": [
            {"championName": "亚索", "rawChampionName": "Character_Yasuo_Name", "riotId": "Me#1", "team": "ORDER", "scores": {}, "items": []},
            {"championName": "安妮", "rawChampionName": "Character_Annie_Name", "riotId": "En#1", "team": "CHAOS", "scores": {}, "items": []},
        ],
        "events": {
            "Events": [
                {"EventName": "GameStart", "EventTime": 0.0},
                {"EventName": "AugmentSelected", "PlayerName": "En#1", "AugmentID": 3081},
            ]
        },
    }
    snap = parse_live_game(
        payload,
        augment_lookup=lambda k: (3081, "命运之武器", "prismatic") if str(k) == "3081" else None,
    )
    assert snap.enemy_team.players[0].augments[0].id == 3081
    assert "event:AugmentSelected" in snap.augment_schema_keys
    assert "active:currentGold" in snap.augment_schema_keys
    assert "player:championName" in snap.augment_schema_keys


def test_scoreboard_scanner_matches_icons_and_rejects_distractor(tmp_path: Path) -> None:
    cache = AugmentIconCache(tmp_path / "icons")
    icon_cross = _draw_distinct_icon("cross", (180, 140, 255))
    icon_diamond = _draw_distinct_icon("diamond", (80, 200, 240))
    icon_bars = _draw_distinct_icon("bars", (200, 200, 200))
    distractor = _draw_distinct_icon("dot", (60, 120, 60))

    cache.add_in_memory_icon(101, "十字圣印", "prismatic", icon_cross)
    cache.add_in_memory_icon(102, "棱彩菱形", "gold", icon_diamond)
    cache.add_in_memory_icon(103, "双光之刃", "silver", icon_bars)

    # Render synthetic 1280x720 bright game frame with centered dark TAB scoreboard
    frame = np.full((720, 1280, 3), (125, 138, 152), dtype=np.uint8)
    px0, py0, px1, py1 = 180, 110, 1100, 600
    frame[py0:py1, px0:px1] = (24, 30, 42)
    cv2.rectangle(frame, (px0, py0), (px1, py1), (90, 108, 132), 2)

    body_y0 = py0 + int((py1 - py0) * 0.11)
    body_h = int((py1 - py0) * 0.81)
    row_h = body_h // 5
    mid_x = (px0 + px1) // 2

    def place_slot(x: int, y: int, img_rgb: np.ndarray, sz: int = 44) -> None:
        resized = cv2.resize(img_rgb, (sz, sz), interpolation=cv2.INTER_AREA)
        frame[y : y + sz, x : x + sz] = resized
        cv2.rectangle(frame, (x - 1, y - 1), (x + sz, y + sz), (170, 185, 205), 1)

    # Ally row 0 gets cross + diamond + distractor
    place_slot(px0 + 60, body_y0 + 14, icon_cross)
    place_slot(px0 + 120, body_y0 + 14, icon_diamond)
    place_slot(px0 + 210, body_y0 + 14, distractor)
    # Enemy row 2 gets bars (even with a different border ring!)
    bars_gold_border = _draw_distinct_icon("bars", (80, 200, 240))
    place_slot(mid_x + 80, body_y0 + row_h * 2 + 14, bars_gold_border)

    res = scan_scoreboard_image(Image.fromarray(frame), cache)
    assert res.ok is True
    assert res.panel_found is True
    ally_r0 = next(r for r in res.rows if r.side == "ally" and r.row_index == 0)
    enemy_r2 = next(r for r in res.rows if r.side == "enemy" and r.row_index == 2)
    assert {a.id for a in ally_r0.augments} == {101, 102}
    assert [a.id for a in enemy_r2.augments] == [103]

    # Empty bright frame without scoreboard must fail honestly and prompt TAB
    blank = Image.fromarray(np.full((720, 1280, 3), (125, 138, 152), dtype=np.uint8))
    empty_res = scan_scoreboard_image(blank, cache)
    assert empty_res.ok is False
    assert empty_res.panel_found is False
    assert "TAB" in empty_res.error


def test_scoreboard_scanner_handles_dark_death_screen_and_snow_backdrop(tmp_path: Path) -> None:
    """Scoreboard detection works on both greyscale dark death screens and bright snow backdrops."""

    cache = AugmentIconCache(tmp_path / "icons")
    icon_cross = _draw_distinct_icon("cross", (180, 140, 255))
    icon_diamond = _draw_distinct_icon("diamond", (80, 200, 240))
    icon_bars = _draw_distinct_icon("bars", (200, 200, 200))
    cache.add_in_memory_icon(201, "十字圣印", "prismatic", icon_cross)
    cache.add_in_memory_icon(202, "棱彩菱形", "gold", icon_diamond)
    cache.add_in_memory_icon(203, "双光之刃", "silver", icon_bars)

    def make_scene(bg_rgb: tuple[int, int, int], panel_rgb: tuple[int, int, int]) -> np.ndarray:
        frame = np.full((720, 1280, 3), bg_rgb, dtype=np.uint8)
        px0, py0, px1, py1 = 180, 122, 1100, 568
        frame[py0:py1, px0:px1] = panel_rgb
        cv2.rectangle(frame, (px0, py0), (px1, py1), (110, 125, 145), 2)
        body_y0 = py0 + int((py1 - py0) * 0.11)
        body_h = int((py1 - py0) * 0.81)
        row_h = body_h // 5
        mid_x = (px0 + px1) // 2

        def place_slot(x: int, y: int, img_rgb: np.ndarray, sz: int = 44) -> None:
            resized = cv2.resize(img_rgb, (sz, sz), interpolation=cv2.INTER_AREA)
            frame[y : y + sz, x : x + sz] = resized
            cv2.rectangle(frame, (x - 1, y - 1), (x + sz, y + sz), (170, 185, 205), 1)

        # Populate multiple balanced left/right icon slots as on a real 5v5 scoreboard
        for r in range(3):
            place_slot(px0 + 60, body_y0 + row_h * r + 12, icon_cross if r == 0 else icon_diamond)
            place_slot(mid_x + 70, body_y0 + row_h * r + 12, icon_bars)
        return frame

    # 1. Dark greyscale death screen (very dark outer background, previously merged > 0.96 width)
    death_frame = make_scene(bg_rgb=(18, 20, 24), panel_rgb=(28, 32, 42))
    death_res = scan_scoreboard_image(Image.fromarray(death_frame), cache)
    assert death_res.ok is True
    assert death_res.panel_found is True
    assert death_res.matched_count >= 4

    # 2. Bright Howling Abyss snow with translucent brighter scoreboard (V ~ 104)
    snow_frame = make_scene(bg_rgb=(205, 215, 228), panel_rgb=(88, 96, 104))
    snow_res = scan_scoreboard_image(Image.fromarray(snow_frame), cache)
    assert snow_res.ok is True
    assert snow_res.panel_found is True
    assert snow_res.matched_count >= 4

    # 3. Dark screen WITHOUT TAB scoreboard open must still fail honestly and prompt TAB
    blank_dark = Image.fromarray(np.full((720, 1280, 3), (18, 20, 24), dtype=np.uint8))
    dark_empty = scan_scoreboard_image(blank_dark, cache)
    assert dark_empty.ok is False
    assert dark_empty.panel_found is False
    assert "TAB" in dark_empty.error


def test_service_v083_manual_debug_and_last_game(tmp_path: Path, sample_dataset: dict) -> None:
    seed = tmp_path / "seed.json"
    seed.write_text(json.dumps(sample_dataset, ensure_ascii=False), encoding="utf-8")
    service = AramService(tmp_path, seed_path=seed, db_path=tmp_path / "cache" / "stats.sqlite3")
    try:
        assert VERSION == "0.8.6"
        snap_payload = service.snapshot()
        assert "augment_icon_count" in snap_payload
        dbg = service.mmr_augments_debug()
        assert dbg["ok"] is True
        assert dbg["version"] == "0.8.6"
        assert dbg["auto_scan_tab"] is True

        cat = service.augment_catalog("命运", limit=5)
        assert any(item["id"] == 3081 for item in cat)

        # Fake active roster and manually record augments
        service._last_roster = RosterSnapshot(
            available=True,
            in_game=True,
            source="live_only",
            game_id=4242,
            my_team=(RosterMember(key="me", display_name="我方#1", champion_id=157, champion_name="亚索", is_self=True),),
            enemy_team=(RosterMember(key="en", display_name="敌方#1", champion_id=1, champion_name="安妮", is_enemy=True),),
        )
        service._postgame_roster = service._last_roster

        upd = service.set_player_augments("me", "命运之武器, 测试银色", mode="replace")
        assert upd["ok"] is True
        assert upd["count"] == 2
        mmr_info = upd["mmr"]
        assert mmr_info["augment_status"] == "partial"
        assert "manual" in mmr_info["augment_sources"]
        assert mmr_info["augment_best_key"] == "me"

        clr = service.set_player_augments("me", "", mode="clear")
        assert clr["ok"] is True
        assert clr["mmr"]["augment_status"] == "unavailable"

        # Mock LCU client for load_last_game_augments()
        fake_client = MagicMock()
        fake_client.match_history.return_value = {
            "games": {"games": [{"gameId": 777001, "queueId": 2400, "gameMode": "KIWI"}]}
        }
        fake_client.match_detail.return_value = {
            "gameId": 777001,
            "queueId": 2400,
            "gameMode": "KIWI",
            "participantIdentities": [
                {"participantId": 1, "player": {"puuid": "self-puuid", "gameName": "我", "tagLine": "CN1"}},
                {"participantId": 2, "player": {"puuid": "en-puuid", "gameName": "敌", "tagLine": "CN1"}},
            ],
            "participants": [
                {"participantId": 1, "teamId": 100, "championId": 157, "stats": {"playerAugment1": 3081}},
                {"participantId": 2, "teamId": 200, "championId": 1, "stats": {"playerAugment1": 1030}},
            ],
        }
        service._client = fake_client
        service._summoner_puuid = "self-puuid"
        service._lcu_snapshot = lambda: {"connected": True, "phase": "Lobby", "in_game": False, "error": ""}  # type: ignore[method-assign]
        last_res = service.load_last_game_augments()
        assert last_res["ok"] is True
        assert last_res["game_id"] == 777001
        assert last_res["players_with_augments"] == 2
        assert "match_history" in last_res["mmr"]["augment_sources"]
        assert last_res["mmr"]["augment_status"] == "ok"
    finally:
        service.live_reader.close()
        service.mmr_tracker.close()
        service.repo.close()
