"""Asynchronous, rate-limited MMR lookup orchestrator with SQLite caching."""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from ..data.models import MatchMMRSnapshot, PlayerMMR
from ..lcu.mmr_roster import RosterMember, RosterSnapshot
from .cache import MMRCache
from .estimator import compute_balance, summarize_team_mmr
from .provider import MMRProvider

log = logging.getLogger(__name__)


def _from_cache(member: RosterMember, cached: dict[str, Any]) -> PlayerMMR:
    riot_id = member.riot_id or str(cached.get("riot_id") or "")
    summoner_name = member.summoner_name or str(cached.get("summoner_name") or "")
    display = riot_id or summoner_name or str(cached.get("display_name") or member.display_name)
    status = str(cached.get("status") or "ok")
    if status == "ok":
        status = "cached"
    return PlayerMMR(
        key=member.key,
        puuid=member.puuid or str(cached.get("puuid") or ""),
        riot_id=riot_id,
        summoner_name=summoner_name,
        display_name=display,
        champion_id=member.champion_id,
        champion_name=member.champion_name,
        team=member.team,
        is_self=member.is_self,
        is_enemy=member.is_enemy,
        mmr=cached.get("mmr"),
        mmr_low=cached.get("mmr_low"),
        mmr_high=cached.get("mmr_high"),
        sigma=float(cached.get("sigma") or 0.0),
        status=status,
        status_label=str(cached.get("status_label") or ""),
        confidence=str(cached.get("confidence") or "none"),
        rank_tier=str(cached.get("rank_tier") or ""),
        rank_division=str(cached.get("rank_division") or ""),
        rank_lp=int(cached.get("rank_lp") or 0),
        rank_label=str(cached.get("rank_label") or "无排位"),
        rank_queue=str(cached.get("rank_queue") or ""),
        rank_anchor=int(cached.get("rank_anchor") or 1500),
        mayhem_games=int(cached.get("mayhem_games") or 0),
        mayhem_wins=int(cached.get("mayhem_wins") or 0),
        mayhem_losses=int(cached.get("mayhem_losses") or 0),
        mayhem_win_rate=cached.get("mayhem_win_rate"),
        mayhem_streak=int(cached.get("mayhem_streak") or 0),
        source=str(cached.get("source") or "lcu_local"),
        updated_at=float(cached.get("updated_at") or 0.0),
        diagnostic=str(cached.get("diagnostic") or ""),
    )


def _pending_player(member: RosterMember) -> PlayerMMR:
    can_lookup = bool(member.puuid or member.summoner_id > 0 or member.riot_id or member.summoner_name)
    return PlayerMMR(
        key=member.key,
        puuid=member.puuid,
        riot_id=member.riot_id,
        summoner_name=member.summoner_name,
        display_name=member.display_name,
        champion_id=member.champion_id,
        champion_name=member.champion_name,
        team=member.team,
        is_self=member.is_self,
        is_enemy=member.is_enemy,
        status="pending" if can_lookup else "unrevealed",
        status_label="查询中…" if can_lookup else "未找到会话PUUID",
        confidence="none",
        rank_label="--",
        source="lcu_local",
        updated_at=0.0,
        diagnostic="" if can_lookup else "客户端会话未提供该玩家身份信息",
    )


def _merge_roster_metadata(member: RosterMember, entry: PlayerMMR) -> PlayerMMR:
    riot_id = member.riot_id or entry.riot_id
    summoner_name = member.summoner_name or entry.summoner_name
    display = riot_id or summoner_name or entry.display_name or member.display_name
    return PlayerMMR(
        key=member.key,
        puuid=member.puuid or entry.puuid,
        riot_id=riot_id,
        summoner_name=summoner_name,
        display_name=display,
        champion_id=member.champion_id,
        champion_name=member.champion_name,
        team=member.team,
        is_self=member.is_self,
        is_enemy=member.is_enemy,
        mmr=entry.mmr,
        mmr_low=entry.mmr_low,
        mmr_high=entry.mmr_high,
        sigma=entry.sigma,
        status=entry.status,
        status_label=entry.status_label,
        confidence=entry.confidence,
        rank_tier=entry.rank_tier,
        rank_division=entry.rank_division,
        rank_lp=entry.rank_lp,
        rank_label=entry.rank_label,
        rank_queue=entry.rank_queue,
        rank_anchor=entry.rank_anchor,
        mayhem_games=entry.mayhem_games,
        mayhem_wins=entry.mayhem_wins,
        mayhem_losses=entry.mayhem_losses,
        mayhem_win_rate=entry.mayhem_win_rate,
        mayhem_streak=entry.mayhem_streak,
        source=entry.source,
        updated_at=entry.updated_at,
        error=entry.error,
        diagnostic=entry.diagnostic,
    )


