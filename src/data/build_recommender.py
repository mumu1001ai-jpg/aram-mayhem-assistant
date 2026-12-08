"""Four-stage context-aware ARAM: Mayhem build recommendation engine.

Pure, stateless domain logic (no HTTP, LCU, filesystem or Qt dependencies).
Recommends build route, boots, quick counter components, next complete items
and situational alerts from:
  1. Own champion + currently owned items + live stats + gold
  2. Ally team composition + already-purchased utility/aura items
  3. Enemy team composition + observed live items + threat weights
  4. Optional selected/detected Mayhem augments
"""

from __future__ import annotations

from dataclasses import dataclass

from .item_catalog import (
    AD_STYLES,
    AP_STYLES,
    BOOT_ITEM_IDS,
    ITEM_RULES,
    STYLE_DAMAGE_FAMILY,
    STYLE_LABELS,
    ChampionProfile,
    champion_profile,
    extract_augment_synergies,
    infer_item_rule,
    is_boot_item,
    is_shop_purchasable,
)
from .models import (
    ActivePlayerStats,
    BuildAlert,
    BuildRecommendation,
    Champion,
    ChampionBuild,
    ItemRef,
    ItemSnapshot,
    LiveGameSnapshot,
    MatchupContext,
    PlayerSnapshot,
    PlayerThreat,
    RecommendedItem,
)
from .store import StatsRepository

_TEAM_AURA_LABELS = {
    "frozen_heart": "冰霜之心",
    "abyssal_mask": "深渊面具",
    "locket": "钢铁烈阳之匣",
    "shurelya": "舒瑞娅的战歌",
    "redemption": "救赎",
    "ardent": "炽热香炉",
    "sofw": "流水法杖",
    "zeke": "基克的聚合",
}

_SUPPRESSION_OR_PICK_ALIASES = {
    "malzahar",
    "skarner",
    "mordekaiser",
    "warwick",
    "lissandra",
    "nautilus",
    "leona",
    "amumu",
    "morgana",
    "sejuani",
    "twistedfate",
    "vi",
}


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _item_exclusive_groups(item_id: str, item_ref: ItemRef | None = None) -> set[str]:
    """Return all mutually exclusive groups locked by owning ``item_id``."""

    rule = infer_item_rule(item_id, item_ref)
    groups: set[str] = set()
    if rule.exclusive_group:
        groups.add(rule.exclusive_group)
    # Cross-group locks in LoL:
    # - Mortal Reminder (3033) is both Last Whisper %armor pen AND anti-heal.
    # - Terminus (3302) locks both %armor pen AND %magic pen.
    if str(item_id) == "3033":
        groups.add("anti_heal")
        groups.add("pct_armor_pen")
    elif str(item_id) == "3302":
        groups.add("pct_armor_pen")
        groups.add("pct_magic_pen")
    return groups


@dataclass
class _InferredPlayer:
    player: PlayerSnapshot
    champion: Champion | None
    build: ChampionBuild | None
    prior: ChampionProfile
    detected_style: str
    ad_ratio: float
    ap_ratio: float
    tankiness: float
    heal_score: float
    shield_score: float
    crit_score: float
    as_score: float
    cc_score: float
    burst_score: float
    poke_score: float
    frontline: bool
    has_anti_heal: bool
    has_armor_stack: bool
    has_mr_stack: bool
    team_auras: tuple[str, ...]
    nonboot_gold: int
    complete_count: int
    off_meta: bool
    off_meta_note: str
    tags: tuple[str, ...]
    threat_weight: float = 1.0


def _resolve_item_ref(repo: StatsRepository, item: ItemSnapshot) -> ItemRef:
    meta = repo.get_item(item.id)
    if meta.name and meta.name != item.id:
        return meta
    return ItemRef(
        id=item.id,
        name=item.name or meta.name,
        total=item.price or meta.total,
        types=item.types or meta.types,
        category=item.category or meta.category,
    )


