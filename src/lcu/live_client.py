"""Read-only Riot Live Client Data reader (https://127.0.0.1:2999).

Reads only officially exposed in-game scoreboard state without touching game
memory or fabricating hidden enemy picks.  Rate-limited to at most one request
per second with short timeouts and graceful fallback when no match is active.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any

import requests
import urllib3

from ..data.models import (
    ActivePlayerStats,
    AugmentSnapshot,
    ChampSelectState,
    DeathEventSummary,
    ItemRef,
    ItemSnapshot,
    LiveGameSnapshot,
    PlayerSnapshot,
    TeamSnapshot,
)

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

log = logging.getLogger(__name__)

LIVE_CLIENT_BASE = "https://127.0.0.1:2999"
ALL_GAME_DATA_URL = f"{LIVE_CLIENT_BASE}/liveclientdata/allgamedata"
PLAYER_LIST_URL = f"{LIVE_CLIENT_BASE}/liveclientdata/playerlist"

_RAW_SPELL_MAP = {
    "summonerflash": "闪现",
    "summonersnowball": "标记",
    "summonerheal": "治疗术",
    "summonerbarrier": "屏障",
    "summonerdot": "点燃",
    "summonerexhaust": "虚弱",
    "summonerhaste": "幽灵疾步",
    "summonerboost": "净化",
    "summonermana": "清晰术",
    "summonerteleport": "传送",
    "summonersmite": "惩戒",
}

# Localization / resource key words that appear inside rawChampionName and must
# NEVER be treated as champion names (e.g. "Name" -> fuzzy "Nami", "Skin" -> "Sion").
_RAW_RESERVED_TOKENS = frozenset(
    {
        "game",
        "character",
        "characters",
        "displayname",
        "name",
        "skin",
        "title",
        "champion",
        "tft",
        "base",
        "default",
        "generatedtip",
        "localized",
    }
)

_RAW_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^game_character_(?:skin_)?displayname_([A-Za-z0-9]+)", re.IGNORECASE),
    re.compile(r"^characters?_([A-Za-z0-9]+)_(?:name|displayname|title)$", re.IGNORECASE),
    re.compile(r"^characters?/([A-Za-z0-9]+)", re.IGNORECASE),
)


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _normalize_identity(value: Any) -> str:
    text = str(value or "").strip().casefold()
    if "#" in text:
        left, right = text.split("#", 1)
        return f"{left.strip()}#{right.strip()}"
    return text


def _split_identity(value: Any) -> tuple[str, str]:
    """Return ``(full_key, base_name_without_tag)`` for Riot ID / summoner matching."""

    norm = _normalize_identity(value)
    if not norm:
        return "", ""
    if "#" in norm:
        base, tag = norm.split("#", 1)
        return (f"{base}#{tag}" if tag else base), base
    return norm, norm


def _collect_identity_keys(
    source: dict[str, Any] | None = None,
    *,
    extra_hints: str | Iterable[str] = (),
) -> tuple[set[str], set[str]]:
    """Extract ``(full_keys, base_keys)`` from Riot player objects and LCU hints."""

    full_keys: set[str] = set()
    base_keys: set[str] = set()

    def add(raw: Any) -> None:
        full, base = _split_identity(raw)
        if full:
            full_keys.add(full)
        if base:
            base_keys.add(base)

    if isinstance(source, dict):
        for field_name in ("riotId", "summonerName", "riotIdGameName", "displayName", "gameName"):
            add(source.get(field_name))
        gname = str(source.get("riotIdGameName") or source.get("gameName") or "").strip()
        tag = str(source.get("riotIdTagLine") or source.get("tagLine") or "").strip()
        if gname and tag:
            add(f"{gname}#{tag}")

    if isinstance(extra_hints, str):
        add(extra_hints)
    else:
        for hint in extra_hints:
            add(hint)

    return full_keys, base_keys


def _extract_raw_champion_candidates(raw_name: str) -> tuple[str, ...]:
    """Extract clean champion alias candidates from all Riot ``rawChampionName`` formats.

    Handles both legacy ``game_character_displayname_Ahri`` and reworked/modern
    ``Character_Aatrox_Name`` / ``game_character_skin_displayname_Aatrox_1`` keys
    without ever returning reserved tokens like ``Name`` or ``Skin``.
    """

    text = str(raw_name or "").strip()
    if not text:
        return ()

    candidates: list[str] = []

    def push(token: str) -> None:
        cleaned = token.strip()
        if not cleaned:
            return
        low = cleaned.casefold()
        if low in _RAW_RESERVED_TOKENS or cleaned.isdigit():
            return
        if cleaned not in candidates:
            candidates.append(cleaned)

    for pattern in _RAW_PATTERNS:
        match = pattern.match(text)
        if match:
            push(match.group(1))

    parts = [tok for tok in re.split(r"[_\s/\\-]+", text) if tok]
    filtered = [tok for tok in parts if tok.casefold() not in _RAW_RESERVED_TOKENS and not tok.isdigit()]
    for tok in filtered:
        push(tok)
    if len(filtered) >= 2:
        push("".join(filtered))
    return tuple(candidates)


def _extract_raw_champion_key(raw_name: str) -> str:
    candidates = _extract_raw_champion_candidates(raw_name)
    return candidates[0] if candidates else ""


def _parse_spell_name(spell: Any) -> str:
    if isinstance(spell, str):
        return spell.strip()
    if not isinstance(spell, dict):
        return ""
    display = str(spell.get("displayName") or "").strip()
    if display:
        return display
    raw = str(spell.get("rawDisplayName") or "").strip().casefold()
    for token, label in _RAW_SPELL_MAP.items():
        if token in raw:
            return label
    return ""


def _parse_spells(raw_spells: Any) -> tuple[str, ...]:
    if not isinstance(raw_spells, dict):
        return ()
    result: list[str] = []
    for key in ("summonerSpellOne", "summonerSpellTwo"):
        name = _parse_spell_name(raw_spells.get(key))
        if name:
            result.append(name)
    return tuple(result)


def _parse_items(
    raw_items: Any,
    item_lookup: Callable[[str], ItemRef | None] | None = None,
) -> tuple[ItemSnapshot, ...]:
    if not isinstance(raw_items, list):
        return ()
    parsed: list[ItemSnapshot] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        item_id_int = _safe_int(raw.get("itemID"), 0)
        if item_id_int <= 0:
            continue
        item_id = str(item_id_int)
        meta = item_lookup(item_id) if item_lookup is not None else None
        name = (meta.name if meta and meta.name else "") or str(raw.get("displayName") or f"装备 {item_id}")
        price = (meta.total if meta and meta.total > 0 else 0) or _safe_int(raw.get("price"), 0)
        types = tuple(meta.types) if meta else ()
        category = meta.category if meta else "other"
        consumable = bool(raw.get("consumable", False)) or ("Consumable" in types)
        parsed.append(
            ItemSnapshot(
                id=item_id,
                name=name,
                count=max(1, _safe_int(raw.get("count"), 1)),
                price=max(0, price),
                slot=_safe_int(raw.get("slot"), len(parsed)),
                consumable=consumable,
                types=types,
                category=category,
            )
        )
    parsed.sort(key=lambda item: item.slot)
    return tuple(parsed)


_AUGMENT_LIST_KEYS: tuple[str, ...] = (
    "augments",
    "playerAugments",
    "cherryAugments",
    "selectedAugments",
    "arenaAugments",
    "perkAugments",
)
_AUGMENT_SLOT_KEYS: tuple[str, ...] = tuple(
    key for idx in range(1, 7) for key in (f"playerAugment{idx}", f"augment{idx}")
)


def _normalize_augment_rarity(raw_rarity: Any) -> str:
    low = str(raw_rarity or "").strip().casefold()
    if "prism" in low:
        return "prismatic"
    if "silver" in low:
        return "silver"
    if "gold" in low:
        return "gold"
    return ""


def _parse_augments(
    source: dict[str, Any] | None,
    augment_lookup: Callable[[int | str], tuple[int, str, str] | None] | None = None,
) -> tuple[AugmentSnapshot, ...]:
    """Extract ARAM: Mayhem / Arena augment entries from a Riot player object.

    Handles both list payloads (``augments`` / ``playerAugments`` /
    ``cherryAugments``) and flat numbered IDs (``playerAugment1..6``).  Returns
    an empty tuple when the local client build does not expose augment data.
    """

    if not isinstance(source, dict):
        return ()

    raw_entries: list[Any] = []
    for key in _AUGMENT_LIST_KEYS:
        val = source.get(key)
        if isinstance(val, list) and val:
            raw_entries.extend(val)
    for key in _AUGMENT_SLOT_KEYS:
        val = source.get(key)
        if val not in (None, "", 0, "0"):
            raw_entries.append(val)

    if not raw_entries:
        return ()

    parsed: list[AugmentSnapshot] = []
    seen_keys: set[tuple[int, str]] = set()
    for entry in raw_entries:
        aid = 0
        raw_name = ""
        disp_name = ""
        rarity = ""

        if isinstance(entry, dict):
            aid = _safe_int(entry.get("id") or entry.get("augmentId") or entry.get("augmentID"), 0)
            disp_name = str(entry.get("displayName") or entry.get("name") or "").strip()
            raw_name = str(entry.get("rawDisplayName") or entry.get("apiName") or disp_name).strip()
            rarity = _normalize_augment_rarity(entry.get("rarity") or entry.get("tier"))
        elif isinstance(entry, bool):
            continue
        elif isinstance(entry, int):
            aid = entry
        elif isinstance(entry, str):
            text = entry.strip()
            if not text:
                continue
            if text.isdigit():
                aid = int(text)
            else:
                raw_name = text
                disp_name = text
        else:
            continue

        if aid <= 0 and not disp_name and not raw_name:
            continue

        resolved_id = aid
        resolved_name = disp_name
        resolved_rarity = rarity
        if augment_lookup is not None:
            found = None
            if aid > 0:
                found = augment_lookup(aid)
            if found is None and disp_name:
                found = augment_lookup(disp_name)
            if found is None and raw_name and raw_name != disp_name:
                found = augment_lookup(raw_name)
            if found is not None:
                f_id, f_name, f_rarity = found
                if f_id > 0:
                    resolved_id = f_id
                if f_name:
                    resolved_name = f_name
                if f_rarity and not resolved_rarity:
                    resolved_rarity = _normalize_augment_rarity(f_rarity)

        final_name = resolved_name or raw_name or (f"海克斯 {resolved_id}" if resolved_id > 0 else "")
        if not final_name:
            continue
        dedup_key = (resolved_id, final_name if resolved_id <= 0 else "")
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        parsed.append(
            AugmentSnapshot(
                id=max(0, resolved_id),
                name=final_name,
                raw_name=raw_name,
                rarity=resolved_rarity,
            )
        )
    return tuple(parsed[:6])


def _parse_active_stats(active_player: Any) -> ActivePlayerStats | None:
    if not isinstance(active_player, dict):
        return None
    stats = active_player.get("championStats")
    if not isinstance(stats, dict) or not stats:
        return None
    return ActivePlayerStats(
        attack_damage=_safe_float(stats.get("attackDamage")),
        ability_power=_safe_float(stats.get("abilityPower")),
        armor=_safe_float(stats.get("armor")),
        magic_resist=_safe_float(stats.get("magicResist")),
        max_health=_safe_float(stats.get("maxHealth")),
        attack_speed=_safe_float(stats.get("attackSpeed")),
        crit_chance=_safe_float(stats.get("critChance")),
        ability_haste=_safe_float(stats.get("abilityHaste")),
        armor_pen_flat=_safe_float(stats.get("physicalLethality") or stats.get("armorPenetrationFlat")),
        armor_pen_percent=_safe_float(stats.get("armorPenetrationPercent")),
        magic_pen_flat=_safe_float(stats.get("magicPenetrationFlat")),
        magic_pen_percent=_safe_float(stats.get("magicPenetrationPercent")),
        life_steal=_safe_float(stats.get("lifeSteal")),
        omnivamp=_safe_float(stats.get("omnivamp")),
    )


def _resolve_champion(
    champion_name: str,
    raw_champion_name: str,
    champion_lookup: Callable[[str], tuple[int, str] | None] | None,
) -> tuple[int, str]:
    raw_candidates = _extract_raw_champion_candidates(raw_champion_name)
    if champion_lookup is None:
        return 0, champion_name or (raw_candidates[0] if raw_candidates else "")

    candidates: list[str] = list(raw_candidates)
    disp = str(champion_name or "").strip()
    if disp:
        if disp not in candidates:
            candidates.append(disp)
        for token in re.split(r"[\s·•・/]+", disp):
            tok = token.strip()
            if tok and tok not in candidates:
                candidates.append(tok)

    for candidate in candidates:
        if not candidate or candidate.casefold() in _RAW_RESERVED_TOKENS:
            continue
        found = champion_lookup(candidate)
        if found is not None and found[0] > 0:
            return found[0], found[1] or disp or candidate
    return 0, disp or (raw_candidates[0] if raw_candidates else "")


def _locate_self_index(
    raw_rows: list[dict[str, Any]],
    parsed_players: list[PlayerSnapshot],
    *,
    active_player: dict[str, Any],
    summoner_hint: str | Iterable[str],
    my_champion_id_hint: int,
) -> int | None:
    """Four-tier deterministic self-player matching inside ``allPlayers``."""

    active_full, active_base = _collect_identity_keys(active_player)
    hint_full, hint_base = _collect_identity_keys(extra_hints=summoner_hint)

    player_keys = [_collect_identity_keys(row) for row in raw_rows]

    # Tier 1: exact Riot ID / full summoner match against activePlayer
    if active_full:
        for idx, (p_full, _p_base) in enumerate(player_keys):
            if p_full & active_full:
                return idx

    # Tier 2: base-name match (ignoring #tagLine differences) against activePlayer
    if active_base:
        matches = [idx for idx, (_p_full, p_base) in enumerate(player_keys) if p_base & active_base]
        if len(matches) == 1:
            return matches[0]
        if matches and my_champion_id_hint > 0:
            for idx in matches:
                if parsed_players[idx].champion_id == my_champion_id_hint:
                    return idx
        if matches:
            return matches[0]

    # Tier 3: LCU current_summoner hints (full match first, then base name)
    if hint_full:
        for idx, (p_full, _p_base) in enumerate(player_keys):
            if p_full & hint_full:
                return idx
    if hint_base:
        matches = [idx for idx, (_p_full, p_base) in enumerate(player_keys) if p_base & hint_base]
        if len(matches) == 1:
            return matches[0]
        if matches and my_champion_id_hint > 0:
            for idx in matches:
                if parsed_players[idx].champion_id == my_champion_id_hint:
                    return idx
        if matches:
            return matches[0]

    # Tier 4: LCU champ-select my_champion_id fallback when unique in allPlayers
    if my_champion_id_hint > 0:
        champ_matches = [
            idx for idx, player in enumerate(parsed_players) if player.champion_id == my_champion_id_hint
        ]
        if len(champ_matches) == 1:
            return champ_matches[0]

    return None


def _extract_event_list(raw_events: Any) -> list[dict[str, Any]]:
    if isinstance(raw_events, dict):
        items = raw_events.get("Events")
        if isinstance(items, list):
            return [row for row in items if isinstance(row, dict)]
        return []
    if isinstance(raw_events, list):
        return [row for row in raw_events if isinstance(row, dict)]
    return []


def _parse_last_death_event(
    raw_events: Any,
    raw_rows: list[dict[str, Any]],
    players: list[PlayerSnapshot],
    *,
    self_index: int | None,
    active_player: dict[str, Any],
    summoner_hint: str | Iterable[str],
) -> DeathEventSummary | None:
    """Find the most recent ``ChampionKill`` event where the local player was slain."""

    events = _extract_event_list(raw_events)
    if not events or self_index is None or self_index >= len(players):
        return None

    self_full, self_base = _collect_identity_keys(raw_rows[self_index], extra_hints=summoner_hint)
    act_full, act_base = _collect_identity_keys(active_player)
    self_full |= act_full
    self_base |= act_base
    if not self_full and not self_base:
        return None

    player_keys = [_collect_identity_keys(row) for row in raw_rows]
    self_team = players[self_index].team

    def _matches_self(raw_name: Any) -> bool:
        full, base = _split_identity(raw_name)
        if full and full in self_full:
            return True
        return bool(base and base in self_base)

    def _resolve_participant(raw_name: Any) -> PlayerSnapshot | None:
        full, base = _split_identity(raw_name)
        if not full and not base:
            return None
        if full:
            for idx, (p_full, _p_base) in enumerate(player_keys):
                if full in p_full:
                    return players[idx]
        if base:
            matches = [idx for idx, (_p_full, p_base) in enumerate(player_keys) if base in p_base]
            if len(matches) == 1:
                return players[matches[0]]
            enemy_matches = [idx for idx in matches if players[idx].team != self_team]
            if enemy_matches:
                return players[enemy_matches[0]]
            if matches:
                return players[matches[0]]
        return None

    latest_row: dict[str, Any] | None = None
    latest_key = (-1.0, -1)
    for idx, ev in enumerate(events):
        if str(ev.get("EventName") or "") != "ChampionKill":
            continue
        if not _matches_self(ev.get("VictimName")):
            continue
        ev_time = _safe_float(ev.get("EventTime"), 0.0)
        ev_id = _safe_int(ev.get("EventID"), idx)
        sort_key = (ev_time, ev_id)
        if latest_row is None or sort_key >= latest_key:
            latest_row = ev
            latest_key = sort_key

    if latest_row is None:
        return None

    killer_raw = str(latest_row.get("KillerName") or "").strip()
    killer_player = _resolve_participant(killer_raw)
    raw_assisters = latest_row.get("Assisters")
    assister_names: list[str] = []
    assister_cids: list[int] = []
    assister_cnames: list[str] = []
    if isinstance(raw_assisters, list):
        for entry in raw_assisters:
            aname = str(entry or "").strip()
            if not aname:
                continue
            assister_names.append(aname)
            aplayer = _resolve_participant(aname)
            if aplayer is not None and aplayer.champion_id > 0 and aplayer.champion_id not in assister_cids:
                assister_cids.append(aplayer.champion_id)
                assister_cnames.append(aplayer.champion_name)

    return DeathEventSummary(
        event_id=_safe_int(latest_row.get("EventID"), 0),
        event_time=max(0.0, _safe_float(latest_row.get("EventTime"), 0.0)),
        killer_name=killer_raw,
        killer_champion_id=killer_player.champion_id if killer_player else 0,
        killer_champion_name=killer_player.champion_name if killer_player else "",
        assister_names=tuple(assister_names),
        assister_champion_ids=tuple(assister_cids),
        assister_champion_names=tuple(assister_cnames),
    )


def parse_playerlist(
    raw_players: Any,
    *,
    active_player: dict[str, Any] | None = None,
    game_data: dict[str, Any] | None = None,
    events: Any = None,
    summoner_hint: str | Iterable[str] = "",
    my_champion_id_hint: int = 0,
    champion_lookup: Callable[[str], tuple[int, str] | None] | None = None,
    item_lookup: Callable[[str], ItemRef | None] | None = None,
    augment_lookup: Callable[[int | str], tuple[int, str, str] | None] | None = None,
    now: float | None = None,
) -> LiveGameSnapshot:
    """Parse Riot Live Client ``playerlist`` (and optional ``activePlayer``/``gameData``)."""

    timestamp = time.time() if now is None else now
    if not isinstance(raw_players, list) or not raw_players:
        return LiveGameSnapshot(
            available=False,
            in_game=False,
            source="none",
            updated_at=timestamp,
        )

    active = active_player if isinstance(active_player, dict) else {}
    gdata = game_data if isinstance(game_data, dict) else {}

    raw_rows: list[dict[str, Any]] = []
    players: list[PlayerSnapshot] = []
    for row in raw_players:
        if not isinstance(row, dict):
            continue
        raw_champ = str(row.get("rawChampionName") or "")
        disp_champ = str(row.get("championName") or "")
        cid, resolved_name = _resolve_champion(disp_champ, raw_champ, champion_lookup)
        scores = row.get("scores") if isinstance(row.get("scores"), dict) else {}
        team = str(row.get("team") or "").upper()
        raw_rows.append(row)
        players.append(
            PlayerSnapshot(
                champion_id=cid,
                champion_name=resolved_name or disp_champ or _extract_raw_champion_key(raw_champ),
                raw_champion_name=raw_champ,
                summoner_name=str(row.get("summonerName") or row.get("riotIdGameName") or ""),
                riot_id=str(row.get("riotId") or ""),
                team=team,
                level=max(1, _safe_int(row.get("level"), 1)),
                kills=max(0, _safe_int(scores.get("kills"), 0)),
                deaths=max(0, _safe_int(scores.get("deaths"), 0)),
                assists=max(0, _safe_int(scores.get("assists"), 0)),
                creep_score=max(0, _safe_int(scores.get("creepScore"), 0)),
                is_dead=bool(row.get("isDead", False)),
                respawn_timer=max(0.0, _safe_float(row.get("respawnTimer"), 0.0)),
                summoner_spells=_parse_spells(row.get("summonerSpells")),
                items=_parse_items(row.get("items"), item_lookup=item_lookup),
                augments=_parse_augments(row, augment_lookup=augment_lookup),
                is_self=False,
                is_enemy=False,
            )
        )

    if not players:
        return LiveGameSnapshot(
            available=False,
            in_game=False,
            source="none",
            updated_at=timestamp,
        )

    self_index = _locate_self_index(
        raw_rows,
        players,
        active_player=active,
        summoner_hint=summoner_hint,
        my_champion_id_hint=my_champion_id_hint,
    )
    self_team = players[self_index].team if self_index is not None else (players[0].team or "ORDER")

    allies: list[PlayerSnapshot] = []
    enemies: list[PlayerSnapshot] = []
    self_player: PlayerSnapshot | None = None
    active_augs = _parse_augments(active, augment_lookup=augment_lookup)
    for idx, player in enumerate(players):
        is_self = self_index is not None and idx == self_index
        is_enemy = bool(player.team and player.team != self_team)
        augments = player.augments
        if is_self and not augments and active_augs:
            augments = active_augs
        updated = PlayerSnapshot(
            champion_id=player.champion_id,
            champion_name=player.champion_name,
            raw_champion_name=player.raw_champion_name,
            summoner_name=player.summoner_name,
            riot_id=player.riot_id,
            team=player.team,
            level=player.level,
            kills=player.kills,
            deaths=player.deaths,
            assists=player.assists,
            creep_score=player.creep_score,
            is_dead=player.is_dead,
            respawn_timer=player.respawn_timer,
            summoner_spells=player.summoner_spells,
            items=player.items,
            augments=augments,
            is_self=is_self,
            is_enemy=is_enemy,
        )
        if is_self:
            self_player = updated
        if is_enemy:
            enemies.append(updated)
        else:
            allies.append(updated)

    enemy_team_id = enemies[0].team if enemies else ("CHAOS" if self_team == "ORDER" else "ORDER")
    last_death_event = _parse_last_death_event(
        events,
        raw_rows,
        players,
        self_index=self_index,
        active_player=active,
        summoner_hint=summoner_hint,
    )
    event_aug_map = _parse_augment_events(events, augment_lookup=augment_lookup)
    if event_aug_map:
        def _merge_event_augs(group: list[PlayerSnapshot]) -> list[PlayerSnapshot]:
            merged: list[PlayerSnapshot] = []
            for p in group:
                if p.augments:
                    merged.append(p)
                    continue
                matched_augs: list[AugmentSnapshot] = []
                fulls, bases = _collect_identity_keys(
                    extra_hints=(p.riot_id, p.summoner_name, p.champion_name)
                )
                for key_id in (*fulls, *bases):
                    if key_id in event_aug_map:
                        matched_augs.extend(event_aug_map[key_id])
                if matched_augs:
                    dedup: list[AugmentSnapshot] = []
                    seen: set[tuple[int, str]] = set()
                    for aug in matched_augs:
                        dk = (aug.id, aug.name.casefold() if aug.id <= 0 else "")
                        if dk not in seen:
                            seen.add(dk)
                            dedup.append(aug)
                    merged.append(
                        PlayerSnapshot(
                            champion_id=p.champion_id,
                            champion_name=p.champion_name,
                            raw_champion_name=p.raw_champion_name,
                            summoner_name=p.summoner_name,
                            riot_id=p.riot_id,
                            team=p.team,
                            level=p.level,
                            kills=p.kills,
                            deaths=p.deaths,
                            assists=p.assists,
                            creep_score=p.creep_score,
                            is_dead=p.is_dead,
                            respawn_timer=p.respawn_timer,
                            summoner_spells=p.summoner_spells,
                            items=p.items,
                            augments=tuple(dedup[:6]),
                            is_self=p.is_self,
                            is_enemy=p.is_enemy,
                        )
                    )
                else:
                    merged.append(p)
            return merged

        allies = _merge_event_augs(allies)
        enemies = _merge_event_augs(enemies)
        if self_player is not None:
            for p in allies:
                if p.is_self:
                    self_player = p
                    break

    schema_keys: list[str] = []
    if active:
        for k in sorted(active.keys()):
            schema_keys.append(f"active:{k}")
    if raw_rows and isinstance(raw_rows[0], dict):
        for k in sorted(raw_rows[0].keys()):
            schema_keys.append(f"player:{k}")
    if isinstance(events, dict) and isinstance(events.get("Events"), list):
        ev_names = sorted(
            {
                str(ev.get("EventName") or "").strip()
                for ev in events["Events"]
                if isinstance(ev, dict) and str(ev.get("EventName") or "").strip()
            }
        )
        for ev_name in ev_names:
            schema_keys.append(f"event:{ev_name}")

    return LiveGameSnapshot(
        available=True,
        in_game=True,
        source="live_client",
        game_mode=str(gdata.get("gameMode") or ""),
        game_time=max(0.0, _safe_float(gdata.get("gameTime"), 0.0)),
        map_number=_safe_int(gdata.get("mapNumber"), 0),
        current_gold=max(0.0, _safe_float(active.get("currentGold"), 0.0)),
        active_stats=_parse_active_stats(active),
        self_player=self_player,
        my_team=TeamSnapshot(team_id=self_team, is_enemy=False, players=tuple(allies), hidden_count=0),
        enemy_team=TeamSnapshot(team_id=enemy_team_id, is_enemy=True, players=tuple(enemies), hidden_count=0),
        last_death_event=last_death_event,
        augment_schema_keys=tuple(schema_keys[:64]),
        updated_at=timestamp,
        stale=False,
        error="",
    )


def _parse_augment_events(
    events: Any,
    *,
    augment_lookup: Callable[[int | str], tuple[int, str, str] | None] | None = None,
) -> dict[str, list[AugmentSnapshot]]:
    """Defensively extract any augment-related entries inside ``events.Events``."""

    if not isinstance(events, dict):
        return {}
    ev_list = events.get("Events")
    if not isinstance(ev_list, list):
        return {}
    out: dict[str, list[AugmentSnapshot]] = {}
    for ev in ev_list:
        if not isinstance(ev, dict):
            continue
        ev_name = str(ev.get("EventName") or "").casefold()
        if "augment" not in ev_name and "kiwi" not in ev_name:
            continue
        raw_aug = (
            ev.get("AugmentID")
            or ev.get("AugmentId")
            or ev.get("AugmentName")
            or ev.get("Augment")
            or ev.get("augmentId")
            or ev.get("augmentName")
        )
        if raw_aug in (None, "", 0, "0"):
            continue
        augs = _parse_augments({"augments": [raw_aug]}, augment_lookup=augment_lookup)
        if not augs:
            continue
        player_name = (
            ev.get("PlayerName")
            or ev.get("SummonerName")
            or ev.get("RiotID")
            or ev.get("Recipient")
            or ev.get("VictimName")
            or ""
        )
        fulls, bases = _collect_identity_keys(extra_hints=str(player_name))
        for key_id in (*fulls, *bases):
            out.setdefault(key_id, []).extend(augs)
    return out


def parse_live_game(
    payload: Any,
    *,
    summoner_hint: str | Iterable[str] = "",
    my_champion_id_hint: int = 0,
    champion_lookup: Callable[[str], tuple[int, str] | None] | None = None,
    item_lookup: Callable[[str], ItemRef | None] | None = None,
    augment_lookup: Callable[[int | str], tuple[int, str, str] | None] | None = None,
    now: float | None = None,
) -> LiveGameSnapshot:
    """Parse Riot Live Client ``allgamedata`` JSON payload."""

    if not isinstance(payload, dict):
        return LiveGameSnapshot(available=False, in_game=False, source="none", updated_at=now or time.time())
    return parse_playerlist(
        payload.get("allPlayers"),
        active_player=payload.get("activePlayer") if isinstance(payload.get("activePlayer"), dict) else None,
        game_data=payload.get("gameData") if isinstance(payload.get("gameData"), dict) else None,
        events=payload.get("events"),
        summoner_hint=summoner_hint,
        my_champion_id_hint=my_champion_id_hint,
        champion_lookup=champion_lookup,
        item_lookup=item_lookup,
        augment_lookup=augment_lookup,
        now=now,
    )


def champ_select_live_snapshot(
    state: ChampSelectState | None,
    *,
    champion_by_id: Callable[[int], tuple[str, str] | None] | None = None,
    summoner_name: str = "",
    now: float | None = None,
) -> LiveGameSnapshot:
    """Build a read-only ``LiveGameSnapshot`` from LCU champ-select state.

    Never fabricates hidden enemy champions: when ``theirTeam`` has no revealed
    champion IDs, ``enemy_team.players`` stays empty and ``hidden_count`` records
    that enemy picks are not yet public.
    """

    timestamp = time.time() if now is None else now
    if state is None:
        return LiveGameSnapshot(available=False, in_game=False, source="none", updated_at=timestamp)

    ally_ids = list(state.ally_champion_ids)
    if state.my_champion_id > 0 and state.my_champion_id not in ally_ids:
        ally_ids.insert(0, state.my_champion_id)

    def make_player(cid: int, *, is_self: bool, is_enemy: bool) -> PlayerSnapshot:
        name, alias = (f"英雄 {cid}", "")
        if champion_by_id is not None:
            found = champion_by_id(cid)
            if found is not None:
                name, alias = found
        return PlayerSnapshot(
            champion_id=cid,
            champion_name=name,
            raw_champion_name=alias,
            summoner_name=summoner_name if is_self else "",
            team="ENEMY" if is_enemy else "ALLY",
            level=1,
            is_self=is_self,
            is_enemy=is_enemy,
        )

    allies: list[PlayerSnapshot] = []
    self_player: PlayerSnapshot | None = None
    for cid in ally_ids:
        if cid <= 0:
            continue
        is_self = cid == state.my_champion_id
        snap = make_player(cid, is_self=is_self, is_enemy=False)
        allies.append(snap)
        if is_self:
            self_player = snap

    enemies = [
        make_player(cid, is_self=False, is_enemy=True)
        for cid in state.enemy_champion_ids
        if cid > 0
    ]
    hidden_enemies = max(0, 5 - len(enemies))
    has_any = bool(allies or enemies)
    return LiveGameSnapshot(
        available=has_any,
        in_game=False,
        source="lcu_champ_select" if has_any else "none",
        game_mode=state.game_mode,
        game_time=0.0,
        map_number=12 if state.is_aram else 0,
        current_gold=1400.0 if state.is_aram else 500.0,
        active_stats=None,
        self_player=self_player,
        my_team=TeamSnapshot(team_id="ALLY", is_enemy=False, players=tuple(allies), hidden_count=0),
        enemy_team=TeamSnapshot(
            team_id="ENEMY",
            is_enemy=True,
            players=tuple(enemies),
            hidden_count=hidden_enemies,
        ),
        updated_at=state.updated_at or timestamp,
        stale=False,
        error="",
    )


class LiveClientReader:
    """Rate-limited, read-only client for Riot's local Live Client Data API."""

    def __init__(
        self,
        *,
        base_url: str = LIVE_CLIENT_BASE,
        timeout: float = 0.8,
        min_interval: float = 1.0,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = max(0.2, float(timeout))
        self.min_interval = max(1.0, float(min_interval))
        self._lock = threading.RLock()
        self._session = session or requests.Session()
        # Local loopback must bypass Windows system proxies (Clash/v2ray/etc.).
        self._session.trust_env = False
        self._session.verify = False
        self._last_fetch_mono = 0.0
        self._last_snapshot: LiveGameSnapshot | None = None

    def close(self) -> None:
        with self._lock:
            try:
                self._session.close()
            except Exception:
                pass

    def invalidate(self) -> None:
        with self._lock:
            self._last_fetch_mono = 0.0
            self._last_snapshot = None

    def fetch(
        self,
        *,
        summoner_hint: str | Iterable[str] = "",
        my_champion_id_hint: int = 0,
        champion_lookup: Callable[[str], tuple[int, str] | None] | None = None,
        item_lookup: Callable[[str], ItemRef | None] | None = None,
        augment_lookup: Callable[[int | str], tuple[int, str, str] | None] | None = None,
        force: bool = False,
    ) -> LiveGameSnapshot:
        """Fetch the latest in-game snapshot, at most once per ``min_interval``."""

        with self._lock:
            now_mono = time.monotonic()
            if (
                not force
                and self._last_snapshot is not None
                and now_mono - self._last_fetch_mono < self.min_interval
            ):
                return self._last_snapshot
            self._last_fetch_mono = now_mono

            snapshot = self._fetch_uncached(
                summoner_hint=summoner_hint,
                my_champion_id_hint=my_champion_id_hint,
                champion_lookup=champion_lookup,
                item_lookup=item_lookup,
                augment_lookup=augment_lookup,
            )
            self._last_snapshot = snapshot
            return snapshot

    def _fetch_uncached(
        self,
        *,
        summoner_hint: str | Iterable[str],
        my_champion_id_hint: int,
        champion_lookup: Callable[[str], tuple[int, str] | None] | None,
        item_lookup: Callable[[str], ItemRef | None] | None,
        augment_lookup: Callable[[int | str], tuple[int, str, str] | None] | None,
    ) -> LiveGameSnapshot:
        now = time.time()
        all_url = f"{self.base_url}/liveclientdata/allgamedata"
        players_url = f"{self.base_url}/liveclientdata/playerlist"

        try:
            response = self._session.get(all_url, timeout=self.timeout, verify=False)
            if response.status_code == 200:
                payload = response.json()
                snapshot = parse_live_game(
                    payload,
                    summoner_hint=summoner_hint,
                    my_champion_id_hint=my_champion_id_hint,
                    champion_lookup=champion_lookup,
                    item_lookup=item_lookup,
                    augment_lookup=augment_lookup,
                    now=now,
                )
                if snapshot.available:
                    return snapshot
            elif response.status_code not in (404, 400):
                return self._degrade(f"Live Client Data 返回 HTTP {response.status_code}", now=now, transient=True)
        except requests.Timeout:
            return self._degrade("Live Client Data 请求超时", now=now, transient=True)
        except requests.ConnectionError:
            return LiveGameSnapshot(
                available=False,
                in_game=False,
                source="none",
                updated_at=now,
                error="当前未进入游戏对局",
            )
        except (requests.RequestException, ValueError) as exc:
            return self._degrade(f"Live Client Data 解析失败：{exc}", now=now, transient=False)

        # Fallback to playerlist endpoint when allgamedata is unavailable/partial.
        try:
            response = self._session.get(players_url, timeout=self.timeout, verify=False)
            if response.status_code == 200:
                payload = response.json()
                return parse_playerlist(
                    payload,
                    summoner_hint=summoner_hint,
                    my_champion_id_hint=my_champion_id_hint,
                    champion_lookup=champion_lookup,
                    item_lookup=item_lookup,
                    augment_lookup=augment_lookup,
                    now=now,
                )
            return LiveGameSnapshot(
                available=False,
                in_game=False,
                source="none",
                updated_at=now,
                error="当前未进入游戏对局" if response.status_code == 404 else f"HTTP {response.status_code}",
            )
        except requests.Timeout:
            return self._degrade("Live Client Data playerlist 超时", now=now, transient=True)
        except (requests.RequestException, ValueError) as exc:
            return LiveGameSnapshot(
                available=False,
                in_game=False,
                source="none",
                updated_at=now,
                error=str(exc),
            )

    def _degrade(self, error: str, *, now: float, transient: bool) -> LiveGameSnapshot:
        prev = self._last_snapshot
        if transient and prev is not None and prev.available and (now - prev.updated_at) <= 6.0:
            return LiveGameSnapshot(
                available=prev.available,
                in_game=prev.in_game,
                source=prev.source,
                game_mode=prev.game_mode,
                game_time=prev.game_time,
                map_number=prev.map_number,
                current_gold=prev.current_gold,
                active_stats=prev.active_stats,
                self_player=prev.self_player,
                my_team=prev.my_team,
                enemy_team=prev.enemy_team,
                last_death_event=prev.last_death_event,
                death_recap_ocr=prev.death_recap_ocr,
                augment_schema_keys=prev.augment_schema_keys,
                updated_at=prev.updated_at,
                stale=True,
                error=error,
            )
        return LiveGameSnapshot(
            available=False,
            in_game=False,
            source="none",
            updated_at=now,
            stale=False,
            error=error,
        )
