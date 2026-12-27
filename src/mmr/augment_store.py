"""Per-match multi-source ARAM: Mayhem augment store and post-game LCU extractor.

Because Riot's local ``127.0.0.1:2999`` Live Client Data endpoint does not
reliably expose selected augments for ARAM: Mayhem (``KIWI``), this module
merges strictly read-only augment observations across verified channels:

1. ``live_client`` / ``match_history`` (official client JSON when exposed)
2. ``manual`` (explicit user entry or correction in the overlay)
3. ``scoreboard_cv`` (passive read-only ``TAB`` scoreboard icon matching)
4. ``self_scan`` (optional match from user's own augment-card OCR scan)

All entries stay strictly scoped to the current match and are never fabricated.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from ..data.models import AugmentSnapshot
from ..lcu.live_client import _normalize_augment_rarity, _parse_augments
from ..lcu.mmr_roster import RosterMember

SOURCE_PRIORITY: dict[str, int] = {
    "self_scan": 1,
    "scoreboard_cv": 2,
    "manual": 3,
    "live_client": 4,
    "match_history": 4,
}

SOURCE_LABELS: dict[str, str] = {
    "live_client": "实时接口",
    "match_history": "结算战绩",
    "manual": "手动录入",
    "scoreboard_cv": "记分板识别",
    "self_scan": "选卡识别",
}


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _extract_slot_augments(
    stats: dict[str, Any] | None,
    augment_lookup: Callable[[int | str], tuple[int, str, str] | None] | None,
) -> tuple[AugmentSnapshot, ...]:
    if not isinstance(stats, dict):
        return ()
    synthetic: dict[str, Any] = {}
    for idx in range(1, 7):
        for key in (
            f"playerAugment{idx}",
            f"PLAYER_AUGMENT_{idx}",
            f"augment{idx}",
            f"AUGMENT_{idx}",
        ):
            val = stats.get(key)
            if val not in (None, "", 0, "0"):
                synthetic[f"playerAugment{idx}"] = val
                break
    for key in ("augments", "playerAugments", "cherryAugments"):
        val = stats.get(key)
        if isinstance(val, list) and val:
            synthetic[key] = val
    return _parse_augments(synthetic, augment_lookup=augment_lookup) if synthetic else ()


@dataclass(frozen=True)
class StoredAugmentEntry:
    augments: tuple[AugmentSnapshot, ...]
    source: str
    confidence: float = 1.0
    updated_at: float = 0.0


@dataclass(frozen=True)
class PostGameParticipantAugments:
    puuid: str = ""
    riot_id: str = ""
    summoner_name: str = ""
    champion_id: int = 0
    team_id: int = 0
    augments: tuple[AugmentSnapshot, ...] = ()


@dataclass(frozen=True)
class PostGameAugmentReport:
    game_id: int = 0
    game_mode: str = ""
    queue_id: int | None = None
    participants: tuple[PostGameParticipantAugments, ...] = ()

    @property
    def has_augments(self) -> bool:
        return any(p.augments for p in self.participants)


def extract_postgame_augments(
    payload: dict[str, Any] | None,
    *,
    augment_lookup: Callable[[int | str], tuple[int, str, str] | None] | None = None,
) -> PostGameAugmentReport:
    """Parse ``playerAugment1..6`` from either ``match_detail`` or ``eog-stats-block``."""

    if not isinstance(payload, dict):
        return PostGameAugmentReport()

    game_id = max(0, _safe_int(payload.get("gameId"), 0))
    game_mode = str(payload.get("gameMode") or "")
    queue_raw = payload.get("queueId")
    if queue_raw is None and isinstance(payload.get("queue"), dict):
        queue_raw = payload["queue"].get("id")
    queue_id = _safe_int(queue_raw, 0) or None

    items: list[PostGameParticipantAugments] = []

    # Format A: /lol-match-history/v1/games/{gameId}
    participants = payload.get("participants")
    identities = payload.get("participantIdentities")
    if isinstance(participants, list) and participants:
        id_map: dict[int, dict[str, Any]] = {}
        if isinstance(identities, list):
            for entry in identities:
                if not isinstance(entry, dict):
                    continue
                pid = _safe_int(entry.get("participantId"), 0)
                player = entry.get("player")
                if pid > 0 and isinstance(player, dict):
                    id_map[pid] = player
        for p in participants:
            if not isinstance(p, dict):
                continue
            pid = _safe_int(p.get("participantId"), 0)
            player = id_map.get(pid) or {}
            stats = p.get("stats") if isinstance(p.get("stats"), dict) else {}
            augs = _extract_slot_augments(stats, augment_lookup) or _extract_slot_augments(p, augment_lookup)
            puuid = str(player.get("puuid") or p.get("puuid") or "").strip()
            gname = str(player.get("gameName") or player.get("riotIdGameName") or "").strip()
            tag = str(player.get("tagLine") or player.get("riotIdTagLine") or "").strip()
            riot_id = f"{gname}#{tag}" if (gname and tag) else str(player.get("riotId") or "").strip()
            sname = str(player.get("summonerName") or player.get("displayName") or gname or "").strip()
            cid = max(0, _safe_int(p.get("championId"), 0))
            tid = max(0, _safe_int(p.get("teamId"), 0))
            items.append(
                PostGameParticipantAugments(
                    puuid=puuid,
                    riot_id=riot_id,
                    summoner_name=sname,
                    champion_id=cid,
                    team_id=tid,
                    augments=augs,
                )
            )
        return PostGameAugmentReport(
            game_id=game_id,
            game_mode=game_mode,
            queue_id=queue_id,
            participants=tuple(items),
        )

    # Format B: /lol-end-of-game/v1/eog-stats-block
    teams = payload.get("teams")
    if isinstance(teams, list) and teams:
        for team in teams:
            if not isinstance(team, dict):
                continue
            tid = max(0, _safe_int(team.get("teamId"), 0))
            players = team.get("players")
            if not isinstance(players, list):
                continue
            for p in players:
                if not isinstance(p, dict):
                    continue
                stats = p.get("stats") if isinstance(p.get("stats"), dict) else {}
                augs = _extract_slot_augments(stats, augment_lookup) or _extract_slot_augments(p, augment_lookup)
                puuid = str(p.get("puuid") or "").strip()
                gname = str(p.get("riotIdGameName") or p.get("gameName") or "").strip()
                tag = str(p.get("riotIdTagLine") or p.get("tagLine") or "").strip()
                riot_id = f"{gname}#{tag}" if (gname and tag) else str(p.get("riotId") or "").strip()
                sname = str(p.get("summonerName") or p.get("displayName") or gname or "").strip()
                cid = max(0, _safe_int(p.get("championId"), 0))
                items.append(
                    PostGameParticipantAugments(
                        puuid=puuid,
                        riot_id=riot_id,
                        summoner_name=sname,
                        champion_id=cid,
                        team_id=tid,
                        augments=augs,
                    )
                )

    return PostGameAugmentReport(
        game_id=game_id,
        game_mode=game_mode,
        queue_id=queue_id,
        participants=tuple(items),
    )


def _dedup_augments(augs: Iterable[AugmentSnapshot]) -> tuple[AugmentSnapshot, ...]:
    out: list[AugmentSnapshot] = []
    seen: set[tuple[int, str]] = set()
    for aug in augs:
        norm_rarity = _normalize_augment_rarity(aug.rarity) or aug.rarity
        key = (aug.id, aug.name.casefold() if aug.id <= 0 else "")
        if key in seen:
            continue
        seen.add(key)
        out.append(
            AugmentSnapshot(
                id=max(0, int(aug.id)),
                name=aug.name,
                raw_name=aug.raw_name or aug.name,
                rarity=norm_rarity,
            )
        )
    return tuple(out[:6])


class MatchAugmentStore:
    """Thread-safe per-match store merging read-only augment observations."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._game_key = ""
        self._entries: dict[str, StoredAugmentEntry] = {}

    def _ensure_game_locked(self, game_key: str) -> None:
        key = str(game_key or "").strip()
        if not key:
            return
        if self._game_key and self._game_key != key:
            self._entries.clear()
        self._game_key = key

    def current_game_key(self) -> str:
        with self._lock:
            return self._game_key

    def record(
        self,
        game_key: str,
        player_key: str,
        augments: Iterable[AugmentSnapshot],
        *,
        source: str,
        confidence: float = 1.0,
        mode: str = "replace",  # replace | add | merge_if_higher
    ) -> StoredAugmentEntry | None:
        pkey = str(player_key or "").strip()
        if not pkey:
            return None
        incoming = _dedup_augments(augments)
        if not incoming and mode != "replace":
            return None

        now = time.time()
        src_prio = SOURCE_PRIORITY.get(source, 0)
        with self._lock:
            self._ensure_game_locked(game_key)
            existing = self._entries.get(pkey)
            if mode == "replace":
                if not incoming:
                    self._entries.pop(pkey, None)
                    return None
                entry = StoredAugmentEntry(
                    augments=incoming,
                    source=source,
                    confidence=round(float(confidence), 3),
                    updated_at=now,
                )
                self._entries[pkey] = entry
                return entry
            if mode == "add":
                merged = _dedup_augments([*(existing.augments if existing else ()), *incoming])
                entry = StoredAugmentEntry(
                    augments=merged,
                    source=source if (not existing or src_prio >= SOURCE_PRIORITY.get(existing.source, 0)) else existing.source,
                    confidence=round(float(confidence), 3),
                    updated_at=now,
                )
                self._entries[pkey] = entry
                return entry
            # merge_if_higher: keep higher-priority source, or richer count at same priority
            if existing is not None:
                ex_prio = SOURCE_PRIORITY.get(existing.source, 0)
                if ex_prio > src_prio:
                    return existing
                if ex_prio == src_prio and len(incoming) < len(existing.augments):
                    return existing
            entry = StoredAugmentEntry(
                augments=incoming,
                source=source,
                confidence=round(float(confidence), 3),
                updated_at=now,
            )
            self._entries[pkey] = entry
            return entry

    def clear(self, game_key: str = "", player_key: str | None = None) -> None:
        with self._lock:
            if game_key and self._game_key and self._game_key != game_key:
                return
            if player_key is None:
                self._entries.clear()
            else:
                self._entries.pop(player_key, None)

    def resolve_for_match(
        self,
        game_key: str,
        roster_members: tuple[RosterMember, ...] | list[RosterMember],
    ) -> tuple[dict[str, StoredAugmentEntry], list[str]]:
        """Return ``({player_key: StoredAugmentEntry}, sorted_active_sources)``."""

        resolved: dict[str, StoredAugmentEntry] = {}
        active_sources: list[str] = []
        with self._lock:
            if game_key and self._game_key and self._game_key != game_key:
                # Clear stale entries only when transitioning to a distinct non-empty match.
                self._entries.clear()
                self._game_key = game_key
            elif game_key and not self._game_key:
                self._game_key = game_key

            for member in roster_members:
                stored = self._entries.get(member.key)
                live_augs = member.augments
                if live_augs:
                    chosen = StoredAugmentEntry(augments=live_augs, source="live_client", confidence=1.0)
                    # Let manual or match_history still display if stored entry has equal/higher priority and more items
                    if stored is not None and (
                        (stored.source == "match_history" and len(stored.augments) >= len(live_augs))
                        or (stored.source == "manual" and len(stored.augments) > len(live_augs))
                    ):
                        chosen = stored
                elif stored is not None and stored.augments:
                    chosen = stored
                else:
                    continue
                resolved[member.key] = chosen
                if chosen.source not in active_sources:
                    active_sources.append(chosen.source)
        return resolved, active_sources

    def summary(self) -> dict[str, Any]:
        with self._lock:
            counts: dict[str, int] = {}
            for entry in self._entries.values():
                counts[entry.source] = counts.get(entry.source, 0) + 1
            return {
                "game_key": self._game_key,
                "player_count": len(self._entries),
                "by_source": counts,
            }
