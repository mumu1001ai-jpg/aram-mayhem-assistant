"""SQLite-backed statistics storage.

The database is a derived cache: it can always be rebuilt from the portable
JSON dataset.  Import is transactional so readers never see a half-filled
snapshot.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

from .models import (
    Augment,
    Champion,
    ChampionAugment,
    ChampionBuild,
    CoreBuild,
    DatasetMeta,
    DestinyBuild,
    ItemRef,
)
from .schema import CURRENT_SCHEMA_VERSION, validate_dataset

log = logging.getLogger(__name__)


class RepositoryError(RuntimeError):
    pass


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def _meta_from_dict(raw: dict[str, Any]) -> DatasetMeta:
    regions = raw.get("regions", [])
    if not isinstance(regions, list):
        regions = []
    return DatasetMeta(
        patch=str(raw.get("patch", "未知")),
        label=str(raw.get("label", "")),
        source=str(raw.get("source", "")),
        source_url=str(raw.get("source_url", "")),
        license=str(raw.get("license", "")),
        updated_at=str(raw.get("updated_at", "")),
        matches=int(raw.get("matches", 0) or 0),
        player_games=int(raw.get("player_games", 0) or 0),
        regions=tuple(str(item) for item in regions),
        notes=str(raw.get("notes", "")),
        is_demo=bool(raw.get("is_demo", False)),
        schema_version=int(raw.get("schema_version", CURRENT_SCHEMA_VERSION) or CURRENT_SCHEMA_VERSION),
    )


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS champions (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    alias TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    win_rate REAL NOT NULL DEFAULT 0,
    pick_rate REAL NOT NULL DEFAULT 0,
    games INTEGER NOT NULL DEFAULT 0,
    wins INTEGER NOT NULL DEFAULT 0,
    rank INTEGER NOT NULL DEFAULT 0,
    tier TEXT NOT NULL DEFAULT 'T2'
);
CREATE TABLE IF NOT EXISTS augments (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    rarity TEXT NOT NULL DEFAULT 'gold',
    description TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    win_rate REAL NOT NULL DEFAULT 0,
    pick_rate REAL NOT NULL DEFAULT 0,
    games INTEGER NOT NULL DEFAULT 0,
    wins INTEGER NOT NULL DEFAULT 0,
    tier TEXT NOT NULL DEFAULT 'T2'
);
CREATE TABLE IF NOT EXISTS champion_augments (
    champion_id INTEGER NOT NULL,
    augment_id INTEGER NOT NULL,
    games INTEGER NOT NULL DEFAULT 0,
    wins INTEGER NOT NULL DEFAULT 0,
    win_rate REAL NOT NULL DEFAULT 0,
    low_sample INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (champion_id, augment_id),
    FOREIGN KEY (champion_id) REFERENCES champions(id) ON DELETE CASCADE,
    FOREIGN KEY (augment_id) REFERENCES augments(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_champion_augments_champion ON champion_augments(champion_id);
CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    total INTEGER NOT NULL DEFAULT 0,
    types TEXT NOT NULL DEFAULT '[]',
    category TEXT NOT NULL DEFAULT 'other'
);
CREATE TABLE IF NOT EXISTS builds (
    champion_id INTEGER PRIMARY KEY,
    starting_item_ids TEXT NOT NULL DEFAULT '[]',
    core_builds TEXT NOT NULL DEFAULT '[]',
    boot_item_ids TEXT NOT NULL DEFAULT '[]',
    skill_priority TEXT NOT NULL DEFAULT '[]',
    skill_note TEXT NOT NULL DEFAULT '',
    spells TEXT NOT NULL DEFAULT '[]',
    destiny TEXT,
    notes TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (champion_id) REFERENCES champions(id) ON DELETE CASCADE
);
"""


