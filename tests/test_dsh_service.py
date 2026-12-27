"""Local service smoke tests for the DSH plugin."""

from __future__ import annotations

import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen

from scripts.dsh_service import AramService, _handler_for


def test_service_queries(tmp_path: Path, sample_dataset: dict) -> None:
    seed = tmp_path / "seed.json"
    seed.write_text(json.dumps(sample_dataset, ensure_ascii=False), encoding="utf-8")
    service = AramService(
        tmp_path,
        seed_path=seed,
        db_path=tmp_path / "cache" / "stats.sqlite3",
    )
    try:
        health = service.health()
        assert health["ok"] is True
        assert health["patch"] == "16.23-test"
        assert health["counts"]["champions"] == 5

        summary = service.champion("亚索", top=2)
        assert summary is not None
        assert summary["champion"]["id"] == 157
        assert summary["top_augments"][0]["rank"] == 1
        assert summary["top_augments"][0]["is_best"] is True

        evaluations = service.augments("157", augments="命运之武器,测试银色", top=2)
        assert evaluations is not None
        assert evaluations[0]["augment"]["id"] == 3081
        assert evaluations[0]["delta"] == 0.0 or "契合" not in evaluations[0]["tags"]

        build = service.build("亚索")
        assert build is not None
        assert build["build"]["core_builds"][0]["items"][0]["name"] == "无尽之刃"

        snapshot = service.snapshot()
        assert snapshot["ok"] is True
        assert snapshot["meta"]["patch"] == "16.23-test"
        assert snapshot["lcu"]["connected"] in (True, False)

        # Live endpoints must degrade gracefully when not in game and support
        # champion-override recommendations without raising.
        live_payload = service.live(include_build=True, champion="亚索", augments="歌利亚巨人")
        assert live_payload["ok"] is True
        assert "live" in live_payload
        assert live_payload["recommendation"] is not None
        assert live_payload["recommendation"]["champion_id"] == 157
        assert live_payload["recommendation"]["next_items"]

        live_build_payload = service.live_build(champion="157")
        assert live_build_payload["ok"] is True
        assert live_build_payload["recommendation"]["champion_id"] == 157

        scan = service.scan("亚索")
        assert scan["ok"] in (True, False)
        if not scan["ok"]:
            assert scan["error"]
    finally:
        service.live_reader.close()
        service.repo.close()


def test_service_live_http_endpoints(tmp_path: Path, sample_dataset: dict) -> None:
    seed = tmp_path / "seed.json"
    seed.write_text(json.dumps(sample_dataset, ensure_ascii=False), encoding="utf-8")
    service = AramService(
        tmp_path,
        seed_path=seed,
        db_path=tmp_path / "cache" / "stats.sqlite3",
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler_for(service))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urlopen(f"http://127.0.0.1:{port}/live?include_build=1&champion=157", timeout=5) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["ok"] is True
            assert data["recommendation"]["champion_id"] == 157

        req = Request(
            f"http://127.0.0.1:{port}/live/build",
            data=json.dumps({"champion": "亚索", "augments": ["歌利亚巨人"], "style": "ad_bruiser"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=5) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert data["ok"] is True
            assert data["recommendation"]["recommended_route"] == "ad_bruiser"
            assert "歌利亚巨人" in data["recommendation"]["selected_augments"]
    finally:
        server.shutdown()
        server.server_close()
        service.live_reader.close()
        service.repo.close()


def test_service_absorbs_single_lcu_timeout_and_uses_live_2999_when_lcu_closed(
    tmp_path: Path, sample_dataset: dict
) -> None:
    from unittest.mock import MagicMock

    from src.data.models import LiveGameSnapshot, PlayerSnapshot, TeamSnapshot
    from src.lcu.connector import LCUCredentials, LCUError

    seed = tmp_path / "seed.json"
    seed.write_text(json.dumps(sample_dataset, ensure_ascii=False), encoding="utf-8")
    service = AramService(tmp_path, seed_path=seed, db_path=tmp_path / "cache" / "stats.sqlite3")
    try:
        # 1) Active LCU client is reused without re-scanning, and 1 transient timeout does not drop it.
        fake_client = MagicMock()
        fake_client.credentials = LCUCredentials(port=61234, token="tok")
        fake_client.phase.return_value = "InProgress"
        fake_client.gameflow_session.return_value = {"gameData": {"gameMode": "KIWI", "queue": {"id": 2400}}}
        service._client = fake_client
        service._client_key = (61234, "tok")
        service._summoner_name = "测试玩家"

        s1 = service._lcu_snapshot()
        assert s1["connected"] is True
        assert s1["phase"] == "InProgress"

        fake_client.phase.side_effect = LCUError("Read timed out")
        s2 = service._lcu_snapshot()
        # First transient timeout absorbed -> still connected!
        assert s2["connected"] is True
        assert service._client is fake_client

        # Second consecutive timeout drops cleanly.
        s3 = service._lcu_snapshot()
        assert s3["connected"] is False
        assert service._client is None

        # 2) Even when LCU client closed during game, live 2999 reports live_connected & in_game!
        service.connector.find = lambda **kw: None  # type: ignore[method-assign]
        live_snap = LiveGameSnapshot(
            available=True,
            in_game=True,
            source="live_client",
            game_mode="KIWI",
            self_player=PlayerSnapshot(
                champion_id=157,
                champion_name="亚索",
                riot_id="局内玩家#CN1",
                team="ORDER",
                is_self=True,
            ),
            my_team=TeamSnapshot(team_id="ORDER", is_enemy=False),
            enemy_team=TeamSnapshot(team_id="CHAOS", is_enemy=True),
        )
        service._live_probe = lambda: live_snap  # type: ignore[method-assign]
        snap = service.snapshot()
        assert snap["lcu"]["connected"] is False
        assert snap["lcu"]["live_connected"] is True
        assert snap["lcu"]["in_game"] is True
        assert snap["lcu"]["phase"] == "InProgress"
        assert snap["lcu"]["is_mayhem"] is True
        assert snap["lcu"]["summoner"] == "局内玩家#CN1"
        assert snap["my_champion"]["champion"]["id"] == 157
    finally:
        service.live_reader.close()
        service.mmr_tracker.close()
        service.repo.close()