class MMRTracker:
    """Thread-safe, on-demand batch tracker with pacing and generation guards."""

    def __init__(
        self,
        cache: MMRCache,
        *,
        sample_matches: int = 30,
        base_mmr: int = 1500,
        cache_ttl_minutes: float = 30.0,
        concurrency: int = 2,
        request_interval: float = 0.15,
        refresh_cooldown_seconds: float = 10.0,
    ) -> None:
        self.cache = cache
        self.sample_matches = max(5, int(sample_matches))
        self.base_mmr = int(base_mmr)
        self.cache_ttl_seconds = max(60.0, float(cache_ttl_minutes) * 60.0)
        self.concurrency = max(1, min(4, int(concurrency)))
        self.request_interval = max(0.0, float(request_interval))
        self.refresh_cooldown_seconds = max(0.0, float(refresh_cooldown_seconds))

        self._lock = threading.RLock()
        self._pace_lock = threading.Lock()
        self._last_req_mono = 0.0
        self._generation = 0
        self._roster_key: tuple[Any, ...] = ()
        self._entries: dict[str, PlayerMMR] = {}
        self._loading = False
        self._progress_done = 0
        self._progress_total = 0
        self._last_refresh_mono = 0.0
        self._last_updated_at = 0.0

    def close(self) -> None:
        self.cache.close()

    def _pace(self) -> None:
        if self.request_interval <= 0:
            return
        with self._pace_lock:
            now = time.monotonic()
            wait = self.request_interval - (now - self._last_req_mono)
            if wait > 0:
                time.sleep(wait)
            self._last_req_mono = time.monotonic()

    def snapshot(
        self,
        roster: RosterSnapshot,
        provider: MMRProvider | None,
        *,
        refresh: bool = False,
        error: str = "",
    ) -> MatchMMRSnapshot:
        if not roster.available:
            return MatchMMRSnapshot(
                available=False,
                in_game=False,
                source="none",
                error=error or "当前未在选人或对局中",
            )

        all_members = (*roster.my_team, *roster.enemy_team)
        now_wall = time.time()
        now_mono = time.monotonic()
        roster_sig = roster.signature
        ttl_s = self.cache_ttl_seconds

        to_fetch: list[RosterMember] = []
        spawn_gen: int | None = None
        cooldown_left = 0.0

        with self._lock:
            # Reset in-memory map when entering a new game/champ-select roster.
            same_roster = roster_sig == self._roster_key
            if not same_roster:
                self._generation += 1
                self._roster_key = roster_sig
                # Preserve already-resolved entries across transitions (ChampSelect -> InProgress,
                # live_only -> live_and_lcu) by matching key, PUUID, or normalized Riot ID.
                prev_by_key = dict(self._entries)
                prev_by_puuid = {v.puuid.casefold(): v for v in prev_by_key.values() if v.puuid}
                prev_by_rid = {
                    (v.riot_id or v.summoner_name).strip().casefold(): v
                    for v in prev_by_key.values()
                    if (v.riot_id or v.summoner_name)
                }
                preserved: dict[str, PlayerMMR] = {}
                for m in all_members:
                    found = prev_by_key.get(m.key)
                    if found is None and m.puuid:
                        found = prev_by_puuid.get(m.puuid.casefold())
                    if found is None and (m.riot_id or m.summoner_name):
                        found = prev_by_rid.get((m.riot_id or m.summoner_name).strip().casefold())
                    if found is not None and found.status in ("ok", "cached", "hidden", "no_sample"):
                        preserved[m.key] = _merge_roster_metadata(m, found)
                self._entries = preserved
                self._loading = False
                self._progress_done = 0
                self._progress_total = 0

            force_refresh = False
            if refresh:
                elapsed = now_mono - self._last_refresh_mono
                if self._last_refresh_mono > 0 and elapsed < self.refresh_cooldown_seconds:
                    cooldown_left = round(self.refresh_cooldown_seconds - elapsed, 1)
                else:
                    force_refresh = True
                    self._last_refresh_mono = now_mono

            if force_refresh:
                self._generation += 1
                self._loading = False
                for m in all_members:
                    if m.puuid or m.summoner_id > 0 or m.riot_id or m.summoner_name:
                        to_fetch.append(m)
                    self._entries[m.key] = _pending_player(m)
            else:
                for m in all_members:
                    can_lookup = bool(m.puuid or m.summoner_id > 0 or m.riot_id or m.summoner_name)
                    existing = self._entries.get(m.key)
                    if existing is not None:
                        if existing.status in ("ok", "cached", "hidden"):
                            self._entries[m.key] = _merge_roster_metadata(m, existing)
                            continue
                        if existing.status == "no_sample":
                            # Genuine verified non-Mayhem player stays stable; transient 0-game/404 retries after 20s.
                            is_empty_hiccup = "0 场" in existing.diagnostic or "404" in existing.diagnostic
                            if not is_empty_hiccup or (now_wall - existing.updated_at) < 20.0:
                                self._entries[m.key] = _merge_roster_metadata(m, existing)
                                continue
                        if existing.status in ("error", "unrevealed") and (now_wall - existing.updated_at) < 15.0:
                            self._entries[m.key] = _merge_roster_metadata(m, existing)
                            continue
                    if not can_lookup:
                        self._entries[m.key] = _pending_player(m)
                        continue
                    cached = (
                        self.cache.get(
                            m.puuid,
                            ttl_seconds=ttl_s,
                            sample_limit=self.sample_matches,
                            now=now_wall,
                        )
                        if m.puuid
                        else self.cache.get_by_riot_id(
                            m.riot_id or m.summoner_name,
                            ttl_seconds=ttl_s,
                            sample_limit=self.sample_matches,
                            now=now_wall,
                        )
                    )
                    if cached is not None:
                        self._entries[m.key] = _from_cache(m, cached)
                    else:
                        if existing is None or existing.status != "pending":
                            self._entries[m.key] = _pending_player(m)
                        if not self._loading:
                            to_fetch.append(m)

            if to_fetch and provider is not None:
                self._loading = True
                self._progress_done = sum(
                    1
                    for m in all_members
                    if (e := self._entries.get(m.key)) is not None and e.status != "pending"
                )
                self._progress_total = len(all_members)
                spawn_gen = self._generation
            elif not self._loading:
                self._progress_done = sum(
                    1
                    for m in all_members
                    if (e := self._entries.get(m.key)) is not None and e.status != "pending"
                )
                self._progress_total = len(all_members)

            my_players = [self._entries.get(m.key, _pending_player(m)) for m in roster.my_team]
            enemy_players = [self._entries.get(m.key, _pending_player(m)) for m in roster.enemy_team]
            loading = self._loading
            prog_done = self._progress_done
            prog_total = self._progress_total
            updated_at = self._last_updated_at or now_wall

        if spawn_gen is not None and provider is not None:
            threading.Thread(
                target=self._run_batch,
                args=(spawn_gen, list(to_fetch), provider),
                name=f"mmr-fetch-{spawn_gen}",
                daemon=True,
            ).start()

        my_team = summarize_team_mmr(
            my_players[0].team if my_players else "ALLY",
            my_players,
            is_enemy=False,
            hidden_count=0,
        )
        enemy_team = summarize_team_mmr(
            enemy_players[0].team if enemy_players else "ENEMY",
            enemy_players,
            is_enemy=True,
            hidden_count=roster.enemy_hidden_count,
        )
        diff, balance = compute_balance(my_team, enemy_team)

        note = "基于 LCU 排位锚点与近期海克斯大乱斗（2400/KIWI）战绩本地估算；战绩隐藏按默认 1500 计入均值，无海斗样本不计入。"
        if roster.enemy_hidden_count > 0:
            note = "选人阶段敌方身份未公开，暂仅展示己方预估隐藏分；进入对局后自动补全敌方。"
        elif roster.source == "live_only":
            note = "已读取局内游戏 ID，暂未从客户端会话获取到玩家 PUUID，无法拉取海斗战绩。"

        return MatchMMRSnapshot(
            available=True,
            in_game=roster.in_game,
            source=roster.source,
            game_mode=roster.game_mode,
            queue_id=roster.queue_id,
            game_id=roster.game_id,
            my_team=my_team,
            enemy_team=enemy_team,
            mmr_diff=diff,
            balance_label=balance,
            progress_done=prog_done,
            progress_total=prog_total,
            loading=loading,
            updated_at=updated_at,
            refresh_cooldown_left=cooldown_left,
            note=note,
            error=error,
        )

    def _run_batch(self, gen: int, members: list[RosterMember], provider: MMRProvider) -> None:
        def worker(member: RosterMember) -> None:
            with self._lock:
                if gen != self._generation:
                    return
            self._pace()
            with self._lock:
                if gen != self._generation:
                    return
            try:
                result, cacheable = provider.fetch_player(
                    member,
                    sample_matches=self.sample_matches,
                    base_mmr=self.base_mmr,
                )
            except Exception as exc:
                log.debug("MMR lookup failed for %s: %s", member.display_name, exc)
                result = PlayerMMR(
                    key=member.key,
                    puuid=member.puuid,
                    riot_id=member.riot_id,
                    summoner_name=member.summoner_name,
                    display_name=member.display_name,
                    champion_id=member.champion_id,
                    champion_name=member.champion_name,
                    team=member.team,
                    is_self=member.is_self,
                    is_enemy=member.is_enemy,
                    status="error",
                    status_label="查询失败",
                    confidence="none",
                    rank_label="--",
                    source="lcu_local",
                    updated_at=time.time(),
                    error=str(exc),
                    diagnostic=f"查询异常：{exc}",
                )
                cacheable = False

            if cacheable:
                try:
                    self.cache.put(result, sample_limit=self.sample_matches)
                except Exception:
                    log.debug("Could not persist MMR cache entry", exc_info=True)

            with self._lock:
                if gen != self._generation:
                    return
                self._entries[member.key] = result
                self._progress_done = min(self._progress_total, self._progress_done + 1)
                self._last_updated_at = time.time()

        try:
            with ThreadPoolExecutor(max_workers=self.concurrency, thread_name_prefix="mmr-worker") as pool:
                list(pool.map(worker, members))
        finally:
            with self._lock:
                if gen == self._generation:
                    self._loading = False
                    self._last_updated_at = time.time()