def _infer_player(
    player: PlayerSnapshot,
    repo: StatsRepository,
    *,
    active_stats: ActivePlayerStats | None = None,
) -> _InferredPlayer:
    champion = repo.get_champion(player.champion_id) if player.champion_id > 0 else None
    build = repo.get_build(player.champion_id) if player.champion_id > 0 else None
    prior = champion_profile(champion, build)

    style_votes: dict[str, float] = {style: 0.0 for style in STYLE_LABELS}
    ad_gold = 0.0
    ap_gold = 0.0
    tank_gold = 0.0
    nonboot_gold = 0
    complete_count = 0
    armor_item_gold = 0
    mr_item_gold = 0
    crit_gold = 0.0
    as_gold = 0.0
    heal_item_bonus = 0.0
    shield_item_bonus = 0.0
    has_anti_heal = False
    team_auras: list[str] = []
    signature_ap_item = ""
    signature_ad_item = ""
    signature_tank_item = ""

    for snap_item in player.items:
        if snap_item.consumable:
            continue
        ref = _resolve_item_ref(repo, snap_item)
        rule = infer_item_rule(snap_item.id, ref)
        rtags = set(rule.tags)
        itypes = set(ref.types) | set(snap_item.types)
        price = max(snap_item.price, ref.total, rule.fallback_price)
        weight = max(350.0, float(price)) / 1000.0
        boot = is_boot_item(snap_item.id, ref)

        if "anti_heal" in rtags:
            has_anti_heal = True
        if rule.team_aura and rule.team_aura not in team_auras:
            team_auras.append(rule.team_aura)

        if not boot:
            nonboot_gold += price
            if ref.category == "complete_equipment" or (price >= 2200 and not rule.is_component):
                complete_count += 1

        if "enemy_armor_item" in rtags or "Armor" in itypes:
            armor_item_gold += price
        if "enemy_mr_item" in rtags or "SpellBlock" in itypes or "MagicResist" in itypes:
            mr_item_gold += price

        if "enemy_crit_item" in rtags or "CriticalStrike" in itypes:
            crit_gold += price
        if "enemy_as_item" in rtags or "AttackSpeed" in itypes or "OnHit" in itypes:
            as_gold += price
        if "enemy_heal_item" in rtags:
            heal_item_bonus += 0.25
        if "enemy_shield_item" in rtags:
            shield_item_bonus += 0.25

        # Style votes from observed items
        vote_scale = 0.35 if boot else 1.0
        if "style_ap" in rtags or "SpellDamage" in itypes:
            ap_gold += price * vote_scale
            if not boot and not signature_ap_item:
                signature_ap_item = ref.name or snap_item.name
            if "burn_dot" in rtags or "Health" in itypes:
                style_votes["ap_dps"] += weight * vote_scale
                style_votes["ap_burst"] += weight * 0.45 * vote_scale
            else:
                style_votes["ap_burst"] += weight * vote_scale
                style_votes["ap_dps"] += weight * 0.4 * vote_scale
        if "style_ad_crit" in rtags or "CriticalStrike" in itypes:
            ad_gold += price * vote_scale
            if not boot and not signature_ad_item:
                signature_ad_item = ref.name or snap_item.name
            style_votes["ad_crit"] += weight * vote_scale
        if "style_ad_onhit" in rtags:
            ad_gold += price * 0.85 * vote_scale
            if not boot and not signature_ad_item:
                signature_ad_item = ref.name or snap_item.name
            style_votes["ad_onhit"] += weight * vote_scale
        if "style_ad_lethality" in rtags:
            ad_gold += price * vote_scale
            if not boot and not signature_ad_item:
                signature_ad_item = ref.name or snap_item.name
            style_votes["ad_lethality"] += weight * vote_scale
        if "style_ad_bruiser" in rtags:
            ad_gold += price * 0.85 * vote_scale
            tank_gold += price * 0.35 * vote_scale
            if not boot and not signature_ad_item:
                signature_ad_item = ref.name or snap_item.name
            style_votes["ad_bruiser"] += weight * vote_scale
        if "style_tank" in rtags:
            tank_gold += price * vote_scale
            if not boot and not signature_tank_item:
                signature_tank_item = ref.name or snap_item.name
            style_votes["tank"] += weight * vote_scale
        if "style_enchanter" in rtags:
            ap_gold += price * 0.35 * vote_scale
            style_votes["enchanter"] += weight * 1.15 * vote_scale
        if (
            "Damage" in itypes
            and "style_ad_crit" not in rtags
            and "style_ad_onhit" not in rtags
            and "style_ad_lethality" not in rtags
            and "style_ad_bruiser" not in rtags
        ):
            ad_gold += price * 0.75 * vote_scale
            style_votes["ad_bruiser"] += weight * 0.45 * vote_scale

    # Incorporate live activePlayer stats when available for self.
    if active_stats is not None:
        if active_stats.ability_power >= 90 and active_stats.attack_damage < 140:
            style_votes["ap_burst"] += 1.4
            style_votes["ap_dps"] += 1.0
            ap_gold = max(ap_gold, active_stats.ability_power * 18.0)
        if active_stats.crit_chance >= 0.25:
            style_votes["ad_crit"] += 1.8
            ad_gold = max(ad_gold, 2200.0)
        if active_stats.armor_pen_flat >= 15:
            style_votes["ad_lethality"] += 1.6
            ad_gold = max(ad_gold, 2200.0)
        if active_stats.max_health >= 3200 and (active_stats.armor >= 120 or active_stats.magic_resist >= 100):
            style_votes["tank"] += 1.4
            tank_gold = max(tank_gold, 2400.0)

    # Determine detected style from blended prior + observed items.
    top_obs_style = max(style_votes, key=lambda key: style_votes[key])
    top_obs_score = style_votes[top_obs_style]
    detected_style = prior.default_style
    if (
        top_obs_score >= 1.5
        and (nonboot_gold >= 1600 or active_stats is not None)
        and (top_obs_style in prior.allowed_styles or top_obs_score >= 2.2)
    ):
        detected_style = top_obs_style

    # Detect off-meta / surprise ARAM builds (e.g. AP Malphite, AP Kai'Sa, Tank Katarina).
    off_meta = False
    off_meta_note = ""
    champ_name = player.champion_name or (champion.name if champion else f"英雄 {player.champion_id}")
    prior_family = STYLE_DAMAGE_FAMILY.get(prior.default_style, "ap")
    obs_family = STYLE_DAMAGE_FAMILY.get(detected_style, prior_family)

    if nonboot_gold >= 1800:
        if prior.default_style == "tank" and ap_gold >= 2000 and tank_gold < 1200:
            detected_style = "ap_burst"
            off_meta = True
            item_hint = f"（{signature_ap_item}）" if signature_ap_item else ""
            off_meta_note = f"敌方{champ_name}实装为 AP 爆发{item_hint}，按法师防范，勿误判为纯坦"
        elif prior_family == "ad" and ap_gold >= 2000 and ad_gold < 1200:
            detected_style = "ap_burst" if style_votes["ap_burst"] >= style_votes["ap_dps"] else "ap_dps"
            off_meta = True
            item_hint = f"（{signature_ap_item}）" if signature_ap_item else ""
            off_meta_note = f"敌方{champ_name}实装为 AP 路线{item_hint}，魔抗价值上升"
        elif prior_family == "ap" and ad_gold >= 2000 and ap_gold < 1200:
            off_meta = True
            item_hint = f"（{signature_ad_item}）" if signature_ad_item else ""
            off_meta_note = f"敌方{champ_name}实装为 AD 路线{item_hint}，护甲价值上升"
        elif prior_family in ("ad", "ap") and tank_gold >= 2400 and max(ad_gold, ap_gold) < 1200:
            detected_style = "tank"
            off_meta = True
            item_hint = f"（{signature_tank_item}）" if signature_tank_item else ""
            off_meta_note = f"敌方{champ_name}走肉装坦克{item_hint}，注意百分比穿透"
        elif obs_family != prior_family and nonboot_gold >= 2600:
            off_meta = True
            off_meta_note = f"敌方{champ_name}当前实装偏向 {STYLE_LABELS.get(detected_style, detected_style)}"

    # Blend damage split and combat scores with observed item build.
    blend = min(0.90, nonboot_gold / 3200.0) if nonboot_gold > 0 else 0.0
    obs_dmg_total = ad_gold + ap_gold
    if obs_dmg_total >= 800:
        obs_ad = ad_gold / obs_dmg_total
        obs_ap = ap_gold / obs_dmg_total
        ad_ratio = prior.ad_ratio * (1.0 - blend) + obs_ad * blend
        ap_ratio = prior.ap_ratio * (1.0 - blend) + obs_ap * blend
    else:
        ad_ratio = prior.ad_ratio
        ap_ratio = prior.ap_ratio

    # Normalize AD/AP share cleanly.
    dmg_sum = ad_ratio + ap_ratio
    if dmg_sum > 0:
        ad_ratio /= dmg_sum
        ap_ratio /= dmg_sum

    obs_tankiness = min(1.0, (tank_gold + 0.5 * (armor_item_gold + mr_item_gold)) / 4200.0)
    if detected_style == "ap_burst" and prior.default_style == "tank" and off_meta:
        tankiness = min(0.25, obs_tankiness)
        frontline = False
    else:
        tankiness = prior.tankiness * (1.0 - 0.65 * blend) + obs_tankiness * (0.65 * blend)
        if tank_gold >= 2600:
            tankiness = max(tankiness, 0.72)
        frontline = prior.frontline if not off_meta else (detected_style in ("tank", "ad_bruiser"))
        if tankiness >= 0.68:
            frontline = True

    heal_score = min(1.0, prior.heal_score + heal_item_bonus)
    shield_score = min(1.0, prior.shield_score + shield_item_bonus)
    crit_score = min(1.0, prior.crit_score * (1.0 - 0.4 * blend) + min(1.0, crit_gold / 4500.0) * (0.4 * blend + 0.55))
    if detected_style == "ad_crit" and crit_gold >= 2600:
        crit_score = max(crit_score, 0.85)
    elif detected_style in ("ap_burst", "ap_dps", "tank") and crit_gold == 0 and nonboot_gold >= 2000:
        crit_score = min(crit_score, 0.1)

    as_score = min(1.0, prior.as_score * (1.0 - 0.35 * blend) + min(1.0, as_gold / 4200.0) * (0.35 * blend + 0.45))
    burst_score = prior.burst_score
    if detected_style == "ap_burst" and off_meta:
        burst_score = max(burst_score, 0.9)
    poke_score = prior.poke_score
    cc_score = prior.cc_score

    tags: list[str] = []
    if tankiness >= 0.65:
        tags.append("前排坦度")
    if heal_score >= 0.65:
        tags.append("高回复")
    if shield_score >= 0.65:
        tags.append("高护盾")
    if crit_score >= 0.75:
        tags.append("高暴击")
    if cc_score >= 0.75:
        tags.append("强硬控")
    if burst_score >= 0.80:
        tags.append("高爆发")
    if poke_score >= 0.80:
        tags.append("远程消耗")
    if off_meta:
        tags.append("非常规出装")

    return _InferredPlayer(
        player=player,
        champion=champion,
        build=build,
        prior=prior,
        detected_style=detected_style,
        ad_ratio=round(ad_ratio, 3),
        ap_ratio=round(ap_ratio, 3),
        tankiness=round(tankiness, 3),
        heal_score=round(heal_score, 3),
        shield_score=round(shield_score, 3),
        crit_score=round(crit_score, 3),
        as_score=round(as_score, 3),
        cc_score=round(cc_score, 3),
        burst_score=round(burst_score, 3),
        poke_score=round(poke_score, 3),
        frontline=frontline,
        has_anti_heal=has_anti_heal,
        has_armor_stack=armor_item_gold >= 1200,
        has_mr_stack=mr_item_gold >= 1200,
        team_auras=tuple(team_auras),
        nonboot_gold=nonboot_gold,
        complete_count=complete_count,
        off_meta=off_meta,
        off_meta_note=off_meta_note,
        tags=tuple(tags[:4]),
    )


