"""Build the portable dataset used by the assistant.

Input: a local checkout of ``czgreat/aramhex-data`` (CC BY-NC 4.0) plus
CommunityDragon's localized game metadata.  Output: one normalized JSON file
that the runtime imports into SQLite.

Usage:
    python scripts/build_seed.py --aramhex-dir C:\\path\\to\\aramhex-data
    python scripts/sync_data.py --accept-license

The generated data is *not* official Tencent/Riot statistics.  Keep the
attribution in the output and in the UI.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.core.paths import PROJECT_ROOT
from src.data.scoring import tier_from_percentile, tier_from_rank
from src.data.store import StatsRepository

CD_BASE = (
    "https://raw.communitydragon.org/latest/plugins/rcp-be-lol-game-data/global/zh_cn/v1"
)
CD_FILES = ("champion-summary.json", "cherry-augments.json")

SPELL_NAMES = {
    "1": "净化",
    "3": "虚弱",
    "4": "闪现",
    "6": "幽灵疾步",
    "7": "治疗术",
    "11": "惩戒",
    "12": "传送",
    "13": "清晰术",
    "14": "点燃",
    "21": "屏障",
    "30": "回城",
    "31": "惩戒",
    "32": "标记",
    "39": "闪现",
}

STARTER_ITEMS = {
    "ad": ("1036", "长剑"),
    "ap": ("1052", "增幅典籍"),
    "tank": ("2051", "守护者号角"),
    "support": ("1004", "仙女护符"),
}
POTION = ("2003", "生命药水")

BOOTS = {
    "ad": ("3006", "3158"),
    "ap": ("3020", "3158"),
    "tank": ("3047", "3111"),
    "support": ("3158", "3020"),
}

AUGMENT_TAG_MAP = {
    "kDamage": "伤害",
    "kUtility": "功能",
    "kResilience": "生存",
    "kSpeed": "速度",
    "kAlly": "团队",
    "kEconomy": "经济",
    "kGeneral": "通用",
    "kQuest": "任务",
    "kQuestline": "任务",
    "kStatAnvil": "属性",
    "kClassicish": "经典",
}


@dataclass
class BuildInputs:
    heroes: dict[str, Any]
    augments: dict[str, Any]
    hero_augments: dict[str, Any]
    core_builds: dict[str, Any]
    hero_items: dict[str, Any]
    hero_spells: dict[str, Any]
    hero_augment_items: dict[str, Any]
    items: dict[str, Any]
    meta: dict[str, Any]
    champion_summary: list[dict[str, Any]] = field(default_factory=list)
    cherry_augments: list[dict[str, Any]] = field(default_factory=list)


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _download_json(url: str, cache_dir: Path, *, timeout: float = 30.0) -> Any:
    cache_dir.mkdir(parents=True, exist_ok=True)
    name = url.rsplit("/", 1)[-1]
    target = cache_dir / name
    if target.exists():
        try:
            return _load_json(target)
        except (OSError, json.JSONDecodeError):
            pass
    response = requests.get(url, timeout=timeout, headers={"User-Agent": "ARAM-Mayhem-Assistant/0.1"})
    response.raise_for_status()
    payload = response.json()
    target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


def load_inputs(aramhex_dir: Path, *, metadata_cache: Path | None = None, use_network: bool = True) -> BuildInputs:
    root = aramhex_dir
    latest_file = root / "latest.json"
    if latest_file.exists():
        latest = _load_json(latest_file)
        relative = latest.get("path")
        if relative:
            root = root / relative
    if not (root / "heroes.json").exists():
        raise SystemExit(
            f"找不到 heroes.json。请传 --aramhex-dir 指向 aramhex-data 仓库根目录或 patches/<版本>/<规则> 目录：{root}"
        )

    cache = metadata_cache or (PROJECT_ROOT / "data" / "raw" / "communitydragon")
    champion_summary: list[dict[str, Any]] = []
    cherry_augments: list[dict[str, Any]] = []
    if use_network:
        try:
            champion_summary = _download_json(f"{CD_BASE}/champion-summary.json", cache)
            cherry_augments = _download_json(f"{CD_BASE}/cherry-augments.json", cache)
        except Exception as exc:  # metadata is optional; stats remain usable
            print(f"[warn] CommunityDragon metadata unavailable: {exc}", file=sys.stderr)

    return BuildInputs(
        heroes=_load_json(root / "heroes.json"),
        augments=_load_json(root / "augments.json"),
        hero_augments=_load_json(root / "hero_augments.json"),
        core_builds=_load_json(root / "core_builds.json"),
        hero_items=_load_json(root / "hero_items.json"),
        hero_spells=_load_json(root / "hero_spells.json"),
        hero_augment_items=_load_json(root / "hero_augment_items.json"),
        items=_load_json(root / "item_metadata.json"),
        meta=_load_json(root / "meta.json"),
        champion_summary=champion_summary,
        cherry_augments=cherry_augments,
    )


def _safe_rate(wins: int, games: int) -> float:
    return float(wins / games) if games > 0 else 0.0


def _augment_tags(raw: dict[str, Any], cd: dict[int, dict[str, Any]]) -> list[str]:
    tags = []
    for value in cd.get(int(raw.get("_id", 0)), {}).get("augmentDisplayTags", []) or []:
        label = AUGMENT_TAG_MAP.get(value)
        if label and label not in tags:
            tags.append(label)
    return tags


def _spell_combo(raw: dict[str, Any]) -> list[str]:
    if not isinstance(raw, dict) or not raw:
        return ["闪现", "标记"]
    ranked = sorted(
        ((int(info.get("games", 0) or 0), key, info) for key, info in raw.items()),
        reverse=True,
    )
    for games, key, _info in ranked:
        if games < 100:
            continue
        parts = str(key).split("+")
        names = [SPELL_NAMES.get(part, f"技能{part}") for part in parts]
        if names:
            return names
    return ["闪现", "标记"]


def _profile(hero: dict[str, Any], champion_tags: list[str], cores: list[dict[str, Any]], item_map: dict[str, Any]) -> str:
    if "tank" in champion_tags:
        return "tank"
    if "support" in champion_tags and "mage" not in champion_tags:
        return "support"
    counter: Counter[str] = Counter()
    for core in cores:
        for iid in core.get("items", []) or []:
            for item_type in item_map.get(str(iid), {}).get("types", []) or []:
                counter[item_type] += 1
    physical = sum(counter[name] for name in ("Damage", "AttackSpeed", "CriticalStrike", "OnHit", "ArmorPenetration"))
    magic = sum(counter[name] for name in ("SpellDamage", "MagicPenetration", "Mana", "AbilityHaste"))
    tank = sum(counter[name] for name in ("Health", "Armor", "SpellBlock", "Tenacity"))
    if tank > max(physical, magic) and tank >= 2:
        return "tank"
    if magic > physical:
        return "ap"
    if physical > 0:
        return "ad"
    if "mage" in champion_tags:
        return "ap"
    if "marksman" in champion_tags or "assassin" in champion_tags or "fighter" in champion_tags:
        return "ad"
    if "support" in champion_tags:
        return "support"
    return "ap"


def _build_entries(
    inputs: BuildInputs,
    *,
    champion_ids: set[int],
    tags_by_id: dict[int, list[str]],
    skill_overrides: dict[int, dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    items_out = []
    for iid, raw in inputs.items.items():
        if not isinstance(raw, dict):
            continue
        items_out.append(
            {
                "id": str(iid),
                "name": str(raw.get("name", "")),
                "total": int(raw.get("total", 0) or 0),
                "types": list(raw.get("types", []) or []),
                "category": str(raw.get("category", "other") or "other"),
            }
        )
    known_items = {row["id"] for row in items_out}

    def ensure_item(iid: str, fallback_name: str = "") -> None:
        if iid in known_items:
            return
        raw = inputs.items.get(iid, {}) if isinstance(inputs.items, dict) else {}
        items_out.append(
            {
                "id": iid,
                "name": str(raw.get("name") or fallback_name or f"装备 {iid}"),
                "total": int(raw.get("total", 0) or 0),
                "types": list(raw.get("types", []) or []),
                "category": str(raw.get("category", "other") or "other"),
            }
        )
        known_items.add(iid)

    core_out: dict[int, list[dict[str, Any]]] = {}
    for cid in champion_ids:
        raw_cores = inputs.core_builds.get(str(cid), []) or []
        cores = []
        for core in raw_cores[:3]:
            ids = [str(x) for x in core.get("items", []) or []]
            if not ids:
                continue
            for iid in ids:
                ensure_item(iid)
            cores.append(
                {
                    "item_ids": ids,
                    "games": int(core.get("games", 0) or 0),
                    "win_rate": float(core.get("win", 0) or 0),
                    "pick_rate": float(core.get("pick", 0) or 0),
                }
            )
        if cores:
            core_out[cid] = cores

    builds = []
    for cid in sorted(champion_ids):
        hero = inputs.heroes.get(str(cid), {}) if isinstance(inputs.heroes, dict) else {}
        champion_tags = tags_by_id.get(cid, [])
        cores = core_out.get(cid, [])
        profile = _profile(hero, champion_tags, cores, inputs.items)
        starter_id, _starter_name = STARTER_ITEMS.get(profile, STARTER_ITEMS["ap"])
        potion_id, _ = POTION
        for iid in (starter_id, potion_id):
            ensure_item(iid)
        starter_ids = [starter_id, potion_id]
        boot_ids = list(BOOTS.get(profile, BOOTS["ap"]))
        for iid in boot_ids:
            ensure_item(iid)

        override = skill_overrides.get(cid) or {}
        priority = [str(x).upper() for x in override.get("priority", ["Q", "W", "E"])]
        note = str(
            override.get(
                "note",
                "通用模板：主Q → 副W → 有R点R；不是海斗统计数据，请根据对局与个人熟练度调整。",
            )
        )

        destiny = None
        raw_destiny = (inputs.hero_augment_items.get(str(cid), {}) or {}).get("3081")
        if isinstance(raw_destiny, dict):
            entries = []
            for item in raw_destiny.get("items", []) or []:
                iid = str(item.get("item", ""))
                if not iid:
                    continue
                ensure_item(iid, str(item.get("name", "")))
                games = int(item.get("games", 0) or 0)
                wins = int(item.get("wins", 0) or 0)
                if games <= 0:
                    continue
                entries.append(
                    {
                        "item_id": iid,
                        "games": games,
                        "wins": wins,
                        "win_rate": _safe_rate(wins, games),
                        "style": str(item.get("style", "") or ""),
                    }
                )
            if entries:
                entries.sort(key=lambda row: (row["win_rate"], row["games"]), reverse=True)
                total_games = sum(row["games"] for row in entries)
                total_wins = sum(row["wins"] for row in entries)
                style_note = " / ".join(
                    f"{row['style'] + ': ' if row['style'] else ''}{inputs.items.get(row['item_id'], {}).get('name', row['item_id'])}"
                    for row in entries
                )
                destiny = {
                    "item_ids": [row["item_id"] for row in entries],
                    "games": total_games,
                    "win_rate": _safe_rate(total_wins, total_games),
                    "note": style_note or "命运之武器首件传说装备参考",
                }

        builds.append(
            {
                "champion_id": cid,
                "starting_item_ids": starter_ids,
                "core_builds": cores,
                "boot_item_ids": boot_ids,
                "skill_priority": priority,
                "skill_note": note,
                "spells": _spell_combo(inputs.hero_spells.get(str(cid), {})),
                "destiny": destiny,
                "notes": "核心三件套来自统计样本；出门装与鞋子按定位推荐，非胜率结论。",
            }
        )
    return items_out, builds


def build_dataset(
    aramhex_dir: str | Path,
    *,
    metadata_cache: str | Path | None = None,
    use_network: bool = True,
    skill_orders_path: str | Path | None = None,
) -> dict[str, Any]:
    inputs = load_inputs(
        Path(aramhex_dir),
        metadata_cache=Path(metadata_cache) if metadata_cache else None,
        use_network=use_network,
    )
    cd_champions = {int(row["id"]): row for row in inputs.champion_summary if isinstance(row, dict)}
    cd_augments = {int(row["id"]): row for row in inputs.cherry_augments if isinstance(row, dict)}
    aliases = {cid: str(row.get("alias", "")) for cid, row in cd_champions.items()}
    tags_by_id = {
        cid: [str(tag) for tag in row.get("roles", []) or []]
        for cid, row in cd_champions.items()
    }

    champion_ids = {int(cid) for cid in inputs.heroes}
    total_champions = len(champion_ids)

    champions = []
    ranked = sorted(
        ((int(cid), row) for cid, row in inputs.heroes.items()),
        key=lambda item: int(item[1].get("rank", 9999) or 9999),
    )
    for cid, raw in ranked:
        games = int(raw.get("games", 0) or 0)
        wins = int(raw.get("wins", 0) or 0)
        rank = int(raw.get("rank", 0) or 0)
        champions.append(
            {
                "id": cid,
                "name": str(raw.get("name", "")),
                "title": str(raw.get("title", "")),
                "alias": aliases.get(cid, ""),
                "tags": tags_by_id.get(cid, []),
                "win_rate": float(raw.get("win_rate", _safe_rate(wins, games)) or 0),
                "pick_rate": float(raw.get("pick_rate", 0) or 0),
                "games": games,
                "wins": wins,
                "rank": rank,
                "tier": tier_from_rank(rank, total_champions),
            }
        )

    # Aggregate global augment totals from the champion x augment table.  Every
    # pair is keyed by the player's champion, so summing across champions gives
    # the number of player-games in which the augment was held.
    aggregate: dict[int, dict[str, int]] = {}
    for cid_text, per_champion in inputs.hero_augments.items():
        for aid_text, stats in per_champion.items():
            aid = int(aid_text)
            entry = aggregate.setdefault(aid, {"games": 0, "wins": 0})
            entry["games"] += int(stats.get("games", 0) or 0)
            entry["wins"] += int(stats.get("wins", 0) or 0)

    matches = int(inputs.meta.get("matches", {}).get("valid", 0) or 0)
    player_games = max(1, matches * 10)
    eligible = sorted(
        (
            (aid, _safe_rate(entry["wins"], entry["games"]), entry["games"])
            for aid, entry in aggregate.items()
            if entry["games"] >= 3000
        ),
        key=lambda item: (item[1], item[2]),
        reverse=True,
    )
    rank_by_id = {aid: index for index, (aid, _rate, _games) in enumerate(eligible, start=1)}

    augments = []
    for aid_text, raw in inputs.augments.items():
        aid = int(aid_text)
        entry = aggregate.get(aid, {"games": 0, "wins": 0})
        cd = cd_augments.get(aid, {})
        games = int(entry["games"])
        wins = int(entry["wins"])
        rate = _safe_rate(wins, games)
        if games >= 3000 and aid in rank_by_id:
            tier = tier_from_percentile((rank_by_id[aid] - 1) / max(1, len(eligible) - 1))
        elif games < 3000:
            tier = "T2"
        else:
            tier = "T2"
        augments.append(
            {
                "id": aid,
                "name": str(raw.get("name", cd.get("nameTRA", ""))),
                "rarity": str(raw.get("rarity", "gold")),
                "description": "",
                "tags": _augment_tags({"_id": aid}, cd_augments),
                "win_rate": rate if games else 0.0,
                "pick_rate": games / player_games if player_games else 0.0,
                "games": games,
                "wins": wins,
                "tier": tier,
            }
        )
    augments.sort(key=lambda row: (row["tier"], -row["win_rate"], -row["games"]))

    pairs = []
    augment_ids = {int(aid) for aid in inputs.augments}
    for cid_text, per_champion in inputs.hero_augments.items():
        cid = int(cid_text)
        for aid_text, stats in per_champion.items():
            aid = int(aid_text)
            if aid not in augment_ids:
                continue
            games = int(stats.get("games", 0) or 0)
            if games < 10:
                continue
            wins = int(stats.get("wins", 0) or 0)
            pairs.append(
                {
                    "champion_id": cid,
                    "augment_id": aid,
                    "games": games,
                    "wins": wins,
                    "win_rate": _safe_rate(wins, games),
                    "low_sample": bool(stats.get("low_sample")) or games < 3000,
                }
            )

    skill_overrides: dict[int, dict[str, Any]] = {}
    if skill_orders_path:
        path = Path(skill_orders_path)
        if path.exists():
            raw = _load_json(path)
            if isinstance(raw, dict):
                for key, value in raw.items():
                    try:
                        skill_overrides[int(key)] = value
                    except (TypeError, ValueError):
                        continue

    items_out, builds = _build_entries(
        inputs,
        champion_ids=champion_ids,
        tags_by_id=tags_by_id,
        skill_overrides=skill_overrides,
    )

    # Only keep item rows that are actually referenced, plus all metadata for
    # future UI features.  Sorting makes diffs easier to read across releases.
    items_out.sort(key=lambda row: (len(row["id"]), row["id"]))
    builds.sort(key=lambda row: row["champion_id"])
    pairs.sort(key=lambda row: (row["champion_id"], -row["games"]))

    mode_label = str(inputs.meta.get("mode_label", "常规"))
    label = f"{inputs.meta.get('patch', '?')} · 国服{mode_label}"
    notes = (
        "统计样本不是全服数据；海克斯胜率与持有是相关关系，不代表因果。"
        "低样本组合的胜率波动较大。"
    )
    meta = {
        "schema_version": 2,
        "patch": str(inputs.meta.get("patch", "?")),
        "label": label,
        "source": "AramHex",
        "source_url": "https://github.com/czgreat/aramhex-data",
        "license": "CC BY-NC 4.0",
        "attribution": "海克斯大乱斗统计数据（github.com/czgreat/aramhex-data），CC BY-NC 4.0",
        "updated_at": str(inputs.meta.get("snapshot_at", "")),
        "matches": matches,
        "player_games": player_games,
        "regions": list(inputs.meta.get("regions", []) or []),
        "notes": notes,
        "is_demo": False,
        "mode": str(inputs.meta.get("mode", "normal")),
        "builds": list(inputs.meta.get("builds", []) or []),
        "limitations": list(inputs.meta.get("limitations", []) or []),
    }

    return {
        "schema_version": 2,
        "meta": meta,
        "champions": champions,
        "augments": augments,
        "champion_augments": pairs,
        "items": items_out,
        "builds": builds,
    }


def write_dataset(data: dict[str, Any], out_path: str | Path, *, db_path: str | Path | None = None) -> None:
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"[ok] wrote {out} ({out.stat().st_size / 1024 / 1024:.2f} MB)")
    if db_path:
        repo = StatsRepository(db_path)
        try:
            repo.import_json_file(out)
            print(f"[ok] initialized {db_path}")
        finally:
            repo.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the ARAM: Mayhem assistant dataset")
    parser.add_argument("--aramhex-dir", required=True, help="aramhex-data checkout root or patch directory")
    parser.add_argument("--out", default=str(PROJECT_ROOT / "data" / "seed_16.23.json"))
    parser.add_argument("--db", default="")
    parser.add_argument("--metadata-cache", default=str(PROJECT_ROOT / "data" / "raw" / "communitydragon"))
    parser.add_argument("--no-network", action="store_true", help="do not fetch CommunityDragon metadata")
    parser.add_argument("--skill-orders", default=str(PROJECT_ROOT / "config" / "skill_orders.json"))
    args = parser.parse_args(argv)
    data = build_dataset(
        args.aramhex_dir,
        metadata_cache=args.metadata_cache,
        use_network=not args.no_network,
        skill_orders_path=args.skill_orders,
    )
    write_dataset(data, args.out, db_path=args.db or None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