class StatsRepository:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._champions: dict[int, Champion] | None = None
        self._augments: dict[int, Augment] | None = None
        self._items: dict[str, ItemRef] | None = None
        self._champ_aug_cache: dict[int, dict[int, ChampionAugment]] = {}
        self._open()

    # ------------------------------------------------------------------ setup
    def _open(self) -> None:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(SCHEMA_SQL)
        conn.commit()
        self._conn = conn

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RepositoryError("database is closed")
        return self._conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.execute("PRAGMA optimize")
                except sqlite3.Error:
                    pass
                self._conn.close()
                self._conn = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # --------------------------------------------------------------- importing
    @staticmethod
    def file_hash(path: str | Path) -> str:
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def needs_import(self, seed_path: str | Path) -> bool:
        seed_path = Path(seed_path)
        if not seed_path.exists():
            return False
        with self._lock:
            if self.is_empty():
                return True
            stored_version = self.get_meta_value("schema_version")
            if stored_version != str(CURRENT_SCHEMA_VERSION):
                return True
            stored = self.get_meta_value("seed_sha256")
            return stored != self.file_hash(seed_path)

    def import_json_file(self, path: str | Path) -> DatasetMeta:
        path = Path(path)
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
        except OSError as exc:
            raise RepositoryError(f"无法读取数据文件 {path}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise RepositoryError(f"数据文件不是有效 JSON {path}: {exc}") from exc
        return self.import_dataset(raw, seed_hash=self.file_hash(path))

    def import_dataset(self, data: Any, *, seed_hash: str = "") -> DatasetMeta:
        data = validate_dataset(data)
        meta = dict(data["meta"])
        meta["schema_version"] = int(data["schema_version"])
        meta.setdefault("source", "")
        meta.setdefault("license", "")

        champions = data["champions"]
        augments = data["augments"]
        champion_rows = [
            (
                int(row["id"]),
                str(row.get("name", "")),
                str(row.get("title", "")),
                str(row.get("alias", "")),
                json.dumps(list(row.get("tags", []) or []), ensure_ascii=False),
                float(row.get("win_rate", 0) or 0),
                float(row.get("pick_rate", 0) or 0),
                int(row.get("games", 0) or 0),
                int(row.get("wins", 0) or 0),
                int(row.get("rank", 0) or 0),
                str(row.get("tier", "T2") or "T2"),
            )
            for row in champions
        ]
        augment_rows = [
            (
                int(row["id"]),
                str(row.get("name", "")),
                str(row.get("rarity", "gold")),
                str(row.get("description", "")),
                json.dumps(list(row.get("tags", []) or []), ensure_ascii=False),
                float(row.get("win_rate", 0) or 0),
                float(row.get("pick_rate", 0) or 0),
                int(row.get("games", 0) or 0),
                int(row.get("wins", 0) or 0),
                str(row.get("tier", "T2") or "T2"),
            )
            for row in augments
        ]
        pair_rows = [
            (
                int(row["champion_id"]),
                int(row["augment_id"]),
                int(row.get("games", 0) or 0),
                int(row.get("wins", 0) or 0),
                float(row.get("win_rate", 0) or 0),
                1 if row.get("low_sample") else 0,
            )
            for row in data["champion_augments"]
        ]
        item_rows = [
            (
                str(row["id"]),
                str(row.get("name", "")),
                int(row.get("total", 0) or 0),
                json.dumps(list(row.get("types", []) or []), ensure_ascii=False),
                str(row.get("category", "other") or "other"),
            )
            for row in data["items"]
        ]
        build_rows = [
            (
                int(row["champion_id"]),
                json.dumps(list(row.get("starting_item_ids", []) or []), ensure_ascii=False),
                json.dumps(list(row.get("core_builds", []) or []), ensure_ascii=False),
                json.dumps(list(row.get("boot_item_ids", []) or []), ensure_ascii=False),
                json.dumps(list(row.get("skill_priority", []) or []), ensure_ascii=False),
                str(row.get("skill_note", "")),
                json.dumps(list(row.get("spells", []) or []), ensure_ascii=False),
                json.dumps(row.get("destiny"), ensure_ascii=False) if row.get("destiny") else None,
                str(row.get("notes", "")),
            )
            for row in data["builds"]
        ]

        now = datetime.now(UTC).isoformat(timespec="seconds")
        meta["imported_at"] = now
        with self._lock:
            conn = self.conn
            try:
                conn.execute("BEGIN IMMEDIATE")
                for table in (
                    "champion_augments",
                    "builds",
                    "items",
                    "augments",
                    "champions",
                    "meta",
                ):
                    conn.execute(f"DELETE FROM {table}")
                conn.executemany(
                    "INSERT INTO champions (id,name,title,alias,tags,win_rate,pick_rate,games,wins,rank,tier) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    champion_rows,
                )
                conn.executemany(
                    "INSERT INTO augments (id,name,rarity,description,tags,win_rate,pick_rate,games,wins,tier) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    augment_rows,
                )
                conn.executemany(
                    "INSERT INTO champion_augments (champion_id,augment_id,games,wins,win_rate,low_sample) "
                    "VALUES (?,?,?,?,?,?)",
                    pair_rows,
                )
                conn.executemany(
                    "INSERT INTO items (id,name,total,types,category) VALUES (?,?,?,?,?)",
                    item_rows,
                )
                conn.executemany(
                    "INSERT INTO builds (champion_id,starting_item_ids,core_builds,boot_item_ids,"
                    "skill_priority,skill_note,spells,destiny,notes) VALUES (?,?,?,?,?,?,?,?,?)",
                    build_rows,
                )
                meta_values = {
                    "dataset": json.dumps(meta, ensure_ascii=False),
                    "schema_version": str(data["schema_version"]),
                    "seed_sha256": seed_hash,
                    "imported_at": now,
                }
                conn.executemany(
                    "INSERT INTO meta (key,value) VALUES (?,?)",
                    [(key, value) for key, value in meta_values.items()],
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            self._champions = None
            self._augments = None
            self._items = None
            self._champ_aug_cache.clear()
            log.info(
                "Imported dataset %s: %d champions, %d augments, %d pairs, %d builds",
                meta.get("patch", "?"),
                len(champion_rows),
                len(augment_rows),
                len(pair_rows),
                len(build_rows),
            )
        return _meta_from_dict(meta)

    def is_empty(self) -> bool:
        with self._lock:
            row = self.conn.execute("SELECT COUNT(*) AS n FROM champions").fetchone()
            return not row or int(row["n"]) == 0

    def get_meta_value(self, key: str) -> str | None:
        with self._lock:
            row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return str(row["value"]) if row else None

    def dataset_meta(self) -> DatasetMeta:
        raw = _loads(self.get_meta_value("dataset"), {})
        if not isinstance(raw, dict):
            raw = {}
        raw.setdefault("schema_version", CURRENT_SCHEMA_VERSION)
        return _meta_from_dict(raw)

    # ------------------------------------------------------------------ lookups
    def _champion_cache(self) -> dict[int, Champion]:
        if self._champions is None:
            with self._lock:
                rows = self.conn.execute("SELECT * FROM champions").fetchall()
                self._champions = {
                    int(row["id"]): Champion(
                        id=int(row["id"]),
                        name=str(row["name"]),
                        title=str(row["title"]),
                        alias=str(row["alias"]),
                        tags=tuple(_loads(row["tags"], [])),
                        win_rate=float(row["win_rate"]),
                        pick_rate=float(row["pick_rate"]),
                        games=int(row["games"]),
                        wins=int(row["wins"]),
                        rank=int(row["rank"]),
                        tier=str(row["tier"]),
                    )
                    for row in rows
                }
        return self._champions

    def _augment_cache(self) -> dict[int, Augment]:
        if self._augments is None:
            with self._lock:
                rows = self.conn.execute("SELECT * FROM augments").fetchall()
                self._augments = {
                    int(row["id"]): Augment(
                        id=int(row["id"]),
                        name=str(row["name"]),
                        rarity=str(row["rarity"]),
                        description=str(row["description"]),
                        tags=tuple(_loads(row["tags"], [])),
                        win_rate=float(row["win_rate"]),
                        pick_rate=float(row["pick_rate"]),
                        games=int(row["games"]),
                        wins=int(row["wins"]),
                        tier=str(row["tier"]),
                    )
                    for row in rows
                }
        return self._augments

    def _item_cache(self) -> dict[str, ItemRef]:
        if self._items is None:
            with self._lock:
                rows = self.conn.execute("SELECT * FROM items").fetchall()
                self._items = {
                    str(row["id"]): ItemRef(
                        id=str(row["id"]),
                        name=str(row["name"]),
                        total=int(row["total"]),
                        types=tuple(_loads(row["types"], [])),
                        category=str(row["category"] or "other"),
                    )
                    for row in rows
                }
        return self._items

    def get_champion(self, champion_id: int) -> Champion | None:
        return self._champion_cache().get(int(champion_id))

    def get_augment(self, augment_id: int) -> Augment | None:
        return self._augment_cache().get(int(augment_id))

    def get_item(self, item_id: str) -> ItemRef:
        return self._item_cache().get(str(item_id), ItemRef(id=str(item_id), name=str(item_id)))

    def champions(self) -> list[Champion]:
        return sorted(self._champion_cache().values(), key=lambda c: (c.rank or 999, -c.win_rate))

    def augments(self) -> list[Augment]:
        return list(self._augment_cache().values())

    def items(self) -> list[ItemRef]:
        return list(self._item_cache().values())

    def champion_augments(self, champion_id: int) -> dict[int, ChampionAugment]:
        champion_id = int(champion_id)
        cached = self._champ_aug_cache.get(champion_id)
        if cached is not None:
            return cached
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM champion_augments WHERE champion_id=?", (champion_id,)
            ).fetchall()
            result = {
                int(row["augment_id"]): ChampionAugment(
                    champion_id=int(row["champion_id"]),
                    augment_id=int(row["augment_id"]),
                    games=int(row["games"]),
                    wins=int(row["wins"]),
                    win_rate=float(row["win_rate"]),
                    low_sample=bool(row["low_sample"]),
                )
                for row in rows
            }
            self._champ_aug_cache[champion_id] = result
            return result

    def get_champion_augment(self, champion_id: int, augment_id: int) -> ChampionAugment | None:
        return self.champion_augments(champion_id).get(int(augment_id))

    def champion_options(self) -> dict[int, str]:
        return {c.id: c.name for c in self._champion_cache().values()}

    def find_champions(self, query: str) -> list[Champion]:
        q = query.strip().casefold()
        if not q:
            return []
        matches = []
        for champion in self._champion_cache().values():
            haystack = {champion.name.casefold(), champion.alias.casefold(), champion.title.casefold()}
            if q in haystack or any(q in value for value in haystack if value):
                matches.append(champion)
        return sorted(matches, key=lambda c: (len(c.name), c.rank or 999))

    # ------------------------------------------------------------------- build
    def get_build(self, champion_id: int) -> ChampionBuild | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM builds WHERE champion_id=?", (int(champion_id),)).fetchone()
        if not row:
            return None
        items = self._item_cache()

        def resolve(item_ids: Iterable[Any]) -> tuple[ItemRef, ...]:
            result = []
            for item_id in item_ids or []:
                key = str(item_id)
                result.append(items.get(key, ItemRef(id=key, name=f"装备 {key}")))
            return tuple(result)

        cores: list[CoreBuild] = []
        for core in _loads(row["core_builds"], []):
            if not isinstance(core, dict):
                continue
            cores.append(
                CoreBuild(
                    items=resolve(core.get("item_ids", [])),
                    games=int(core.get("games", 0) or 0),
                    win_rate=float(core.get("win_rate", 0) or 0),
                    pick_rate=(float(core["pick_rate"]) if core.get("pick_rate") is not None else None),
                )
            )
        destiny = None
        raw_destiny = _loads(row["destiny"], None)
        if isinstance(raw_destiny, dict) and raw_destiny.get("item_ids"):
            destiny = DestinyBuild(
                items=resolve(raw_destiny.get("item_ids", [])),
                games=int(raw_destiny.get("games", 0) or 0),
                win_rate=float(raw_destiny.get("win_rate", 0) or 0),
                note=str(raw_destiny.get("note", "")),
            )
        return ChampionBuild(
            champion_id=int(row["champion_id"]),
            starting_items=resolve(_loads(row["starting_item_ids"], [])),
            core_builds=tuple(cores),
            boots=resolve(_loads(row["boot_item_ids"], [])),
            skill_priority=tuple(str(x) for x in _loads(row["skill_priority"], [])),
            skill_note=str(row["skill_note"]),
            spells=tuple(str(x) for x in _loads(row["spells"], [])),
            destiny=destiny,
            notes=str(row["notes"]),
        )

    def counts(self) -> dict[str, int]:
        with self._lock:
            result = {}
            for table in ("champions", "augments", "champion_augments", "items", "builds"):
                row = self.conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()
                result[table] = int(row["n"]) if row else 0
            return result

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"StatsRepository({self.db_path!s})"
