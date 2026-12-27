"""Validation for the portable JSON dataset format.

The same format is used by the bundled snapshot, by ``stats_url`` downloads and
by the sync script, which keeps the runtime paths simple and testable.
"""

from __future__ import annotations

import math
from typing import Any

REQUIRED_TOP_LEVEL = ("schema_version", "meta", "champions", "augments", "champion_augments", "items", "builds")
CURRENT_SCHEMA_VERSION = 2


class DataValidationError(ValueError):
    pass


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise DataValidationError(message)


def _number(value: Any, field: str, *, low: float | None = None, high: float | None = None) -> float:
    _require(isinstance(value, (int, float)) and not isinstance(value, bool), f"{field} 必须是数字")
    result = float(value)
    _require(math.isfinite(result), f"{field} 不能是 NaN/Inf")
    if low is not None:
        _require(result >= low, f"{field} 不能小于 {low}")
    if high is not None:
        _require(result <= high, f"{field} 不能大于 {high}")
    return result


def _int(value: Any, field: str, *, low: int | None = None) -> int:
    _require(isinstance(value, int) and not isinstance(value, bool), f"{field} 必须是整数")
    if low is not None:
        _require(value >= low, f"{field} 不能小于 {low}")
    return value


def validate_dataset(data: Any) -> dict[str, Any]:
    _require(isinstance(data, dict), "数据集顶层必须是 JSON 对象")
    for key in REQUIRED_TOP_LEVEL:
        _require(key in data, f"数据集缺少字段 {key}")
    version = data.get("schema_version")
    _require(isinstance(version, int) and version >= 1, "schema_version 必须是正整数")
    _require(version <= CURRENT_SCHEMA_VERSION, f"不支持更新的 schema_version={version}")

    meta = data["meta"]
    _require(isinstance(meta, dict), "meta 必须是对象")
    _require(isinstance(meta.get("patch", ""), str), "meta.patch 必须是字符串")

    champions = data["champions"]
    augments = data["augments"]
    _require(isinstance(champions, list) and champions, "champions 必须是非空数组")
    _require(isinstance(augments, list) and augments, "augments 必须是非空数组")

    champion_ids: set[int] = set()
    for index, row in enumerate(champions):
        _require(isinstance(row, dict), f"champions[{index}] 必须是对象")
        cid = _int(row.get("id"), f"champions[{index}].id", low=0)
        _require(cid not in champion_ids, f"重复的英雄 ID: {cid}")
        champion_ids.add(cid)
        _require(isinstance(row.get("name"), str) and row["name"], f"英雄 {cid} 缺少 name")
        _number(row.get("win_rate", 0), f"champions[{index}].win_rate", low=0, high=1)
        _number(row.get("pick_rate", 0), f"champions[{index}].pick_rate", low=0, high=1)
        _int(row.get("games", 0), f"champions[{index}].games", low=0)

    augment_ids: set[int] = set()
    for index, row in enumerate(augments):
        _require(isinstance(row, dict), f"augments[{index}] 必须是对象")
        aid = _int(row.get("id"), f"augments[{index}].id", low=0)
        _require(aid not in augment_ids, f"重复的海克斯 ID: {aid}")
        augment_ids.add(aid)
        _require(isinstance(row.get("name"), str) and row["name"], f"海克斯 {aid} 缺少 name")
        _number(row.get("win_rate", 0), f"augments[{index}].win_rate", low=0, high=1)
        _number(row.get("pick_rate", 0), f"augments[{index}].pick_rate", low=0, high=1)

    rows = data["champion_augments"]
    _require(isinstance(rows, list), "champion_augments 必须是数组")
    seen_pairs: set[tuple[int, int]] = set()
    for index, row in enumerate(rows):
        _require(isinstance(row, dict), f"champion_augments[{index}] 必须是对象")
        cid = _int(row.get("champion_id"), f"champion_augments[{index}].champion_id", low=0)
        aid = _int(row.get("augment_id"), f"champion_augments[{index}].augment_id", low=0)
        _require(cid in champion_ids, f"champion_augments[{index}] 引用未知英雄 {cid}")
        _require(aid in augment_ids, f"champion_augments[{index}] 引用未知海克斯 {aid}")
        _require((cid, aid) not in seen_pairs, f"重复的英雄/海克斯组合: {cid}/{aid}")
        seen_pairs.add((cid, aid))
        games = _int(row.get("games", 0), f"champion_augments[{index}].games", low=0)
        wins = _int(row.get("wins", 0), f"champion_augments[{index}].wins", low=0)
        _require(wins <= games, f"champion_augments[{index}] wins 大于 games")
        _number(row.get("win_rate", 0), f"champion_augments[{index}].win_rate", low=0, high=1)

    items = data["items"]
    _require(isinstance(items, list), "items 必须是数组")
    item_ids: set[str] = set()
    for index, row in enumerate(items):
        _require(isinstance(row, dict), f"items[{index}] 必须是对象")
        iid = str(row.get("id", ""))
        _require(bool(iid), f"items[{index}] 缺少 id")
        _require(iid not in item_ids, f"重复的装备 ID: {iid}")
        item_ids.add(iid)
        _require(isinstance(row.get("name", ""), str), f"items[{index}].name 必须是字符串")
        _int(row.get("total", 0), f"items[{index}].total", low=0)

    builds = data["builds"]
    _require(isinstance(builds, list), "builds 必须是数组")
    build_ids: set[int] = set()
    for index, row in enumerate(builds):
        _require(isinstance(row, dict), f"builds[{index}] 必须是对象")
        cid = _int(row.get("champion_id"), f"builds[{index}].champion_id", low=0)
        _require(cid in champion_ids, f"builds[{index}] 引用未知英雄 {cid}")
        _require(cid not in build_ids, f"重复的英雄出装: {cid}")
        build_ids.add(cid)
        for key in ("starting_item_ids", "boot_item_ids"):
            ids = row.get(key, [])
            _require(isinstance(ids, list), f"builds[{index}].{key} 必须是数组")
            for iid in ids:
                _require(str(iid) in item_ids, f"builds[{index}].{key} 引用未知装备 {iid}")
        for core in row.get("core_builds", []) or []:
            _require(isinstance(core, dict), f"builds[{index}].core_builds 元素必须是对象")
            for iid in core.get("item_ids", []):
                _require(str(iid) in item_ids, f"builds[{index}] 核心装引用未知装备 {iid}")

    return data
