"""Score all revealed players' selected ARAM: Mayhem augments for the current match.

Reuses the exact same Bayesian-shrunk ``evaluate_candidate`` scoring math as the
augment recommendation tab so scores stay consistent and transparent across the
whole plugin (0-100 per augment, plus total score, average match score, and
percentage-point win-rate delta vs champion baseline).
"""

from __future__ import annotations

from dataclasses import replace

from ..data.matcher import StatsMatcher
from ..data.models import (
    RARITY_LABELS,
    AugmentSnapshot,
    MatchMMRSnapshot,
    PlayerAugmentRating,
    PlayerMMR,
    TeamMMRSummary,
)
from ..data.scoring import evaluate_candidate
from ..data.store import StatsRepository
from ..lcu.mmr_roster import RosterMember


def _rate_single_augment(
    champion_id: int,
    snap: AugmentSnapshot,
    repo: StatsRepository,
    matcher: StatsMatcher | None,
    *,
    source: str = "",
) -> PlayerAugmentRating:
    augment = repo.get_augment(snap.id) if snap.id > 0 else None
    if augment is None and matcher is not None and snap.name:
        matched = matcher.match_augment(snap.name)
        if matched is not None and matched.match_score >= 0.78:
            augment = matched.augment
    if augment is None:
        rarity = snap.rarity or "gold"
        return PlayerAugmentRating(
            id=snap.id,
            name=snap.name or f"海克斯 {snap.id}",
            rarity=rarity,
            rarity_label=RARITY_LABELS.get(rarity, "黄金"),
            tier="--",
            score=50.0,
            adjusted_win_rate=0.5,
            delta=0.0,
            games=0,
            has_champion_sample=False,
            source=source,
        )

    champion = repo.get_champion(champion_id) if champion_id > 0 else None
    stats = repo.get_champion_augment(champion_id, augment.id) if champion is not None else None
    adjusted, delta, _pick_rate, score = evaluate_candidate(
        global_rate=augment.win_rate,
        global_games=augment.games,
        global_wins=augment.wins,
        champion_rate=stats.win_rate if stats else augment.win_rate,
        champion_games=stats.games if stats else 0,
        champion_wins=stats.wins if stats else 0,
        champion_baseline=(champion.win_rate if champion else 0.5),
        player_games=(max(1, champion.games) if champion else 1),
        low_sample=bool(stats and stats.low_sample),
    )
    if stats is None:
        delta = 0.0
    rarity = augment.rarity or snap.rarity or "gold"
    return PlayerAugmentRating(
        id=augment.id,
        name=augment.name or snap.name,
        rarity=rarity,
        rarity_label=RARITY_LABELS.get(rarity, rarity),
        tier=augment.tier or "T2",
        score=round(score, 1),
        adjusted_win_rate=round(adjusted, 4),
        delta=round(delta, 4),
        games=stats.games if stats else augment.games,
        has_champion_sample=bool(stats is not None and stats.games > 0),
        source=source,
    )


def _evaluate_team_augments(
    team: TeamMMRSummary,
    roster_map: dict[str, RosterMember],
    repo: StatsRepository,
    matcher: StatsMatcher | None,
    player_sources: dict[str, str] | None = None,
) -> TeamMMRSummary:
    updated_players: list[PlayerMMR] = []
    team_total = 0.0
    team_avg_samples: list[float] = []

    for player in team.players:
        member = roster_map.get(player.key)
        raw_augs = member.augments if member is not None else ()
        cid = player.champion_id or (member.champion_id if member else 0)
        if not raw_augs:
            updated_players.append(
                replace(
                    player,
                    augments=(),
                    augment_total_score=0.0,
                    augment_avg_score=None,
                    augment_delta_avg=0.0,
                    augment_rank=0,
                    is_best_augment=False,
                )
            )
            continue

        psrc = (player_sources or {}).get(player.key, "")
        rated = tuple(_rate_single_augment(cid, snap, repo, matcher, source=psrc) for snap in raw_augs)
        total_score = round(sum(r.score for r in rated), 1)
        avg_score = round(total_score / len(rated), 1)
        delta_avg = round(sum(r.delta for r in rated) / len(rated), 4)
        team_total += total_score
        team_avg_samples.append(avg_score)
        updated_players.append(
            replace(
                player,
                augments=rated,
                augment_total_score=total_score,
                augment_avg_score=avg_score,
                augment_delta_avg=delta_avg,
                augment_rank=0,
                is_best_augment=False,
            )
        )

    team_avg = round(sum(team_avg_samples) / len(team_avg_samples), 1) if team_avg_samples else None
    return replace(
        team,
        players=tuple(updated_players),
        augment_total_score=round(team_total, 1),
        augment_avg_score=team_avg,
        augment_valid_count=len(team_avg_samples),
    )


