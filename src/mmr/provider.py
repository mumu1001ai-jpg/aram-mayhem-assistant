"""Pluggable MMR providers. Default: strictly local read-only LCU provider."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Protocol

from ..data.models import PlayerMMR
from ..lcu.connector import LCUAuthError, LCUClient, LCUError
from ..lcu.mmr_roster import RosterMember
from .estimator import estimate_player_mmr, extract_mayhem_matches, parse_rank_info

log = logging.getLogger(__name__)


def _extract_riot_id(summoner: dict | None) -> tuple[str, str]:
    if not isinstance(summoner, dict):
        return "", ""
    game_name = str(summoner.get("gameName") or summoner.get("riotIdGameName") or "").strip()
    tag_line = str(summoner.get("tagLine") or summoner.get("riotIdTagLine") or "").strip()
    display_name = str(summoner.get("displayName") or summoner.get("summonerName") or "").strip()
    riot_id = f"{game_name}#{tag_line}" if (game_name and tag_line) else ""
    if not riot_id and "#" in display_name:
        riot_id = display_name
    return riot_id, (display_name or game_name)


def _extract_raw_games_count(payload: dict | list | None) -> int:
    if isinstance(payload, list):
        return len(payload)
    if isinstance(payload, dict):
        g = payload.get("games")
        if isinstance(g, dict) and isinstance(g.get("games"), list):
            return len(g["games"])
        if isinstance(g, list):
            return len(g)
    return 0


def _is_private_payload(payload: dict | list | None) -> bool:
    if not isinstance(payload, dict):
        return False
    if str(payload.get("privacy") or "").strip().upper() == "PRIVATE":
        return True
    games = payload.get("games")
    return bool(isinstance(games, dict) and str(games.get("privacy") or "").strip().upper() == "PRIVATE")


class MMRProvider(Protocol):
    def fetch_player(
        self,
        member: RosterMember,
        *,
        sample_matches: int,
        base_mmr: int,
    ) -> tuple[PlayerMMR, bool]: ...


class LocalLCUProvider:
    """Read-only local LCU MMR estimator using ranked anchor + Mayhem (2400/KIWI) history."""

    def __init__(
        self,
        client: LCUClient,
        *,
        client_getter: Callable[[], LCUClient | None] | None = None,
    ) -> None:
        self._initial_client = client
        self._client_getter = client_getter

    @property
    def client(self) -> LCUClient:
        if self._client_getter is not None:
            live = self._client_getter()
            if live is not None:
                return live
        return self._initial_client

    def _resolve_missing_puuid(self, member: RosterMember) -> tuple[str, str, str]:
        """Try resolving PUUID via ``summoner_by_id``, Riot ID alias lookup, and legacy name."""

        riot_id = member.riot_id
        summoner_name = member.summoner_name
        if member.summoner_id > 0:
            try:
                summ = self.client.summoner_by_id(member.summoner_id)
                if isinstance(summ, dict) and summ.get("puuid"):
                    f_rid, f_name = _extract_riot_id(summ)
                    return str(summ["puuid"]).strip(), (f_rid or riot_id), (f_name or summoner_name)
            except LCUAuthError:
                raise
            except LCUError:
                pass

        # 1) Official LCU Riot ID lookup: /lol-summoner/v1/alias/lookup?gameName=...&tagLine=...
        for raw in (riot_id, summoner_name):
            clean = str(raw or "").replace("\u200b", "").replace("\ufeff", "").replace("\u3000", " ").strip()
            if "#" not in clean:
                continue
            gname, tag = (part.strip() for part in clean.split("#", 1))
            if not (gname and tag):
                continue
            lookup_fn = getattr(self.client, "summoner_by_riot_id", None)
            if callable(lookup_fn):
                try:
                    summ = lookup_fn(gname, tag)
                    if isinstance(summ, dict) and summ.get("puuid"):
                        f_rid, f_name = _extract_riot_id(summ)
                        return str(summ["puuid"]).strip(), (f_rid or f"{gname}#{tag}"), (f_name or summoner_name)
                except LCUAuthError:
                    raise
                except LCUError:
                    pass

        # 2) Legacy summoner_by_name fallback (full ID, then base name)
        candidates: list[str] = []
        for raw in (riot_id, summoner_name):
            clean = str(raw or "").replace("\u200b", "").replace("\ufeff", "").replace("\u3000", " ").strip()
            if not clean:
                continue
            if clean not in candidates:
                candidates.append(clean)
            if "#" in clean:
                base = clean.split("#", 1)[0].strip()
                if base and base not in candidates:
                    candidates.append(base)

        for cand in candidates:
            try:
                summ = self.client.summoner_by_name(cand)
                if isinstance(summ, dict) and summ.get("puuid"):
                    f_rid, f_name = _extract_riot_id(summ)
                    return str(summ["puuid"]).strip(), (f_rid or riot_id), (f_name or summoner_name)
            except LCUAuthError:
                raise
            except LCUError:
                continue
        return "", riot_id, summoner_name

    def _fetch_history_page(self, puuid: str, beg: int, end: int) -> tuple[int, dict | list | None]:
        """Fetch one match-history page with a single retry on transient 429/5xx/timeout."""

        for attempt in range(2):
            try:
                code, payload = self.client.match_history_raw(puuid, beg_index=beg, end_index=end)
            except LCUAuthError:
                raise
            except LCUError:
                if attempt == 0:
                    time.sleep(0.25)
                    continue
                raise
            if code in (429, 502, 503, 504) and attempt == 0:
                time.sleep(0.30)
                continue
            return code, payload
        return 500, None

    def fetch_player(
        self,
        member: RosterMember,
        *,
        sample_matches: int = 30,
        base_mmr: int = 1500,
    ) -> tuple[PlayerMMR, bool]:
        now = time.time()
        puuid = member.puuid.strip()
        riot_id = member.riot_id
        summoner_name = member.summoner_name

        if not puuid:
            puuid, riot_id, summoner_name = self._resolve_missing_puuid(member)

        if not puuid:
            has_name = bool(riot_id or summoner_name)
            slabel = "身份反查失败" if has_name else "未找到会话PUUID"
            diag = (
                f"2999与客户端会话未匹配，且按名称「{riot_id or summoner_name}」反查PUUID失败"
                if has_name
                else "当前仅读到局内英雄，客户端会话未提供该玩家PUUID"
            )
            return (
                PlayerMMR(
                    key=member.key,
                    puuid="",
                    riot_id=riot_id,
                    summoner_name=summoner_name,
                    display_name=member.display_name,
                    champion_id=member.champion_id,
                    champion_name=member.champion_name,
                    team=member.team,
                    is_self=member.is_self,
                    is_enemy=member.is_enemy,
                    status="unrevealed",
                    status_label=slabel,
                    confidence="none",
                    rank_label="无排位",
                    rank_anchor=int(base_mmr),
                    source="lcu_local",
                    updated_at=now,
                    diagnostic=diag,
                ),
                False,
            )

        try:
            # Resolve Riot ID via LCU if roster did not include it (e.g. champ select).
            if not riot_id:
                try:
                    summ = self.client.summoner_by_puuid(puuid)
                    found_riot_id, found_name = _extract_riot_id(summ)
                    if found_riot_id:
                        riot_id = found_riot_id
                    if not summoner_name and found_name:
                        summoner_name = found_name
                except LCUAuthError:
                    raise
                except LCUError:
                    pass

            ranked_raw = None
            try:
                ranked_raw = self.client.ranked_stats(puuid)
            except LCUAuthError:
                raise
            except LCUError as exc:
                log.debug("ranked_stats unavailable for %s: %s", puuid[:8], exc)

            rank = parse_rank_info(ranked_raw, base_mmr=base_mmr)

            # Fetch page 1 (0..49); fallback to 0..19 on CN builds rejecting large pages
            # OR silently returning HTTP 200 with an empty games list / transient 404.
            code, payload = self._fetch_history_page(puuid, 0, 49)
            first_private = code == 200 and _is_private_payload(payload)
            first_raw = _extract_raw_games_count(payload) if code == 200 else 0
            if code in (400, 404, 422, 500) or (code == 200 and not first_private and first_raw == 0):
                if code in (200, 404):
                    time.sleep(0.20)
                code_fb, payload_fb = self._fetch_history_page(puuid, 0, 19)
                if code_fb == 200 or code_fb == 403 or code in (400, 422, 500):
                    code, payload = code_fb, payload_fb

            is_hidden = code == 403 or (code == 200 and _is_private_payload(payload))
            hidden_reason = ""
            if code == 403:
                hidden_reason = f"LCU返回HTTP 403（个人战绩隐藏），按默认 {int(base_mmr)} 计入均值"
            elif is_hidden:
                hidden_reason = f"LCU返回privacy=PRIVATE（个人战绩隐藏），按默认 {int(base_mmr)} 计入均值"

            matches = (
                list(
                    extract_mayhem_matches(
                        payload,
                        puuid=puuid,
                        summoner_id=member.summoner_id,
                        riot_id=riot_id or summoner_name,
                        limit=sample_matches,
                    )
                )
                if (code == 200 and not is_hidden)
                else []
            )
            scanned_games = _extract_raw_games_count(payload) if code == 200 else 0

            # Paginate up to 2 extra pages when CN LCU silently caps page size (e.g. 15/20/50).
            if code == 200 and not is_hidden and len(matches) < sample_matches and scanned_games >= 15:
                offset = scanned_games
                merged_ids = {m.game_id for m in matches if m.game_id > 0}
                for _page in range(2):
                    if len(matches) >= sample_matches:
                        break
                    try:
                        code_p, payload_p = self._fetch_history_page(puuid, offset, offset + 19)
                    except LCUAuthError:
                        raise
                    except LCUError:
                        break
                    if code_p != 200:
                        break
                    page_raw = _extract_raw_games_count(payload_p)
                    if page_raw <= 0:
                        break
                    scanned_games += page_raw
                    added = 0
                    for extra in extract_mayhem_matches(
                        payload_p,
                        puuid=puuid,
                        summoner_id=member.summoner_id,
                        riot_id=riot_id or summoner_name,
                        limit=sample_matches,
                    ):
                        if extra.game_id <= 0 or extra.game_id not in merged_ids:
                            matches.append(extra)
                            added += 1
                            if extra.game_id > 0:
                                merged_ids.add(extra.game_id)
                    if page_raw < 15 or (added == 0 and page_raw < 20):
                        break
                    offset += page_raw
                matches.sort(key=lambda r: (r.created_ms, r.game_id), reverse=True)
                matches = matches[:sample_matches]
            elif code not in (200, 403, 404):
                display = riot_id or summoner_name or member.display_name
                return (
                    PlayerMMR(
                        key=member.key,
                        puuid=puuid,
                        riot_id=riot_id,
                        summoner_name=summoner_name,
                        display_name=display,
                        champion_id=member.champion_id,
                        champion_name=member.champion_name,
                        team=member.team,
                        is_self=member.is_self,
                        is_enemy=member.is_enemy,
                        status="error",
                        status_label=f"接口HTTP {code}",
                        confidence="none",
                        rank_tier=rank.tier,
                        rank_division=rank.division,
                        rank_lp=rank.lp,
                        rank_label=rank.label,
                        rank_queue=rank.queue_type,
                        rank_anchor=rank.anchor,
                        source="lcu_local",
                        updated_at=now,
                        error=f"LCU match-history 返回 HTTP {code}",
                        diagnostic=f"LCU战绩接口异常（HTTP {code}），可稍后点刷新重试",
                    ),
                    False,
                )

            est = estimate_player_mmr(
                rank,
                matches,
                base_mmr=base_mmr,
                is_hidden=is_hidden,
                hidden_reason=hidden_reason,
                scanned_games=scanned_games,
            )
            diag = str(est.get("diagnostic") or "")
            if code == 404 and not matches and not is_hidden:
                diag = "LCU战绩接口返回HTTP 404（未查到该玩家历史对局）"
            display = riot_id or summoner_name or member.display_name
            player = PlayerMMR(
                key=member.key,
                puuid=puuid,
                riot_id=riot_id,
                summoner_name=summoner_name,
                display_name=display,
                champion_id=member.champion_id,
                champion_name=member.champion_name,
                team=member.team,
                is_self=member.is_self,
                is_enemy=member.is_enemy,
                mmr=est["mmr"],
                mmr_low=est["mmr_low"],
                mmr_high=est["mmr_high"],
                sigma=est["sigma"],
                status=est["status"],
                status_label=est["status_label"],
                confidence=est["confidence"],
                rank_tier=rank.tier,
                rank_division=rank.division,
                rank_lp=rank.lp,
                rank_label=rank.label,
                rank_queue=rank.queue_type,
                rank_anchor=rank.anchor,
                mayhem_games=est["mayhem_games"],
                mayhem_wins=est["mayhem_wins"],
                mayhem_losses=est["mayhem_losses"],
                mayhem_win_rate=est["mayhem_win_rate"],
                mayhem_streak=est["mayhem_streak"],
                source="lcu_local",
                updated_at=now,
                diagnostic=diag,
            )
            # Never persist transient empty/404 responses into SQLite as no_sample for 5 minutes;
            # only cache genuine no_sample when we actually inspected >= 10 non-Mayhem games.
            cacheable = est["status"] != "no_sample" or scanned_games >= 10
            return player, cacheable
        except LCUError as exc:
            display = riot_id or summoner_name or member.display_name
            short = "请求超时" if "timeout" in str(exc).casefold() or "超时" in str(exc) else "查询失败"
            return (
                PlayerMMR(
                    key=member.key,
                    puuid=puuid,
                    riot_id=riot_id,
                    summoner_name=summoner_name,
                    display_name=display,
                    champion_id=member.champion_id,
                    champion_name=member.champion_name,
                    team=member.team,
                    is_self=member.is_self,
                    is_enemy=member.is_enemy,
                    status="error",
                    status_label=short,
                    confidence="none",
                    rank_label="无排位",
                    rank_anchor=int(base_mmr),
                    source="lcu_local",
                    updated_at=now,
                    error=str(exc),
                    diagnostic=f"LCU查询中断：{exc}",
                ),
                False,
            )
