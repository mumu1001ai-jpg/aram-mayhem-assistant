"""LCU payload parsing and listener state-machine tests."""

from __future__ import annotations

from pathlib import Path

from src.core.event_bus import EventBus
from src.core.events import Topics
from src.lcu.connector import LCUConnector, QueueInfo
from src.lcu.listener import LCUListener, parse_champ_select, parse_queue_info


def _session() -> dict:
    return {
        "localPlayerCellId": 2,
        "myTeam": [
            {"cellId": 0, "championId": 10},
            {"cellId": 1, "championId": 103},
            {"cellId": 2, "championId": 157},
        ],
        "benchChampions": [
            {"championId": 103, "isPriority": False},
            {"championId": 64, "isPriority": True},
            {"championId": 157, "isPriority": False},
            {"championId": 0},
        ],
        "actions": [[{"actorCellId": 2, "championId": 157, "completed": True, "type": "pick"}]],
    }


def _gameflow() -> dict:
    return {
        "gameData": {
            "gameMode": "KIWI",
            "queue": {"id": 2400, "name": "海克斯大乱斗"},
        }
    }


def test_parse_queue_info_detects_mayhem() -> None:
    queue = parse_queue_info(_gameflow())
    assert queue.queue_id == 2400
    assert queue.is_aram is True
    assert queue.is_mayhem is True
    standard = parse_queue_info({"gameData": {"gameMode": "ARAM", "queue": {"id": 450, "name": "极地大乱斗"}}})
    assert standard.is_aram is True
    assert standard.is_mayhem is False


def test_parse_champ_select() -> None:
    state = parse_champ_select(_session(), queue=parse_queue_info(_gameflow()))
    assert state.my_champion_id == 157
    assert state.local_cell_id == 2
    assert state.is_mayhem is True
    # Priority bench entries are surfaced first, and my own champion is removed.
    assert state.bench_champion_ids == (64, 103)


def test_parse_champ_select_actions_fallback() -> None:
    session = _session()
    session["myTeam"][2]["championId"] = 0
    state = parse_champ_select(session)
    assert state.my_champion_id == 157


def test_parse_champ_select_without_data() -> None:
    state = parse_champ_select(None)
    assert state.my_champion_id == 0
    assert state.bench_champion_ids == ()


def test_wegame_lockfile_layout_is_discovered(tmp_path: Path) -> None:
    root = tmp_path / "WeGameApps"
    lockfile = root / "英雄联盟" / "Game" / "lockfile"
    lockfile.parent.mkdir(parents=True)
    lockfile.write_text("LeagueClient:1234:54321:test-token:https", encoding="utf-8")
    candidates = LCUConnector._lockfile_paths(root)
    assert lockfile in candidates
    parsed = LCUConnector._parse_lockfile(lockfile)
    assert parsed is not None
    assert parsed.port == 54321
    assert parsed.token == "test-token"


def test_lockfile_roots_include_non_c_drives(monkeypatch) -> None:
    monkeypatch.setattr(LCUConnector, "_available_drive_roots", staticmethod(lambda: [Path("H:/")]))
    roots = LCUConnector._lockfile_roots()
    assert Path("H:/WeGameApps") in roots
    assert Path("H:/WeGameApps/英雄联盟") in roots
    assert Path("H:/Riot Games") in roots


def test_manual_install_dir_is_used(tmp_path: Path) -> None:
    install = tmp_path / "WeGameApps" / "英雄联盟"
    lockfile = install / "Game" / "lockfile"
    lockfile.parent.mkdir(parents=True)
    lockfile.write_text("LeagueClient:9:52123:manual-token:https", encoding="utf-8")
    connector = LCUConnector(install_dir=install)
    found = connector._from_manual_path()
    assert len(found) == 1
    assert found[0].port == 52123
    assert found[0].token == "manual-token"


class FakeClient:
    def __init__(self) -> None:
        self.current_phase = "ChampSelect"
        self.sessions = 0

    def phase(self) -> str:
        return self.current_phase

    def gameflow_session(self) -> dict:
        return _gameflow()

    def champ_select_session(self) -> dict:
        self.sessions += 1
        return _session()

    def current_summoner(self) -> dict:
        return {"displayName": "TestPlayer"}


def test_listener_state_machine(settings) -> None:
    bus = EventBus()
    events: list[tuple[str, object]] = []
    for topic in (Topics.LCU_PHASE, Topics.CHAMP_SELECT, Topics.GAME_STARTED, Topics.GAME_ENDED):
        bus.subscribe(topic, lambda payload, t=topic: events.append((t, payload)))
    client = FakeClient()
    listener = LCUListener(settings, bus, client=client)
    listener._client = client
    listener._tick()
    assert any(topic == Topics.CHAMP_SELECT for topic, _ in events)
    assert listener.phase == "ChampSelect"

    client.current_phase = "InProgress"
    listener._tick()
    assert any(topic == Topics.GAME_STARTED for topic, _ in events)
    assert listener.in_game is True

    client.current_phase = "WaitingForStats"
    listener._tick()
    assert any(topic == Topics.GAME_ENDED for topic, _ in events)
    assert listener.in_game is False


def test_queue_info_modes() -> None:
    assert QueueInfo(queue_id=450, queue_name="ARAM").is_aram
    assert QueueInfo(queue_id=2400, game_mode="KIWI").is_mayhem
    assert not QueueInfo(queue_id=420, queue_name="排位赛").is_aram