def _compute_enemy_threats(enemies: list[_InferredPlayer], *, in_game: bool) -> None:
    if not enemies:
        return
    if not in_game or all(e.player.item_gold == 0 and e.player.kills == 0 for e in enemies):
        for enemy in enemies:
            enemy.threat_weight = 1.0
        return
    avg_gold = max(1400.0, sum(e.player.item_gold for e in enemies) / len(enemies))
    for enemy in enemies:
        gold_delta = (enemy.player.item_gold - avg_gold) / max(1800.0, avg_gold)
        kda_signal = _clamp(
            enemy.player.kills * 0.12 + enemy.player.assists * 0.04 - enemy.player.deaths * 0.06,
            -0.6,
            1.4,
        )
        enemy.threat_weight = round(_clamp(1.0 + 0.45 * gold_delta + 0.35 * kda_signal, 0.6, 2.0), 2)


def _format_targets(targets: list[tuple[float, str]], limit: int = 2) -> tuple[str, ...]:
    ordered = sorted(targets, key=lambda pair: pair[0], reverse=True)
    result: list[str] = []
    for _score, name in ordered:
        if name and name not in result:
            result.append(name)
        if len(result) >= limit:
            break
    return tuple(result)


def recommend_build(
    snapshot: LiveGameSnapshot | None,
    repo: StatsRepository,
    *,
    champion_id: int | None = None,
    selected_augments: tuple[str, ...] | list[str] = (),
    preferred_style: str | None = None,
) -> BuildRecommendation | None:
    """Compute contextual build recommendation from a live or champ-select snapshot."""

    snap = snapshot or LiveGameSnapshot()
    self_player = snap.self_player
    resolved_cid = int(champion_id or (self_player.champion_id if self_player else 0) or 0)
    if resolved_cid <= 0:
        return None

    champion = repo.get_champion(resolved_cid)
    if champion is None and self_player is None:
        return None
    champ_name = champion.name if champion else (self_player.champion_name if self_player else f"英雄 {resolved_cid}")

    # Ensure we have a PlayerSnapshot representing self (even in preview/champion_only mode).
    if self_player is None or (champion_id and self_player.champion_id != resolved_cid):
        effective_self = PlayerSnapshot(
            champion_id=resolved_cid,
            champion_name=champ_name,
            raw_champion_name=champion.alias if champion else "",
            is_self=True,
            is_enemy=False,
        )
        effective_stats = None
        effective_gold = 0.0
    else:
        effective_self = self_player
        effective_stats = snap.active_stats
        effective_gold = snap.current_gold

    self_inf = _infer_player(effective_self, repo, active_stats=effective_stats)
    ally_infs = [
        _infer_player(p, repo)
        for p in snap.my_team.players
        if p.champion_id > 0 and not p.is_self and p.champion_id != resolved_cid
    ]
    enemy_infs = [_infer_player(p, repo) for p in snap.enemy_team.players if p.champion_id > 0]
    _compute_enemy_threats(enemy_infs, in_game=snap.in_game)

    stage = (
        "in_game"
        if snap.in_game
        else ("champ_select" if snap.source == "lcu_champ_select" else "champion_only")
    )

    # ------------------------------------------------- Stage 2: Matchup context
    enemy_ad_sum = 0.0
    enemy_ap_sum = 0.0
    tank_pressure = 0.0
    heal_pressure = 0.0
    shield_pressure = 0.0
    crit_pressure = 0.0
    as_pressure = 0.0
    cc_pressure = 0.0
    burst_pressure = 0.0
    ad_burst_pressure = 0.0
    ap_burst_pressure = 0.0
    poke_pressure = 0.0
    armor_stackers = 0
    mr_stackers = 0
    pick_cc_targets: list[tuple[float, str]] = []

    tank_targets: list[tuple[float, str]] = []
    heal_targets: list[tuple[float, str]] = []
    shield_targets: list[tuple[float, str]] = []
    crit_targets: list[tuple[float, str]] = []
    as_targets: list[tuple[float, str]] = []
    cc_targets: list[tuple[float, str]] = []
    ad_burst_targets: list[tuple[float, str]] = []
    ap_burst_targets: list[tuple[float, str]] = []
    poke_targets: list[tuple[float, str]] = []

    for enemy in enemy_infs:
        w = enemy.threat_weight
        ename = enemy.player.champion_name or (enemy.champion.name if enemy.champion else "")
        dps_weight = 0.55 if enemy.detected_style in ("tank", "enchanter") else 1.0
        enemy_ad_sum += w * dps_weight * enemy.ad_ratio
        enemy_ap_sum += w * dps_weight * enemy.ap_ratio

        if enemy.has_armor_stack:
            armor_stackers += 1
        if enemy.has_mr_stack:
            mr_stackers += 1

        if enemy.tankiness >= 0.55:
            val = w * enemy.tankiness
            tank_pressure += val
            tank_targets.append((val, ename))
        if enemy.heal_score >= 0.55:
            val = w * enemy.heal_score
            heal_pressure += val
            heal_targets.append((val, ename))
        if enemy.shield_score >= 0.55:
            val = w * enemy.shield_score
            shield_pressure += val
            shield_targets.append((val, ename))
        if enemy.crit_score >= 0.65:
            val = w * enemy.crit_score
            crit_pressure += val
            crit_targets.append((val, ename))
        if enemy.as_score >= 0.65:
            val = w * enemy.as_score
            as_pressure += val
            as_targets.append((val, ename))
        if enemy.cc_score >= 0.60:
            val = w * enemy.cc_score
            cc_pressure += val
            cc_targets.append((val, ename))
            alias_k = (enemy.champion.alias if enemy.champion else "").casefold()
            if alias_k in _SUPPRESSION_OR_PICK_ALIASES:
                pick_cc_targets.append((val, ename))
        if enemy.burst_score >= 0.68:
            val = w * enemy.burst_score
            burst_pressure += val
            if enemy.ad_ratio >= 0.55:
                ad_burst_pressure += val
                ad_burst_targets.append((val, ename))
            else:
                ap_burst_pressure += val
                ap_burst_targets.append((val, ename))
        if enemy.poke_score >= 0.70:
            val = w * enemy.poke_score
            poke_pressure += val
            poke_targets.append((val, ename))

    enemy_dmg_total = enemy_ad_sum + enemy_ap_sum
    enemy_ad_share = round(enemy_ad_sum / enemy_dmg_total, 3) if enemy_dmg_total > 0 else 0.5
    enemy_ap_share = round(1.0 - enemy_ad_share, 3) if enemy_dmg_total > 0 else 0.5

    # Ally team aggregation (excluding self for route balancing, plus full team shares).
    other_ally_ad = sum((0.6 if a.detected_style in ("tank", "enchanter") else 1.0) * a.ad_ratio for a in ally_infs)
    other_ally_ap = sum((0.6 if a.detected_style in ("tank", "enchanter") else 1.0) * a.ap_ratio for a in ally_infs)
    other_ally_total = other_ally_ad + other_ally_ap
    other_ally_ad_share = other_ally_ad / other_ally_total if other_ally_total > 0 else 0.5
    other_ally_ap_share = other_ally_ap / other_ally_total if other_ally_total > 0 else 0.5

    full_ally_ad = other_ally_ad + self_inf.ad_ratio
    full_ally_ap = other_ally_ap + self_inf.ap_ratio
    full_ally_total = full_ally_ad + full_ally_ap
    ally_ad_share = round(full_ally_ad / full_ally_total, 3) if full_ally_total > 0 else 0.5
    ally_ap_share = round(1.0 - ally_ad_share, 3) if full_ally_total > 0 else 0.5

    other_ally_frontlines = sum(1 for a in ally_infs if a.frontline)
    ally_frontline_count = other_ally_frontlines + (1 if self_inf.frontline else 0)

    ally_anti_heal_carriers: list[str] = []
    ally_has_aoe_anti_heal = False
    ally_auras: dict[str, str] = {}
    for ally in ally_infs:
        aname = ally.player.champion_name or (ally.champion.name if ally.champion else "")
        if ally.has_anti_heal:
            ally_anti_heal_carriers.append(aname)
            if ally.prior.aoe_anti_heal:
                ally_has_aoe_anti_heal = True
        for aura in ally.team_auras:
            ally_auras.setdefault(aura, aname)

    enemy_threats = tuple(
        PlayerThreat(
            champion_id=e.player.champion_id,
            champion_name=e.player.champion_name or (e.champion.name if e.champion else ""),
            detected_style=e.detected_style,
            detected_style_label=STYLE_LABELS.get(e.detected_style, e.detected_style),
            threat_weight=e.threat_weight,
            item_gold=e.player.item_gold,
            kda_label=e.player.kda_label,
            off_meta=e.off_meta,
            off_meta_note=e.off_meta_note,
            tags=e.tags,
        )
        for e in sorted(enemy_infs, key=lambda item: (item.threat_weight, item.player.item_gold), reverse=True)
    )

    threat_badges: list[str] = []
    if enemy_infs:
        if enemy_ad_share >= 0.65:
            threat_badges.append(f"敌方偏物理 {round(enemy_ad_share * 100)}%")
        elif enemy_ap_share >= 0.65:
            threat_badges.append(f"敌方偏法伤 {round(enemy_ap_share * 100)}%")
        else:
            threat_badges.append(f"敌方双修 {round(enemy_ad_share * 100)}%AD/{round(enemy_ap_share * 100)}%AP")
        if heal_pressure >= 1.0:
            threat_badges.append("高回复")
        if shield_pressure >= 1.0:
            threat_badges.append("高护盾")
        if crit_pressure >= 1.0:
            threat_badges.append("高暴击")
        if tank_pressure >= 1.0:
            threat_badges.append("多前排")
        if cc_pressure >= 1.3:
            threat_badges.append("多硬控")
        if poke_pressure >= 1.2:
            threat_badges.append("强Poke")
    elif snap.enemy_team.hidden_count > 0:
        threat_badges.append("敌方阵容未公开（选人阶段）")

    context = MatchupContext(
        stage=stage,
        enemy_known_count=len(enemy_infs),
        enemy_hidden_count=snap.enemy_team.hidden_count,
        enemy_ad_share=enemy_ad_share,
        enemy_ap_share=enemy_ap_share,
        enemy_tank_pressure=round(tank_pressure, 2),
        enemy_heal_pressure=round(heal_pressure, 2),
        enemy_shield_pressure=round(shield_pressure, 2),
        enemy_crit_pressure=round(crit_pressure, 2),
        enemy_as_pressure=round(as_pressure, 2),
        enemy_cc_pressure=round(cc_pressure, 2),
        enemy_burst_pressure=round(burst_pressure, 2),
        enemy_poke_pressure=round(poke_pressure, 2),
        ally_ad_share=ally_ad_share,
        ally_ap_share=ally_ap_share,
        ally_frontline_count=ally_frontline_count,
        ally_anti_heal_carriers=tuple(ally_anti_heal_carriers),
        ally_team_auras=tuple(f"{_TEAM_AURA_LABELS.get(k, k)}({v})" for k, v in ally_auras.items()),
        enemy_threats=enemy_threats,
        threat_badges=tuple(threat_badges),
    )

    # --------------------------------------- Stage 3: Style lock & constraints
    augment_tags = extract_augment_synergies(selected_augments)
    style_locked = (
        self_inf.complete_count >= 1
        or self_inf.nonboot_gold >= 2200
        or (
            effective_stats is not None
            and (
                effective_stats.ability_power >= 95
                or effective_stats.crit_chance >= 0.25
                or effective_stats.armor_pen_flat >= 15
            )
        )
    )

    active_style = self_inf.detected_style
    route_reason = f"按 {champ_name} 常规高胜率定位（{STYLE_LABELS.get(active_style, active_style)}）推进"

    if preferred_style and preferred_style in STYLE_LABELS:
        active_style = preferred_style
        route_reason = f"已按手动选择路线：{STYLE_LABELS[active_style]}"
    elif style_locked:
        route_reason = f"当前已成型 {STYLE_LABELS.get(active_style, active_style)}，后续围绕该路线补齐针对与保命装"
    else:
        allowed = self_inf.prior.allowed_styles
        ad_options = [s for s in allowed if s in AD_STYLES]
        ap_options = [s for s in allowed if s in AP_STYLES]

        if "magic_to_ad" in augment_tags and ad_options:
            active_style = ad_options[0]
            route_reason = f"已选海克斯支持物法转换，建议走 {STYLE_LABELS[active_style]}"
        elif "ad_to_magic" in augment_tags and ap_options:
            active_style = ap_options[0]
            route_reason = f"已选海克斯支持物法转换，建议走 {STYLE_LABELS[active_style]}"
        elif len(ally_infs) >= 2 and other_ally_ap_share >= 0.72 and ad_options:
            active_style = ad_options[0]
            route_reason = (
                f"队友 AP 占比达 {round(other_ally_ap_share * 100)}%，建议转走"
                f" {STYLE_LABELS[active_style]} 平衡团队伤害，避免敌方纯堆魔抗"
            )
        elif len(ally_infs) >= 2 and other_ally_ad_share >= 0.78 and ap_options:
            active_style = ap_options[0]
            route_reason = (
                f"队友物理占比达 {round(other_ally_ad_share * 100)}%，建议转走"
                f" {STYLE_LABELS[active_style]} 补足魔法输出"
            )
        elif len(ally_infs) >= 2 and other_ally_frontlines == 0 and "tank" in allowed:
            active_style = "tank"
            route_reason = "己方缺少前排承伤与开团，建议优先前排坦克路线提升团战容错"
        elif enemy_infs and tank_pressure >= 1.5 and "ad_onhit" in allowed and active_style != "ad_onhit":
            active_style = "ad_onhit"
            route_reason = "敌方多前排高坦度，特效攻速流打肉效率显著优于纯穿甲/爆发"

    owned_ids: set[str] = set()
    owned_groups: set[str] = set()
    boots_owned = False
    occupied_slots = 0
    for snap_item in effective_self.items:
        if snap_item.consumable:
            continue
        occupied_slots += 1
        ref = _resolve_item_ref(repo, snap_item)
        owned_ids.add(snap_item.id)
        owned_groups.update(_item_exclusive_groups(snap_item.id, ref))
        if is_boot_item(snap_item.id, ref):
            boots_owned = True
    empty_slots = max(0, 6 - occupied_slots)
    self_has_anti_heal = self_inf.has_anti_heal

    def _item_display(iid: str) -> tuple[str, int, tuple[str, ...]]:
        ref = repo.get_item(iid)
        rule = ITEM_RULES.get(iid)
        name = ref.name if ref.name and ref.name != iid else (rule.fallback_name if rule else f"装备 {iid}")
        price = ref.total if ref.total > 0 else (rule.fallback_price if rule else 0)
        types = ref.types
        return name, price, types

    # ------------------------------------------------ Stage 4A: Boots ranking
    boot_candidates: list[RecommendedItem] = []
    baseline_boots = {b.id for b in (self_inf.build.boots if self_inf.build else ())}
    for bid in BOOT_ITEM_IDS:
        rule = ITEM_RULES[bid]
        if active_style not in rule.fit_styles and bid not in ("3047", "3111"):
            continue
        name, price, types = _item_display(bid)
        score = 52.0
        reasons: list[str] = []
        targets: list[str] = []

        if bid in baseline_boots and active_style == self_inf.prior.default_style:
            score += 14.0
        if bid == "3047":
            if enemy_infs and (enemy_ad_share >= 0.60 or crit_pressure >= 0.95 or as_pressure >= 1.15):
                bonus = 24.0 if active_style in ("tank", "ad_bruiser") else 16.0
                if crit_pressure >= 1.1:
                    bonus += 10.0
                score += bonus
                reasons.append(
                    f"敌方物理占比 {round(enemy_ad_share * 100)}%"
                    + ("且暴击/普攻威胁高" if crit_pressure >= 0.95 or as_pressure >= 1.1 else "")
                )
                targets.extend(_format_targets(crit_targets or as_targets))
            elif active_style == "tank":
                score += 6.0
                reasons.append("前排承伤常规护甲鞋")
        elif bid == "3111":
            if enemy_infs and (cc_pressure >= 1.15 or enemy_ap_share >= 0.62):
                bonus = 24.0 if active_style in ("tank", "ad_bruiser") else 18.0
                if cc_pressure >= 1.5:
                    bonus += 10.0
                score += bonus
                parts = []
                if cc_pressure >= 1.15:
                    parts.append("硬控密集需韧性")
                if enemy_ap_share >= 0.62:
                    parts.append(f"法伤占比 {round(enemy_ap_share * 100)}%")
                reasons.append("敌方" + "且".join(parts))
                targets.extend(_format_targets(cc_targets))
            elif active_style in ("tank", "ad_bruiser"):
                score += 4.0
        elif bid == "3020":
            if active_style in AP_STYLES:
                score += 20.0
                if enemy_infs and cc_pressure < 1.3 and ad_burst_pressure < 1.3:
                    score += 6.0
                    reasons.append("法穿收益稳定，当前控制压力可控")
                else:
                    reasons.append("法师标准爆发穿抗鞋")
        elif bid == "3006":
            if active_style in ("ad_crit", "ad_onhit"):
                score += 21.0
                reasons.append("攻速手感与持续输出核心")
        elif bid == "3158":
            if active_style in ("enchanter", "ad_lethality", "ap_burst", "ap_dps"):
                score += 17.0
                reasons.append("技能急速与召唤师技能冷却性价比高")
            if "ability_haste" in augment_tags:
                score += 8.0
                reasons.append("联动急速海克斯")
        elif bid == "3009":
            if enemy_infs and poke_pressure >= 1.2:
                score += 12.0
                reasons.append("移速与减速抗性利于躲避 Poke")
        elif bid == "3008" and enemy_infs and poke_pressure >= 1.1 and active_style in AD_STYLES:
            score += 13.0
            reasons.append("大乱斗全能吸血对抗消耗")

        if not reasons:
            reasons.append("常规适配鞋子")
        is_owned = bid in owned_ids
        boot_candidates.append(
            RecommendedItem(
                id=bid,
                name=name,
                price=price,
                role="鞋子",
                score=round(_clamp(score, 0.0, 99.0), 1),
                priority="high" if score >= 74 else "medium",
                affordable=bool(snap.in_game and effective_gold >= price and not boots_owned),
                owned=is_owned,
                reasons=tuple(reasons[:2]),
                counter_targets=tuple(dict.fromkeys(targets))[:2],
                types=types,
            )
        )
    boot_candidates.sort(key=lambda item: (item.owned, item.score), reverse=True)
    recommended_boots = tuple(boot_candidates[:2])

    # --------------------------------------- Stage 4B: Quick counter components
    quick_components: list[RecommendedItem] = []
    if enemy_infs and (empty_slots >= 1 or not snap.in_game):
        def _can_recommend_component(cid_item: str) -> bool:
            if cid_item in owned_ids:
                return False
            rule = ITEM_RULES.get(cid_item)
            if rule is None or active_style not in rule.fit_styles:
                return False
            if rule.exclusive_group and rule.exclusive_group in owned_groups:
                return False
            return not any(up in owned_ids for up in rule.upgrades_to)

        # 1) 800G Anti-heal component (style-matched)
        if heal_pressure >= 0.95 and not self_has_anti_heal:
            comp_id = (
                "3916"
                if active_style in ("ap_burst", "ap_dps", "enchanter")
                else ("3076" if active_style == "tank" else "3123")
            )
            if _can_recommend_component(comp_id) and not (ally_has_aoe_anti_heal and heal_pressure < 1.85):
                name, price, types = _item_display(comp_id)
                targets = _format_targets(heal_targets)
                score = 72.0 + min(24.0, heal_pressure * 12.0)
                if ally_anti_heal_carriers:
                    score -= 14.0
                reason = (
                    f"敌方 {'/'.join(targets) or '阵容'} 高回复，先买 {price}G 小件压制治疗（不必急合大件）"
                )
                if ally_anti_heal_carriers:
                    reason += f"（队友{ally_anti_heal_carriers[0]}已补重伤，按需跟进）"
                quick_components.append(
                    RecommendedItem(
                        id=comp_id,
                        name=name,
                        price=price,
                        role="小件",
                        score=round(_clamp(score, 0.0, 99.0), 1),
                        priority="high" if score >= 78 else "medium",
                        affordable=bool(snap.in_game and effective_gold >= price),
                        reasons=(reason,),
                        counter_targets=targets,
                        upgrade_to=tuple(_item_display(u)[0] for u in ITEM_RULES[comp_id].upgrades_to),
                        types=types,
                    )
                )

        # 2) 1300G QSS for AD carries vs heavy pick/suppression CC
        if (cc_pressure >= 1.65 or (pick_cc_targets and cc_pressure >= 1.2)) and _can_recommend_component("3140"):
            name, price, types = _item_display("3140")
            targets = _format_targets(pick_cc_targets or cc_targets)
            score = 68.0 + min(22.0, cc_pressure * 10.0)
            quick_components.append(
                RecommendedItem(
                    id="3140",
                    name=name,
                    price=price,
                    role="小件",
                    score=round(_clamp(score, 0.0, 99.0), 1),
                    priority="high" if score >= 80 else "medium",
                    affordable=bool(snap.in_game and effective_gold >= price),
                    reasons=(f"敌方 {'/'.join(targets)} 强控点杀威胁大，可先留水银解控",),
                    counter_targets=targets,
                    upgrade_to=("水银弯刀",),
                    types=types,
                )
            )

        # 3) 1000G Warden's Mail for tanks/bruisers vs heavy crit/AS
        if (crit_pressure >= 1.1 or (enemy_ad_share >= 0.65 and as_pressure >= 1.1)) and _can_recommend_component("3082"):
            name, price, types = _item_display("3082")
            targets = _format_targets(crit_targets or as_targets)
            score = 70.0 + min(22.0, (crit_pressure + 0.5 * as_pressure) * 10.0)
            quick_components.append(
                RecommendedItem(
                    id="3082",
                    name=name,
                    price=price,
                    role="小件",
                    score=round(_clamp(score, 0.0, 99.0), 1),
                    priority="high" if score >= 78 else "medium",
                    affordable=bool(snap.in_game and effective_gold >= price),
                    reasons=(f"敌方 {'/'.join(targets)} 暴击/普攻输出高，1000G 减伤性价比极高",),
                    counter_targets=targets,
                    upgrade_to=("兰顿之兆", "冰霜之心"),
                    types=types,
                )
            )

        # 4) MR component for tanks/bruisers vs heavy AP / AP poke
        if enemy_ap_share >= 0.65:
            mr_comp = "3211" if poke_pressure >= 1.1 else "1057"
            if _can_recommend_component(mr_comp):
                name, price, types = _item_display(mr_comp)
                score = 68.0 + (enemy_ap_share - 0.5) * 45.0
                reason = (
                    f"敌方法伤占比 {round(enemy_ap_share * 100)}% 且远程消耗强，幽魂斗篷续航显著"
                    if mr_comp == "3211"
                    else f"敌方法伤占比 {round(enemy_ap_share * 100)}%，先补负极斗篷稳住魔抗"
                )
                quick_components.append(
                    RecommendedItem(
                        id=mr_comp,
                        name=name,
                        price=price,
                        role="小件",
                        score=round(_clamp(score, 0.0, 98.0), 1),
                        priority="high" if score >= 76 else "medium",
                        affordable=bool(snap.in_game and effective_gold >= price),
                        reasons=(reason,),
                        counter_targets=_format_targets(poke_targets or ap_burst_targets),
                        upgrade_to=tuple(_item_display(u)[0] for u in ITEM_RULES[mr_comp].upgrades_to[:2]),
                        types=types,
                    )
                )

        # 5) Hexdrinker 1300G for AD vs heavy AP burst
        if enemy_ap_share >= 0.60 and ap_burst_pressure >= 0.85 and _can_recommend_component("3155"):
            name, price, types = _item_display("3155")
            targets = _format_targets(ap_burst_targets)
            score = 70.0 + min(20.0, ap_burst_pressure * 11.0)
            quick_components.append(
                RecommendedItem(
                    id="3155",
                    name=name,
                    price=price,
                    role="小件",
                    score=round(_clamp(score, 0.0, 97.0), 1),
                    priority="high" if score >= 78 else "medium",
                    affordable=bool(snap.in_game and effective_gold >= price),
                    reasons=(f"敌方 {'/'.join(targets)} AP 爆发高，先补饮魔刀防秒杀",),
                    counter_targets=targets,
                    upgrade_to=("玛莫提乌斯之噬",),
                    types=types,
                )
            )

        # 6) Seeker's Armguard 1600G for AP vs heavy AD burst
        if enemy_ad_share >= 0.55 and ad_burst_pressure >= 0.9 and _can_recommend_component("2420"):
            name, price, types = _item_display("2420")
            targets = _format_targets(ad_burst_targets)
            score = 69.0 + min(20.0, ad_burst_pressure * 10.0)
            quick_components.append(
                RecommendedItem(
                    id="2420",
                    name=name,
                    price=price,
                    role="小件",
                    score=round(_clamp(score, 0.0, 96.0), 1),
                    priority="medium",
                    affordable=bool(snap.in_game and effective_gold >= price),
                    reasons=(f"敌方 {'/'.join(targets)} 物理突进爆发高，护臂可提供关键保命凝滞",),
                    counter_targets=targets,
                    upgrade_to=("中娅沙漏",),
                    types=types,
                )
            )

        quick_components.sort(key=lambda item: (item.score, item.affordable), reverse=True)
        quick_components = quick_components[:2]

    # --------------------------------------- Stage 4C: Complete item ranking
    # Build baseline core score map from ChampionBuild statistical core_builds.
    core_base_score: dict[str, float] = {}
    core_order_note: dict[str, str] = {}
    if self_inf.build:
        for b_idx, core in enumerate(self_inf.build.core_builds[:3]):
            # Check if this core build aligns with active_style (important when hybrid switched!).
            aligned_count = 0
            for item in core.items:
                rule = infer_item_rule(item.id, item)
                if active_style in rule.fit_styles:
                    aligned_count += 1
            alignment = aligned_count / max(1, len(core.items))
            if alignment < 0.34:
                continue
            wr_bonus = (core.win_rate - 0.5) * 35.0
            for pos, item in enumerate(core.items):
                if not is_shop_purchasable(item.id, item) or is_boot_item(item.id, item):
                    continue
                base = 63.0 - b_idx * 4.5 - pos * 2.5 + wr_bonus + alignment * 5.0
                if base > core_base_score.get(item.id, 0.0):
                    core_base_score[item.id] = base
                    core_order_note[item.id] = (
                        f"高胜率核心件（{core.win_rate * 100:.1f}% 胜率）"
                        if core.games >= 500
                        else "英雄核心出装"
                    )

    candidate_ids: list[str] = []
    for iid in core_base_score:
        if iid not in candidate_ids:
            candidate_ids.append(iid)
    for iid, rule in ITEM_RULES.items():
        if rule.is_component or rule.exclusive_group == "boots":
            continue
        if active_style not in rule.fit_styles:
            continue
        if iid not in candidate_ids:
            candidate_ids.append(iid)

    scored_items: list[tuple[RecommendedItem, set[str]]] = []
    active_family = STYLE_DAMAGE_FAMILY.get(active_style, "ap")
    for iid in candidate_ids:
        ref = repo.get_item(iid)
        if not is_shop_purchasable(iid, ref) or is_boot_item(iid, ref):
            continue
        if iid in owned_ids:
            continue
        rule = infer_item_rule(iid, ref)
        if rule.is_component:
            continue
        if active_style not in rule.fit_styles:
            continue
        item_groups = _item_exclusive_groups(iid, ref)
        if item_groups & owned_groups:
            continue

        rtags = set(rule.tags)
        name, price, types = _item_display(iid)
        in_core = iid in core_base_score
        score = core_base_score.get(iid, 41.0 if rule.role == "核心" else 36.0)
        reasons: list[str] = []
        targets: list[str] = []
        role = "核心" if in_core else rule.role

        if in_core and core_order_note.get(iid):
            reasons.append(core_order_note[iid])

        # ---- Enemy counter scoring ----
        if enemy_infs:
            # Anti-heal complete items
            if "anti_heal" in rtags:
                if heal_pressure >= 0.95 and not self_has_anti_heal:
                    ah_bonus = 24.0 + min(18.0, heal_pressure * 10.0)
                    if ally_has_aoe_anti_heal and heal_pressure < 1.85:
                        ah_bonus -= 20.0
                        reasons.append(f"队友{ally_anti_heal_carriers[0]}已覆盖重伤，优先级可降低")
                    elif ally_anti_heal_carriers:
                        ah_bonus -= 10.0
                        reasons.append(f"敌方回复偏高（队友{ally_anti_heal_carriers[0]}已出重伤，按需补齐）")
                    else:
                        t = _format_targets(heal_targets)
                        targets.extend(t)
                        reasons.append(f"针对 {'/'.join(t) or '敌方'} 高回复，且己方暂无重伤")
                        role = "针对"
                    score += ah_bonus
                elif self_has_anti_heal:
                    # If self already has the 800G component for this upgrade, modest completion value.
                    if any(
                        comp_id in owned_ids and iid in ITEM_RULES[comp_id].upgrades_to
                        for comp_id in ("3123", "3916", "3076")
                    ):
                        score += 8.0
                        reasons.append("可由包内重伤小件平滑升级")
                    else:
                        score -= 18.0
                else:
                    score -= 10.0

            # Anti-shield (Serpent's Fang - AD only via fit_styles)
            if "anti_shield" in rtags:
                if shield_pressure >= 1.0:
                    t = _format_targets(shield_targets)
                    targets.extend(t)
                    score += 26.0 + min(18.0, shield_pressure * 11.0)
                    reasons.append(f"克制 {'/'.join(t) or '敌方'} 高额护盾，大幅削弱团战护盾量")
                    role = "针对"
                else:
                    score -= 12.0

            # Percentage Armor Penetration
            if "armor_pen_pct" in rtags and active_family == "ad":
                pen_need = tank_pressure + armor_stackers * 0.65 + (0.65 if ally_ad_share >= 0.72 else 0.0)
                if pen_need >= 0.95:
                    t = _format_targets(tank_targets)
                    targets.extend(t)
                    score += 18.0 + min(20.0, pen_need * 8.5)
                    detail = f"敌方 {'/'.join(t)} 坦度/护甲偏高" if t else "敌方护甲偏高"
                    if ally_ad_share >= 0.72:
                        detail += "且己方物理占比高"
                    reasons.append(detail + "，需要百分比穿甲")
                    role = "针对"

            # Percentage Magic Penetration
            if "magic_pen_pct" in rtags and active_family == "ap":
                mpen_need = tank_pressure + mr_stackers * 0.75 + (0.75 if ally_ap_share >= 0.72 else 0.0)
                if mpen_need >= 0.95:
                    t = _format_targets(tank_targets)
                    targets.extend(t)
                    score += 18.0 + min(22.0, mpen_need * 9.0)
                    detail = f"敌方 {'/'.join(t)} 前排/魔抗成型" if (t or mr_stackers) else "敌方魔抗压力上升"
                    if ally_ap_share >= 0.72:
                        detail += "且己方 AP 占比高"
                    reasons.append(detail + "，尽早补百分比法穿")
                    role = "针对"

            # Anti-HP / %HP shred
            if "anti_hp" in rtags and tank_pressure >= 0.95:
                t = _format_targets(tank_targets)
                targets.extend(t)
                score += 16.0 + min(16.0, tank_pressure * 8.0)
                reasons.append(f"针对 {'/'.join(t) or '敌方高血量前排'}，百分比伤害收益突出")
                if not in_core:
                    role = "针对"

            # Anti-Crit (Randuin's Omen)
            if "anti_crit" in rtags:
                if crit_pressure >= 0.95:
                    t = _format_targets(crit_targets)
                    targets.extend(t)
                    score += 28.0 + min(20.0, crit_pressure * 12.0)
                    reasons.append(f"强克制 {'/'.join(t)} 暴击输出，直接降低暴击伤害")
                    role = "针对"
                else:
                    score -= 10.0

            # Anti-Attack Speed (Frozen Heart / Thornmail)
            if "anti_as" in rtags and as_pressure >= 1.0:
                t = _format_targets(as_targets)
                targets.extend(t)
                score += 14.0 + min(14.0, as_pressure * 7.0)
                reasons.append(f"压制 {'/'.join(t) or '敌方'} 攻速特效输出")
                role = "针对"

            # Armor defense vs enemy AD share
            if "armor_def" in rtags:
                if enemy_ad_share >= 0.62:
                    score += 14.0 + (enemy_ad_share - 0.60) * 38.0
                    if not any("物理" in r or "暴击" in r for r in reasons):
                        reasons.append(f"敌方物理伤害占比 {round(enemy_ad_share * 100)}%，护甲收益高")
                elif enemy_ad_share <= 0.28 and "mr_def" not in rtags:
                    score -= 18.0

            # Magic resist defense vs enemy AP share
            if "mr_def" in rtags:
                if enemy_ap_share >= 0.62:
                    score += 15.0 + (enemy_ap_share - 0.60) * 40.0
                    if not any("法伤" in r or "魔抗" in r or "爆发" in r for r in reasons):
                        reasons.append(f"敌方法术伤害占比 {round(enemy_ap_share * 100)}%，魔抗收益高")
                elif enemy_ap_share <= 0.28 and "armor_def" not in rtags:
                    score -= 18.0

            # Burst mitigation / Stasis / Spellshield / QSS
            if "stasis" in rtags and (ad_burst_pressure >= 0.85 or burst_pressure >= 1.4):
                t = _format_targets(ad_burst_targets or ap_burst_targets)
                targets.extend(t)
                score += 18.0 + min(15.0, max(ad_burst_pressure, burst_pressure * 0.65) * 9.0)
                reasons.append(f"规避 {'/'.join(t) or '敌方'} 关键突进与爆发秒杀")
                role = "保命"

            if "burst_mitigation" in rtags and "stasis" not in rtags:
                relevant_burst = (
                    ap_burst_pressure
                    if ("mr_def" in rtags and "armor_def" not in rtags)
                    else (ad_burst_pressure if ("armor_def" in rtags and "mr_def" not in rtags) else burst_pressure * 0.7)
                )
                if relevant_burst >= 0.85:
                    t = _format_targets(
                        ap_burst_targets
                        if ("mr_def" in rtags and "armor_def" not in rtags)
                        else (ad_burst_targets if "armor_def" in rtags else (ad_burst_targets + ap_burst_targets))
                    )
                    targets.extend(t)
                    score += 14.0 + min(14.0, relevant_burst * 8.0)
                    if not any("爆发" in r or "秒杀" in r for r in reasons):
                        reasons.append(f"提升对抗 {'/'.join(t) or '敌方爆发'} 的生存容错")
                    if not in_core:
                        role = "保命"

            if "spellshield" in rtags and (cc_pressure >= 1.15 or poke_pressure >= 1.1):
                t = _format_targets(cc_targets or poke_targets)
                targets.extend(t)
                score += 16.0 + min(14.0, max(cc_pressure, poke_pressure) * 7.0)
                reasons.append(f"法术护盾可挡掉 {'/'.join(t) or '敌方'} 关键先手控/消耗")
                role = "保命"

            if "qss" in rtags and (cc_pressure >= 1.5 or (pick_cc_targets and cc_pressure >= 1.1)):
                t = _format_targets(pick_cc_targets or cc_targets)
                targets.extend(t)
                score += 18.0 + min(14.0, cc_pressure * 7.0)
                reasons.append(f"主动解控应对 {'/'.join(t)} 点杀")
                role = "保命"

            if "tenacity" in rtags and cc_pressure >= 1.25:
                score += 10.0 + min(8.0, cc_pressure * 4.0)
                if not any("控" in r or "韧性" in r for r in reasons):
                    reasons.append("敌方控制链偏长，韧性收益明显")

            if "anti_poke_sustain" in rtags and poke_pressure >= 1.05:
                t = _format_targets(poke_targets)
                targets.extend(t)
                score += 14.0 + min(14.0, poke_pressure * 8.0)
                reasons.append(f"对抗 {'/'.join(t) or '敌方远程消耗'}，保证持续团战血量")
                if not in_core:
                    role = "针对"

        # ---- Ally synergy & redundancy ----
        if "ap_team_amp" in rtags and ally_ap_share >= 0.60 and enemy_ap_share >= 0.40:
            score += 14.0
            reasons.append(f"己方 AP 占比 {round(ally_ap_share * 100)}%，深渊增伤放大全队输出")

        if (
            other_ally_frontlines == 0
            and len(ally_infs) >= 2
            and active_style in ("ad_bruiser", "ap_dps")
            and (rtags & {"burst_mitigation", "armor_def", "mr_def", "hp_stack", "anti_poke_sustain"})
        ):
            score += 9.0
            if not any("前排" in r or "容错" in r for r in reasons):
                reasons.append("己方缺前排，半肉属性提升团战站场能力")

        if rule.team_aura and rule.team_aura in ally_auras:
            score -= 28.0
            reasons.append(f"队友{ally_auras[rule.team_aura]}已出{_TEAM_AURA_LABELS.get(rule.team_aura, '同类光环')}，避免重复")

        # ---- Mayhem Augment synergy ----
        if "crit_spell" in augment_tags and ("crit_core" in rtags or "style_ad_crit" in rtags):
            score += 11.0
            reasons.append("联动暴击海克斯放大收益")
        if "hp_stack" in augment_tags and "hp_stack" in rtags:
            score += 13.0
            reasons.append("联动生命值成长海克斯")
        if "on_hit" in augment_tags and ("style_ad_onhit" in rtags or iid in ("3153", "3124", "6672", "3091", "3115")):
            score += 12.0
            reasons.append("联动攻速/特效海克斯")
        if "burn_dot" in augment_tags and "burn_dot" in rtags:
            score += 12.0
            reasons.append("联动灼烧/献祭海克斯")
        if "heal_shield" in augment_tags and "heal_shield_amp" in rtags:
            score += 12.0
            reasons.append("联动治疗/护盾海克斯")
        if "ability_haste" in augment_tags and "ability_haste" in rtags:
            score += 8.0
            reasons.append("联动技能急速海克斯")

        if not reasons:
            reasons.append(f"契合当前 {STYLE_LABELS.get(active_style, active_style)}")

        dedup_reasons = tuple(dict.fromkeys(reasons))[:2]
        dedup_targets = tuple(dict.fromkeys(targets))[:2]
        final_score = round(_clamp(score, 0.0, 99.0), 1)
        item_rec = RecommendedItem(
            id=iid,
            name=name,
            price=price,
            role=role,
            score=final_score,
            priority="high" if final_score >= 76 else ("medium" if final_score >= 60 else "low"),
            affordable=bool(snap.in_game and price > 0 and effective_gold >= price),
            owned=False,
            reasons=dedup_reasons,
            counter_targets=dedup_targets,
            types=types,
        )
        scored_items.append((item_rec, item_groups))

    scored_items.sort(key=lambda pair: (pair[0].score, pair[0].affordable), reverse=True)

    # Deduplicate mutually exclusive groups in final Top 5 so we never recommend
    # two conflicting Last Whisper / Void Staff / Lifeline items side-by-side.
    selected_next: list[RecommendedItem] = []
    used_groups: set[str] = set()
    for item_rec, groups in scored_items:
        if groups and (groups & used_groups):
            continue
        selected_next.append(item_rec)
        used_groups.update(groups)
        if len(selected_next) >= 5:
            break

    # ------------------------------------------------- Stage 4D: Build alerts
    alerts: list[BuildAlert] = []
    for enemy in enemy_infs:
        if enemy.off_meta and enemy.off_meta_note:
            alerts.append(BuildAlert(level="warn", title="注意敌方非常规路线", detail=enemy.off_meta_note))

    if enemy_infs and heal_pressure >= 1.0 and ally_anti_heal_carriers and not self_has_anti_heal:
        carriers = "、".join(ally_anti_heal_carriers[:2])
        alerts.append(
            BuildAlert(
                level="tip",
                title="队友已覆盖重伤",
                detail=f"队友 {carriers} 已出重伤，你可暂缓重伤优先核心输出或保命装。",
            )
        )
    elif enemy_infs and heal_pressure >= 1.1 and not ally_anti_heal_carriers and not self_has_anti_heal:
        t = "、".join(_format_targets(heal_targets))
        alerts.append(
            BuildAlert(
                level="warn",
                title="全队暂无重伤",
                detail=f"敌方 {t or '回复偏高'} 且己方无人出重伤，建议尽早补 800G 重伤小件。",
            )
        )

    if len(ally_infs) >= 2:
        if ally_ap_share >= 0.75:
            alerts.append(
                BuildAlert(
                    level="tip",
                    title="己方 AP 伤害高度集中",
                    detail=(
                        f"己方 AP 占比 {round(ally_ap_share * 100)}%，"
                        + ("对面已开始堆魔抗，建议提前规划法穿。" if mr_stackers else "敌方大概率堆魔抗，注意双修调整或提前补法穿。")
                    ),
                )
            )
        elif ally_ad_share >= 0.78:
            alerts.append(
                BuildAlert(
                    level="tip",
                    title="己方物理伤害高度集中",
                    detail=(
                        f"己方物理占比 {round(ally_ad_share * 100)}%，"
                        + ("对面已开始堆护甲，建议提前补百分比破甲。" if armor_stackers else "敌方大概率堆护甲，注意提前规划穿甲。")
                    ),
                )
            )

    if ally_auras:
        aura_text = "、".join(f"{who}({ _TEAM_AURA_LABELS.get(aura, aura) })" for aura, who in list(ally_auras.items())[:2])
        alerts.append(
            BuildAlert(
                level="info",
                title="团队光环避免重复",
                detail=f"队友已出光环装：{aura_text}，同名唯一光环不可叠加。",
            )
        )

    if enemy_threats and snap.in_game and enemy_threats[0].threat_weight >= 1.25:
        top = enemy_threats[0]
        alerts.append(
            BuildAlert(
                level="warn",
                title=f"头号威胁：{top.champion_name}",
                detail=f"{top.kda_label} · {top.detected_style_label}（装备经济 {top.item_gold:,}G），防御装优先针对该目标。",
            )
        )

    note = (
        "选人阶段敌方未公开，当前基于自己与己方阵容给路线参考；进入对局后将随敌方实装动态更新。"
        if stage == "champ_select" and not enemy_infs
        else (
            "对局推荐仅基于客户端已公开的双方阵容与装备状态，结合统计基线动态计算。"
            if stage == "in_game"
            else "当前未在对局或选人中，以下展示该英雄基础定位出装建议。"
        )
    )

    return BuildRecommendation(
        champion_id=resolved_cid,
        champion_name=champ_name,
        stage=stage,
        current_gold=round(effective_gold, 1),
        detected_style=self_inf.detected_style,
        detected_style_label=STYLE_LABELS.get(self_inf.detected_style, self_inf.detected_style),
        style_locked=style_locked,
        recommended_route=active_style,
        recommended_route_label=STYLE_LABELS.get(active_style, active_style),
        route_reason=route_reason,
        boots=recommended_boots,
        boots_owned=boots_owned,
        quick_components=tuple(quick_components),
        next_items=tuple(selected_next),
        alerts=tuple(alerts[:4]),
        context=context,
        selected_augments=tuple(str(a) for a in selected_augments if str(a).strip()),
        note=note,
    )
