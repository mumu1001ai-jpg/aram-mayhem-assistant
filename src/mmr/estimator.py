"""Pure, transparent ARAM: Mayhem (queue 2400 / KIWI) hidden MMR estimator.

Combines mainstream skill-rating mechanics without relying on any third-party
server or fabricated numbers:
  1. Ranked Solo/Duo (with Flex fallback -50) tier/division/LP anchor on the
     familiar 1000-3000+ LoL Elo scale; unranked players default to ``1500``.
  2. Strict ARAM: Mayhem sample filtering (ONLY queue 2400 / gameMode KIWI;
     remakes excluded).  Players with hidden history or zero Mayhem samples
     return ``mmr=None`` and are EXCLUDED from team arithmetic averages.
  3. Recency-weighted Elo pass (oldest -> newest) with dynamic Glicko-like
     K-factor tapering as sample size grows.
  4. Beta-Binomial Bayesian win-rate shrinkage centered at 50% (prevents tiny
     samples like 2W-0L from spiking unrealistically) plus bounded streak tilt.
  5. Uncertainty band (``sigma`` / ``mmr_low``..``mmr_high``) and confidence.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..data.models import PlayerMMR, TeamMMRSummary

MAYHEM_QUEUE_IDS: frozenset[int] = frozenset({2400})
MAYHEM_GAME_MODES: frozenset[str] = frozenset({"KIWI"})
MIN_VALID_GAME_SECONDS = 210

_TIER_ZH: dict[str, str] = {
    "IRON": "黑铁",
    "BRONZE": "黄铜",
    "SILVER": "白银",
    "GOLD": "黄金",
    "PLATINUM": "铂金",
    "EMERALD": "翡翠",
    "DIAMOND": "钻石",
    "MASTER": "大师",
    "GRANDMASTER": "宗师",
    "CHALLENGER": "王者",
}

_APEX_TIERS: frozenset[str] = frozenset({"MASTER", "GRANDMASTER", "CHALLENGER"})

# Familiar LoL Elo anchor scale aligned with community MMR trackers (Unranked = 1500).
_TIER_BASE_ELO: dict[str, dict[str, int]] = {
    "IRON": {"IV": 820, "III": 900, "II": 980, "I": 1060},
    "BRONZE": {"IV": 1130, "III": 1200, "II": 1270, "I": 1340},
    "SILVER": {"IV": 1400, "III": 1460, "II": 1520, "I": 1580},
    "GOLD": {"IV": 1640, "III": 1700, "II": 1760, "I": 1820},
    "PLATINUM": {"IV": 1880, "III": 1940, "II": 2000, "I": 2060},
    "EMERALD": {"IV": 2130, "III": 2200, "II": 2270, "I": 2340},
    "DIAMOND": {"IV": 2420, "III": 2510, "II": 2600, "I": 2690},
    "MASTER": {"I": 2780},
    "GRANDMASTER": {"I": 2980},
    "CHALLENGER": {"I": 3180},
}


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_created_ms(raw: dict[str, Any]) -> int:
    gc = raw.get("gameCreation")
    if gc is not None:
        val = _safe_int(gc, 0)
        if val > 0:
            # Handle rare second-resolution timestamps cleanly.
            return val * 1000 if val < 10_000_000_000 else val
    iso = str(raw.get("gameCreationDate") or "").strip()
    if iso:
        try:
            dt = datetime.fromisoformat(iso)
            return int(dt.timestamp() * 1000)
        except ValueError:
            pass
    return 0


@dataclass(frozen=True)
class RankInfo:
    tier: str = ""
    division: str = ""
    lp: int = 0
    label: str = "无排位"
    queue_type: str = ""
    anchor: int = 1500
    wins: int = 0
    losses: int = 0
    is_ranked: bool = False


@dataclass(frozen=True)
class MayhemMatchRecord:
    game_id: int
    created_ms: int
    duration_s: int
    win: bool
    champion_id: int = 0
    kills: int = 0
    deaths: int = 0
    assists: int = 0
    opponent_rating: float | None = None


def _extract_rank_queues(payload: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not isinstance(payload, dict):
        return {}
    result: dict[str, dict[str, Any]] = {}
    qmap = payload.get("queueMap")
    if isinstance(qmap, dict):
        for key, entry in qmap.items():
            if isinstance(entry, dict):
                result[str(key).upper()] = entry
    queues = payload.get("queues")
    if isinstance(queues, list):
        for entry in queues:
            if not isinstance(entry, dict):
                continue
            qt = str(entry.get("queueType") or "").upper()
            if qt:
                result.setdefault(qt, entry)
    return result


def _entry_to_rank(entry: dict[str, Any], queue_type: str, *, flex_penalty: int = 0) -> RankInfo | None:
    tier = str(entry.get("tier") or "").strip().upper()
    if not tier or tier in ("UNRANKED", "NONE", "NA") or tier not in _TIER_BASE_ELO:
        return None
    division = str(entry.get("division") or entry.get("rank") or "").strip().upper()
    if division in ("NA", "NONE", "UNRANKED"):
        division = ""
    lp = max(0, _safe_int(entry.get("leaguePoints"), 0))
    wins = max(0, _safe_int(entry.get("wins"), 0))
    losses = max(0, _safe_int(entry.get("losses"), 0))

    tier_table = _TIER_BASE_ELO[tier]
    if tier in _APEX_TIERS:
        base_elo = float(tier_table["I"])
        if tier == "MASTER":
            lp_bonus = min(450.0, lp * 0.75)
        elif tier == "GRANDMASTER":
            lp_bonus = min(400.0, lp * 0.45)
        else:
            lp_bonus = min(350.0, lp * 0.30)
        label = f"{_TIER_ZH[tier]} {lp}LP" if lp > 0 else _TIER_ZH[tier]
        division_out = ""
    else:
        div_key = division if division in tier_table else "IV"
        base_elo = float(tier_table[div_key])
        lp_bonus = min(65.0, lp * 0.62)
        label = f"{_TIER_ZH[tier]}{div_key}" + (f" {lp}LP" if lp > 0 else "")
        division_out = div_key

    # Ranked win-rate tilt mimics LP-gain divergence (hot/smurf vs demotion shield).
    total_games = wins + losses
    wr_tilt = 0.0
    if total_games >= 20:
        wr = wins / total_games
        wr_tilt = _clamp((wr - 0.50) * 140.0, -55.0, 55.0)

    anchor = round(_clamp(base_elo + lp_bonus + wr_tilt - flex_penalty, 800.0, 3550.0))
    return RankInfo(
        tier=tier,
        division=division_out,
        lp=lp,
        label=label,
        queue_type=queue_type,
        anchor=anchor,
        wins=wins,
        losses=losses,
        is_ranked=True,
    )


def parse_rank_info(payload: dict[str, Any] | None, *, base_mmr: int = 1500) -> RankInfo:
    """Extract the best ranked anchor (Solo/Duo primary, Flex -50 fallback)."""

    queues = _extract_rank_queues(payload)
    solo_raw = queues.get("RANKED_SOLO_5X5")
    flex_raw = queues.get("RANKED_FLEX_SR")
    solo = _entry_to_rank(solo_raw, "RANKED_SOLO_5x5") if solo_raw else None
    if solo is not None:
        return solo
    flex = _entry_to_rank(flex_raw, "RANKED_FLEX_SR", flex_penalty=50) if flex_raw else None
    if flex is not None:
        return flex
    return RankInfo(tier="UNRANKED", label="无排位", anchor=int(base_mmr), is_ranked=False)


def _extract_win_flag(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().casefold()
        if low == "win":
            return True
        if low in ("fail", "loss", "lose"):
            return False
    return None


def _is_mayhem_game(game: dict[str, Any]) -> bool:
    queue_id = _safe_int(game.get("queueId"), 0)
    game_mode = str(game.get("gameMode") or "").strip().upper()
    return queue_id in MAYHEM_QUEUE_IDS or game_mode in MAYHEM_GAME_MODES


def _find_participant(
    game: dict[str, Any],
    puuid: str,
    *,
    summoner_id: int = 0,
    riot_id: str = "",
) -> dict[str, Any] | None:
    participants = game.get("participants")
    if not isinstance(participants, list) or not participants:
        return None
    target_puuid = puuid.strip().casefold()
    if target_puuid:
        for part in participants:
            if isinstance(part, dict) and str(part.get("puuid") or "").strip().casefold() == target_puuid:
                return part

    identities = game.get("participantIdentities")
    if isinstance(identities, list):
        by_pid = {
            _safe_int(part.get("participantId"), -2): part
            for part in participants
            if isinstance(part, dict)
        }
        # 1) Exact PUUID match
        if target_puuid:
            for ident in identities:
                if not isinstance(ident, dict):
                    continue
                player = ident.get("player")
                if not isinstance(player, dict):
                    continue
                if str(player.get("puuid") or "").strip().casefold() == target_puuid:
                    found = by_pid.get(_safe_int(ident.get("participantId"), -1))
                    if found is not None:
                        return found
        # 2) Fallback summonerId match (older CN/WeGame match-history payloads omit puuid)
        if summoner_id > 0:
            for ident in identities:
                if not isinstance(ident, dict):
                    continue
                player = ident.get("player")
                if not isinstance(player, dict):
                    continue
                if _safe_int(player.get("summonerId"), 0) == summoner_id:
                    found = by_pid.get(_safe_int(ident.get("participantId"), -1))
                    if found is not None:
                        return found
        # 3) Fallback Riot ID / base name match
        norm_rid = riot_id.replace("\u200b", "").replace("\ufeff", "").strip().casefold()
        norm_base = norm_rid.split("#", 1)[0].strip() if "#" in norm_rid else norm_rid
        if norm_base:
            for ident in identities:
                if not isinstance(ident, dict):
                    continue
                player = ident.get("player")
                if not isinstance(player, dict):
                    continue
                gname = str(player.get("gameName") or player.get("riotIdGameName") or "").strip().casefold()
                tag = str(player.get("tagLine") or player.get("riotIdTagLine") or "").strip().casefold()
                sname = str(player.get("summonerName") or player.get("displayName") or "").strip().casefold()
                full = f"{gname}#{tag}" if (gname and tag) else ""
                if (norm_rid and norm_rid in (full, sname)) or norm_base in (gname, sname.split("#", 1)[0].strip()):
                    found = by_pid.get(_safe_int(ident.get("participantId"), -1))
                    if found is not None:
                        return found

    # Many LCU summary endpoints return only the queried player's participant entry.
    if len(participants) == 1 and isinstance(participants[0], dict):
        return participants[0]
    return None


def _extract_game_list(payload: dict[str, Any] | list[Any] | None) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [g for g in payload if isinstance(g, dict)]
    if not isinstance(payload, dict):
        return []
    games_obj = payload.get("games")
    if isinstance(games_obj, dict):
        inner = games_obj.get("games")
        if isinstance(inner, list):
            return [g for g in inner if isinstance(g, dict)]
    if isinstance(games_obj, list):
        return [g for g in games_obj if isinstance(g, dict)]
    return []


def extract_mayhem_matches(
    payload: dict[str, Any] | list[Any] | None,
    *,
    puuid: str = "",
    summoner_id: int = 0,
    riot_id: str = "",
    limit: int = 30,
) -> tuple[MayhemMatchRecord, ...]:
    """Filter LCU match history strictly to ARAM: Mayhem (queue 2400 / KIWI)."""

    raw_games = _extract_game_list(payload)
    if not raw_games:
        return ()

    records: list[MayhemMatchRecord] = []
    seen_ids: set[int] = set()
    for game in raw_games:
        if not _is_mayhem_game(game):
            continue
        duration = max(0, _safe_int(game.get("gameDuration"), 0))
        if 0 < duration < MIN_VALID_GAME_SECONDS:
            continue
        end_result = str(game.get("endOfGameResult") or "").strip().casefold()
        if "abort" in end_result or "remake" in end_result:
            continue

        gid = _safe_int(game.get("gameId"), 0)
        if gid > 0:
            if gid in seen_ids:
                continue
            seen_ids.add(gid)

        part = _find_participant(game, puuid, summoner_id=summoner_id, riot_id=riot_id)
        if part is None:
            continue
        stats = part.get("stats") if isinstance(part.get("stats"), dict) else {}
        if (stats.get("earlyEndedInRemake") or stats.get("gameEndedInEarlySurrender")) and duration < 300:
            continue
        win = _extract_win_flag(stats.get("win"))
        if win is None:
            continue

        records.append(
            MayhemMatchRecord(
                game_id=gid,
                created_ms=_parse_created_ms(game),
                duration_s=duration,
                win=win,
                champion_id=max(0, _safe_int(part.get("championId"), 0)),
                kills=max(0, _safe_int(stats.get("kills"), 0)),
                deaths=max(0, _safe_int(stats.get("deaths"), 0)),
                assists=max(0, _safe_int(stats.get("assists"), 0)),
            )
        )

    records.sort(key=lambda r: (r.created_ms, r.game_id), reverse=True)
    return tuple(records[: max(1, int(limit))])


def _current_streak(matches_newest_first: tuple[MayhemMatchRecord, ...]) -> int:
    if not matches_newest_first:
        return 0
    first_win = matches_newest_first[0].win
    count = 0
    for rec in matches_newest_first:
        if rec.win == first_win:
            count += 1
        else:
            break
    return count if first_win else -count


def estimate_player_mmr(
    rank: RankInfo,
    matches_newest_first: tuple[MayhemMatchRecord, ...] | list[MayhemMatchRecord],
    *,
    base_mmr: int = 1500,
    is_hidden: bool = False,
    hidden_reason: str = "",
    scanned_games: int = 0,
) -> dict[str, Any]:
    """Compute a transparent ARAM: Mayhem Elo estimate from rank prior + Mayhem history.

    Returns a dictionary of numeric/status fields ready to merge into ``PlayerMMR``.
    Players with hidden match history default to ``base_mmr`` (``1500``) and count
    toward team arithmetic averages.  Zero-sample (non-hidden) players stay
    ``mmr=None`` with an explicit diagnostic reason.
    """

    matches = tuple(matches_newest_first)
    default_score = int(base_mmr)
    if is_hidden and not matches:
        return {
            "mmr": default_score,
            "mmr_low": max(800, default_score - 220),
            "mmr_high": min(3600, default_score + 220),
            "sigma": 220.0,
            "status": "hidden",
            "status_label": f"隐藏·默认{default_score}",
            "confidence": "low",
            "mayhem_games": 0,
            "mayhem_wins": 0,
            "mayhem_losses": 0,
            "mayhem_win_rate": None,
            "mayhem_streak": 0,
            "diagnostic": hidden_reason or f"个人战绩隐藏，按默认 {default_score} 计入均值",
        }

    games = len(matches)
    if games == 0:
        if scanned_games > 0:
            slabel = f"近{scanned_games}场无海斗"
            diag = f"已检索近期 {scanned_games} 场对局，均为其他模式（不含海克斯大乱斗 2400/KIWI）"
        else:
            slabel = "无海斗样本"
            diag = "客户端返回 0 场近期对局记录（新号或久未对局）"
        return {
            "mmr": None,
            "mmr_low": None,
            "mmr_high": None,
            "sigma": 0.0,
            "status": "no_sample",
            "status_label": slabel,
            "confidence": "none",
            "mayhem_games": 0,
            "mayhem_wins": 0,
            "mayhem_losses": 0,
            "mayhem_win_rate": None,
            "mayhem_streak": 0,
            "diagnostic": diag,
        }

    wins = sum(1 for m in matches if m.win)
    losses = games - wins
    win_rate = wins / games
    streak = _current_streak(matches)

    # Prior anchor: unranked starts strictly at base_mmr (default 1500).
    # Ranked players softly regress 20% toward base_mmr because Mayhem has its own pool.
    prior = (0.80 * rank.anchor + 0.20 * base_mmr) if rank.is_ranked else float(base_mmr)

    # Step 1: Recency-weighted sequential Elo pass (oldest -> newest).
    rating = prior
    k_base = 42.0 if games < 8 else (34.0 if games < 18 else 28.0)
    chronological = list(reversed(matches))
    for idx, rec in enumerate(chronological):
        age_from_newest = games - 1 - idx
        recency_w = max(0.55, 0.95 ** age_from_newest)
        opp_rating = (
            rec.opponent_rating
            if rec.opponent_rating is not None
            else (0.72 * rating + 0.28 * prior)
        )
        expected = 1.0 / (1.0 + 10.0 ** ((opp_rating - rating) / 400.0))
        actual = 1.0 if rec.win else 0.0
        rating += k_base * recency_w * (actual - expected)

    # Step 2: Beta(3, 3) Bayesian win-rate shrinkage prevents tiny-sample spikes.
    shrunk_wr = (wins + 3.0) / (games + 6.0)
    wr_estimate = prior + (shrunk_wr - 0.50) * 680.0
    blended = 0.65 * rating + 0.35 * wr_estimate

    # Step 3: Bounded streak acceleration (only kicks in at 3+ win/loss streak).
    if abs(streak) >= 3:
        nudge = min(36.0, (abs(streak) - 2) * 8.0)
        blended += nudge if streak > 0 else -nudge

    final_mmr = round(_clamp(blended, 800.0, 3600.0))

    # Glicko-inspired uncertainty band shrinking with sample size.
    sigma = round(max(45.0, 220.0 / math.sqrt(1.0 + games * 0.45)), 1)
    mmr_low = max(800, round(final_mmr - sigma))
    mmr_high = min(3600, round(final_mmr + sigma))
    confidence = "high" if games >= 15 else ("medium" if games >= 5 else "low")

    return {
        "mmr": final_mmr,
        "mmr_low": mmr_low,
        "mmr_high": mmr_high,
        "sigma": sigma,
        "status": "ok",
        "status_label": f"海斗 {games} 场",
        "confidence": confidence,
        "mayhem_games": games,
        "mayhem_wins": wins,
        "mayhem_losses": losses,
        "mayhem_win_rate": round(win_rate, 4),
        "mayhem_streak": streak,
        "diagnostic": "",
    }


def summarize_team_mmr(
    team_id: str,
    players: list[PlayerMMR] | tuple[PlayerMMR, ...],
    *,
    is_enemy: bool,
    hidden_count: int = 0,
) -> TeamMMRSummary:
    """Sort players and compute the simple arithmetic mean of valid estimates only."""

    status_rank = {
        "ok": 0,
        "cached": 0,
        "pending": 1,
        "no_sample": 2,
        "hidden": 2,
        "error": 3,
        "unrevealed": 4,
    }
    ordered = tuple(
        sorted(
            players,
            key=lambda p: (
                status_rank.get(p.status, 5),
                -(p.mmr if p.counts_for_average and p.mmr is not None else -1),
                not p.is_self,
                p.display_name,
            ),
        )
    )
    valid_scores = [p.mmr for p in ordered if p.counts_for_average and p.mmr is not None]
    avg = round(sum(valid_scores) / len(valid_scores), 1) if valid_scores else None
    return TeamMMRSummary(
        team_id=team_id,
        is_enemy=is_enemy,
        players=ordered,
        hidden_count=max(0, int(hidden_count)),
        average_mmr=avg,
        valid_count=len(valid_scores),
        total_count=len(ordered) + max(0, int(hidden_count)),
        min_mmr=min(valid_scores) if valid_scores else None,
        max_mmr=max(valid_scores) if valid_scores else None,
    )


def compute_balance(my_team: TeamMMRSummary, enemy_team: TeamMMRSummary) -> tuple[float | None, str]:
    """Compute ``(my_avg - enemy_avg, balance_label)`` from valid team averages."""

    if my_team.average_mmr is None or enemy_team.average_mmr is None:
        return None, "样本不足"
    diff = round(my_team.average_mmr - enemy_team.average_mmr, 1)
    if diff >= 120.0:
        return diff, "我方优势"
    if diff >= 45.0:
        return diff, "我方小优"
    if diff <= -120.0:
        return diff, "敌方高压"
    if diff <= -45.0:
        return diff, "敌方小优"
    return diff, "势均力敌"
