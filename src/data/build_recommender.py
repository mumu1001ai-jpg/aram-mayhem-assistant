"""Four-stage context-aware ARAM: Mayhem build recommendation engine.

Pure, stateless domain logic (no HTTP, LCU, filesystem or Qt dependencies).
Core tactical philosophy:
  1. Holistic Role x Style inference: determine dynamic combat role (法师 / 射手 /
     刺客 / 战士 / 坦克 / 软辅) and build style jointly from champion kit, early
     800G+ components/complete items, live stats, augments, and ally frontline.
  2. Role-differentiated priorities:
     - Mage / Marksman / Assassin: output & dive/kill threshold first, plus one
       targeted survival item (Zhonya/Banshee, Shieldbow/BT/Maw, Edge of Night/DD).
     - Fighter / AP Bruiser: vamp/sustained DPS when team has frontline, or
       semi-tank mitigation + Spirit Visage sustain when solo frontline; NO QSS.
     - Tank: targeted damage mitigation + ARAM sustain (Unending Despair,
       Warmog's with HP-threshold pacing, Spirit Visage, Fimbulwinter); NO QSS.
  3. Accurate CC taxonomy: separate Airborne/Knockup (immune to QSS & Tenacity),
     Tenacity-reducible hard CC, and true Suppression (Malzahar/Warwick/Skarner;
     never Mordekaiser); respect Summoner Cleanse (净化).
  4. Last-Death damage recap integration: combine adaptive left-screen OCR shares
     with 2999 ChampionKill killer/assister attribution to highlight dominant
     fatal damage and recommend concrete counter items.
"""

from __future__ import annotations

from dataclasses import dataclass

