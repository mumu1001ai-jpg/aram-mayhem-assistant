"""Four-stage context-aware ARAM: Mayhem build recommendation engine.

Pure, stateless domain logic (no HTTP, LCU, filesystem or Qt dependencies).
Core tactical philosophy:
  1. Core items come FIRST by default (do not delay 1st/2nd core items unnecessarily).
  2. Single enemy carry -> prioritize diving/focus-killing that carry with core
     output items rather than prematurely pivoting into defensive counter items.
  3. Dual/multi enemy carries or stacked counter systems (>=2 real threats that
     cannot be solved by killing one target) -> elevate counter items & quick
     counter components ahead of lower-priority items.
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

    @property
    def display_name(self) -> str:
        return self.player.champion_name or (self.champion.name if self.champion else f"英雄 {self.player.champion_id}")

    @property
    def is_carry_role(self) -> bool:
        return self.detected_style not in ("tank", "enchanter")

    @property
    def is_active_carry(self) -> bool:
        if not self.is_carry_role:
            return False
        if self.threat_weight >= 1.12:
            return True
        return (
            self.complete_count >= 1
            and self.threat_weight >= 0.90
            and self.player.deaths <= self.player.kills + 3
        )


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

    top_obs_style = max(style_votes, key=lambda key: style_votes[key])
    top_obs_score = style_votes[top_obs_style]
    detected_style = prior.default_style
    if (
        top_obs_score >= 1.5
        and (nonboot_gold >= 1600 or active_stats is not None)
        and (top_obs_style in prior.allowed_styles or top_obs_score >= 2.2)
    ):
        detected_style = top_obs_style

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
            off_meta_note = f"敌方{champ_name}实装为 AP 路线{item_hint}，法伤威胁上升"
        elif prior_family == "ap" and ad_gold >= 2000 and ap_gold < 1200:
            off_meta = True
            item_hint = f"（{signature_ad_item}）" if signature_ad_item else ""
            off_meta_note = f"敌方{champ_name}实装为 AD 路线{item_hint}，物理威胁上升"
        elif prior_family in ("ad", "ap") and tank_gold >= 2400 and max(ad_gold, ap_gold) < 1200:
            detected_style = "tank"
            off_meta = True
            item_hint = f"（{signature_tank_item}）" if signature_tank_item else ""
            off_meta_note = f"敌方{champ_name}走肉装坦克{item_hint}，注意百分比穿透"
        elif obs_family != prior_family and nonboot_gold >= 2600:
            off_meta = True
            off_meta_note = f"敌方{champ_name}当前实装偏向 {STYLE_LABELS.get(detected_style, detected_style)}"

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

    # --------------------------------- Stage 2: Matchup & Carry Pattern Analysis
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

    # Distinct enemy counts per threat axis (used to distinguish solo vs dual/multi threat).
    ad_carry_count = 0
    ap_carry_count = 0
    crit_threat_count = 0
    as_threat_count = 0
    heal_threat_count = 0
    shield_threat_count = 0
    tank_threat_count = 0
    cc_threat_count = 0
    burst_threat_count = 0
    ad_burst_count = 0
    ap_burst_count = 0
    poke_threat_count = 0
    extreme_solo_healer: _InferredPlayer | None = None

    for enemy in enemy_infs:
        w = enemy.threat_weight
        ename = enemy.display_name
        dps_weight = 0.55 if not enemy.is_carry_role else 1.0
        enemy_ad_sum += w * dps_weight * enemy.ad_ratio
        enemy_ap_sum += w * dps_weight * enemy.ap_ratio

        if enemy.has_armor_stack:
            armor_stackers += 1
        if enemy.has_mr_stack:
            mr_stackers += 1

        if enemy.is_carry_role and w >= 0.85:
            if enemy.ad_ratio >= 0.65:
                ad_carry_count += 1
            if enemy.ap_ratio >= 0.65:
                ap_carry_count += 1

        if enemy.tankiness >= 0.55:
            val = w * enemy.tankiness
            tank_pressure += val
            tank_targets.append((val, ename))
            if enemy.tankiness >= 0.60 or enemy.has_armor_stack or enemy.has_mr_stack:
                tank_threat_count += 1
        if enemy.heal_score >= 0.55:
            val = w * enemy.heal_score
            heal_pressure += val
            heal_targets.append((val, ename))
            if enemy.heal_score >= 0.60 and w >= 0.80:
                heal_threat_count += 1
            if enemy.heal_score >= 0.90 and w >= 1.35 and (
                extreme_solo_healer is None or w > extreme_solo_healer.threat_weight
            ):
                extreme_solo_healer = enemy
        if enemy.shield_score >= 0.55:
            val = w * enemy.shield_score
            shield_pressure += val
            shield_targets.append((val, ename))
            if enemy.shield_score >= 0.60 and w >= 0.80:
                shield_threat_count += 1
        if enemy.crit_score >= 0.65:
            val = w * enemy.crit_score
            crit_pressure += val
            crit_targets.append((val, ename))
            if w >= 0.85:
                crit_threat_count += 1
        if enemy.as_score >= 0.65:
            val = w * enemy.as_score
            as_pressure += val
            as_targets.append((val, ename))
            if w >= 0.85:
                as_threat_count += 1
        if enemy.cc_score >= 0.60:
            val = w * enemy.cc_score
            cc_pressure += val
            cc_targets.append((val, ename))
            if enemy.cc_score >= 0.70:
                cc_threat_count += 1
            alias_k = (enemy.champion.alias if enemy.champion else "").casefold()
            if alias_k in _SUPPRESSION_OR_PICK_ALIASES:
                pick_cc_targets.append((val, ename))
        if enemy.burst_score >= 0.68:
            val = w * enemy.burst_score
            burst_pressure += val
            if enemy.burst_score >= 0.72 and w >= 0.85:
                burst_threat_count += 1
            if enemy.ad_ratio >= 0.55:
                ad_burst_pressure += val
                ad_burst_targets.append((val, ename))
                if enemy.burst_score >= 0.72 and w >= 0.85:
                    ad_burst_count += 1
            else:
                ap_burst_pressure += val
                ap_burst_targets.append((val, ename))
                if enemy.burst_score >= 0.72 and w >= 0.85:
                    ap_burst_count += 1
        if enemy.poke_score >= 0.70:
            val = w * enemy.poke_score
            poke_pressure += val
            poke_targets.append((val, ename))
            if enemy.poke_score >= 0.75 and w >= 0.85:
                poke_threat_count += 1

    enemy_dmg_total = enemy_ad_sum + enemy_ap_sum
    enemy_ad_share = round(enemy_ad_sum / enemy_dmg_total, 3) if enemy_dmg_total > 0 else 0.5
    enemy_ap_share = round(1.0 - enemy_ad_share, 3) if enemy_dmg_total > 0 else 0.5

    # Classify enemy carry pattern: single_carry vs multi_carry vs normal.
    active_carries = sorted(
        (e for e in enemy_infs if e.is_active_carry),
        key=lambda e: (e.threat_weight, e.player.item_gold),
        reverse=True,
    )
    carry_names = tuple(e.display_name for e in active_carries)

    multi_crit = crit_threat_count >= 2
    multi_as = as_threat_count >= 2
    multi_ad = ad_carry_count >= 2 and enemy_ad_share >= 0.62
    multi_ap = ap_carry_count >= 2 and enemy_ap_share >= 0.62
    multi_heal = heal_threat_count >= 2
    multi_shield = shield_threat_count >= 2
    multi_tank = tank_threat_count >= 2
    multi_cc = cc_threat_count >= 2
    multi_burst = burst_threat_count >= 2
    multi_ad_burst = ad_burst_count >= 2
    multi_ap_burst = ap_burst_count >= 2
    multi_poke = poke_threat_count >= 2

    any_multi_damage_axis = any(
        (multi_crit, multi_as, multi_ad, multi_ap, multi_burst, multi_poke)
    )
    any_multi_system_axis = any((multi_heal, multi_shield))

    if not snap.in_game or not enemy_infs:
        threat_pattern = "normal"
        threat_pattern_label = "常规对局 · 优先核心装"
        strategy_advice = (
            "选人阶段优先按己方阵容确定核心路线；进入对局后再结合敌方核心数量动态判断。"
            if stage == "champ_select"
            else "当前未在对局中，优先按英雄高胜率核心装出装。"
        )
    elif len(active_carries) >= 2 and (
        any_multi_damage_axis or any_multi_system_axis or multi_tank or len(active_carries) >= 2
    ):
        threat_pattern = "multi_carry"
        focus_names = " / ".join(carry_names[:3])
        threat_pattern_label = "敌方双核/多核 · 可出针对装"
        strategy_advice = (
            f"敌方多核成型（{focus_names}），单靠先杀难以接管团战，已开启针对装与过渡小件推荐。"
        )
    elif any_multi_system_axis and len(active_carries) != 1:
        threat_pattern = "multi_carry"
        sys_label = "高回复" if multi_heal else "高护盾"
        threat_pattern_label = f"敌方多{sys_label}体系 · 可出针对装"
        strategy_advice = f"敌方存在多名{sys_label}英雄形成体系，单靠集火难以压制，建议按需补针对装。"
    elif len(active_carries) == 1:
        solo = active_carries[0]
        threat_pattern = "single_carry"
        threat_pattern_label = f"敌方单核（{solo.display_name}）· 优先先杀/切后排"
        strategy_advice = (
            f"敌方核心输出集中在 {solo.display_name}（{solo.player.kda_label}），"
            "团战优先集火切死/先杀即可，不建议为单核提前转纯防御装拖慢节奏，优先补齐核心装。"
        )
    else:
        threat_pattern = "normal"
        threat_pattern_label = "常规对局 · 优先核心装"
        strategy_advice = "敌方暂无明显双核/多核压制，优先按顺序做出英雄高胜率核心装。"

    # Only allow defensive counter items to overtake core builds when facing dual/multi threats.
    allow_defense_counters = threat_pattern == "multi_carry"

    # Ally team aggregation.
    other_ally_ad = sum((0.6 if not a.is_carry_role else 1.0) * a.ad_ratio for a in ally_infs)
    other_ally_ap = sum((0.6 if not a.is_carry_role else 1.0) * a.ap_ratio for a in ally_infs)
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
        aname = ally.display_name
        if ally.has_anti_heal:
            ally_anti_heal_carriers.append(aname)
            if ally.prior.aoe_anti_heal:
                ally_has_aoe_anti_heal = True
        for aura in ally.team_auras:
            ally_auras.setdefault(aura, aname)

    enemy_threats = tuple(
        PlayerThreat(
            champion_id=e.player.champion_id,
            champion_name=e.display_name,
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
        if threat_pattern == "single_carry" and carry_names:
            threat_badges.append(f"单核:{carry_names[0]} · 优先切杀")
        elif threat_pattern == "multi_carry":
            threat_badges.append("双核/多核 · 可针对")
        else:
            threat_badges.append("核心装优先")
        if enemy_ad_share >= 0.65:
            threat_badges.append(f"敌方偏物理 {round(enemy_ad_share * 100)}%")
        elif enemy_ap_share >= 0.65:
            threat_badges.append(f"敌方偏法伤 {round(enemy_ap_share * 100)}%")
        else:
            threat_badges.append(f"敌方双修 {round(enemy_ad_share * 100)}%AD/{round(enemy_ap_share * 100)}%AP")
        if multi_heal:
            threat_badges.append("多回复")
        if multi_shield:
            threat_badges.append("多护盾")
        if multi_crit:
            threat_badges.append("双暴击")
        if multi_tank:
            threat_badges.append("多前排")
        if multi_cc and cc_pressure >= 1.5:
            threat_badges.append("多硬控")
        if multi_poke and poke_pressure >= 1.4:
            threat_badges.append("多Poke")
    elif snap.enemy_team.hidden_count > 0:
        threat_badges.append("敌方阵容未公开（选人阶段）")

    context = MatchupContext(
        stage=stage,
        threat_pattern=threat_pattern,
        threat_pattern_label=threat_pattern_label,
        strategy_advice=strategy_advice,
        carry_threats=carry_names[:3],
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
    route_reason = f"按 {champ_name} 高胜率核心路线（{STYLE_LABELS.get(active_style, active_style)}）推进"

    if preferred_style and preferred_style in STYLE_LABELS:
        active_style = preferred_style
        route_reason = f"已按手动选择路线：{STYLE_LABELS[active_style]}"
    elif style_locked:
        route_reason = (
            f"当前已成型 {STYLE_LABELS.get(active_style, active_style)}，"
            + (
                "敌方双核/多核压力大，可结合局势补针对装"
                if allow_defense_counters
                else "优先补齐核心装提升秒杀与持续输出能力"
            )
        )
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
        elif enemy_infs and multi_tank and "ad_onhit" in allowed and active_style != "ad_onhit":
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
            score += 15.0
        if bid == "3047":
            if enemy_infs and (
                (multi_ad or multi_crit or multi_as)
                or (active_style == "tank" and enemy_ad_share >= 0.60)
            ):
                bonus = 24.0 if active_style in ("tank", "ad_bruiser") else 14.0
                if multi_crit:
                    bonus += 10.0
                score += bonus
                reasons.append(
                    f"敌方物理占比 {round(enemy_ad_share * 100)}%"
                    + ("且多暴击/普攻核" if multi_crit or multi_as else "")
                )
                targets.extend(_format_targets(crit_targets or as_targets))
            elif active_style == "tank":
                score += 6.0
                reasons.append("前排承伤常规护甲鞋")
        elif bid == "3111":
            if enemy_infs and (
                (multi_cc and cc_pressure >= 1.3)
                or multi_ap
                or (active_style == "tank" and enemy_ap_share >= 0.62)
            ):
                bonus = 24.0 if active_style in ("tank", "ad_bruiser") else 16.0
                if multi_cc and cc_pressure >= 1.6:
                    bonus += 10.0
                score += bonus
                parts = []
                if multi_cc and cc_pressure >= 1.3:
                    parts.append("多硬控需韧性")
                if multi_ap or enemy_ap_share >= 0.62:
                    parts.append(f"法伤占比 {round(enemy_ap_share * 100)}%")
                reasons.append("敌方" + "且".join(parts))
                targets.extend(_format_targets(cc_targets))
            elif active_style in ("tank", "ad_bruiser"):
                score += 4.0
        elif bid == "3020":
            if active_style in AP_STYLES:
                score += 22.0
                reasons.append("法师核心爆发穿抗鞋")
        elif bid == "3006":
            if active_style in ("ad_crit", "ad_onhit"):
                score += 22.0
                reasons.append("攻速手感与核心输出节奏")
        elif bid == "3158":
            if active_style in ("enchanter", "ad_lethality", "ap_burst", "ap_dps"):
                score += 18.0
                reasons.append("技能急速与召唤师技能冷却性价比高")
            if "ability_haste" in augment_tags:
                score += 8.0
                reasons.append("联动急速海克斯")
        elif bid == "3009":
            if enemy_infs and multi_poke:
                score += 12.0
                reasons.append("移速与减速抗性利于躲避多 Poke")
        elif bid == "3008" and enemy_infs and multi_poke and active_style in AD_STYLES:
            score += 13.0
            reasons.append("大乱斗全能吸血对抗多消耗")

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
    # Strictly gated: only recommend quick counter components when facing dual/multi
    # counter threats (or an extreme hyper-fed solo drain tank that cannot be bursted).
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

        # 1) 800G Anti-heal component: requires >=2 healers (or extreme solo drain-tank)
        if not self_has_anti_heal and (multi_heal or extreme_solo_healer is not None):
            comp_id = (
                "3916"
                if active_style in ("ap_burst", "ap_dps", "enchanter")
                else ("3076" if active_style == "tank" else "3123")
            )
            if _can_recommend_component(comp_id) and not (ally_has_aoe_anti_heal and heal_pressure < 1.85):
                name, price, types = _item_display(comp_id)
                targets = _format_targets(heal_targets)
                if multi_heal:
                    score = 74.0 + min(22.0, heal_pressure * 10.0)
                    reason = f"敌方多回复体系（{'/'.join(targets)}），先买 {price}G 小件压制治疗（不必急合大件）"
                else:
                    assert extreme_solo_healer is not None
                    score = 62.0
                    reason = f"敌方单核 {extreme_solo_healer.display_name} 吸血极强，若集火秒不掉再补 {price}G 重伤小件"
                if ally_anti_heal_carriers:
                    score -= 14.0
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

        # Remaining defensive quick components ONLY trigger in multi_carry matches.
        if allow_defense_counters:
            # 2) 1300G QSS for AD carries vs >=2 heavy CC/pick threats
            if multi_cc and (cc_pressure >= 1.7 or (len(pick_cc_targets) >= 2 and cc_pressure >= 1.35)) and _can_recommend_component("3140"):
                name, price, types = _item_display("3140")
                targets = _format_targets(pick_cc_targets or cc_targets)
                score = 68.0 + min(20.0, cc_pressure * 9.0)
                quick_components.append(
                    RecommendedItem(
                        id="3140",
                        name=name,
                        price=price,
                        role="小件",
                        score=round(_clamp(score, 0.0, 99.0), 1),
                        priority="high" if score >= 80 else "medium",
                        affordable=bool(snap.in_game and effective_gold >= price),
                        reasons=(f"敌方多硬控（{'/'.join(targets)}），核心成型后可留水银解控",),
                        counter_targets=targets,
                        upgrade_to=("水银弯刀",),
                        types=types,
                    )
                )

            # 3) 1000G Warden's Mail for tanks/bruisers vs >=2 crit or >=2 AS/AD carries
            if (multi_crit or (multi_ad and multi_as)) and _can_recommend_component("3082"):
                name, price, types = _item_display("3082")
                targets = _format_targets(crit_targets or as_targets)
                score = 72.0 + min(20.0, (crit_pressure + 0.5 * as_pressure) * 9.0)
                quick_components.append(
                    RecommendedItem(
                        id="3082",
                        name=name,
                        price=price,
                        role="小件",
                        score=round(_clamp(score, 0.0, 99.0), 1),
                        priority="high" if score >= 78 else "medium",
                        affordable=bool(snap.in_game and effective_gold >= price),
                        reasons=(f"敌方双/多暴击普攻核（{'/'.join(targets)}），1000G 减伤性价比极高",),
                        counter_targets=targets,
                        upgrade_to=("兰顿之兆", "冰霜之心"),
                        types=types,
                    )
                )

            # 4) MR component for tanks/bruisers vs >=2 AP carries
            if multi_ap:
                mr_comp = "3211" if multi_poke else "1057"
                if _can_recommend_component(mr_comp):
                    name, price, types = _item_display(mr_comp)
                    score = 70.0 + (enemy_ap_share - 0.5) * 40.0
                    reason = (
                        f"敌方多 AP 消耗（法伤占比 {round(enemy_ap_share * 100)}%），幽魂斗篷续航显著"
                        if mr_comp == "3211"
                        else f"敌方多 AP 核（法伤占比 {round(enemy_ap_share * 100)}%），先补负极斗篷稳住魔抗"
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

            # 5) Hexdrinker 1300G for AD vs >=2 AP burst threats
            if multi_ap and multi_ap_burst and _can_recommend_component("3155"):
                name, price, types = _item_display("3155")
                targets = _format_targets(ap_burst_targets)
                score = 70.0 + min(18.0, ap_burst_pressure * 10.0)
                quick_components.append(
                    RecommendedItem(
                        id="3155",
                        name=name,
                        price=price,
                        role="小件",
                        score=round(_clamp(score, 0.0, 97.0), 1),
                        priority="high" if score >= 78 else "medium",
                        affordable=bool(snap.in_game and effective_gold >= price),
                        reasons=(f"敌方多 AP 爆发（{'/'.join(targets)}），先补饮魔刀防双核秒杀",),
                        counter_targets=targets,
                        upgrade_to=("玛莫提乌斯之噬",),
                        types=types,
                    )
                )

            # 6) Seeker's Armguard 1600G for AP vs >=2 AD burst threats
            if multi_ad and multi_ad_burst and _can_recommend_component("2420"):
                name, price, types = _item_display("2420")
                targets = _format_targets(ad_burst_targets)
                score = 69.0 + min(18.0, ad_burst_pressure * 9.0)
                quick_components.append(
                    RecommendedItem(
                        id="2420",
                        name=name,
                        price=price,
                        role="小件",
                        score=round(_clamp(score, 0.0, 96.0), 1),
                        priority="medium",
                        affordable=bool(snap.in_game and effective_gold >= price),
                        reasons=(f"敌方多物理爆发（{'/'.join(targets)}），护臂提供关键保命凝滞",),
                        counter_targets=targets,
                        upgrade_to=("中娅沙漏",),
                        types=types,
                    )
                )

        quick_components.sort(key=lambda item: (item.score, item.affordable), reverse=True)
        quick_components = quick_components[:2]

    # --------------------------------------- Stage 4C: Complete item ranking
    # Core-First baseline: hero's statistical core builds sit at 72-84 points so
    # counter items ONLY overtake core items when facing dual/multi threats.
    core_base_score: dict[str, float] = {}
    core_order_note: dict[str, str] = {}
    if self_inf.build:
        for b_idx, core in enumerate(self_inf.build.core_builds[:3]):
            aligned_count = 0
            for item in core.items:
                rule = infer_item_rule(item.id, item)
                if active_style in rule.fit_styles:
                    aligned_count += 1
            alignment = aligned_count / max(1, len(core.items))
            if alignment < 0.34:
                continue
            wr_bonus = (core.win_rate - 0.5) * 30.0
            for pos, item in enumerate(core.items):
                if not is_shop_purchasable(item.id, item) or is_boot_item(item.id, item):
                    continue
                base = 76.0 - b_idx * 4.0 - pos * 2.5 + wr_bonus + alignment * 4.0
                if base > core_base_score.get(item.id, 0.0):
                    core_base_score[item.id] = base
                    core_order_note[item.id] = (
                        f"高胜率核心装（{core.win_rate * 100:.1f}% 胜率）"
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
    late_core_ready = self_inf.complete_count >= 2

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
        # Non-core items start well below core baseline so they never crowd out core builds in normal/single-carry games.
        score = core_base_score.get(iid, 38.0 if rule.role == "核心" else 34.0)
        reasons: list[str] = []
        targets: list[str] = []
        role = "核心" if in_core else rule.role

        if in_core and core_order_note.get(iid):
            reasons.append(core_order_note[iid])

        # In single_carry matches, reinforce core kill/burst items instead of defensive detours.
        if threat_pattern == "single_carry" and in_core and active_style != "tank":
            score += 4.0
            if carry_names and not any("单核" in r for r in reasons):
                reasons.append(f"敌方单核 {carry_names[0]}，优先核心装提速秒杀/切后排")

        # ---- Enemy counter scoring (strictly gated by multi-threat axes) ----
        if enemy_infs:
            # Anti-heal complete items: only jump ahead when >=2 healers and not covered by ally AoE
            if "anti_heal" in rtags:
                if multi_heal and not self_has_anti_heal:
                    ah_bonus = 36.0 + min(16.0, heal_pressure * 8.0)
                    if ally_has_aoe_anti_heal and heal_pressure < 1.85:
                        ah_bonus -= 28.0
                        reasons.append(f"队友{ally_anti_heal_carriers[0]}已覆盖重伤，优先核心装")
                    elif ally_anti_heal_carriers:
                        ah_bonus -= 14.0
                        reasons.append(f"敌方多回复（队友{ally_anti_heal_carriers[0]}已出重伤，按需补齐）")
                    else:
                        t = _format_targets(heal_targets)
                        targets.extend(t)
                        reasons.append(f"敌方多回复体系（{'/'.join(t)}）且己方无重伤，建议针对")
                        role = "针对"
                    score += ah_bonus
                elif self_has_anti_heal:
                    if any(
                        comp_id in owned_ids and iid in ITEM_RULES[comp_id].upgrades_to
                        for comp_id in ("3123", "3916", "3076")
                    ):
                        score += 10.0
                        reasons.append("可由包内重伤小件平滑升级")
                    else:
                        score -= 16.0
                else:
                    score -= 10.0

            # Anti-shield (Serpent's Fang): only when >=2 shielders
            if "anti_shield" in rtags:
                if multi_shield:
                    t = _format_targets(shield_targets)
                    targets.extend(t)
                    score += 38.0 + min(16.0, shield_pressure * 9.0)
                    reasons.append(f"敌方多护盾体系（{'/'.join(t)}），巨蛇之牙收益极高")
                    role = "针对"
                else:
                    score -= 12.0

            # Percentage Armor Penetration:
            # Early jump (<2 core items) only when >=2 enemies actually stack Armor
            # (or multi_carry + >=2 tanks); otherwise prioritize finishing 2 core items first.
            if "armor_pen_pct" in rtags and active_family == "ad":
                pen_need = tank_pressure + armor_stackers * 0.65 + (0.65 if ally_ad_share >= 0.72 else 0.0)
                early_pen_trigger = armor_stackers >= 2 or (allow_defense_counters and multi_tank and armor_stackers >= 1)
                if early_pen_trigger or (late_core_ready and pen_need >= 0.95):
                    t = _format_targets(tank_targets)
                    targets.extend(t)
                    boost = 34.0 if early_pen_trigger else 22.0
                    score += boost + min(14.0, pen_need * 5.0)
                    detail = f"敌方多前排/护甲成型（{'/'.join(t)}）" if t else "敌方护甲偏高"
                    if ally_ad_share >= 0.72:
                        detail += "且己方物理占比高"
                    reasons.append(detail + "，补百分比破甲")
                    if not in_core:
                        role = "针对"

            # Percentage Magic Penetration:
            # Early jump (<2 core items) only when >=2 enemies actually stack MR
            # (or multi_carry + >=2 tanks with MR); don't derail 2nd core vs armor tanks or single carry.
            if "magic_pen_pct" in rtags and active_family == "ap":
                mpen_need = tank_pressure + mr_stackers * 0.75 + (0.75 if ally_ap_share >= 0.72 else 0.0)
                early_mpen_trigger = mr_stackers >= 2 or (allow_defense_counters and multi_tank and mr_stackers >= 1)
                if early_mpen_trigger or (late_core_ready and mpen_need >= 0.95):
                    t = _format_targets(tank_targets)
                    targets.extend(t)
                    boost = 34.0 if early_mpen_trigger else 22.0
                    score += boost + min(14.0, mpen_need * 5.0)
                    detail = f"敌方多前排/魔抗成型（{'/'.join(t)}）" if (t or mr_stackers) else "敌方魔抗偏高"
                    if ally_ap_share >= 0.72:
                        detail += "且己方 AP 占比高"
                    reasons.append(detail + "，补百分比法穿")
                    if not in_core:
                        role = "针对"

            # Anti-HP / %HP shred: early jump only in multi_carry vs >=2 tanks, or after 2 core items
            if "anti_hp" in rtags and ((allow_defense_counters and multi_tank) or (late_core_ready and tank_pressure >= 1.1)):
                t = _format_targets(tank_targets)
                targets.extend(t)
                score += (26.0 if (allow_defense_counters and multi_tank) else 14.0) + min(12.0, tank_pressure * 5.0)
                reasons.append(f"针对敌方多前排（{'/'.join(t) or '高血量阵容'}），百分比伤害突出")
                if not in_core:
                    role = "针对"

            # Anti-Crit (Randuin's Omen): ONLY jumps ahead when >=2 crit threats!
            if "anti_crit" in rtags:
                if allow_defense_counters and multi_crit:
                    t = _format_targets(crit_targets)
                    targets.extend(t)
                    score += 42.0 + min(16.0, crit_pressure * 8.0)
                    reasons.append(f"敌方多暴击核（{'/'.join(t)}），单靠先杀难以处理，兰顿直降暴伤")
                    role = "针对"
                else:
                    score -= 10.0

            # Anti-Attack Speed (Frozen Heart / Thornmail): ONLY jumps ahead when >=2 AS threats
            if "anti_as" in rtags and allow_defense_counters and multi_as:
                t = _format_targets(as_targets)
                targets.extend(t)
                score += 24.0 + min(12.0, as_pressure * 6.0)
                reasons.append(f"压制敌方多攻速核（{'/'.join(t)}）持续输出")
                role = "针对"

            # Armor defense: full jump in multi_carry AD; mild tie-breaker for tanks otherwise
            if "armor_def" in rtags:
                if allow_defense_counters and multi_ad:
                    score += 22.0 + (enemy_ad_share - 0.60) * 32.0
                    if not any("物理" in r or "暴击" in r for r in reasons):
                        reasons.append(f"敌方多物理核（物理占比 {round(enemy_ad_share * 100)}%），护甲收益高")
                elif active_style == "tank" and enemy_ad_share >= 0.65:
                    score += 8.0
                elif enemy_ad_share <= 0.28 and "mr_def" not in rtags:
                    score -= 18.0

            # Magic resist defense: full jump in multi_carry AP; mild tie-breaker for tanks otherwise
            if "mr_def" in rtags:
                if allow_defense_counters and multi_ap:
                    score += 24.0 + (enemy_ap_share - 0.60) * 34.0
                    if not any("法伤" in r or "魔抗" in r or "爆发" in r for r in reasons):
                        reasons.append(f"敌方多 AP 核（法伤占比 {round(enemy_ap_share * 100)}%），魔抗收益高")
                elif active_style == "tank" and enemy_ap_share >= 0.65:
                    score += 8.0
                elif enemy_ap_share <= 0.28 and "armor_def" not in rtags:
                    score -= 18.0

            # Burst mitigation / Stasis / Spellshield / QSS / Anti-poke:
            # only overtake core builds when facing dual/multi threats (or late-game 4th+ item)
            if "stasis" in rtags and ((allow_defense_counters and (multi_ad_burst or multi_burst)) or (late_core_ready and ad_burst_pressure >= 1.0)):
                t = _format_targets(ad_burst_targets or ap_burst_targets)
                targets.extend(t)
                score += (26.0 if allow_defense_counters else 14.0) + min(12.0, burst_pressure * 5.0)
                reasons.append(f"规避敌方多爆发（{'/'.join(t) or '高爆发阵容'}）进场秒杀")
                role = "保命"

            if "burst_mitigation" in rtags and "stasis" not in rtags:
                relevant_multi = (
                    multi_ap_burst
                    if ("mr_def" in rtags and "armor_def" not in rtags)
                    else (multi_ad_burst if ("armor_def" in rtags and "mr_def" not in rtags) else multi_burst)
                )
                if allow_defense_counters and relevant_multi:
                    t = _format_targets(
                        ap_burst_targets
                        if ("mr_def" in rtags and "armor_def" not in rtags)
                        else (ad_burst_targets if "armor_def" in rtags else (ad_burst_targets + ap_burst_targets))
                    )
                    targets.extend(t)
                    score += 22.0 + min(12.0, burst_pressure * 5.0)
                    if not any("爆发" in r or "秒杀" in r for r in reasons):
                        reasons.append(f"应对敌方双/多爆发核（{'/'.join(t) or '高爆发'}），防止进场融化")
                    if not in_core:
                        role = "保命"

            if "spellshield" in rtags and allow_defense_counters and (multi_cc or multi_poke):
                t = _format_targets(cc_targets or poke_targets)
                targets.extend(t)
                score += 22.0 + min(10.0, max(cc_pressure, poke_pressure) * 5.0)
                reasons.append(f"法术护盾抵挡敌方多先手控/消耗（{'/'.join(t)}）")
                role = "保命"

            if "qss" in rtags and allow_defense_counters and multi_cc and (cc_pressure >= 1.6 or len(pick_cc_targets) >= 2):
                t = _format_targets(pick_cc_targets or cc_targets)
                targets.extend(t)
                score += 24.0 + min(12.0, cc_pressure * 5.0)
                reasons.append(f"主动解控应对敌方多硬控点杀（{'/'.join(t)}）")
                role = "保命"

            if "tenacity" in rtags and allow_defense_counters and multi_cc and cc_pressure >= 1.4:
                score += 12.0
                if not any("控" in r or "韧性" in r for r in reasons):
                    reasons.append("敌方多段控制链，韧性收益明显")

            if "anti_poke_sustain" in rtags and allow_defense_counters and multi_poke:
                t = _format_targets(poke_targets)
                targets.extend(t)
                score += 22.0 + min(12.0, poke_pressure * 6.0)
                reasons.append(f"对抗敌方多远程消耗（{'/'.join(t)}），维持团战血线")
                if not in_core:
                    role = "针对"

        # ---- Ally synergy & redundancy ----
        if "ap_team_amp" in rtags and ally_ap_share >= 0.60 and enemy_ap_share >= 0.40 and (allow_defense_counters or active_style == "tank"):
            score += 14.0
            reasons.append(f"己方 AP 占比 {round(ally_ap_share * 100)}%，深渊增伤放大全队输出")

        if (
            other_ally_frontlines == 0
            and len(ally_infs) >= 2
            and active_style in ("ad_bruiser", "ap_dps")
            and (rtags & {"burst_mitigation", "armor_def", "mr_def", "hp_stack", "anti_poke_sustain"})
        ):
            score += 8.0
            if not any("前排" in r or "容错" in r for r in reasons):
                reasons.append("己方缺前排，半肉属性提升团战站场能力")

        if rule.team_aura and rule.team_aura in ally_auras:
            score -= 30.0
            reasons.append(f"队友{ally_auras[rule.team_aura]}已出{_TEAM_AURA_LABELS.get(rule.team_aura, '同类光环')}，避免重复")

        # ---- Mayhem Augment synergy ----
        if "crit_spell" in augment_tags and ("crit_core" in rtags or "style_ad_crit" in rtags):
            score += 11.0
            reasons.append("联动暴击海克斯放大收益")
        if "hp_stack" in augment_tags and "hp_stack" in rtags:
            score += 16.0
            reasons.append("联动生命值成长海克斯")
        if "on_hit" in augment_tags and ("style_ad_onhit" in rtags or iid in ("3153", "3124", "6672", "3091", "3115")):
            score += 14.0
            reasons.append("联动攻速/特效海克斯")
        if "burn_dot" in augment_tags and "burn_dot" in rtags:
            score += 14.0
            reasons.append("联动灼烧/献祭海克斯")
        if "heal_shield" in augment_tags and "heal_shield_amp" in rtags:
            score += 14.0
            reasons.append("联动治疗/护盾海克斯")
        if "ability_haste" in augment_tags and "ability_haste" in rtags:
            score += 9.0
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
    if threat_pattern == "single_carry" and active_carries:
        solo = active_carries[0]
        alerts.append(
            BuildAlert(
                level="tip",
                title=f"单核局优先切杀：{solo.display_name}",
                detail=f"{solo.display_name}（{solo.player.kda_label} · {solo.player.item_gold:,}G）为敌方唯一成型核心，优先集火先杀，不建议提前出纯防御针对装，优先核心装。",
            )
        )
    elif threat_pattern == "multi_carry" and len(active_carries) >= 2:
        top_text = "、".join(f"{e.display_name}({e.player.kda_label})" for e in active_carries[:2])
        alerts.append(
            BuildAlert(
                level="warn",
                title="敌方双核/多核压制",
                detail=f"{top_text} 均已成型，单靠先杀难以解决团战，建议按需插队补针对装。",
            )
        )

    for enemy in enemy_infs:
        if enemy.off_meta and enemy.off_meta_note:
            alerts.append(BuildAlert(level="warn", title="注意敌方非常规路线", detail=enemy.off_meta_note))

    if enemy_infs and multi_heal and ally_anti_heal_carriers and not self_has_anti_heal:
        carriers = "、".join(ally_anti_heal_carriers[:2])
        alerts.append(
            BuildAlert(
                level="tip",
                title="队友已覆盖重伤",
                detail=f"队友 {carriers} 已出重伤，你可优先核心输出装。",
            )
        )
    elif enemy_infs and multi_heal and not ally_anti_heal_carriers and not self_has_anti_heal:
        t = "、".join(_format_targets(heal_targets))
        alerts.append(
            BuildAlert(
                level="warn",
                title="敌方多回复且全队暂无重伤",
                detail=f"敌方 {t or '回复偏高'} 且己方无人出重伤，建议补 800G 重伤小件。",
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
                        + ("对面已开始堆魔抗，核心成型后注意补法穿。" if mr_stackers else "敌方大概率堆魔抗，注意双修调整或后期补法穿。")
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
                        + ("对面已开始堆护甲，核心成型后注意补破甲。" if armor_stackers else "敌方大概率堆护甲，注意后期规划破甲。")
                    ),
                )
            )

    if ally_auras:
        aura_text = "、".join(
            f"{who}({_TEAM_AURA_LABELS.get(aura, aura)})"
            for aura, who in list(ally_auras.items())[:2]
        )
        alerts.append(
            BuildAlert(
                level="info",
                title="团队光环避免重复",
                detail=f"队友已出光环装：{aura_text}，同名唯一光环不可叠加。",
            )
        )

    note = (
        "选人阶段敌方未公开，当前基于自己与己方阵容给核心路线参考；进入对局后将随敌方实装动态更新。"
        if stage == "champ_select" and not enemy_infs
        else (
            "对局推荐仅基于客户端已公开的双方阵容与装备状态：默认优先核心装，单核优先先杀/切后排，双核压制时推荐针对装。"
            if stage == "in_game"
            else "当前未在对局或选人中，以下展示该英雄核心出装建议。"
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
