"""Local service smoke tests for the DSH plugin."""

from __future__ import annotations

import json
from pathlib import Path

from scripts.dsh_service import AramService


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

        scan = service.scan("亚索")
        assert scan["ok"] in (True, False)
        if not scan["ok"]:
            assert scan["error"]
    finally:
        service.repo.close()