from .item_catalog import (
    AD_STYLES,
    AP_STYLES,
    BOOT_ITEM_IDS,
    ITEM_RULES,
    ROLE_LABELS,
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
    DeathDamageProfile,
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

# Only true QSS-cleansable suppressions (Mordekaiser R is NOT cleansable by QSS).
_SUPPRESSION_ALIASES = frozenset({"malzahar", "warwick", "skarner"})

# Non-knockup hard pick CCs (Stun / Root / Charm / Fear / Taunt / Sleep) that
# CAN be cleansed by QSS or Summoner Cleanse and shortened by Tenacity.
_CLEANSABLE_PICK_CC_ALIASES = frozenset(
    {
        "lissandra",
        "leona",
        "amumu",
        "morgana",
        "sejuani",
        "twistedfate",
        "veigar",
        "ashe",
        "zoe",
        "lux",
        "annie",
        "syndra",
        "neeko",
        "ahri",
        "fiddlesticks",
        "rammus",
        "shen",
        "pantheon",
        "elise",
        "ryze",
        "renata",
        "seraphine",
        "sona",
        "taric",
        "tahmkench",
        "kennen",
    }
)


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


def _has_cleanse_spell(spells: tuple[str, ...]) -> bool:
    for spell in spells:
        low = str(spell or "").strip().casefold()
        if "净化" in low or "cleanse" in low or "summonerboost" in low:
            return True
    return False


def _has_ignite_spell(spells: tuple[str, ...]) -> bool:
    for spell in spells:
        low = str(spell or "").strip().casefold()
        if "点燃" in low or "引燃" in low or "ignite" in low or "summonerdot" in low:
            return True
    return False


@dataclass
class _InferredPlayer:
    player: PlayerSnapshot
    champion: Champion | None
    build: ChampionBuild | None
    prior: ChampionProfile
    detected_style: str
    ad_ratio: float
    ap_ratio: float
    true_dmg_score: float
    tankiness: float
    heal_score: float
    shield_score: float
    crit_score: float
    as_score: float
    cc_score: float
    knockup_ratio: float
    tenacity_cc_score: float
    knockup_cc_score: float
    has_suppression: bool
    burst_score: float
    poke_score: float
    frontline: bool
    has_anti_heal: bool
    has_vamp_item: bool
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
    leth_gold = 0.0
    nonboot_gold = 0
    complete_count = 0
    armor_item_gold = 0
    mr_item_gold = 0
    crit_gold = 0.0
    as_gold = 0.0
    heal_item_bonus = 0.0
    shield_item_bonus = 0.0
    true_item_bonus = 0.0
    has_anti_heal = False
    has_vamp_item = False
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
        if "lifesteal_vamp" in rtags or "LifeSteal" in itypes or "SpellVamp" in itypes:
            has_vamp_item = True
        if snap_item.id == "4633":
            true_item_bonus += 0.15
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
            if "burn_dot" in rtags or ("Health" in itypes and "Armor" not in itypes and "SpellBlock" not in itypes):
                style_votes["ap_dps"] += weight * vote_scale
                style_votes["ap_burst"] += weight * 0.55 * vote_scale
            else:
                style_votes["ap_burst"] += weight * vote_scale
                style_votes["ap_dps"] += weight * 0.4 * vote_scale
        if "style_ad_crit" in rtags or "CriticalStrike" in itypes:
            ad_gold += price * vote_scale
            if not boot and not signature_ad_item:
                signature_ad_item = ref.name or snap_item.name
            style_votes["ad_crit"] += weight * vote_scale
        if "style_ad_onhit" in rtags or ("AttackSpeed" in itypes and "CriticalStrike" not in itypes and not boot):
            ad_gold += price * 0.85 * vote_scale
            if not boot and not signature_ad_item:
                signature_ad_item = ref.name or snap_item.name
            style_votes["ad_onhit"] += weight * vote_scale
        if "style_ad_lethality" in rtags or ("ArmorPenetration" in itypes and "Health" not in itypes and "CriticalStrike" not in itypes):
            ad_gold += price * vote_scale
            leth_gold += price * vote_scale
            if not boot and not signature_ad_item:
                signature_ad_item = ref.name or snap_item.name
            style_votes["ad_lethality"] += weight * vote_scale
        if "style_ad_bruiser" in rtags:
            ad_gold += price * 0.85 * vote_scale
            tank_gold += price * 0.35 * vote_scale
            if not boot and not signature_ad_item:
                signature_ad_item = ref.name or snap_item.name
            style_votes["ad_bruiser"] += weight * vote_scale
        if "style_tank" in rtags or (not boot and "Health" in itypes and ("Armor" in itypes or "SpellBlock" in itypes) and "Damage" not in itypes and "SpellDamage" not in itypes):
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
            and "CriticalStrike" not in itypes
            and "ArmorPenetration" not in itypes
        ):
            ad_gold += price * 0.75 * vote_scale
            style_votes["ad_bruiser"] += weight * 0.45 * vote_scale

    if active_stats is not None:
        if active_stats.ability_power >= 75 and active_stats.attack_damage < 135:
            style_votes["ap_burst"] += 1.35
            style_votes["ap_dps"] += 0.95
            ap_gold = max(ap_gold, active_stats.ability_power * 18.0)
        if active_stats.crit_chance >= 0.20:
            style_votes["ad_crit"] += 1.7
            ad_gold = max(ad_gold, 1800.0)
        if active_stats.armor_pen_flat >= 10:
            style_votes["ad_lethality"] += 1.5
            ad_gold = max(ad_gold, 1800.0)
            leth_gold = max(leth_gold, 1400.0)
        if active_stats.max_health >= 3200 and (active_stats.armor >= 120 or active_stats.magic_resist >= 100):
            style_votes["tank"] += 1.4
            tank_gold = max(tank_gold, 2400.0)
        if active_stats.life_steal >= 0.08 or active_stats.omnivamp >= 0.08:
            has_vamp_item = True

    top_obs_style = max(style_votes, key=lambda key: style_votes[key])
    top_obs_score = style_votes[top_obs_style]
    detected_style = prior.default_style

    # Fast holistic switch: react from 850G+ unambiguous starting components (e.g. Lost Chapter 1200G, Dirk 1000G)
    if (
        top_obs_score >= 0.85
        and (nonboot_gold >= 850 or active_stats is not None)
        and (top_obs_style in prior.allowed_styles or top_obs_score >= 1.8 or (nonboot_gold >= 1000 and style_votes[prior.default_style] < 0.25))
    ):
        detected_style = top_obs_style

    off_meta = False
    off_meta_note = ""
    champ_name = player.champion_name or (champion.name if champion else f"英雄 {player.champion_id}")
    prior_family = STYLE_DAMAGE_FAMILY.get(prior.default_style, "ap")

    if nonboot_gold >= 1000:
        if prior.default_style == "tank" and ap_gold >= 1100 and tank_gold < 800:
            detected_style = "ap_burst" if style_votes["ap_burst"] >= style_votes["ap_dps"] else "ap_dps"
            off_meta = True
            item_hint = f"（{signature_ap_item}）" if signature_ap_item else ""
            off_meta_note = f"敌方{champ_name}实装为 AP 爆发{item_hint}，按法师防范，勿误判为纯坦"
        elif prior.default_style == "tank" and leth_gold >= 1000 and tank_gold < 800:
            detected_style = "ad_lethality"
            off_meta = True
            item_hint = f"（{signature_ad_item}）" if signature_ad_item else ""
            off_meta_note = f"敌方{champ_name}实装为穿甲爆发{item_hint}，注意防范突进秒杀"
        elif prior_family == "ad" and ap_gold >= 1100 and ad_gold < 700:
            detected_style = "ap_burst" if style_votes["ap_burst"] >= style_votes["ap_dps"] else "ap_dps"
            off_meta = True
            item_hint = f"（{signature_ap_item}）" if signature_ap_item else ""
            off_meta_note = f"敌方{champ_name}实装为 AP 路线{item_hint}，法伤威胁上升"
        elif prior_family in ("ap", "support") and ad_gold >= 1100 and ap_gold < 700:
            if style_votes["ad_onhit"] >= max(style_votes["ad_crit"], style_votes["ad_lethality"]):
                detected_style = "ad_onhit"
            elif style_votes["ad_crit"] >= style_votes["ad_lethality"]:
                detected_style = "ad_crit"
            else:
                detected_style = "ad_lethality"
            off_meta = True
            item_hint = f"（{signature_ad_item}）" if signature_ad_item else ""
            off_meta_note = f"敌方{champ_name}实装为 AD 路线{item_hint}，物理威胁上升"
        elif prior_family in ("ad", "ap") and tank_gold >= 2000 and max(ad_gold, ap_gold) < 1000:
            detected_style = "tank"
            off_meta = True
            item_hint = f"（{signature_tank_item}）" if signature_tank_item else ""
            off_meta_note = f"敌方{champ_name}走肉装坦克{item_hint}，注意百分比穿透"
        else:
            obs_family = STYLE_DAMAGE_FAMILY.get(detected_style, prior_family)
            if obs_family != prior_family and nonboot_gold >= 2200:
                off_meta = True
                off_meta_note = f"敌方{champ_name}当前实装偏向 {STYLE_LABELS.get(detected_style, detected_style)}"

    blend = min(0.92, nonboot_gold / 2600.0) if nonboot_gold > 0 else 0.0
    obs_dmg_total = ad_gold + ap_gold
    if obs_dmg_total >= 700:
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

    obs_tankiness = min(1.0, (tank_gold + 0.5 * (armor_item_gold + mr_item_gold)) / 4000.0)
    if detected_style in ("ap_burst", "ad_lethality") and prior.default_style == "tank" and off_meta:
        tankiness = min(0.25, obs_tankiness)
        frontline = False
    else:
        tankiness = prior.tankiness * (1.0 - 0.65 * blend) + obs_tankiness * (0.65 * blend)
        if tank_gold >= 2400:
            tankiness = max(tankiness, 0.72)
        frontline = prior.frontline if not off_meta else (detected_style in ("tank", "ad_bruiser"))
        if tankiness >= 0.68:
            frontline = True

    heal_score = min(1.0, prior.heal_score + heal_item_bonus)
    shield_score = min(1.0, prior.shield_score + shield_item_bonus)
    true_dmg_score = min(1.0, prior.true_dmg_score + true_item_bonus + (0.12 if _has_ignite_spell(player.summoner_spells) else 0.0))
    crit_score = min(1.0, prior.crit_score * (1.0 - 0.4 * blend) + min(1.0, crit_gold / 4500.0) * (0.4 * blend + 0.55))
    if detected_style == "ad_crit" and crit_gold >= 2600:
        crit_score = max(crit_score, 0.85)
    elif detected_style in ("ap_burst", "ap_dps", "tank") and crit_gold == 0 and nonboot_gold >= 1800:
        crit_score = min(crit_score, 0.1)

    as_score = min(1.0, prior.as_score * (1.0 - 0.35 * blend) + min(1.0, as_gold / 4200.0) * (0.35 * blend + 0.45))
    burst_score = prior.burst_score
    if detected_style in ("ap_burst", "ad_lethality") and off_meta:
        burst_score = max(burst_score, 0.88)
    poke_score = prior.poke_score
    cc_score = prior.cc_score
    knockup_ratio = prior.knockup_ratio
    tenacity_cc_score = cc_score * (1.0 - 0.85 * knockup_ratio)
    knockup_cc_score = cc_score * knockup_ratio
    has_suppression = prior.has_suppression

    tags: list[str] = []
    if tankiness >= 0.65:
        tags.append("前排坦度")
    if heal_score >= 0.65:
        tags.append("高回复")
    if shield_score >= 0.65:
        tags.append("高护盾")
    if crit_score >= 0.75:
        tags.append("高暴击")
    if has_suppression:
        tags.append("压制控制")
    elif knockup_cc_score >= 0.65:
        tags.append("击飞强开")
    elif cc_score >= 0.75:
        tags.append("强硬控")
    if true_dmg_score >= 0.60:
        tags.append("高真伤")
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
        true_dmg_score=round(true_dmg_score, 3),
        tankiness=round(tankiness, 3),
        heal_score=round(heal_score, 3),
        shield_score=round(shield_score, 3),
        crit_score=round(crit_score, 3),
        as_score=round(as_score, 3),
        cc_score=round(cc_score, 3),
        knockup_ratio=round(knockup_ratio, 3),
        tenacity_cc_score=round(tenacity_cc_score, 3),
        knockup_cc_score=round(knockup_cc_score, 3),
        has_suppression=has_suppression,
        burst_score=round(burst_score, 3),
        poke_score=round(poke_score, 3),
        frontline=frontline,
        has_anti_heal=has_anti_heal,
        has_vamp_item=has_vamp_item,
        has_armor_stack=armor_item_gold >= 1200,
        has_mr_stack=mr_item_gold >= 1200,
        team_auras=tuple(team_auras),
        nonboot_gold=nonboot_gold,
        complete_count=complete_count,
        off_meta=off_meta,
        off_meta_note=off_meta_note,
        tags=tuple(tags[:4]),
    )


