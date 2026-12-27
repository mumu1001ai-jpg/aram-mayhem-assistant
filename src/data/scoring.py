"""Transparent ranking and recommendation math.

All formulas are deliberately simple and documented: a player should be able
to see why a recommendation is shown.  Rates are shrunk towards a prior with a
beta-binomial style pseudo-count so that a 3-game 100% augment does not beat a
5000-game 53% augment.
"""

from __future__ import annotations

import math

from .models import TIER_ORDER

# Pseudo-games used for smoothing. Champion-specific samples get their own
# prior (the augment's global rate); global rates are pulled towards 50%.
CHAMPION_PRIOR_GAMES = 320.0
GLOBAL_PRIOR_GAMES = 500.0


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def shrink_rate(wins: int, games: int, prior_rate: float, prior_games: float) -> float:
    if games <= 0:
        return prior_rate
    games = max(0, int(games))
    wins = max(0, min(games, int(wins)))
    return (wins + prior_rate * prior_games) / (games + prior_games)


def tier_from_percentile(percentile: float) -> str:
    """Map 0 (best) .. 1 (worst) to T0..T3."""

    percentile = clamp(percentile, 0.0, 1.0)
    if percentile <= 0.05:
        return "T0"
    if percentile <= 0.20:
        return "T1"
    if percentile <= 0.60:
        return "T2"
    return "T3"


def tier_from_rank(rank: int, total: int) -> str:
    if total <= 0 or rank <= 0:
        return "T2"
    return tier_from_percentile((rank - 1) / max(1, total - 1))


def tier_sort_key(tier: str) -> int:
    try:
        return TIER_ORDER.index(tier)
    except ValueError:
        return len(TIER_ORDER)


def recommendation_score(adjusted_rate: float) -> float:
    """Map a win rate to a 0-100 confidence score with a logistic curve."""

    # 50% -> 50, 55% -> 69, 60% -> 84, 45% -> 31.
    return clamp(100.0 / (1.0 + math.exp(-(adjusted_rate - 0.5) / 0.055)), 0.0, 100.0)


def evaluate_candidate(
    *,
    global_rate: float,
    global_games: int,
    global_wins: int,
    champion_rate: float,
    champion_games: int,
    champion_wins: int,
    champion_baseline: float,
    player_games: int,
    low_sample: bool,
) -> tuple[float, float, float, float]:
    """Return (adjusted_rate, delta, pick_rate, score).

    ``champion_rate`` should be the source rate for this champion/augment
    combination.  When the combination has no sample it is ignored and the
    global rate is used.
    """

    global_adj = shrink_rate(global_wins, global_games, 0.5, GLOBAL_PRIOR_GAMES)
    if champion_games > 0:
        champion_adj = shrink_rate(champion_wins, champion_games, global_adj, CHAMPION_PRIOR_GAMES)
    else:
        champion_adj = global_adj

    # Blend mostly champion-specific signal with the global augment strength.
    composite = 0.72 * champion_adj + 0.28 * global_adj
    delta = champion_adj - (champion_baseline or 0.5)
    pick_rate = (champion_games / player_games) if player_games > 0 else 0.0
    if low_sample:
        # Low samples are still displayed but should not top the ranking on
        # their own.  Shrinking already handles most of it; this nudges ties.
        composite -= 0.0008
    score = recommendation_score(composite)
    return champion_adj, delta, pick_rate, score


def tags_for_candidate(
    *,
    delta: float,
    global_tier: str,
    games: int,
    low_sample: bool,
    pick_rate: float,
    is_best: bool,
) -> tuple[str, ...]:
    tags: list[str] = []
    if is_best:
        tags.append("首选")
    if global_tier == "T0":
        tags.append("版本 T0")
    elif global_tier == "T1":
        tags.append("版本强势")
    if delta >= 0.015 and games >= 800 and not low_sample:
        tags.append("英雄契合")
    elif delta <= -0.015 and games >= 800 and not low_sample:
        tags.append("契合偏低")
    if pick_rate >= 0.12:
        tags.append("热门")
    if low_sample or games < 800:
        tags.append("样本少")
    return tuple(tags)
