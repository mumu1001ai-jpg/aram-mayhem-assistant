"""Shared pytest fixtures: a tiny, fully-valid dataset and a temp repository."""

from __future__ import annotations

import copy
import os
from pathlib import Path

import pytest

# Keep the Qt smoke test headless.  The real app selects the native platform.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.core.settings import SettingsManager
from src.data.matcher import StatsMatcher
from src.data.store import StatsRepository


def make_dataset() -> dict:
    return {
        "schema_version": 2,
        "meta": {
            "patch": "16.23-test",
            "label": "测试数据",
            "source": "pytest",
            "source_url": "https://example.invalid",
            "license": "test-only",
            "updated_at": "2026-11-30T00:00:00+08:00",
            "matches": 1000,
            "player_games": 10000,
            "regions": ["测试大区"],
            "notes": "测试用样本，不是真实统计。",
            "is_demo": True,
        },
        "champions": [
            {
                "id": 157,
                "name": "亚索",
                "title": "疾风剑豪",
                "alias": "Yasuo",
                "tags": ["fighter", "assassin"],
                "win_rate": 0.55,
                "pick_rate": 0.02,
                "games": 10000,
                "wins": 5500,
                "rank": 1,
                "tier": "T0",
            },
            {
                "id": 10,
                "name": "凯尔",
                "title": "正义天使",
                "alias": "Kayle",
                "tags": ["mage", "fighter"],
                "win_rate": 0.53,
                "pick_rate": 0.02,
                "games": 7000,
                "wins": 3710,
                "rank": 2,
                "tier": "T1",
            },
            {
                "id": 103,
                "name": "阿狸",
                "title": "九尾妖狐",
                "alias": "Ahri",
                "tags": ["mage", "assassin"],
                "win_rate": 0.51,
                "pick_rate": 0.02,
                "games": 6000,
                "wins": 3060,
                "rank": 3,
                "tier": "T2",
            },
            {
                "id": 1,
                "name": "安妮",
                "title": "黑暗之女",
                "alias": "Annie",
                "tags": ["mage"],
                "win_rate": 0.50,
                "pick_rate": 0.01,
                "games": 3000,
                "wins": 1500,
                "rank": 4,
                "tier": "T2",
            },
            {
                "id": 64,
                "name": "李青",
                "title": "盲僧",
                "alias": "LeeSin",
                "tags": ["fighter"],
                "win_rate": 0.48,
                "pick_rate": 0.01,
                "games": 2000,
                "wins": 960,
                "rank": 5,
                "tier": "T3",
            },
        ],
        "augments": [
            {
                "id": 3081,
                "name": "命运之武器",
                "rarity": "gold",
                "description": "",
                "tags": ["通用"],
                "win_rate": 0.52,
                "pick_rate": 0.05,
                "games": 5000,
                "wins": 2600,
                "tier": "T0",
            },
            {
                "id": 1030,
                "name": "尤里卡",
                "rarity": "prismatic",
                "description": "",
                "tags": ["速度"],
                "win_rate": 0.54,
                "pick_rate": 0.06,
                "games": 6000,
                "wins": 3240,
                "tier": "T0",
            },
            {
                "id": 1001,
                "name": "泰坦的坚决",
                "rarity": "prismatic",
                "description": "",
                "tags": ["生存"],
                "win_rate": 0.51,
                "pick_rate": 0.03,
                "games": 3000,
                "wins": 1530,
                "tier": "T1",
            },
            {
                "id": 1041,
                "name": "歌利亚巨人",
                "rarity": "prismatic",
                "description": "",
                "tags": ["生存"],
                "win_rate": 0.49,
                "pick_rate": 0.04,
                "games": 4000,
                "wins": 1960,
                "tier": "T2",
            },
            {
                "id": 9999,
                "name": "测试银色",
                "rarity": "silver",
                "description": "",
                "tags": ["通用"],
                "win_rate": 0.60,
                "pick_rate": 0.005,
                "games": 50,
                "wins": 30,
                "tier": "T2",
            },
        ],
        "champion_augments": [
            {
                "champion_id": 157,
                "augment_id": 3081,
                "games": 5000,
                "wins": 2800,
                "win_rate": 0.56,
                "low_sample": False,
            },
            {
                "champion_id": 157,
                "augment_id": 1030,
                "games": 4000,
                "wins": 2100,
                "win_rate": 0.525,
                "low_sample": False,
            },
            {
                "champion_id": 157,
                "augment_id": 1001,
                "games": 100,
                "wins": 60,
                "win_rate": 0.60,
                "low_sample": True,
            },
            {
                "champion_id": 157,
                "augment_id": 1041,
                "games": 2000,
                "wins": 940,
                "win_rate": 0.47,
                "low_sample": False,
            },
            {
                "champion_id": 103,
                "augment_id": 1030,
                "games": 3000,
                "wins": 1600,
                "win_rate": 0.533,
                "low_sample": False,
            },
            {
                "champion_id": 10,
                "augment_id": 3081,
                "games": 2000,
                "wins": 1100,
                "win_rate": 0.55,
                "low_sample": False,
            },
        ],
        "items": [
            {"id": "1036", "name": "长剑", "total": 350, "types": ["Damage"], "category": "basic"},
            {"id": "2003", "name": "生命药水", "total": 50, "types": ["Consumable"], "category": "basic"},
            {"id": "3006", "name": "狂战士胫甲", "total": 1100, "types": ["Boots"], "category": "other"},
            {"id": "3031", "name": "无尽之刃", "total": 3400, "types": ["Damage"], "category": "complete"},
            {"id": "3032", "name": "育恩塔尔荒野箭", "total": 3000, "types": ["Damage"], "category": "complete"},
            {"id": "3072", "name": "饮血剑", "total": 3400, "types": ["Damage"], "category": "complete"},
            {"id": "4645", "name": "影焰", "total": 3200, "types": ["SpellDamage"], "category": "complete"},
            {"id": "6672", "name": "海妖杀手", "total": 3000, "types": ["AttackSpeed"], "category": "complete"},
        ],
        "builds": [
            {
                "champion_id": 157,
                "starting_item_ids": ["1036", "2003"],
                "core_builds": [
                    {
                        "item_ids": ["3031", "6672", "3072"],
                        "games": 3000,
                        "win_rate": 0.58,
                        "pick_rate": 0.12,
                    }
                ],
                "boot_item_ids": ["3006"],
                "skill_priority": ["Q", "W", "E"],
                "skill_note": "测试加点说明",
                "spells": ["闪现", "标记"],
                "destiny": {
                    "item_ids": ["3032"],
                    "games": 1200,
                    "win_rate": 0.53,
                    "note": "测试命运之武器",
                },
                "notes": "测试出装说明",
            }
        ],
    }


@pytest.fixture()
def sample_dataset() -> dict:
    return copy.deepcopy(make_dataset())


@pytest.fixture()
def repo(tmp_path: Path, sample_dataset: dict) -> StatsRepository:
    repository = StatsRepository(tmp_path / "stats.sqlite3")
    repository.import_dataset(sample_dataset, seed_hash="fixture")
    try:
        yield repository
    finally:
        repository.close()


@pytest.fixture()
def matcher(repo: StatsRepository) -> StatsMatcher:
    return StatsMatcher(repo)


@pytest.fixture()
def settings(tmp_path: Path) -> SettingsManager:
    manager = SettingsManager(tmp_path / "settings.json")
    manager.settings.window.mini = False
    manager.settings.window.click_through = False
    manager.settings.vision.enabled = True
    return manager