def _resolve_dynamic_role(
    self_inf: _InferredPlayer,
    active_style: str,
    *,
    other_ally_frontlines: int,
) -> tuple[str, str, str]:
    """Determine ``(role_key, role_label, role_submode)`` holistically from hero + items + team."""

    prior = self_inf.prior
    deaths = self_inf.player.deaths
    kills = self_inf.player.kills

    if active_style == "tank":
        return "tank", "坦克 · 抗伤与续航", "tank_sustain"

    if active_style == "enchanter":
        return "enchanter", "软辅 · 护盾治疗增益", "enchanter"

    if active_style == "ad_bruiser":
        need_frontline = other_ally_frontlines == 0 or (deaths >= 4 and deaths >= kills + 2) or self_inf.tankiness >= 0.72
        if need_frontline:
            return "fighter", "战士 · 阵容前排抗伤", "fighter_frontline"
        return "fighter", "战士 · 吸血持续输出", "fighter_vamp_dps"

    if active_style == "ad_lethality":
        if prior.base_role == "marksman" and not prior.is_melee:
            return "marksman", "射手 · 穿甲远程输出", "marksman_poke"
        return "assassin", "刺客 · 穿甲切人保命", "assassin_ad"

    if active_style in ("ad_crit", "ad_onhit"):
        if prior.is_melee and prior.base_role == "fighter":
            if self_inf.tankiness >= 0.48:
                return "fighter", "战士 · 半肉吸血输出", "fighter_vamp_dps"
            return "fighter", "近战战士 · 切人吸血保命", "melee_carry"
        return "marksman", "射手 · 持续输出保命", "marksman_dps"

    if active_style == "ap_burst":
        is_dive_ap = (
            prior.base_role == "assassin"
            or (prior.is_melee and (prior.frontline or self_inf.off_meta or prior.burst_score >= 0.75))
        )
        if is_dive_ap:
            return "assassin", "刺客 · 法系突进秒人", "assassin_ap"
        return "mage", "法师 · 爆发输出保命", "mage_burst"

    if active_style == "ap_dps":
        if prior.is_melee or prior.frontline or prior.base_role in ("fighter", "tank"):
            need_frontline = other_ally_frontlines == 0 or (deaths >= 4 and deaths >= kills + 2)
            if need_frontline:
                return "fighter", "法坦战士 · 阵容前排抗伤", "fighter_frontline"
            return "fighter", "法坦战士 · 吸血持续输出", "fighter_vamp_dps"
        return "mage", "法师 · 持续消耗保命", "mage_dps"

    fallback_role = prior.base_role if prior.base_role in ROLE_LABELS else "mage"
    return fallback_role, ROLE_LABELS.get(fallback_role, "常规"), "default"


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


