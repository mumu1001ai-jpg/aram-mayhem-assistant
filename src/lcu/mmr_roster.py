"""Build a unified, strictly read-only roster of players for MMR lookups.

Merges LCU ``gameflow/session`` (``teamOne``/``teamTwo`` PUUIDs), LCU
``champ-select/session`` (``myTeam``/``theirTeam``), and Riot Live Client Data
``allPlayers`` (in-game ``riotId``, champions, and verified ORDER/CHAOS sides).
Never fabricates unrevealed enemy players during champ select.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from ..data.models import AugmentSnapshot, LiveGameSnapshot, PlayerSnapshot
from .live_client import _parse_augments


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _split_identity(value: Any) -> tuple[str, str]:
    text = str(value or "").replace("\u200b", "").replace("\ufeff", "").replace("\u3000", " ").strip().casefold()
    if not text:
        return "", ""
    if "#" in text:
        base, tag = text.split("#", 1)
        base = " ".join(base.split())
        tag = " ".join(tag.split())
        return (f"{base}#{tag}" if tag else base), base
    norm = " ".join(text.split())
    return norm, norm


def _member_riot_id(raw: dict[str, Any]) -> tuple[str, str]:
    game_name = str(raw.get("riotIdGameName") or raw.get("gameName") or "").strip()
    tag_line = str(raw.get("riotIdTagLine") or raw.get("tagLine") or "").strip()
    riot_id = str(raw.get("riotId") or "").strip()
    if not riot_id and game_name and tag_line:
        riot_id = f"{game_name}#{tag_line}"
    summoner_name = str(raw.get("summonerName") or raw.get("displayName") or game_name or "").strip()
    if not riot_id and "#" in summoner_name:
        riot_id = summoner_name
    return riot_id, summoner_name


def _identity_sets(raw: dict[str, Any] | None = None, *, hints: Iterable[str] = ()) -> tuple[set[str], set[str]]:
    fulls: set[str] = set()
    bases: set[str] = set()

    def add(val: Any) -> None:
        f, b = _split_identity(val)
        if f:
            fulls.add(f)
        if b:
            bases.add(b)

    if isinstance(raw, dict):
        riot_id, sname = _member_riot_id(raw)
        add(riot_id)
        add(sname)
        add(raw.get("gameName"))
        add(raw.get("displayName"))
    for hint in hints:
        add(hint)
    return fulls, bases


@dataclass(frozen=True)
class RosterMember:
    key: str
    puuid: str = ""
    summoner_id: int = 0
    riot_id: str = ""
    summoner_name: str = ""
    display_name: str = ""
    champion_id: int = 0
    champion_name: str = ""
    team: str = ""
    is_self: bool = False
    is_enemy: bool = False
    augments: tuple[AugmentSnapshot, ...] = ()


@dataclass(frozen=True)
class RosterSnapshot:
    available: bool = False
    in_game: bool = False
    source: str = "none"  # live_and_lcu | lcu_champ_select | live_only | none
    game_mode: str = ""
    queue_id: int | None = None
    game_id: int = 0
    my_team: tuple[RosterMember, ...] = ()
    enemy_team: tuple[RosterMember, ...] = ()
    enemy_hidden_count: int = 0

    @property
    def signature(self) -> tuple[Any, ...]:
        # Intentionally exclude champion_id so ARAM ChampSelect rerolls / bench swaps
        # never bump MMRTracker._generation and abort in-flight player MMR lookups.
        return (
            self.source,
            self.in_game,
            self.game_id,
            tuple((m.key, m.puuid) for m in self.my_team),
            tuple((m.key, m.puuid) for m in self.enemy_team),
            self.enemy_hidden_count,
        )


def _extract_champ_info(
    champion_id: int,
    champion_by_id: Callable[[int], tuple[str, str] | None] | None,
) -> str:
    if champion_id <= 0 or champion_by_id is None:
        return ""
    found = champion_by_id(champion_id)
    return found[0] if found else ""


def _parse_lcu_entry(
    raw: dict[str, Any],
    *,
    champion_by_id: Callable[[int], tuple[str, str] | None] | None,
    augment_lookup: Callable[[int | str], tuple[int, str, str] | None] | None = None,
    team_label: str,
) -> RosterMember | None:
    puuid = str(raw.get("puuid") or "").strip()
    summoner_id = max(0, _safe_int(raw.get("summonerId"), 0))
    riot_id, sname = _member_riot_id(raw)
    cid = max(0, _safe_int(raw.get("championId") or raw.get("championPickIntent"), 0))
    augs = _parse_augments(raw, augment_lookup=augment_lookup)
    # Skip empty/unrevealed enemy placeholders in ARAM champ select.
    if not puuid and not riot_id and not sname and summoner_id <= 0 and cid <= 0:
        return None
    if not puuid and not riot_id and not sname and summoner_id <= 0:
        # Champion visible without identity (never fabricate a fake game ID).
        key = f"champ:{team_label}:{cid}"
        cname = _extract_champ_info(cid, champion_by_id)
        return RosterMember(
            key=key,
            champion_id=cid,
            champion_name=cname,
            display_name="未公开玩家",
            team=team_label,
            augments=augs,
        )
    key = puuid or (riot_id or sname).casefold() or f"sid:{summoner_id}"
    cname = _extract_champ_info(cid, champion_by_id)
    display = riot_id or sname or (f"玩家 {summoner_id}" if summoner_id else f"玩家 {puuid[:6]}")
    return RosterMember(
        key=key,
        puuid=puuid,
        summoner_id=summoner_id,
        riot_id=riot_id,
        summoner_name=sname,
        display_name=display,
        champion_id=cid,
        champion_name=cname,
        team=team_label,
        augments=augs,
    )


def _match_live_to_lcu(
    live_player: PlayerSnapshot,
    lcu_pool: list[RosterMember],
    used_indices: set[int],
) -> RosterMember | None:
    live_full, live_base = _identity_sets(hints=(live_player.riot_id, live_player.summoner_name))

    # Tier 1: exact Riot ID / full name match
    if live_full:
        for idx, cand in enumerate(lcu_pool):
            if idx in used_indices:
                continue
            c_full, _c_base = _identity_sets(hints=(cand.riot_id, cand.summoner_name))
            if live_full & c_full:
                used_indices.add(idx)
                return cand

    # Tier 2: base name match (ignore #tagLine differences)
    if live_base:
        matches = [
            idx
            for idx, cand in enumerate(lcu_pool)
            if idx not in used_indices and (live_base & _identity_sets(hints=(cand.riot_id, cand.summoner_name))[1])
        ]
        if len(matches) == 1:
            used_indices.add(matches[0])
            return lcu_pool[matches[0]]
        if matches and live_player.champion_id > 0:
            for idx in matches:
                if lcu_pool[idx].champion_id == live_player.champion_id:
                    used_indices.add(idx)
                    return lcu_pool[idx]
        if matches:
            used_indices.add(matches[0])
            return lcu_pool[matches[0]]

    # Tier 3: champion_id match when unique among remaining unmatched players
    if live_player.champion_id > 0:
        matches = [
            idx
            for idx, cand in enumerate(lcu_pool)
            if idx not in used_indices and cand.champion_id == live_player.champion_id
        ]
        if len(matches) == 1:
            used_indices.add(matches[0])
            return lcu_pool[matches[0]]

    return None


def _build_team_from_lcu_only(
    entries: list[dict[str, Any]],
    *,
    team_label: str,
    is_enemy: bool,
    self_puuid: str,
    self_hints: Iterable[str],
    local_cell_id: int,
    champion_by_id: Callable[[int], tuple[str, str] | None] | None,
    augment_lookup: Callable[[int | str], tuple[int, str, str] | None] | None = None,
) -> tuple[RosterMember, ...]:
    self_full, self_base = _identity_sets(hints=self_hints)
    norm_self_puuid = self_puuid.strip().casefold()
    members: list[RosterMember] = []
    for raw in entries:
        if not isinstance(raw, dict):
            continue
        parsed = _parse_lcu_entry(
            raw,
            champion_by_id=champion_by_id,
            augment_lookup=augment_lookup,
            team_label=team_label,
        )
        if parsed is None:
            continue
        is_self = False
        if not is_enemy:
            cell_id = _safe_int(raw.get("cellId"), -1)
            c_full, c_base = _identity_sets(hints=(parsed.riot_id, parsed.summoner_name))
            is_self = (
                (local_cell_id >= 0 and cell_id == local_cell_id)
                or (bool(norm_self_puuid) and parsed.puuid.casefold() == norm_self_puuid)
                or bool(self_full and (self_full & c_full))
                or bool(self_base and (self_base & c_base))
            )
        members.append(
            RosterMember(
                key=parsed.key,
                puuid=parsed.puuid,
                summoner_id=parsed.summoner_id,
                riot_id=parsed.riot_id,
                summoner_name=parsed.summoner_name,
                display_name=parsed.display_name,
                champion_id=parsed.champion_id,
                champion_name=parsed.champion_name,
                team=team_label,
                is_self=is_self,
                is_enemy=is_enemy,
                augments=parsed.augments,
            )
        )
    return tuple(members)


def build_mmr_roster(
    gameflow_session: dict[str, Any] | None,
    champ_select_session: dict[str, Any] | None,
    live_snapshot: LiveGameSnapshot | None,
    *,
    phase: str = "",
    self_puuid: str = "",
    self_hints: Iterable[str] = (),
    champion_by_id: Callable[[int], tuple[str, str] | None] | None = None,
    augment_lookup: Callable[[int | str], tuple[int, str, str] | None] | None = None,
) -> RosterSnapshot:
    """Merge LCU session participants with Riot Live Client players safely."""

    game_data = (
        gameflow_session.get("gameData")
        if isinstance(gameflow_session, dict) and isinstance(gameflow_session.get("gameData"), dict)
        else {}
    )
    queue = game_data.get("queue") if isinstance(game_data.get("queue"), dict) else {}
    queue_id_raw = queue.get("id") or (gameflow_session or {}).get("queueId")
    queue_id = _safe_int(queue_id_raw, 0) or None
    game_mode = str(game_data.get("gameMode") or (live_snapshot.game_mode if live_snapshot else "") or "")
    game_id = max(0, _safe_int(game_data.get("gameId"), 0))

    raw_team_one = game_data.get("teamOne") if isinstance(game_data.get("teamOne"), list) else []
    raw_team_two = game_data.get("teamTwo") if isinstance(game_data.get("teamTwo"), list) else []

    # 1) Active in-game snapshot from Riot 2999 (+ optional LCU PUUID enrichment)
    if live_snapshot is not None and live_snapshot.available and live_snapshot.in_game:
        lcu_pool: list[RosterMember] = []
        team_one_members = [
            m
            for raw in raw_team_one
            if isinstance(raw, dict)
            and (
                m := _parse_lcu_entry(
                    raw,
                    champion_by_id=champion_by_id,
                    augment_lookup=augment_lookup,
                    team_label="ORDER",
                )
            )
            is not None
        ]
        team_two_members = [
            m
            for raw in raw_team_two
            if isinstance(raw, dict)
            and (
                m := _parse_lcu_entry(
                    raw,
                    champion_by_id=champion_by_id,
                    augment_lookup=augment_lookup,
                    team_label="CHAOS",
                )
            )
            is not None
        ]
        # Prefer matching within the corresponding ORDER/CHAOS team first, fallback to full pool.
        used_all: set[int] = set()
        if live_snapshot.my_team.team_id == "CHAOS":
            my_lcu_hint, enemy_lcu_hint = team_two_members, team_one_members
        else:
            my_lcu_hint, enemy_lcu_hint = team_one_members, team_two_members
        lcu_pool = my_lcu_hint + enemy_lcu_hint
        has_lcu = any(m.puuid for m in lcu_pool)

        # Verify hint orientation via self PUUID if present.
        if self_puuid:
            norm_self = self_puuid.strip().casefold()
            if any(m.puuid.casefold() == norm_self for m in enemy_lcu_hint) and not any(
                m.puuid.casefold() == norm_self for m in my_lcu_hint
            ):
                my_lcu_hint, enemy_lcu_hint = enemy_lcu_hint, my_lcu_hint
                lcu_pool = my_lcu_hint + enemy_lcu_hint

        def merge_live_team(
            live_players: tuple[PlayerSnapshot, ...],
            preferred_pool: list[RosterMember],
            *,
            is_enemy: bool,
            team_label: str,
        ) -> tuple[RosterMember, ...]:
            pref_indices = {id(m): idx for idx, m in enumerate(lcu_pool)}
            pref_available = [m for m in preferred_pool if pref_indices.get(id(m)) not in used_all]
            other_available = [
                m
                for m in lcu_pool
                if pref_indices.get(id(m)) not in used_all and id(m) not in {id(x) for x in pref_available}
            ]

            matched_map: list[RosterMember | None] = [None] * len(live_players)
            pref_used: set[int] = set()
            other_used: set[int] = set()

            # Pass 1: match within the corresponding team first (prevents cross-team collisions).
            for idx_lp, lp in enumerate(live_players):
                matched = _match_live_to_lcu(lp, pref_available, pref_used)
                if matched is not None:
                    matched_map[idx_lp] = matched
                    g_idx = pref_indices.get(id(matched))
                    if g_idx is not None:
                        used_all.add(g_idx)

            # Pass 2: if exactly one live player and one same-team LCU member remain unmatched, pair them.
            unmatched_lp = [i for i, m in enumerate(matched_map) if m is None]
            unmatched_pref = [i for i in range(len(pref_available)) if i not in pref_used]
            if len(unmatched_lp) == 1 and len(unmatched_pref) == 1:
                m_last = pref_available[unmatched_pref[0]]
                matched_map[unmatched_lp[0]] = m_last
                pref_used.add(unmatched_pref[0])
                g_idx = pref_indices.get(id(m_last))
                if g_idx is not None:
                    used_all.add(g_idx)

            # Pass 3: fallback to any remaining globally unused LCU members from the other pool.
            for idx_lp, lp in enumerate(live_players):
                if matched_map[idx_lp] is not None:
                    continue
                matched = _match_live_to_lcu(lp, other_available, other_used)
                if matched is not None:
                    matched_map[idx_lp] = matched
                    g_idx = pref_indices.get(id(matched))
                    if g_idx is not None:
                        used_all.add(g_idx)

            out: list[RosterMember] = []
            for lp, matched in zip(live_players, matched_map):
                if matched is not None:
                    puuid = matched.puuid
                    sid = matched.summoner_id
                    riot_id = lp.riot_id or matched.riot_id
                    sname = lp.summoner_name or matched.summoner_name
                    cname = lp.champion_name or matched.champion_name
                    cid = lp.champion_id or matched.champion_id
                    key = puuid or (riot_id or sname).casefold() or matched.key
                    augs = lp.augments or matched.augments
                else:
                    puuid = ""
                    sid = 0
                    riot_id = lp.riot_id
                    sname = lp.summoner_name
                    cname = lp.champion_name or _extract_champ_info(lp.champion_id, champion_by_id)
                    cid = lp.champion_id
                    key = (riot_id or sname).casefold() or f"live:{team_label}:{cid}"
                    augs = lp.augments
                display = riot_id or sname or (matched.display_name if matched else "未知玩家")
                out.append(
                    RosterMember(
                        key=key,
                        puuid=puuid,
                        summoner_id=sid,
                        riot_id=riot_id,
                        summoner_name=sname,
                        display_name=display,
                        champion_id=cid,
                        champion_name=cname,
                        team=lp.team or team_label,
                        is_self=lp.is_self,
                        is_enemy=is_enemy,
                        augments=augs,
                    )
                )
            return tuple(out)

        my_members = merge_live_team(
            live_snapshot.my_team.players,
            my_lcu_hint,
            is_enemy=False,
            team_label=live_snapshot.my_team.team_id or "ALLY",
        )
        enemy_members = merge_live_team(
            live_snapshot.enemy_team.players,
            enemy_lcu_hint,
            is_enemy=True,
            team_label=live_snapshot.enemy_team.team_id or "ENEMY",
        )
        return RosterSnapshot(
            available=bool(my_members or enemy_members),
            in_game=True,
            source="live_and_lcu" if has_lcu else "live_only",
            game_mode=game_mode,
            queue_id=queue_id,
            game_id=game_id,
            my_team=my_members,
            enemy_team=enemy_members,
            enemy_hidden_count=0,
        )

    # 2) ChampSelect phase: ally team is public, enemy team ONLY if LCU exposes entries.
    if phase == "ChampSelect" and isinstance(champ_select_session, dict):
        local_cell_id = _safe_int(champ_select_session.get("localPlayerCellId"), -1)
        my_raw = champ_select_session.get("myTeam") if isinstance(champ_select_session.get("myTeam"), list) else []
        their_raw = (
            champ_select_session.get("theirTeam") if isinstance(champ_select_session.get("theirTeam"), list) else []
        )
        my_members = _build_team_from_lcu_only(
            my_raw,
            team_label="ALLY",
            is_enemy=False,
            self_puuid=self_puuid,
            self_hints=self_hints,
            local_cell_id=local_cell_id,
            champion_by_id=champion_by_id,
        )
        enemy_members = _build_team_from_lcu_only(
            their_raw,
            team_label="ENEMY",
            is_enemy=True,
            self_puuid=self_puuid,
            self_hints=self_hints,
            local_cell_id=-1,
            champion_by_id=champion_by_id,
        )
        # Do not count empty/anonymous placeholders as real enemies.
        revealed_enemies = tuple(m for m in enemy_members if m.puuid or m.riot_id or m.summoner_name)
        hidden_enemies = max(0, 5 - len(revealed_enemies))
        return RosterSnapshot(
            available=bool(my_members or revealed_enemies),
            in_game=False,
            source="lcu_champ_select",
            game_mode=game_mode,
            queue_id=queue_id,
            game_id=game_id,
            my_team=my_members,
            enemy_team=revealed_enemies,
            enemy_hidden_count=hidden_enemies,
        )

    # 3) Loading / GameStart when gameflow already has teamOne/teamTwo before port 2999 opens
    if raw_team_one or raw_team_two:
        self_full, self_base = _identity_sets(hints=self_hints)
        norm_self = self_puuid.strip().casefold()

        def belongs_to_self(entries: list[dict[str, Any]]) -> bool:
            for raw in entries:
                if not isinstance(raw, dict):
                    continue
                if norm_self and str(raw.get("puuid") or "").strip().casefold() == norm_self:
                    return True
                f, b = _identity_sets(raw)
                if (self_full and (self_full & f)) or (self_base and (self_base & b)):
                    return True
            return False

        if belongs_to_self(raw_team_two) and not belongs_to_self(raw_team_one):
            my_raw, their_raw = raw_team_two, raw_team_one
            my_label, enemy_label = "CHAOS", "ORDER"
        else:
            my_raw, their_raw = raw_team_one, raw_team_two
            my_label, enemy_label = "ORDER", "CHAOS"

        my_members = _build_team_from_lcu_only(
            my_raw,
            team_label=my_label,
            is_enemy=False,
            self_puuid=self_puuid,
            self_hints=self_hints,
            local_cell_id=-1,
            champion_by_id=champion_by_id,
            augment_lookup=augment_lookup,
        )
        enemy_members = _build_team_from_lcu_only(
            their_raw,
            team_label=enemy_label,
            is_enemy=True,
            self_puuid=self_puuid,
            self_hints=self_hints,
            local_cell_id=-1,
            champion_by_id=champion_by_id,
            augment_lookup=augment_lookup,
        )
        revealed_enemies = tuple(m for m in enemy_members if m.puuid or m.riot_id or m.summoner_name)
        return RosterSnapshot(
            available=bool(my_members or revealed_enemies),
            in_game=phase in ("GameStart", "InProgress", "Reconnect"),
            source="lcu_champ_select",
            game_mode=game_mode,
            queue_id=queue_id,
            game_id=game_id,
            my_team=my_members,
            enemy_team=revealed_enemies,
            enemy_hidden_count=max(0, 5 - len(revealed_enemies)),
        )

    return RosterSnapshot(available=False, in_game=False, source="none")
