"""Dataset bootstrap and URL/file refresh tests."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from src.core.event_bus import EventBus
from src.core.settings import SettingsManager
from src.data.fetcher import DataError, DataService, load_dataset_from_url


def test_load_dataset_from_local_file(sample_dataset, tmp_path: Path) -> None:
    path = tmp_path / "dataset.json"
    path.write_text(json.dumps(sample_dataset, ensure_ascii=False), encoding="utf-8")
    data, digest = load_dataset_from_url(str(path))
    assert data["meta"]["patch"] == "16.23-test"
    assert len(digest) == 64


def test_load_dataset_rejects_unknown_scheme(sample_dataset) -> None:
    with pytest.raises(DataError):
        load_dataset_from_url("ftp://example.invalid/dataset.json")


def test_data_service_bootstrap_and_refresh(sample_dataset, tmp_path: Path) -> None:
    seed = tmp_path / "seed.json"
    seed.write_text(json.dumps(sample_dataset, ensure_ascii=False), encoding="utf-8")
    settings = SettingsManager(tmp_path / "settings.json")
    settings.settings.data.stats_url = str(seed)
    service = DataService(
        settings,
        EventBus(),
        db_path=tmp_path / "stats.sqlite3",
        seed_path=seed,
    )
    try:
        meta = service.bootstrap()
        assert meta.patch == "16.23-test"
        assert service.counts()["champions"] == 5
        assert service.matcher.champion_summary(157) is not None

        updated = copy.deepcopy(sample_dataset)
        updated["meta"]["patch"] = "16.24-test"
        seed.write_text(json.dumps(updated, ensure_ascii=False), encoding="utf-8")
        refreshed = service.refresh(str(seed))
        assert refreshed.patch == "16.24-test"
        assert service.repo.dataset_meta().patch == "16.24-test"
    finally:
        service.close()