def _select_death_counter_items(
    dominant_type: str,
    *,
    role_key: str,
    active_style: str,
    owned_ids: set[str],
    owned_groups: set[str],
    item_display_fn,
    enemy_crit_high: bool = False,
    enemy_as_high: bool = False,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Pick top 1-2 unowned, non-conflicting counter/survival items for the last death's dominant damage."""

    candidates: list[str] = []
    if dominant_type == "magic":
        if role_key == "tank":
            candidates = ["2504", "3065", "4401", "3211", "8020"]
        elif role_key == "fighter":
            candidates = ["3156", "3065", "3155", "3091", "2504"] if active_style in AD_STYLES else ["3065", "3102", "8020", "4632"]
        elif role_key == "marksman":
            candidates = ["3156", "3155", "3091", "3111"]
        elif role_key == "assassin":
            candidates = ["3156", "3155", "3814"] if active_style in AD_STYLES else ["3102", "4632", "3157"]
        elif role_key == "enchanter":
            candidates = ["3190", "3107", "3111"]
        else:  # mage
            candidates = ["3102", "4632", "3040"]
    elif dominant_type == "physical":
        if role_key == "tank":
            if enemy_crit_high:
                candidates = ["3143", "3082", "2502", "3047", "3075"]
            elif enemy_as_high:
                candidates = ["3110", "3075", "2502", "3047"]
            else:
                candidates = ["2502", "3143", "3075", "3047", "3068"]
        elif role_key == "fighter":
            candidates = ["6333", "3053", "3143", "3047"] if active_style in AD_STYLES else ["3157", "2420", "3047"]
        elif role_key == "marksman":
            candidates = ["6673", "3047", "3072"]
        elif role_key == "assassin":
            candidates = ["6333", "3814", "3047"] if active_style in AD_STYLES else ["3157", "2420"]
        elif role_key == "enchanter":
            candidates = ["3190", "3047"]
        else:  # mage
            candidates = ["3157", "2420", "3047"]
    elif dominant_type == "true":
        if role_key == "tank":
            candidates = ["3083", "3110", "3084", "3121", "3190"] if enemy_as_high else ["3083", "3084", "3121", "3190"]
        elif role_key == "fighter":
            candidates = ["3053", "6610", "3748", "2501"] if active_style in AD_STYLES else ["4633", "3157"]
        elif role_key == "marksman":
            candidates = ["6673", "3072"]
        else:
            candidates = ["3157", "3814", "3040"]
    else:  # mixed
        if role_key == "tank":
            candidates = ["6665", "2502", "3083", "3190"]
        elif role_key == "fighter":
            candidates = ["3053", "6333", "6665", "3065"] if active_style in AD_STYLES else ["3157", "6665", "3065"]
        elif role_key == "marksman":
            candidates = ["6673", "3072", "3156"]
        elif role_key == "assassin":
            candidates = ["3814", "6333", "3156"] if active_style in AD_STYLES else ["3157", "3102"]
        else:
            candidates = ["3157", "3040", "3102"]

    picked_ids: list[str] = []
    picked_names: list[str] = []
    for iid in candidates:
        if iid in owned_ids:
            continue
        rule = ITEM_RULES.get(iid)
        if rule is None:
            continue
        if active_style not in rule.fit_styles and rule.exclusive_group != "boots":
            continue
        if rule.exclusive_group and rule.exclusive_group in owned_groups:
            continue
        if rule.is_component and any(up in owned_ids for up in rule.upgrades_to):
            continue
        nm, _pr, _tp = item_display_fn(iid)
        picked_ids.append(iid)
        picked_names.append(nm)
        if len(picked_ids) >= 2:
            break
    return tuple(picked_ids), tuple(picked_names)


def _resolve_last_death_profile(
    snap: LiveGameSnapshot,
    *,
    enemy_infs: list[_InferredPlayer],
    role_key: str,
    active_style: str,
    owned_ids: set[str],
    owned_groups: set[str],
    item_display_fn,
    enemy_crit_high: bool,
    enemy_as_high: bool,
) -> tuple[DeathDamageProfile, tuple[str, ...]]:
    """Fuse Left-Screen OCR death recap with 2999 ChampionKill attribution and generate item advice."""

    ocr_prof = snap.death_recap_ocr
    ev = snap.last_death_event
    enemy_by_id = {e.player.champion_id: e for e in enemy_infs if e.player.champion_id > 0}

    phys_s = 0.0
    magic_s = 0.0
    true_s = 0.0
    total_dmg = 0
    cc_dur = 0.0
    source = "none"
    killer_name = ""
    assisters: tuple[str, ...] = ()
    event_time = 0.0
    conf = 0.0

    if ocr_prof is not None and ocr_prof.available:
        phys_s = ocr_prof.physical_share
        magic_s = ocr_prof.magic_share
        true_s = ocr_prof.true_share
        total_dmg = ocr_prof.total_damage
        cc_dur = ocr_prof.cc_duration
        killer_name = ocr_prof.killer_champion_name
        assisters = ocr_prof.assister_champion_names
        conf = ocr_prof.confidence
        source = "ocr_left_panel"
        if ev is not None:
            event_time = ev.event_time
            if ev.killer_champion_name:
                killer_name = ev.killer_champion_name
            if ev.assister_champion_names:
                assisters = ev.assister_champion_names
            source = "hybrid"
    elif ev is not None:
        participants: list[tuple[float, _InferredPlayer]] = []
        if ev.killer_champion_id and ev.killer_champion_id in enemy_by_id:
            participants.append((1.70, enemy_by_id[ev.killer_champion_id]))
        for acid in ev.assister_champion_ids:
            if acid in enemy_by_id:
                participants.append((0.85, enemy_by_id[acid]))
        if not participants:
            return DeathDamageProfile(available=False, source="none"), ()

        p_acc = 0.0
        m_acc = 0.0
        t_acc = 0.0
        for base_w, enemy in participants:
            eff_w = base_w * max(0.75, enemy.threat_weight)
            t_ratio = _clamp(enemy.true_dmg_score * 0.42, 0.0, 0.52)
            rem = 1.0 - t_ratio
            p_acc += eff_w * rem * enemy.ad_ratio
            m_acc += eff_w * rem * enemy.ap_ratio
            t_acc += eff_w * t_ratio
        denom = max(1e-6, p_acc + m_acc + t_acc)
        phys_s = round(p_acc / denom, 3)
        magic_s = round(m_acc / denom, 3)
        true_s = round(max(0.0, 1.0 - phys_s - magic_s), 3)
        killer_name = ev.killer_champion_name
        assisters = ev.assister_champion_names
        event_time = ev.event_time
        source = "event_attribution"
        conf = 0.76
    else:
        return DeathDamageProfile(available=False, source="none"), ()

    p_pct = round(phys_s * 100)
    m_pct = round(magic_s * 100)
    t_pct = max(0, 100 - p_pct - m_pct) if true_s >= 0.04 else 0
    if t_pct == 0:
        m_pct = max(0, 100 - p_pct)

    if true_s >= 0.34 and true_s >= max(phys_s, magic_s) - 0.08:
        dom_type = "true"
        dom_label = f"真实伤害突出（真伤 {t_pct}% / 物理 {p_pct}% / 魔法 {m_pct}%）"
        explain = "真伤无视双抗，宜撑生命值/护盾或减攻速"
    elif magic_s >= 0.58 and magic_s - phys_s >= 0.14:
        dom_type = "magic"
        extra = f" / 真伤 {t_pct}%" if t_pct >= 8 else ""
        dom_label = f"魔法伤害最高（魔法 {m_pct}% / 物理 {p_pct}%{extra}）"
        explain = "针对高额法伤爆发/消耗补魔抗与法术护盾保命"
    elif phys_s >= 0.58 and phys_s - magic_s >= 0.14:
        dom_type = "physical"
        extra = f" / 真伤 {t_pct}%" if t_pct >= 8 else ""
        dom_label = f"物理伤害最高（物理 {p_pct}% / 魔法 {m_pct}%{extra}）"
        explain = "针对物理爆发/普攻补护甲、减伤或金身盾弓保命"
    else:
        dom_type = "mixed"
        extra = f" / 真伤 {t_pct}%" if t_pct >= 8 else ""
        dom_label = f"物法混合伤害（物理 {p_pct}% / 魔法 {m_pct}%{extra}）"
        explain = "承受物法混合集火，宜补双抗或护盾/延缓流血保命"

    rec_ids, rec_names = _select_death_counter_items(
        dom_type,
        role_key=role_key,
        active_style=active_style,
        owned_ids=owned_ids,
        owned_groups=owned_groups,
        item_display_fn=item_display_fn,
        enemy_crit_high=enemy_crit_high,
        enemy_as_high=enemy_as_high,
    )

    who_bits: list[str] = []
    if killer_name:
        who_bits.append(f"击杀：{killer_name}")
    if assisters:
        who_bits.append(f"助攻：{'/'.join(assisters[:2])}")
    who_suffix = f"（{'，'.join(who_bits)}）" if who_bits else ""

    if rec_names:
        rec_focus = f"上次阵亡{dom_label}{who_suffix} → 推荐补【{' / '.join(rec_names)}】（{explain}）"
    else:
        rec_focus = f"上次阵亡{dom_label}{who_suffix} → {explain}"

    return (
        DeathDamageProfile(
            available=True,
            source=source,
            event_time=event_time,
            physical_share=phys_s,
            magic_share=magic_s,
            true_share=true_s,
            total_damage=total_dmg,
            cc_duration=cc_dur,
            dominant_type=dom_type,
            dominant_label=dom_label,
            killer_champion_name=killer_name,
            assister_champion_names=assisters,
            recommended_focus=rec_focus,
            recommended_item_names=rec_names,
            confidence=conf,
        ),
        rec_ids,
    )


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
    tenacity_cc_pressure = 0.0
    knockup_cc_pressure = 0.0
    true_dmg_pressure = 0.0
    burst_pressure = 0.0
    ad_burst_pressure = 0.0
    ap_burst_pressure = 0.0
    poke_pressure = 0.0
    armor_stackers = 0
    mr_stackers = 0
    pick_cc_targets: list[tuple[float, str]] = []
    suppression_targets: list[tuple[float, str]] = []
    knockup_targets: list[tuple[float, str]] = []
    true_dmg_targets: list[tuple[float, str]] = []

    tank_targets: list[tuple[float, str]] = []
    heal_targets: list[tuple[float, str]] = []
    shield_targets: list[tuple[float, str]] = []
    crit_targets: list[tuple[float, str]] = []
    as_targets: list[tuple[float, str]] = []
    cc_targets: list[tuple[float, str]] = []
    tenacity_cc_targets: list[tuple[float, str]] = []
    ad_burst_targets: list[tuple[float, str]] = []
    ap_burst_targets: list[tuple[float, str]] = []
    poke_targets: list[tuple[float, str]] = []

    ad_carry_count = 0
    ap_carry_count = 0
    crit_threat_count = 0
    as_threat_count = 0
    heal_threat_count = 0
    shield_threat_count = 0
    tank_threat_count = 0
    cc_threat_count = 0
    tenacity_cc_count = 0
    knockup_cc_count = 0
    suppression_count = 0
    fed_suppressor = False
    burst_threat_count = 0
    ad_burst_count = 0
    ap_burst_count = 0
    poke_threat_count = 0
    true_dmg_count = 0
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

        if enemy.true_dmg_score >= 0.55:
            val = w * enemy.true_dmg_score
            true_dmg_pressure += val
            true_dmg_targets.append((val, ename))
            if w >= 0.85:
                true_dmg_count += 1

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

        alias_k = (enemy.champion.alias if enemy.champion else "").casefold()
        if enemy.has_suppression or alias_k in _SUPPRESSION_ALIASES:
            suppression_count += 1
            suppression_targets.append((w * 1.2, ename))
            if w >= 1.12:
                fed_suppressor = True

        if enemy.cc_score >= 0.60:
            val = w * enemy.cc_score
            cc_pressure += val
            cc_targets.append((val, ename))
            if enemy.cc_score >= 0.70:
                cc_threat_count += 1

            if enemy.knockup_cc_score >= 0.50:
                k_val = w * enemy.knockup_cc_score
                knockup_cc_pressure += k_val
                knockup_targets.append((k_val, ename))
                if enemy.knockup_ratio >= 0.70:
                    knockup_cc_count += 1

            if enemy.tenacity_cc_score >= 0.42:
                t_val = w * enemy.tenacity_cc_score
                tenacity_cc_pressure += t_val
                tenacity_cc_targets.append((t_val, ename))
                if enemy.tenacity_cc_score >= 0.52:
                    tenacity_cc_count += 1
                if alias_k in _CLEANSABLE_PICK_CC_ALIASES:
                    pick_cc_targets.append((t_val, ename))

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
    multi_tenacity_cc = tenacity_cc_count >= 2
    multi_knockup_cc = knockup_cc_count >= 2
    predominantly_knockup = knockup_cc_count >= 1 and tenacity_cc_count == 0 and suppression_count == 0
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
    ally_has_enchanter = any(a.detected_style == "enchanter" for a in ally_infs)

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

    # --------------------------------------- Stage 3: Style, Role & Last Death
    augment_tags = extract_augment_synergies(selected_augments)
    self_has_cleanse = _has_cleanse_spell(effective_self.summoner_spells)
    style_locked = (
        self_inf.complete_count >= 1
        or self_inf.nonboot_gold >= 1200
        or (
            effective_stats is not None
            and (
                effective_stats.ability_power >= 90
                or effective_stats.crit_chance >= 0.25
                or effective_stats.armor_pen_flat >= 12
            )
        )
    )

    active_style = self_inf.detected_style
    route_reason = f"按 {champ_name} 高胜率核心路线（{STYLE_LABELS.get(active_style, active_style)}）推进"

    if preferred_style and preferred_style in STYLE_LABELS:
        active_style = preferred_style
        route_reason = f"已按手动选择路线：{STYLE_LABELS[active_style]}"
    elif style_locked:
        if self_inf.off_meta:
            route_reason = f"识别到已购装备走 {STYLE_LABELS.get(active_style, active_style)}，已按当前实际流派动态调整"
        else:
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

    role_key, role_label, role_submode = _resolve_dynamic_role(
        self_inf,
        active_style,
        other_ally_frontlines=other_ally_frontlines,
    )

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

    last_death, death_counter_ids = _resolve_last_death_profile(
        snap,
        enemy_infs=enemy_infs,
        role_key=role_key,
        active_style=active_style,
        owned_ids=owned_ids,
        owned_groups=owned_groups,
        item_display_fn=_item_display,
        enemy_crit_high=(multi_crit or crit_pressure >= 1.1),
        enemy_as_high=(multi_as or as_pressure >= 1.2),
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
        if last_death.available:
            if last_death.dominant_type == "magic":
                threat_badges.append(f"上次致死:魔法 {round(last_death.magic_share * 100)}%")
            elif last_death.dominant_type == "physical":
                threat_badges.append(f"上次致死:物理 {round(last_death.physical_share * 100)}%")
            elif last_death.dominant_type == "true":
                threat_badges.append(f"上次致死:真伤 {round(last_death.true_share * 100)}%")
        if multi_heal:
            threat_badges.append("多回复")
        if multi_shield:
            threat_badges.append("多护盾")
        if multi_crit:
            threat_badges.append("双暴击")
        if multi_tank:
            threat_badges.append("多前排")
        if suppression_count >= 1:
            threat_badges.append("有压制控")
        elif multi_knockup_cc and predominantly_knockup:
            threat_badges.append("多击飞(水银无效)")
        elif multi_tenacity_cc and tenacity_cc_pressure >= 1.2:
            threat_badges.append("多硬控")
        if multi_poke and poke_pressure >= 1.4:
            threat_badges.append("多Poke")
        if true_dmg_count >= 1 and true_dmg_pressure >= 0.85:
            threat_badges.append("高真伤")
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
                or (role_key in ("tank", "fighter") and enemy_ad_share >= 0.60)
                or (last_death.available and last_death.dominant_type == "physical" and role_key in ("tank", "fighter"))
            ):
                bonus = 24.0 if role_key in ("tank", "fighter") else 14.0
                if multi_crit:
                    bonus += 10.0
                if last_death.available and last_death.dominant_type == "physical":
                    bonus += 6.0
                score += bonus
                reasons.append(
                    f"敌方物理占比 {round(enemy_ad_share * 100)}%"
                    + ("且多暴击/普攻核" if multi_crit or multi_as else "")
                )
                targets.extend(_format_targets(crit_targets or as_targets))
            elif role_key == "tank":
                score += 6.0
                reasons.append("前排承伤常规护甲鞋")
        elif bid == "3111":
            # IMPORTANT: Tenacity does NOT reduce Knockup/Airborne duration!
            # Only trigger CC bonus on tenacity_cc_pressure, NOT knockup_cc_pressure.
            tenacity_needed = multi_tenacity_cc and tenacity_cc_pressure >= 1.15
            ap_heavy = multi_ap or (role_key in ("tank", "fighter") and enemy_ap_share >= 0.60) or (
                last_death.available and last_death.dominant_type == "magic" and role_key in ("tank", "fighter")
            )
            if enemy_infs and (tenacity_needed or ap_heavy):
                bonus = 24.0 if role_key in ("tank", "fighter") else 15.0
                if tenacity_needed and tenacity_cc_pressure >= 1.45:
                    bonus += 9.0
                if last_death.available and last_death.dominant_type == "magic":
                    bonus += 6.0
                score += bonus
                parts = []
                if tenacity_needed:
                    parts.append("多可减免硬控需韧性")
                if ap_heavy or enemy_ap_share >= 0.60:
                    parts.append(f"法伤占比 {round(enemy_ap_share * 100)}%")
                reasons.append("敌方" + "且".join(parts))
                targets.extend(_format_targets(tenacity_cc_targets or ap_burst_targets))
            elif predominantly_knockup and enemy_ap_share < 0.52:
                # Avoid misleading players into buying Merc Treads solely for knockups.
                score -= 6.0
            elif role_key in ("tank", "fighter"):
                score += 3.0
        elif bid == "3020":
            if active_style in AP_STYLES and role_key in ("mage", "assassin"):
                score += 24.0
                reasons.append("法师/法刺核心固定法穿爆发鞋")
            elif active_style in AP_STYLES:
                score += 18.0
                reasons.append("提升魔法穿透输出")
        elif bid == "3006":
            if active_style in ("ad_crit", "ad_onhit"):
                score += 23.0
                reasons.append("攻速手感与核心持续输出节奏")
        elif bid == "3158":
            if active_style in ("enchanter", "ad_lethality", "ap_burst", "ap_dps"):
                score += 18.0
                reasons.append("技能急速与召唤师技能冷却性价比高")
            if "ability_haste" in augment_tags:
                score += 8.0
                reasons.append("联动急速海克斯")
        elif bid == "3009":
            if enemy_infs and (multi_poke or (multi_knockup_cc and predominantly_knockup)):
                score += 14.0
                reasons.append(
                    "高移速利于走位规避击飞强开与减速"
                    if multi_knockup_cc and predominantly_knockup
                    else "移速与减速抗性利于躲避多 Poke"
                )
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
    # Eligibility rule for QSS (3140):
    # - NEVER for fighters/tanks/mages/enchanters;
    # - NEVER for pure knockup CC;
    # - NEVER when player already carries Summoner Cleanse (净化) unless facing true Suppression;
    # - For AD assassins, ONLY when facing true Suppression (otherwise Edge of Night is superior).
    qss_role_eligible = (
        role_key == "marksman"
        or (role_key == "assassin" and active_style in AD_STYLES and suppression_count >= 1)
    )
    qss_cc_triggered = (
        suppression_count >= 1 and (allow_defense_counters or fed_suppressor)
    ) or (
        allow_defense_counters
        and role_key == "marksman"
        and not self_has_cleanse
        and multi_tenacity_cc
        and (tenacity_cc_pressure >= 1.45 or (len(pick_cc_targets) >= 2 and tenacity_cc_pressure >= 1.15))
    )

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

        # 1) 800G Anti-heal component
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

        # 2) 1300G QSS: strictly gated by role, suppression/non-knockup CC, and Cleanse check
        if qss_role_eligible and qss_cc_triggered and _can_recommend_component("3140"):
            name, price, types = _item_display("3140")
            if suppression_count >= 1:
                targets = _format_targets(suppression_targets)
                score = 78.0 + min(15.0, suppression_count * 7.0)
                q_reason = f"敌方有压制大招（{'/'.join(targets)}），净化与韧性无效，脆皮需水银解控"
            else:
                targets = _format_targets(pick_cc_targets or tenacity_cc_targets)
                score = 68.0 + min(18.0, tenacity_cc_pressure * 8.0)
                q_reason = f"敌方多非击飞点控（{'/'.join(targets)}）且未带净化，核心成型后可补水银解控"
            quick_components.append(
                RecommendedItem(
                    id="3140",
                    name=name,
                    price=price,
                    role="小件",
                    score=round(_clamp(score, 0.0, 99.0), 1),
                    priority="high" if score >= 78 else "medium",
                    affordable=bool(snap.in_game and effective_gold >= price),
                    reasons=(q_reason,),
                    counter_targets=targets,
                    upgrade_to=("水银弯刀",),
                    types=types,
                )
            )

        # Defensive quick components trigger in multi_carry matches OR when last_death confirms repeated/heavy fatal damage
        death_def_trigger = last_death.available and (allow_defense_counters or effective_self.deaths >= 2)
        if allow_defense_counters or death_def_trigger:
            # 3) 1000G Warden's Mail for tanks/bruisers vs crit/AS or physical death
            if (
                (allow_defense_counters and (multi_crit or (multi_ad and multi_as)))
                or (death_def_trigger and last_death.dominant_type == "physical" and (crit_pressure >= 0.8 or as_pressure >= 0.9))
            ) and _can_recommend_component("3082"):
                name, price, types = _item_display("3082")
                targets = _format_targets(crit_targets or as_targets)
                score = 72.0 + min(20.0, (crit_pressure + 0.5 * as_pressure) * 9.0)
                if last_death.available and last_death.dominant_type == "physical":
                    score += 6.0
                quick_components.append(
                    RecommendedItem(
                        id="3082",
                        name=name,
                        price=price,
                        role="小件",
                        score=round(_clamp(score, 0.0, 99.0), 1),
                        priority="high" if score >= 78 else "medium",
                        affordable=bool(snap.in_game and effective_gold >= price),
                        reasons=(f"敌方暴击/普攻威胁高（{'/'.join(targets) or '物理核心'}），1000G 减伤极稳",),
                        counter_targets=targets,
                        upgrade_to=("兰顿之兆", "冰霜之心"),
                        types=types,
                    )
                )

            # 4) MR / Anti-poke sustain component (Spectre's Cowl 3211 / Negatron 1057) for tanks/bruisers
            if (allow_defense_counters and multi_ap) or (death_def_trigger and last_death.dominant_type == "magic"):
                mr_comp = "3211" if (multi_poke or role_key == "tank") else "1057"
                if not _can_recommend_component(mr_comp):
                    mr_comp = "1057" if mr_comp == "3211" else "3211"
                if _can_recommend_component(mr_comp):
                    name, price, types = _item_display(mr_comp)
                    score = 71.0 + max(0.0, enemy_ap_share - 0.5) * 38.0
                    if last_death.available and last_death.dominant_type == "magic":
                        score += 7.0
                    reason = (
                        f"敌方法伤/消耗高（上次阵亡魔法占 {round(last_death.magic_share * 100)}%），幽魂斗篷兼顾魔抗与回血续航"
                        if (mr_comp == "3211" and last_death.available and last_death.dominant_type == "magic")
                        else (
                            f"敌方多 AP 消耗（法伤占比 {round(enemy_ap_share * 100)}%），幽魂斗篷抗伤续航显著"
                            if mr_comp == "3211"
                            else f"敌方高法伤威胁（法伤占比 {round(enemy_ap_share * 100)}%），先补负极斗篷稳住魔抗"
                        )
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

            # 5) Hexdrinker 1300G for AD carries/assassins/fighters vs AP burst or magic death
            if (
                (allow_defense_counters and multi_ap and multi_ap_burst)
                or (death_def_trigger and last_death.dominant_type == "magic" and last_death.magic_share >= 0.62)
            ) and _can_recommend_component("3155"):
                name, price, types = _item_display("3155")
                targets = _format_targets(ap_burst_targets)
                score = 71.0 + min(18.0, ap_burst_pressure * 10.0)
                reason = (
                    f"上次阵亡魔法伤害占 {round(last_death.magic_share * 100)}%，先补饮魔刀魔抗盾防秒杀"
                    if (last_death.available and last_death.dominant_type == "magic")
                    else f"敌方多 AP 爆发（{'/'.join(targets)}），先补饮魔刀防双核秒杀"
                )
                quick_components.append(
                    RecommendedItem(
                        id="3155",
                        name=name,
                        price=price,
                        role="小件",
                        score=round(_clamp(score, 0.0, 97.0), 1),
                        priority="high" if score >= 78 else "medium",
                        affordable=bool(snap.in_game and effective_gold >= price),
                        reasons=(reason,),
                        counter_targets=targets,
                        upgrade_to=("玛莫提乌斯之噬",),
                        types=types,
                    )
                )

            # 6) Seeker's Armguard 1600G for AP mages/assassins vs AD burst or physical death
            if (
                (allow_defense_counters and multi_ad and multi_ad_burst)
                or (death_def_trigger and last_death.dominant_type == "physical" and last_death.physical_share >= 0.62)
            ) and _can_recommend_component("2420"):
                name, price, types = _item_display("2420")
                targets = _format_targets(ad_burst_targets)
                score = 70.0 + min(18.0, ad_burst_pressure * 9.0)
                reason = (
                    f"上次阵亡物理伤害占 {round(last_death.physical_share * 100)}%，护臂提供护甲与凝滞保命"
                    if (last_death.available and last_death.dominant_type == "physical")
                    else f"敌方多物理爆发（{'/'.join(targets)}），护臂提供关键保命凝滞"
                )
                quick_components.append(
                    RecommendedItem(
                        id="2420",
                        name=name,
                        price=price,
                        role="小件",
                        score=round(_clamp(score, 0.0, 96.0), 1),
                        priority="medium",
                        affordable=bool(snap.in_game and effective_gold >= price),
                        reasons=(reason,),
                        counter_targets=targets,
                        upgrade_to=("中娅沙漏",),
                        types=types,
                    )
                )

            # 7) Verdant Barrier 1600G for AP mages/assassins vs heavy AP pick/death
            if (
                death_def_trigger
                and last_death.dominant_type == "magic"
                and last_death.magic_share >= 0.68
                and _can_recommend_component("4632")
            ):
                name, price, types = _item_display("4632")
                targets = _format_targets(ap_burst_targets or poke_targets)
                score = 69.0 + min(15.0, ap_burst_pressure * 8.0)
                quick_components.append(
                    RecommendedItem(
                        id="4632",
                        name=name,
                        price=price,
                        role="小件",
                        score=round(_clamp(score, 0.0, 95.0), 1),
                        priority="medium",
                        affordable=bool(snap.in_game and effective_gold >= price),
                        reasons=(f"上次阵亡魔法伤害占 {round(last_death.magic_share * 100)}%，翠绿屏障法术护盾防先手秒杀",),
                        counter_targets=targets,
                        upgrade_to=("女妖面纱",),
                        types=types,
                    )
                )

        quick_components.sort(key=lambda item: (item.score, item.affordable), reverse=True)
        quick_components = quick_components[:2]

    # --------------------------------------- Stage 4C: Complete item ranking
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
    first_core_done = self_inf.complete_count >= 1
    death_counter_set = set(death_counter_ids)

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
        # Role gate on QSS complete item (3139 Mercurial Scimitar): never for fighters/tanks/mages/enchanters
        if "qss" in rule.tags and iid == "3139" and not qss_role_eligible:
            continue

        item_groups = _item_exclusive_groups(iid, ref)
        if item_groups & owned_groups:
            continue

        rtags = set(rule.tags)
        name, price, types = _item_display(iid)
        in_core = iid in core_base_score
        score = core_base_score.get(iid, 38.0 if rule.role == "核心" else 34.0)
        reasons: list[str] = []
        targets: list[str] = []
        role = "核心" if in_core else rule.role

        if in_core and core_order_note.get(iid):
            reasons.append(core_order_note[iid])

        if "aram_low_value" in rtags:
            score -= 22.0

        # ---- Role-Specific Tactical Weighting ----
        if role_key in ("mage", "marksman", "assassin"):
            # Output & Dive/Kill threshold comes first for carries & assassins
            if in_core and not late_core_ready:
                score += 4.5
            if role_key == "assassin":
                if rtags & {"burst_kill", "magic_pen_flat", "style_ad_lethality"}:
                    score += 6.0
                    if not in_core:
                        reasons.append("刺客高穿透爆发，强化切后排斩杀线")
                # Key dive survival item once 1st core is online (Edge of Night / Zhonya / DD / Maw)
                if first_core_done and (rtags & {"spellshield", "stasis", "burst_mitigation"}):
                    score += 9.0
                    if not any("保命" in r or "切" in r for r in reasons):
                        reasons.append("刺客进场切人关键容错保命")
            elif role_key == "marksman":
                if first_core_done and (rtags & {"anti_burst_shield", "lifesteal_vamp"}) and "qss" not in rtags:
                    score += 6.5
                    if not in_core and not any("保命" in r or "续航" in r for r in reasons):
                        reasons.append("射手持续输出吸血/护盾保命")
            elif role_key == "mage" and first_core_done and (rtags & {"stasis", "spellshield"}):
                score += 6.0

        elif role_key == "fighter":
            # Fighters split into Vamp/Sustained DPS vs Team Frontline Mitigation
            if role_submode == "fighter_vamp_dps":
                if "lifesteal_vamp" in rtags and (in_core or rule.role == "核心" or first_core_done or allow_defense_counters):
                    score += 10.5
                    if not any("吸血" in r or "回血" in r for r in reasons):
                        reasons.append("战士吸血续航与持续作战输出")
                if first_core_done and "fighter_mitigation" in rtags:
                    score += 6.5
            elif role_submode == "melee_carry":
                if in_core and not late_core_ready:
                    score += 4.5
                if (first_core_done or allow_defense_counters) and ("lifesteal_vamp" in rtags or "anti_burst_shield" in rtags):
                    score += 9.5
                    if not any("吸血" in r or "保命" in r for r in reasons):
                        reasons.append("近战切入吸血与防秒保命")
            else:  # fighter_frontline
                if "fighter_mitigation" in rtags or (rtags & {"armor_def", "mr_def", "hp_stack"}):
                    score += 12.5
                    if not any("前排" in r or "抗伤" in r for r in reasons):
                        reasons.append("己方缺纯坦前排，战士补半肉抗伤站场")
                if iid == "3065" and (self_inf.heal_score >= 0.45 or self_inf.has_vamp_item or self_inf.shield_score >= 0.45):
                    score += 11.0
                    reasons.append("振奋放大自身吸血/回血与护盾 25%")

        elif role_key == "tank" and "tank_sustain" in rtags:
            # Tanks prioritize Targeted Mitigation + ARAM Sustain (no fountain healing)
            if iid == "2502":  # Unending Despair
                score += 13.0 + (5.0 if enemy_ad_share >= 0.48 else 0.0)
                reasons.append("团战周围持续吸取回血，兼顾前排抗伤与续航")
            elif iid == "3083":  # Warmog's Armor (respect bonus HP threshold!)
                if first_core_done or self_inf.nonboot_gold >= 1800 or "hp_stack" in augment_tags:
                    score += 14.0 + (8.0 if (multi_poke or poke_pressure >= 1.0) else 0.0)
                    reasons.append("大乱斗脱战回满血核心续航，避免残血无法开团")
                else:
                    score -= 6.0
            elif iid == "3065":  # Spirit Visage
                has_sustain_synergy = (
                    self_inf.heal_score >= 0.40
                    or self_inf.shield_score >= 0.40
                    or ally_has_enchanter
                    or bool(owned_ids & {"2502", "3083", "3119", "3121", "3084"})
                )
                if enemy_ap_share >= 0.35 or has_sustain_synergy:
                    score += 11.0 + (6.0 if has_sustain_synergy else 0.0)
                    reasons.append("魔抗承伤并放大 25% 治疗与护盾续航")
            elif iid in ("3119", "3121"):
                score += 9.0
                reasons.append("蓝量转高频护盾，增强前排持续抗伤")

        # In single_carry matches, reinforce core kill/burst items for non-tanks
        if threat_pattern == "single_carry" and in_core and role_key != "tank":
            score += 4.0
            if carry_names and not any("单核" in r for r in reasons):
                reasons.append(f"敌方单核 {carry_names[0]}，优先核心装提速秒杀/切后排")

        # ---- Last-Death Damage Recap Feedback ----
        if last_death.available and iid in death_counter_set:
            # Tanks & solo-frontline fighters adapt immediately; carries adapt once 1st core is done or in multi_carry/repeated deaths
            if role_key == "tank" or role_submode == "fighter_frontline":
                death_boost = 22.0
            elif first_core_done or allow_defense_counters or effective_self.deaths >= 2:
                death_boost = 18.0 if allow_defense_counters else 14.0
            else:
                death_boost = 7.0
            score += death_boost
            if last_death.dominant_type == "magic":
                reasons.insert(0, f"针对上次阵亡高魔法伤害（{round(last_death.magic_share * 100)}%）补魔抗/护盾保命")
            elif last_death.dominant_type == "physical":
                reasons.insert(0, f"针对上次阵亡高物理伤害（{round(last_death.physical_share * 100)}%）补护甲/减伤保命")
            elif last_death.dominant_type == "true":
                reasons.insert(0, f"针对上次阵亡高真实伤害（{round(last_death.true_share * 100)}%）撑血量/护盾硬抗")
            else:
                reasons.insert(0, "针对上次阵亡物法混合集火提升双抗/容错")
            if not in_core and role == "核心":
                role = "保命" if role_key in ("mage", "marksman", "assassin") else "针对"

        # ---- Enemy counter scoring ----
        if enemy_infs:
            # Anti-heal complete items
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

            # Anti-shield (Serpent's Fang)
            if "anti_shield" in rtags:
                if multi_shield:
                    t = _format_targets(shield_targets)
                    targets.extend(t)
                    score += 38.0 + min(16.0, shield_pressure * 9.0)
                    reasons.append(f"敌方多护盾体系（{'/'.join(t)}），巨蛇之牙收益极高")
                    role = "针对"
                else:
                    score -= 12.0

            # Percentage Armor Penetration
            if "armor_pen_pct" in rtags and active_family == "ad":
                pen_need = tank_pressure + armor_stackers * 0.65 + (0.65 if ally_ad_share >= 0.72 else 0.0)
                early_pen_trigger = armor_stackers >= 2 or (allow_defense_counters and multi_tank and armor_stackers >= 1)
                if early_pen_trigger or ((late_core_ready or (role_key == "marksman" and first_core_done and armor_stackers >= 1)) and pen_need >= 0.95):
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

            # Percentage Magic Penetration
            if "magic_pen_pct" in rtags and active_family == "ap":
                mpen_need = tank_pressure + mr_stackers * 0.75 + (0.75 if ally_ap_share >= 0.72 else 0.0)
                early_mpen_trigger = mr_stackers >= 2 or (allow_defense_counters and multi_tank and mr_stackers >= 1)
                if early_mpen_trigger or ((late_core_ready or (role_key in ("mage", "assassin") and first_core_done and mr_stackers >= 1)) and mpen_need >= 0.95):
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

            # Anti-HP / %HP shred
            if "anti_hp" in rtags and ((allow_defense_counters and multi_tank) or (late_core_ready and tank_pressure >= 1.1)):
                t = _format_targets(tank_targets)
                targets.extend(t)
                score += (26.0 if (allow_defense_counters and multi_tank) else 14.0) + min(12.0, tank_pressure * 5.0)
                reasons.append(f"针对敌方多前排（{'/'.join(t) or '高血量阵容'}），百分比伤害突出")
                if not in_core:
                    role = "针对"

            # Anti-Crit (Randuin's Omen)
            if "anti_crit" in rtags:
                if (allow_defense_counters and multi_crit) or (role_key == "tank" and crit_pressure >= 1.45):
                    t = _format_targets(crit_targets)
                    targets.extend(t)
                    score += (42.0 if multi_crit else 24.0) + min(16.0, crit_pressure * 8.0)
                    reasons.append(f"敌方暴击核心威胁高（{'/'.join(t)}），兰顿直降暴伤")
                    role = "针对"
                else:
                    score -= 10.0

            # Anti-Attack Speed (Frozen Heart / Thornmail)
            if "anti_as" in rtags and ((allow_defense_counters and multi_as) or (role_key == "tank" and as_pressure >= 1.45)):
                t = _format_targets(as_targets)
                targets.extend(t)
                score += 24.0 + min(12.0, as_pressure * 6.0)
                reasons.append(f"压制敌方攻速核（{'/'.join(t)}）持续普攻与真伤触发频率")
                role = "针对"

            # Armor defense
            if "armor_def" in rtags:
                if allow_defense_counters and multi_ad:
                    score += 22.0 + (enemy_ad_share - 0.60) * 32.0
                    if not any("物理" in r or "暴击" in r for r in reasons):
                        reasons.append(f"敌方多物理核（物理占比 {round(enemy_ad_share * 100)}%），护甲收益高")
                elif role_key == "tank" and enemy_ad_share >= 0.62:
                    score += 14.0
                    if not any("物理" in r for r in reasons):
                        reasons.append(f"敌方偏物理（{round(enemy_ad_share * 100)}%），提升前排物理抗伤")
                elif enemy_ad_share <= 0.28 and "mr_def" not in rtags:
                    score -= 18.0
                # Discount pure single-stat armor when enemy has heavy true damage without HP backing
                if true_dmg_pressure >= 1.2 and "hp_stack" not in rtags and "anti_as" not in rtags and role_key == "tank":
                    score -= 5.0

            # Magic resist defense
            if "mr_def" in rtags:
                if allow_defense_counters and multi_ap:
                    score += 24.0 + (enemy_ap_share - 0.60) * 34.0
                    if not any("法伤" in r or "魔抗" in r or "爆发" in r or "魔法" in r for r in reasons):
                        reasons.append(f"敌方多 AP 核（法伤占比 {round(enemy_ap_share * 100)}%），魔抗收益高")
                elif role_key == "tank" and enemy_ap_share >= 0.62:
                    score += 14.0
                    if not any("法伤" in r or "魔抗" in r for r in reasons):
                        reasons.append(f"敌方偏法伤（{round(enemy_ap_share * 100)}%），提升前排魔法抗伤")
                elif enemy_ap_share <= 0.28 and "armor_def" not in rtags:
                    score -= 18.0

            # Stasis (Zhonya's Hourglass)
            if "stasis" in rtags and (
                (allow_defense_counters and (multi_ad_burst or multi_burst or multi_knockup_cc))
                or (late_core_ready and (ad_burst_pressure >= 1.0 or knockup_cc_pressure >= 1.3))
            ):
                t = _format_targets(ad_burst_targets or knockup_targets or ap_burst_targets)
                targets.extend(t)
                score += (25.0 if allow_defense_counters else 14.0) + min(12.0, max(burst_pressure, knockup_cc_pressure) * 5.0)
                reasons.append(f"金身规避敌方强开击飞/高爆发（{'/'.join(t) or '高爆发阵容'}）进场秒杀")
                role = "保命"

            # Burst mitigation (Sterak's / Maw / Death's Dance / Shieldbow)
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
                    if not any("爆发" in r or "秒杀" in r or "上次阵亡" in r for r in reasons):
                        reasons.append(f"应对敌方双/多爆发核（{'/'.join(t) or '高爆发'}），防止进场融化")
                    if not in_core:
                        role = "保命"

            # Spellshield (Edge of Night / Banshee's Veil): ALSO counters Knockup initiation!
            if "spellshield" in rtags and (
                (allow_defense_counters and (multi_cc or multi_poke or multi_knockup_cc))
                or (role_key in ("assassin", "mage") and first_core_done and (knockup_cc_pressure >= 1.25 or cc_pressure >= 1.5))
            ):
                t = _format_targets(knockup_targets or cc_targets or poke_targets)
                targets.extend(t)
                score += (23.0 if allow_defense_counters else 14.0) + min(10.0, max(cc_pressure, poke_pressure) * 5.0)
                if multi_knockup_cc:
                    reasons.append(f"法术护盾可提前抵挡击飞/先手开团技能（{'/'.join(t)}）")
                else:
                    reasons.append(f"法术护盾抵挡敌方关键先手控/消耗（{'/'.join(t)}）")
                role = "保命"

            # QSS complete item (Mercurial Scimitar / Mikael's)
            if "qss" in rtags:
                if iid == "3222" and role_key == "enchanter" and multi_tenacity_cc and tenacity_cc_pressure >= 1.3:
                    t = _format_targets(pick_cc_targets or tenacity_cc_targets)
                    targets.extend(t)
                    score += 22.0
                    reasons.append(f"坩埚帮核心队友秒解非击飞硬控（{'/'.join(t)}）")
                    role = "针对"
                elif iid == "3139" and qss_role_eligible and qss_cc_triggered:
                    t = _format_targets(suppression_targets or pick_cc_targets or tenacity_cc_targets)
                    targets.extend(t)
                    score += (26.0 if suppression_count >= 1 else 20.0) + min(10.0, tenacity_cc_pressure * 4.0)
                    if "3140" in owned_ids:
                        score += 8.0
                    reasons.append(
                        f"水银解控应对敌方压制大招（{'/'.join(t)}）"
                        if suppression_count >= 1
                        else f"主动解控应对敌方多非击飞点控（{'/'.join(t)}）"
                    )
                    role = "保命"
                else:
                    score -= 18.0

            # Tenacity items (Sterak's / Wit's End / Protoplasm): only value real tenacity-reducible CC!
            if (
                "tenacity" in rtags
                and "qss" not in rtags
                and multi_tenacity_cc
                and tenacity_cc_pressure >= 1.25
                and (allow_defense_counters or role_key in ("fighter", "tank"))
            ):
                score += 13.0
                if not any("控" in r or "韧性" in r for r in reasons):
                    reasons.append("敌方多段可减免硬控，韧性显著缩短受控时间")

            # Anti-poke sustain
            if "anti_poke_sustain" in rtags and (
                (allow_defense_counters and multi_poke)
                or (role_key in ("tank", "fighter") and poke_pressure >= 1.15)
            ):
                t = _format_targets(poke_targets)
                targets.extend(t)
                score += (22.0 if (allow_defense_counters and multi_poke) else 12.0) + min(10.0, poke_pressure * 5.0)
                if not any("消耗" in r or "续航" in r or "回满血" in r for r in reasons):
                    reasons.append(f"对抗敌方远程消耗（{'/'.join(t) or 'Poke 阵容'}），维持团战血线")
                if not in_core and role == "核心":
                    role = "针对"

        # ---- Ally synergy & redundancy ----
        if "ap_team_amp" in rtags and ally_ap_share >= 0.60 and enemy_ap_share >= 0.40 and (allow_defense_counters or role_key == "tank"):
            score += 14.0
            reasons.append(f"己方 AP 占比 {round(ally_ap_share * 100)}%，深渊增伤放大全队输出")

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
            reasons.append(f"契合当前 {role_label}（{STYLE_LABELS.get(active_style, active_style)}）")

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
    if last_death.available and last_death.recommended_focus:
        alerts.append(
            BuildAlert(
                level="warn",
                title="上次阵亡伤害复盘",
                detail=last_death.recommended_focus,
            )
        )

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

    if enemy_infs and multi_knockup_cc and predominantly_knockup and role_key in ("marksman", "assassin", "mage", "fighter"):
        k_names = "、".join(_format_targets(knockup_targets))
        alerts.append(
            BuildAlert(
                level="tip",
                title="敌方控制以击飞为主（水银/韧性无效）",
                detail=f"敌方 {k_names} 为击飞/位移控制，水银无法解除且韧性不减时长，建议靠夜之锋刃/女妖护盾、金身或血手护盾应对。",
            )
        )
    elif enemy_infs and self_has_cleanse and multi_tenacity_cc and suppression_count == 0 and role_key == "marksman":
        alerts.append(
            BuildAlert(
                level="info",
                title="已携带召唤师技能「净化」",
                detail="敌方无压制大招，净化即可覆盖常规硬控，无需再花 1300G 出水银饰带拖慢输出。",
            )
        )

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
            "已结合英雄+实时出装动态判定职位、控制类型（击飞/压制/常规控）与上次死亡伤害占比推荐。"
            if stage == "in_game"
            else "当前未在对局或选人中，以下展示该英雄核心出装建议。"
        )
    )

    return BuildRecommendation(
        champion_id=resolved_cid,
        champion_name=champ_name,
        stage=stage,
        current_gold=round(effective_gold, 1),
        detected_role=role_key,
        detected_role_label=role_label,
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
        alerts=tuple(alerts[:5]),
        context=context,
        last_death=last_death if last_death.available else None,
        selected_augments=tuple(str(a) for a in selected_augments if str(a).strip()),
        note=note,
    )