def enrich_match_mmr_with_augments(
    snapshot: MatchMMRSnapshot,
    roster_members: tuple[RosterMember, ...] | list[RosterMember],
    repo: StatsRepository,
    matcher: StatsMatcher | None = None,
    *,
    player_sources: dict[str, str] | None = None,
    augment_sources: tuple[str, ...] | list[str] = (),
    augment_icon_count: int = 0,
    augment_schema_keys: tuple[str, ...] = (),
    augment_postgame_available: bool = False,
) -> MatchMMRSnapshot:
    """Attach per-player and per-team ARAM: Mayhem augment ratings to ``snapshot``."""

    if not snapshot.available:
        return replace(
            snapshot,
            augment_icon_count=augment_icon_count,
            augment_schema_keys=augment_schema_keys,
            augment_postgame_available=augment_postgame_available,
        )

    roster_map = {m.key: m for m in roster_members}
    my_team = _evaluate_team_augments(snapshot.my_team, roster_map, repo, matcher, player_sources)
    enemy_team = _evaluate_team_augments(snapshot.enemy_team, roster_map, repo, matcher, player_sources)

    # Rank every player with at least one revealed augment.
    # Primary sort: average match score (fair even mid-round while players pick at
    # different seconds); tie-breakers: total score, then champion delta pp.
    all_with_augs = [p for p in (*my_team.players, *enemy_team.players) if p.augment_avg_score is not None]
    total_players = len(my_team.players) + len(enemy_team.players)

    if not all_with_augs:
        if not snapshot.in_game:
            status = "champ_select"
            note = "选人阶段尚未选择海克斯，进入对局后读取。"
        else:
            status = "unavailable"
            note = "当前客户端 2999 未公开海克斯；对局按住 TAB 自动识别，或点「扫记分板」后按 TAB / 手动「录入」/ 拉取「上局战绩」。"
        return replace(
            snapshot,
            my_team=my_team,
            enemy_team=enemy_team,
            augment_status=status,
            augment_diff=None,
            augment_best_key="",
            augment_best_name="",
            augment_best_champion="",
            augment_best_total=0.0,
            augment_best_avg=None,
            augment_best_delta=0.0,
            augment_note=note,
            augment_sources=(),
            augment_icon_count=augment_icon_count,
            augment_schema_keys=augment_schema_keys,
            augment_postgame_available=augment_postgame_available,
        )

    ranked = sorted(
        all_with_augs,
        key=lambda p: (
            float(p.augment_avg_score or 0.0),
            float(p.augment_total_score),
            float(p.augment_delta_avg),
        ),
        reverse=True,
    )
    rank_map = {p.key: idx + 1 for idx, p in enumerate(ranked)}
    winner = ranked[0]

    def apply_ranks(team: TeamMMRSummary) -> TeamMMRSummary:
        new_players = tuple(
            replace(
                p,
                augment_rank=rank_map.get(p.key, 0),
                is_best_augment=(p.key == winner.key),
            )
            for p in team.players
        )
        return replace(team, players=new_players)

    my_team = apply_ranks(my_team)
    enemy_team = apply_ranks(enemy_team)

    aug_diff = (
        round(my_team.augment_avg_score - enemy_team.augment_avg_score, 1)
        if (my_team.augment_avg_score is not None and enemy_team.augment_avg_score is not None)
        else None
    )
    status = "ok" if len(all_with_augs) >= max(2, total_players) else "partial"
    note = (
        f"本局已读取 {len(all_with_augs)}/{total_players} 人海克斯，按英雄专属胜率收缩算法总评。"
        if status == "partial"
        else "已读取全员海克斯，按英雄专属胜率收缩算法（0-100/个）计算总分与匹配均分。"
    )
    return replace(
        snapshot,
        my_team=my_team,
        enemy_team=enemy_team,
        augment_status=status,
        augment_diff=aug_diff,
        augment_best_key=winner.key,
        augment_best_name=winner.display_name,
        augment_best_champion=winner.champion_name,
        augment_best_total=winner.augment_total_score,
        augment_best_avg=winner.augment_avg_score,
        augment_best_delta=winner.augment_delta_avg,
        augment_note=note,
        augment_sources=tuple(augment_sources),
        augment_icon_count=augment_icon_count,
        augment_schema_keys=augment_schema_keys,
        augment_postgame_available=augment_postgame_available,
    )
