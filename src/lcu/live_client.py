"""Read-only Riot Live Client Data reader (https://127.0.0.1:2999).

Reads only officially exposed in-game scoreboard state without touching game
memory or fabricating hidden enemy picks.  Rate-limited to at most one request
per second with short timeouts and graceful fallback when no match is active.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

import requests
import urllib3

from ..data.models import (
    ActivePlayerStats,
    ChampSelectState,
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
    return str(value or "").strip().casefold()


def _extract_raw_champion_key(raw_name: str) -> str:
    text = str(raw_name or "").strip()
    if not text:
        return ""
    if "_" in text:
        return text.rsplit("_", 1)[-1].strip()
    return text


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
    if champion_lookup is None:
        return 0, champion_name or _extract_raw_champion_key(raw_champion_name)
    raw_key = _extract_raw_champion_key(raw_champion_name)
    for candidate in (raw_key, champion_name):
        if not candidate:
            continue
        found = champion_lookup(candidate)
        if found is not None and found[0] > 0:
            return found[0], found[1] or champion_name or raw_key
    return 0, champion_name or raw_key


def _matches_self(player: dict[str, Any], active_keys: set[str]) -> bool:
    if not active_keys:
        return False
    player_keys = {
        _normalize_identity(player.get("riotId")),
        _normalize_identity(player.get("summonerName")),
        _normalize_identity(player.get("riotIdGameName")),
    }
    player_keys.discard("")
    return bool(player_keys & active_keys)


def parse_playerlist(
    raw_players: Any,
    *,
    active_player: dict[str, Any] | None = None,
    game_data: dict[str, Any] | None = None,
    summoner_hint: str = "",
    champion_lookup: Callable[[str], tuple[int, str] | None] | None = None,
    item_lookup: Callable[[str], ItemRef | None] | None = None,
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
    active_keys = {
        _normalize_identity(active.get("riotId")),
        _normalize_identity(active.get("summonerName")),
        _normalize_identity(active.get("riotIdGameName")),
        _normalize_identity(summoner_hint),
    }
    active_keys.discard("")

    players: list[PlayerSnapshot] = []
    self_team = ""
    for row in raw_players:
        if not isinstance(row, dict):
            continue
        raw_champ = str(row.get("rawChampionName") or "")
        disp_champ = str(row.get("championName") or "")
        cid, resolved_name = _resolve_champion(disp_champ, raw_champ, champion_lookup)
        scores = row.get("scores") if isinstance(row.get("scores"), dict) else {}
        team = str(row.get("team") or "").upper()
        is_self = _matches_self(row, active_keys)
        if is_self and team:
            self_team = team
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
                is_self=is_self,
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

    if not self_team:
        self_team = players[0].team or "ORDER"

    allies: list[PlayerSnapshot] = []
    enemies: list[PlayerSnapshot] = []
    self_player: PlayerSnapshot | None = None
    for player in players:
        is_enemy = bool(player.team and player.team != self_team)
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
            is_self=player.is_self,
            is_enemy=is_enemy,
        )
        if updated.is_self:
            self_player = updated
        if is_enemy:
            enemies.append(updated)
        else:
            allies.append(updated)

    enemy_team_id = enemies[0].team if enemies else ("CHAOS" if self_team == "ORDER" else "ORDER")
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
        updated_at=timestamp,
        stale=False,
        error="",
    )


def parse_live_game(
    payload: Any,
    *,
    summoner_hint: str = "",
    champion_lookup: Callable[[str], tuple[int, str] | None] | None = None,
    item_lookup: Callable[[str], ItemRef | None] | None = None,
    now: float | None = None,
) -> LiveGameSnapshot:
    """Parse Riot Live Client ``allgamedata`` JSON payload."""

    if not isinstance(payload, dict):
        return LiveGameSnapshot(available=False, in_game=False, source="none", updated_at=now or time.time())
    return parse_playerlist(
        payload.get("allPlayers"),
        active_player=payload.get("activePlayer") if isinstance(payload.get("activePlayer"), dict) else None,
        game_data=payload.get("gameData") if isinstance(payload.get("gameData"), dict) else None,
        summoner_hint=summoner_hint,
        champion_lookup=champion_lookup,
        item_lookup=item_lookup,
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
        summoner_hint: str = "",
        champion_lookup: Callable[[str], tuple[int, str] | None] | None = None,
        item_lookup: Callable[[str], ItemRef | None] | None = None,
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
                champion_lookup=champion_lookup,
                item_lookup=item_lookup,
            )
            self._last_snapshot = snapshot
            return snapshot

    def _fetch_uncached(
        self,
        *,
        summoner_hint: str,
        champion_lookup: Callable[[str], tuple[int, str] | None] | None,
        item_lookup: Callable[[str], ItemRef | None] | None,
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
                    champion_lookup=champion_lookup,
                    item_lookup=item_lookup,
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
                    champion_lookup=champion_lookup,
                    item_lookup=item_lookup,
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
