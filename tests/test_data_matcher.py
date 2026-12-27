"""Data parsing, fuzzy matching and recommendation tests."""

from __future__ import annotations

import copy

import pytest

from src.data.matcher import StatsMatcher, normalize_text, text_variants
from src.data.models import OCRLine
from src.data.schema import DataValidationError, validate_dataset
from src.data.scoring import shrink_rate, tier_from_percentile, tier_from_rank
from src.data.store import StatsRepository


def test_repository_imports_snapshot(repo: StatsRepository) -> None:
    counts = repo.counts()
    assert counts["champions"] == 5
    assert counts["augments"] == 5
    assert counts["champion_augments"] == 6
    assert counts["builds"] == 1
    meta = repo.dataset_meta()
    assert meta.patch == "16.23-test"
    assert meta.player_games == 10000
    assert repo.get_champion(157).name == "亚索"
    assert repo.get_augment(3081).name == "命运之武器"


def test_build_is_resolved_to_items(repo: StatsRepository) -> None:
    build = repo.get_build(157)
    assert build is not None
    assert [item.name for item in build.starting_items] == ["长剑", "生命药水"]
    assert build.core_builds[0].item_names == "无尽之刃 → 海妖杀手 → 饮血剑"
    assert build.boots[0].name == "狂战士胫甲"
    assert build.destiny and build.destiny.items[0].name == "育恩塔尔荒野箭"
    assert build.spells == ("闪现", "标记")
    assert repo.get_build(103) is None


def test_normalization_and_variants() -> None:
    assert normalize_text("命 运 之 武 器！") == "命运之武器"
    assert normalize_text("棱彩·命运之武器") == "棱彩命运之武器"
    assert "命运之武器" in text_variants("棱彩 命运之武器")
    assert normalize_text("龍") == "龙"


def test_augment_exact_and_fuzzy_matching(matcher: StatsMatcher) -> None:
    for text in ("命运之武器", "命 运 之 武 器", "棱彩 命运之武器", "命运之武器！"):
        match = matcher.match_augment(text)
        assert match is not None, text
        assert match.augment.id == 3081
    typo = matcher.match_augment("命运之武嚣")
    assert typo is not None and typo.augment.id == 3081
    assert matcher.match_augment("完全不相关的文字") is None


def test_augment_line_matching_dedupes_and_sorts(matcher: StatsMatcher) -> None:
    lines = [
        OCRLine("命运之武器", 0.9, ((100, 10), (220, 10), (220, 40), (100, 40))),
        OCRLine("尤里卡", 0.8, ((300, 10), (360, 10), (360, 40), (300, 40))),
        OCRLine("命 运 之 武 器", 0.95, ((100, 10), (220, 10), (220, 40), (100, 40))),
        OCRLine("泰坦的坚决", 0.2, ((500, 10), (620, 10), (620, 40), (500, 40))),
    ]
    matches = matcher.match_augment_lines(lines, min_confidence=0.4)
    assert [match.augment.id for match in matches] == [3081, 1030]
    assert matches[0].confidence == 0.95


def test_champion_matcher_by_name_and_alias(matcher: StatsMatcher) -> None:
    cm = matcher.champion_matcher
    assert cm.by_id(157).name == "亚索"
    assert cm.by_name("亚索").id == 157
    assert cm.by_name("Yasuo").id == 157
    assert cm.by_name("疾风剑豪").id == 157
    assert cm.by_name("不存在的英雄") is None


def test_choice_ranking_penalises_low_samples(matcher: StatsMatcher) -> None:
    evaluations = matcher.evaluate_choices(157, [3081, 1030, 1001, 1041, 9999])
    assert evaluations[0].augment.id == 3081
    assert evaluations[0].is_best
    assert evaluations[0].rank == 1
    by_id = {item.augment.id: item for item in evaluations}
    assert by_id[9999].score < by_id[3081].score
    assert "样本少" in by_id[1001].tags
    assert by_id[3081].delta > 0


def test_champion_summary_includes_build_and_recommendations(matcher: StatsMatcher) -> None:
    summary = matcher.champion_summary(157, top_n=3)
    assert summary is not None
    assert summary.champion.tier == "T0"
    assert summary.build is not None
    assert len(summary.top_augments) == 3
    assert summary.style_label


def test_unknown_champion_has_no_choices(matcher: StatsMatcher) -> None:
    assert matcher.champion_summary(999999) is None
    assert matcher.evaluate_choices(999999, [3081]) == []


def test_evaluate_detected_matches(matcher: StatsMatcher) -> None:
    match = matcher.match_augment("命运之武器")
    evaluations = matcher.evaluate_detected(157, [match])
    assert len(evaluations) == 1
    assert evaluations[0].augment.id == 3081


def test_dataset_validation_rejects_duplicates(sample_dataset: dict) -> None:
    validate_dataset(copy.deepcopy(sample_dataset))
    broken = copy.deepcopy(sample_dataset)
    broken["champions"].append(dict(broken["champions"][0]))
    with pytest.raises(DataValidationError):
        validate_dataset(broken)


def test_dataset_validation_rejects_impossible_wins(sample_dataset: dict) -> None:
    broken = copy.deepcopy(sample_dataset)
    broken["champion_augments"][0]["wins"] = broken["champion_augments"][0]["games"] + 1
    with pytest.raises(DataValidationError):
        validate_dataset(broken)


def test_dataset_validation_rejects_newer_schema(sample_dataset: dict) -> None:
    broken = copy.deepcopy(sample_dataset)
    broken["schema_version"] = 999
    with pytest.raises(DataValidationError):
        validate_dataset(broken)


def test_scoring_helpers() -> None:
    assert tier_from_rank(1, 100) == "T0"
    assert tier_from_rank(100, 100) == "T3"
    assert tier_from_percentile(0.0) == "T0"
    assert tier_from_percentile(0.1) == "T1"
    assert tier_from_percentile(0.5) == "T2"
    assert tier_from_percentile(0.9) == "T3"
    shrunk = shrink_rate(3, 3, 0.5, 500)
    assert 0.5 < shrunk < 0.52
    assert shrink_rate(5000, 10000, 0.5, 500) == pytest.approx(0.5)


def test_repository_needs_import(tmp_path, sample_dataset: dict) -> None:
    import json

    from src.data.store import StatsRepository

    seed = tmp_path / "seed.json"
    seed.write_text(json.dumps(sample_dataset), encoding="utf-8")
    repo = StatsRepository(tmp_path / "cache.sqlite3")
    try:
        assert repo.is_empty()
        assert repo.needs_import(seed) is True
        repo.import_json_file(seed)
        assert repo.needs_import(seed) is False
    finally:
        repo.close()
