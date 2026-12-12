"""Offline item rules, champion traits and augment synergy catalog.

Combines normalized item data from ``seed_*.json`` / SQLite with a compact
domain rule layer (counter tags, exclusive unique-passive groups, team auras,
hybrid champion traits, and augment synergies).  Zero network calls.
"""

from __future__ import annotations

from dataclasses import dataclass

from .models import Champion, ChampionBuild, ItemRef

STYLE_LABELS: dict[str, str] = {
    "ad_crit": "AD 暴击流",
    "ad_onhit": "AD 特效攻速流",
    "ad_lethality": "AD 穿甲技能流",
    "ad_bruiser": "AD 战士半肉流",
    "ap_burst": "AP 爆发消耗流",
    "ap_dps": "AP 持续法坦流",
    "tank": "前排坦克流",
    "enchanter": "软辅增益流",
}

ROLE_LABELS: dict[str, str] = {
    "mage": "法师",
    "marksman": "射手",
    "assassin": "刺客",
    "fighter": "战士",
    "tank": "坦克",
    "enchanter": "软辅",
}

STYLE_DAMAGE_FAMILY: dict[str, str] = {
    "ad_crit": "ad",
    "ad_onhit": "ad",
    "ad_lethality": "ad",
    "ad_bruiser": "ad",
    "ap_burst": "ap",
    "ap_dps": "ap",
    "tank": "tank",
    "enchanter": "support",
}

AD_STYLES = ("ad_crit", "ad_onhit", "ad_lethality", "ad_bruiser")
AP_STYLES = ("ap_burst", "ap_dps")
ALL_STYLES = tuple(STYLE_LABELS.keys())

# Non-standard / quest / 6000G prismatic / utility items that should never be
# suggested as normal shop purchases.
EXCLUDED_SHOP_ITEM_IDS = {
    "2003",
    "2031",
    "2138",
    "2139",
    "2140",
    "2421",
    "3400",
    "3599",
    "3600",
    "994403",
    "223069",
    "226668",
    "228002",
}

BOOT_ITEM_IDS = ("3047", "3111", "3020", "3006", "3158", "3009", "3008")


@dataclass(frozen=True)
class ItemRule:
    id: str
    tags: tuple[str, ...] = ()
    fit_styles: tuple[str, ...] = ()
    exclusive_group: str = ""
    is_component: bool = False
    upgrades_to: tuple[str, ...] = ()
    team_aura: str = ""
    role: str = "核心"  # 鞋子 | 小件 | 核心 | 针对 | 保命
    fallback_name: str = ""
    fallback_price: int = 0


@dataclass(frozen=True)
class ChampionProfile:
    ad_ratio: float = 0.5
    ap_ratio: float = 0.5
    default_style: str = "ap_burst"
    allowed_styles: tuple[str, ...] = ("ap_burst",)
    base_role: str = "mage"  # mage | marksman | assassin | fighter | tank | enchanter
    tankiness: float = 0.0
    heal_score: float = 0.0
    shield_score: float = 0.0
    crit_score: float = 0.0
    as_score: float = 0.0
    cc_score: float = 0.0
    knockup_ratio: float = 0.0  # Fraction of CC that is airborne/displacement (immune to QSS & Tenacity)
    has_suppression: bool = False  # True only for QSS-cleansable suppressions (Malzahar/Warwick/Skarner)
    true_dmg_score: float = 0.0
    burst_score: float = 0.0
    poke_score: float = 0.0
    frontline: bool = False
    is_melee: bool = False
    aoe_anti_heal: bool = False
    is_hybrid: bool = False


def _rule(
    item_id: str,
    *,
    tags: tuple[str, ...] = (),
    fit_styles: tuple[str, ...] = (),
    exclusive_group: str = "",
    is_component: bool = False,
    upgrades_to: tuple[str, ...] = (),
    team_aura: str = "",
    role: str = "针对",
    fallback_name: str = "",
    fallback_price: int = 0,
) -> tuple[str, ItemRule]:
    return (
        item_id,
        ItemRule(
            id=item_id,
            tags=tags,
            fit_styles=fit_styles,
            exclusive_group=exclusive_group,
            is_component=is_component,
            upgrades_to=upgrades_to,
            team_aura=team_aura,
            role=role,
            fallback_name=fallback_name,
            fallback_price=fallback_price,
        ),
    )


ITEM_RULES: dict[str, ItemRule] = dict(
    [
        # ---------------------------------------------------------------- Boots
        _rule(
            "3047",
            tags=("boots", "armor_def", "anti_auto", "enemy_armor_item"),
            fit_styles=ALL_STYLES,
            exclusive_group="boots",
            role="鞋子",
            fallback_name="铁板靴",
            fallback_price=1200,
        ),
        _rule(
            "3111",
            tags=("boots", "mr_def", "tenacity", "enemy_mr_item"),
            fit_styles=ALL_STYLES,
            exclusive_group="boots",
            role="鞋子",
            fallback_name="水银之靴",
            fallback_price=1250,
        ),
        _rule(
            "3020",
            tags=("boots", "magic_pen_flat", "style_ap"),
            fit_styles=("ap_burst", "ap_dps"),
            exclusive_group="boots",
            role="鞋子",
            fallback_name="法师之靴",
            fallback_price=1100,
        ),
        _rule(
            "3006",
            tags=("boots", "attack_speed", "style_ad_crit", "style_ad_onhit"),
            fit_styles=("ad_crit", "ad_onhit"),
            exclusive_group="boots",
            role="鞋子",
            fallback_name="狂战士胫甲",
            fallback_price=1100,
        ),
        _rule(
            "3158",
            tags=("boots", "ability_haste"),
            fit_styles=("ap_burst", "ap_dps", "enchanter", "ad_lethality", "ad_bruiser", "tank"),
            exclusive_group="boots",
            role="鞋子",
            fallback_name="明朗之靴",
            fallback_price=900,
        ),
        _rule(
            "3009",
            tags=("boots", "slow_resist", "mobility"),
            fit_styles=("ad_crit", "ad_lethality", "ad_bruiser", "tank", "ap_dps", "enchanter"),
            exclusive_group="boots",
            role="鞋子",
            fallback_name="轻灵之靴",
            fallback_price=1000,
        ),
        _rule(
            "3008",
            tags=("boots", "anti_poke_sustain", "lifesteal"),
            fit_styles=("ad_bruiser", "ad_crit", "ad_onhit", "ad_lethality"),
            exclusive_group="boots",
            role="鞋子",
            fallback_name="暴食胫甲",
            fallback_price=1100,
        ),
        # -------------------------------------------- Quick counter components
        _rule(
            "3123",
            tags=("anti_heal", "component_counter", "style_ad_crit", "style_ad_bruiser"),
            fit_styles=AD_STYLES,
            is_component=True,
            upgrades_to=("3033", "6609"),
            role="小件",
            fallback_name="死刑宣告",
            fallback_price=800,
        ),
        _rule(
            "3916",
            tags=("anti_heal", "component_counter", "style_ap"),
            fit_styles=("ap_burst", "ap_dps", "enchanter"),
            is_component=True,
            upgrades_to=("3165",),
            role="小件",
            fallback_name="湮灭宝珠",
            fallback_price=800,
        ),
        _rule(
            "3076",
            tags=("anti_heal", "armor_def", "component_counter", "style_tank", "enemy_armor_item"),
            fit_styles=("tank", "ad_bruiser"),
            is_component=True,
            upgrades_to=("3075",),
            role="小件",
            fallback_name="棘刺背心",
            fallback_price=800,
        ),
        _rule(
            "3140",
            tags=("qss", "mr_def", "component_counter"),
            # Fighters (ad_bruiser) and tanks do NOT buy QSS; rely on Tenacity/Sterak's/tankiness instead.
            fit_styles=("ad_crit", "ad_onhit", "ad_lethality"),
            is_component=True,
            upgrades_to=("3139",),
            role="小件",
            fallback_name="水银饰带",
            fallback_price=1300,
        ),
        _rule(
            "3082",
            tags=("armor_def", "anti_crit", "anti_as", "component_counter", "enemy_armor_item"),
            fit_styles=("tank", "ad_bruiser"),
            is_component=True,
            upgrades_to=("3143", "3110"),
            role="小件",
            fallback_name="守望者铠甲",
            fallback_price=1000,
        ),
        _rule(
            "1057",
            tags=("mr_def", "component_counter", "enemy_mr_item"),
            fit_styles=("tank", "ad_bruiser", "ad_onhit"),
            is_component=True,
            upgrades_to=("4401", "2504", "6665", "8020", "3091"),
            role="小件",
            fallback_name="负极斗篷",
            fallback_price=850,
        ),
        _rule(
            "3211",
            tags=("mr_def", "anti_poke_sustain", "component_counter", "enemy_mr_item"),
            fit_styles=("tank", "ad_bruiser"),
            is_component=True,
            upgrades_to=("3065", "2504", "6664"),
            role="小件",
            fallback_name="幽魂斗篷",
            fallback_price=1250,
        ),
        _rule(
            "3155",
            tags=("mr_def", "burst_mitigation", "component_counter"),
            fit_styles=("ad_bruiser", "ad_lethality", "ad_crit", "ad_onhit"),
            exclusive_group="lifeline",
            is_component=True,
            upgrades_to=("3156",),
            role="小件",
            fallback_name="海克斯饮魔刀",
            fallback_price=1300,
        ),
        _rule(
            "2420",
            tags=("armor_def", "stasis", "burst_mitigation", "component_counter"),
            fit_styles=("ap_burst", "ap_dps"),
            is_component=True,
            upgrades_to=("3157",),
            role="小件",
            fallback_name="探索者的护臂",
            fallback_price=1600,
        ),
        _rule(
            "4632",
            tags=("mr_def", "spellshield", "component_counter"),
            fit_styles=("ap_burst", "ap_dps"),
            is_component=True,
            upgrades_to=("3102",),
            role="小件",
            fallback_name="翠绿屏障",
            fallback_price=1600,
        ),
        _rule(
            "3035",
            tags=("armor_pen_pct", "component_counter"),
            fit_styles=("ad_crit", "ad_lethality"),
            is_component=True,
            upgrades_to=("3036", "3033", "6694"),
            role="小件",
            fallback_name="最后的轻语",
            fallback_price=1450,
        ),
        _rule(
            "4630",
            tags=("magic_pen_pct", "component_counter"),
            fit_styles=("ap_burst", "ap_dps"),
            is_component=True,
            upgrades_to=("3135", "3137"),
            role="小件",
            fallback_name="枯萎珠宝",
            fallback_price=1100,
        ),
        # ---------------------------------------------- Anti-heal complete items
        _rule(
            "3033",
            tags=("anti_heal", "armor_pen_pct", "style_ad_crit", "enemy_crit_item"),
            fit_styles=("ad_crit", "ad_onhit", "ad_lethality"),
            exclusive_group="pct_armor_pen",
            role="针对",
            fallback_name="凡性的提醒",
            fallback_price=3000,
        ),
        _rule(
            "6609",
            tags=("anti_heal", "style_ad_bruiser"),
            fit_styles=("ad_bruiser", "ad_lethality"),
            exclusive_group="anti_heal",
            role="针对",
            fallback_name="炼金朋克链锯剑",
            fallback_price=3000,
        ),
        _rule(
            "3165",
            tags=("anti_heal", "style_ap", "ability_haste"),
            fit_styles=("ap_burst", "ap_dps", "enchanter"),
            exclusive_group="anti_heal",
            role="针对",
            fallback_name="莫雷洛秘典",
            fallback_price=2850,
        ),
        _rule(
            "3075",
            tags=("anti_heal", "armor_def", "anti_as", "style_tank", "enemy_tank_item", "enemy_armor_item"),
            fit_styles=("tank", "ad_bruiser"),
            exclusive_group="anti_heal",
            role="针对",
            fallback_name="荆棘之甲",
            fallback_price=2450,
        ),
        # ---------------------------------------------- Anti-shield & Penetration
        _rule(
            "6695",
            tags=("anti_shield", "style_ad_lethality"),
            fit_styles=("ad_lethality", "ad_bruiser", "ad_crit"),
            role="针对",
            fallback_name="巨蛇之牙",
            fallback_price=2500,
        ),
        _rule(
            "3036",
            tags=("armor_pen_pct", "anti_hp", "style_ad_crit", "enemy_crit_item"),
            fit_styles=("ad_crit", "ad_lethality"),
            exclusive_group="pct_armor_pen",
            role="针对",
            fallback_name="多米尼克领主的致意",
            fallback_price=3300,
        ),
        _rule(
            "6694",
            tags=("armor_pen_pct", "slow_utility", "style_ad_lethality"),
            fit_styles=("ad_lethality", "ad_bruiser"),
            exclusive_group="pct_armor_pen",
            role="针对",
            fallback_name="赛瑞尔达的怨恨",
            fallback_price=3000,
        ),
        _rule(
            "3071",
            tags=("armor_pen_pct", "anti_hp", "style_ad_bruiser"),
            fit_styles=("ad_bruiser", "ad_lethality", "ad_onhit"),
            exclusive_group="pct_armor_pen",
            role="针对",
            fallback_name="黑色切割者",
            fallback_price=3000,
        ),
        _rule(
            "3302",
            tags=("armor_pen_pct", "magic_pen_pct", "style_ad_onhit", "enemy_as_item"),
            fit_styles=("ad_onhit",),
            exclusive_group="pct_armor_pen",
            role="核心",
            fallback_name="界弓",
            fallback_price=3000,
        ),
        _rule(
            "3135",
            tags=("magic_pen_pct", "style_ap"),
            fit_styles=("ap_burst", "ap_dps"),
            exclusive_group="pct_magic_pen",
            role="针对",
            fallback_name="虚空之杖",
            fallback_price=3000,
        ),
        _rule(
            "3137",
            tags=("magic_pen_pct", "ability_haste", "style_ap"),
            fit_styles=("ap_burst", "ap_dps"),
            exclusive_group="pct_magic_pen",
            role="针对",
            fallback_name="蜕生",
            fallback_price=3000,
        ),
        _rule(
            "8010",
            tags=("magic_pen_pct", "anti_hp", "style_ap", "ap_bruiser"),
            fit_styles=("ap_dps", "ap_burst"),
            exclusive_group="pct_magic_pen",
            role="针对",
            fallback_name="放血者的诅咒",
            fallback_price=2900,
        ),
        # ----------------------------------------------- Anti-HP / Anti-tank DPS
        _rule(
            "3153",
            tags=("anti_hp", "anti_poke_sustain", "lifesteal_vamp", "style_ad_onhit", "enemy_as_item", "enemy_heal_item"),
            fit_styles=("ad_onhit", "ad_bruiser", "ad_crit"),
            role="针对",
            fallback_name="破败王者之刃",
            fallback_price=3200,
        ),
        _rule(
            "6653",
            tags=("anti_hp", "burn_dot", "style_ap"),
            fit_styles=("ap_dps", "ap_burst"),
            role="针对",
            fallback_name="兰德里的折磨",
            fallback_price=3000,
        ),
        _rule(
            "2503",
            tags=("burn_dot", "ability_haste", "style_ap"),
            fit_styles=("ap_dps", "ap_burst"),
            role="核心",
            fallback_name="黯炎火炬",
            fallback_price=2800,
        ),
        _rule(
            "4633",
            tags=("anti_hp", "anti_poke_sustain", "lifesteal_vamp", "hp_stack", "style_ap", "enemy_heal_item"),
            fit_styles=("ap_dps",),
            role="核心",
            fallback_name="裂隙制造者",
            fallback_price=3100,
        ),
        # ---------------------------------------------- Armor / Anti-Crit / AS
        _rule(
            "3143",
            tags=("armor_def", "anti_crit", "slow_utility", "style_tank", "enemy_tank_item", "enemy_armor_item"),
            fit_styles=("tank", "ad_bruiser"),
            role="针对",
            fallback_name="兰顿之兆",
            fallback_price=2700,
        ),
        _rule(
            "3110",
            tags=("armor_def", "anti_as", "ability_haste", "style_tank", "enemy_tank_item", "enemy_armor_item"),
            fit_styles=("tank", "ad_bruiser", "enchanter"),
            team_aura="frozen_heart",
            role="针对",
            fallback_name="冰霜之心",
            fallback_price=2500,
        ),
        _rule(
            "3068",
            tags=("armor_def", "burn_dot", "style_tank", "enemy_tank_item", "enemy_armor_item"),
            fit_styles=("tank",),
            exclusive_group="immolate",
            role="核心",
            fallback_name="日炎圣盾",
            fallback_price=2800,
        ),
        _rule(
            "2502",
            tags=("armor_def", "anti_poke_sustain", "tank_sustain", "style_tank", "enemy_tank_item", "enemy_armor_item", "enemy_heal_item"),
            fit_styles=("tank", "ad_bruiser"),
            role="核心",
            fallback_name="无终恨意",
            fallback_price=2800,
        ),
        _rule(
            "6662",
            tags=("armor_def", "slow_utility", "style_tank", "enemy_tank_item", "enemy_armor_item"),
            fit_styles=("tank", "ad_bruiser"),
            exclusive_group="spellblade",
            role="核心",
            fallback_name="冰脉护手",
            fallback_price=2900,
        ),
        _rule(
            "3742",
            tags=("armor_def", "mobility", "style_tank", "enemy_tank_item", "enemy_armor_item"),
            fit_styles=("tank", "ad_bruiser"),
            role="核心",
            fallback_name="亡者的板甲",
            fallback_price=2900,
        ),
        _rule(
            "6333",
            tags=("armor_def", "burst_mitigation", "lifesteal_vamp", "fighter_mitigation", "style_ad_bruiser", "enemy_armor_item"),
            fit_styles=("ad_bruiser", "ad_lethality"),
            role="保命",
            fallback_name="死亡之舞",
            fallback_price=3300,
        ),
        _rule(
            "3157",
            tags=("armor_def", "stasis", "burst_mitigation", "style_ap", "enemy_armor_item"),
            fit_styles=("ap_burst", "ap_dps"),
            role="保命",
            fallback_name="中娅沙漏",
            fallback_price=3250,
        ),
        # -------------------------------------------------- MR / Anti-AP / Poke
        _rule(
            "2504",
            tags=("mr_def", "anti_poke_sustain", "burst_mitigation", "style_tank", "enemy_tank_item", "enemy_mr_item", "enemy_shield_item"),
            fit_styles=("tank", "ad_bruiser"),
            role="针对",
            fallback_name="败魔",
            fallback_price=2900,
        ),
        _rule(
            "4401",
            tags=("mr_def", "mobility", "style_tank", "enemy_tank_item", "enemy_mr_item"),
            fit_styles=("tank", "ad_bruiser"),
            role="针对",
            fallback_name="自然之力",
            fallback_price=2800,
        ),
        _rule(
            "3065",
            tags=("mr_def", "anti_poke_sustain", "tank_sustain", "fighter_mitigation", "heal_shield_amp", "style_tank", "enemy_tank_item", "enemy_mr_item", "enemy_heal_item"),
            fit_styles=("tank", "ad_bruiser", "ap_dps"),
            role="针对",
            fallback_name="振奋盔甲",
            fallback_price=2700,
        ),
        _rule(
            "6664",
            tags=("mr_def", "burn_dot", "style_tank", "enemy_tank_item", "enemy_mr_item"),
            fit_styles=("tank",),
            exclusive_group="immolate",
            role="核心",
            fallback_name="璀璨回响",
            fallback_price=2800,
        ),
        _rule(
            "8020",
            tags=("mr_def", "ap_team_amp", "style_tank", "enemy_tank_item", "enemy_mr_item"),
            fit_styles=("tank", "ap_dps"),
            team_aura="abyssal_mask",
            role="针对",
            fallback_name="深渊面具",
            fallback_price=2650,
        ),
        _rule(
            "6665",
            tags=("armor_def", "mr_def", "style_tank", "enemy_tank_item", "enemy_armor_item", "enemy_mr_item"),
            fit_styles=("tank", "ad_bruiser", "ad_onhit"),
            role="保命",
            fallback_name="千变者贾修",
            fallback_price=3200,
        ),
        _rule(
            "3156",
            tags=("mr_def", "burst_mitigation", "anti_burst_shield", "lifesteal_vamp", "fighter_mitigation", "style_ad_bruiser", "enemy_mr_item", "enemy_shield_item"),
            fit_styles=("ad_bruiser", "ad_lethality", "ad_crit", "ad_onhit"),
            exclusive_group="lifeline",
            role="保命",
            fallback_name="玛莫提乌斯之噬",
            fallback_price=3100,
        ),
        _rule(
            "3091",
            tags=("mr_def", "tenacity", "style_ad_onhit", "enemy_as_item", "enemy_mr_item"),
            fit_styles=("ad_onhit", "ad_bruiser"),
            role="针对",
            fallback_name="智慧末刃",
            fallback_price=2800,
        ),
        _rule(
            "3102",
            tags=("mr_def", "spellshield", "burst_mitigation", "style_ap", "enemy_mr_item"),
            fit_styles=("ap_burst", "ap_dps"),
            exclusive_group="spellshield",
            role="保命",
            fallback_name="女妖面纱",
            fallback_price=3000,
        ),
        _rule(
            "3814",
            tags=("spellshield", "burst_mitigation", "style_ad_lethality"),
            fit_styles=("ad_lethality", "ad_bruiser"),
            exclusive_group="spellshield",
            role="保命",
            fallback_name="夜之锋刃",
            fallback_price=3000,
        ),
        # ------------------------------------------- Survival / CC / Anti-poke
        _rule(
            "3139",
            tags=("qss", "mr_def", "anti_poke_sustain", "style_ad_crit", "enemy_mr_item"),
            # Strictly squishy AD carries / assassins (when suppression forces QSS), never bruisers/tanks.
            fit_styles=("ad_crit", "ad_onhit", "ad_lethality"),
            role="保命",
            fallback_name="水银弯刀",
            fallback_price=3200,
        ),
        _rule(
            "3053",
            tags=("tenacity", "burst_mitigation", "anti_burst_shield", "fighter_mitigation", "hp_stack", "style_ad_bruiser", "enemy_shield_item"),
            fit_styles=("ad_bruiser",),
            exclusive_group="lifeline",
            role="保命",
            fallback_name="斯特拉克的挑战护手",
            fallback_price=3200,
        ),
        _rule(
            "6673",
            tags=("burst_mitigation", "anti_burst_shield", "style_ad_crit", "enemy_crit_item", "enemy_shield_item"),
            fit_styles=("ad_crit", "ad_onhit"),
            exclusive_group="lifeline",
            role="保命",
            fallback_name="不朽盾弓",
            fallback_price=3000,
        ),
        _rule(
            "3083",
            tags=("anti_poke_sustain", "tank_sustain", "hp_stack", "style_tank", "enemy_tank_item", "enemy_heal_item"),
            fit_styles=("tank",),
            role="针对",
            fallback_name="狂徒铠甲",
            fallback_price=3100,
        ),
        _rule(
            "3084",
            tags=("hp_stack", "style_tank", "enemy_tank_item"),
            fit_styles=("tank", "ad_bruiser"),
            role="核心",
            fallback_name="心之钢",
            fallback_price=3000,
        ),
        _rule(
            "2501",
            tags=("hp_stack", "style_ad_bruiser", "enemy_tank_item"),
            fit_styles=("ad_bruiser", "tank"),
            role="核心",
            fallback_name="霸王血铠",
            fallback_price=3300,
        ),
        _rule(
            "2525",
            tags=("tenacity", "hp_stack", "style_tank"),
            fit_styles=("tank", "ad_bruiser"),
            role="保命",
            fallback_name="原生质护带",
            fallback_price=2600,
        ),
        _rule(
            "3072",
            tags=("anti_poke_sustain", "lifesteal_vamp", "burst_mitigation", "style_ad_crit", "enemy_heal_item"),
            fit_styles=("ad_crit", "ad_onhit", "ad_lethality"),
            role="保命",
            fallback_name="饮血剑",
            fallback_price=3400,
        ),
        _rule(
            "6610",
            tags=("anti_poke_sustain", "lifesteal_vamp", "style_ad_bruiser", "enemy_heal_item"),
            fit_styles=("ad_bruiser",),
            role="核心",
            fallback_name="焚天",
            fallback_price=3100,
        ),
        _rule(
            "2517",
            tags=("anti_poke_sustain", "lifesteal_vamp", "tenacity", "style_ad_bruiser", "enemy_heal_item"),
            fit_styles=("ad_bruiser",),
            role="核心",
            fallback_name="无穷饥渴",
            fallback_price=3100,
        ),
        _rule(
            "3222",
            tags=("qss", "heal_shield_amp", "style_enchanter", "enemy_heal_item"),
            fit_styles=("enchanter",),
            role="针对",
            fallback_name="米凯尔的祝福",
            fallback_price=2300,
        ),
        # --------------------------------------------------- Enchanter / Auras
        _rule(
            "3190",
            tags=("armor_def", "mr_def", "burst_mitigation", "style_tank", "style_enchanter", "enemy_shield_item"),
            fit_styles=("tank", "enchanter"),
            team_aura="locket",
            role="保命",
            fallback_name="钢铁烈阳之匣",
            fallback_price=2200,
        ),
        _rule(
            "3107",
            tags=("heal_shield_amp", "anti_poke_sustain", "style_enchanter", "enemy_heal_item"),
            fit_styles=("enchanter", "tank"),
            team_aura="redemption",
            role="核心",
            fallback_name="救赎",
            fallback_price=2300,
        ),
        _rule(
            "6617",
            tags=("heal_shield_amp", "style_enchanter", "enemy_heal_item", "enemy_shield_item"),
            fit_styles=("enchanter",),
            role="核心",
            fallback_name="月石再生器",
            fallback_price=2200,
        ),
        _rule(
            "6620",
            tags=("heal_shield_amp", "style_enchanter", "enemy_heal_item"),
            fit_styles=("enchanter",),
            role="核心",
            fallback_name="海力亚的回响",
            fallback_price=2200,
        ),
        _rule(
            "6621",
            tags=("heal_shield_amp", "style_enchanter", "enemy_heal_item", "enemy_shield_item"),
            fit_styles=("enchanter",),
            role="核心",
            fallback_name="黎明核心",
            fallback_price=2500,
        ),
        _rule(
            "3504",
            tags=("heal_shield_amp", "style_enchanter", "enemy_shield_item"),
            fit_styles=("enchanter",),
            team_aura="ardent",
            role="核心",
            fallback_name="炽热香炉",
            fallback_price=2200,
        ),
        _rule(
            "6616",
            tags=("heal_shield_amp", "style_enchanter"),
            fit_styles=("enchanter",),
            team_aura="sofw",
            role="核心",
            fallback_name="流水法杖",
            fallback_price=2250,
        ),
        _rule(
            "2065",
            tags=("mobility", "style_enchanter"),
            fit_styles=("enchanter",),
            team_aura="shurelya",
            role="核心",
            fallback_name="舒瑞娅的战歌",
            fallback_price=2200,
        ),
        _rule(
            "3050",
            tags=("armor_def", "mr_def", "style_tank"),
            fit_styles=("tank",),
            team_aura="zeke",
            role="核心",
            fallback_name="基克的聚合",
            fallback_price=2200,
        ),
        # ------------------------------------------- Key Core DPS & Tear / Hydra
        _rule(
            "3031",
            tags=("style_ad_crit", "crit_core", "enemy_crit_item"),
            fit_styles=("ad_crit",),
            role="核心",
            fallback_name="无尽之刃",
            fallback_price=3500,
        ),
        _rule(
            "3032",
            tags=("style_ad_crit", "crit_core", "enemy_crit_item", "enemy_as_item"),
            fit_styles=("ad_crit",),
            role="核心",
            fallback_name="育恩塔尔荒野箭",
            fallback_price=3000,
        ),
        _rule(
            "6676",
            tags=("style_ad_crit", "style_ad_lethality", "enemy_crit_item"),
            fit_styles=("ad_crit", "ad_lethality"),
            role="核心",
            fallback_name="收集者",
            fallback_price=3000,
        ),
        _rule(
            "3085",
            tags=("style_ad_crit", "style_ad_onhit", "enemy_crit_item", "enemy_as_item"),
            fit_styles=("ad_crit", "ad_onhit"),
            role="核心",
            fallback_name="卢安娜的飓风",
            fallback_price=2650,
        ),
        _rule(
            "3094",
            tags=("style_ad_crit", "enemy_crit_item", "enemy_as_item"),
            fit_styles=("ad_crit",),
            role="核心",
            fallback_name="疾射火炮",
            fallback_price=2650,
        ),
        _rule(
            "3046",
            tags=("style_ad_crit", "enemy_crit_item", "enemy_as_item"),
            fit_styles=("ad_crit",),
            role="核心",
            fallback_name="幻影之舞",
            fallback_price=2650,
        ),
        _rule(
            "6675",
            tags=("style_ad_crit", "ability_haste", "enemy_crit_item", "enemy_as_item"),
            fit_styles=("ad_crit",),
            role="核心",
            fallback_name="纳沃利烁刃",
            fallback_price=2650,
        ),
        _rule(
            "6672",
            tags=("style_ad_onhit", "style_ad_crit", "enemy_as_item"),
            fit_styles=("ad_onhit", "ad_crit"),
            role="核心",
            fallback_name="海妖杀手",
            fallback_price=3000,
        ),
        _rule(
            "3124",
            tags=("style_ad_onhit", "enemy_as_item"),
            fit_styles=("ad_onhit",),
            role="核心",
            fallback_name="鬼索的狂暴之刃",
            fallback_price=3000,
        ),
        _rule(
            "3089",
            tags=("style_ap", "ap_cap"),
            fit_styles=("ap_burst", "ap_dps"),
            role="核心",
            fallback_name="灭世者的死亡之帽",
            fallback_price=3500,
        ),
        _rule(
            "4645",
            tags=("style_ap", "crit_core", "magic_pen_flat"),
            fit_styles=("ap_burst", "ap_dps"),
            role="核心",
            fallback_name="影焰",
            fallback_price=3200,
        ),
        _rule(
            "3118",
            tags=("style_ap", "ability_haste"),
            fit_styles=("ap_burst", "ap_dps"),
            role="核心",
            fallback_name="残疫",
            fallback_price=2700,
        ),
        _rule(
            "6655",
            tags=("style_ap", "ability_haste"),
            fit_styles=("ap_burst",),
            role="核心",
            fallback_name="卢登的回声",
            fallback_price=2750,
        ),
        _rule(
            "3116",
            tags=("style_ap", "slow_utility"),
            fit_styles=("ap_dps", "ap_burst"),
            role="核心",
            fallback_name="瑞莱的冰晶节杖",
            fallback_price=2600,
        ),
        _rule(
            "3115",
            tags=("style_ap", "style_ad_onhit", "enemy_as_item"),
            fit_styles=("ap_dps", "ad_onhit"),
            role="核心",
            fallback_name="纳什之牙",
            fallback_price=2900,
        ),
        _rule(
            "3003",
            tags=("style_ap", "ability_haste", "burst_mitigation"),
            fit_styles=("ap_burst", "ap_dps"),
            exclusive_group="lifeline",
            role="核心",
            fallback_name="大天使之杖",
            fallback_price=2900,
        ),
        _rule(
            "3040",
            tags=("style_ap", "ability_haste", "burst_mitigation", "enemy_shield_item"),
            fit_styles=("ap_burst", "ap_dps"),
            exclusive_group="lifeline",
            role="核心",
            fallback_name="炽天使之拥",
            fallback_price=2900,
        ),
        _rule(
            "3004",
            tags=("style_ad_lethality", "style_ad_onhit"),
            fit_styles=("ad_lethality", "ad_onhit", "ad_crit"),
            exclusive_group="tear",
            role="核心",
            fallback_name="魔宗",
            fallback_price=2900,
        ),
        _rule(
            "3042",
            tags=("style_ad_lethality", "style_ad_onhit"),
            fit_styles=("ad_lethality", "ad_onhit", "ad_crit"),
            exclusive_group="tear",
            role="核心",
            fallback_name="魔切",
            fallback_price=2900,
        ),
        _rule(
            "3119",
            tags=("style_tank", "tank_sustain", "hp_stack"),
            fit_styles=("tank",),
            exclusive_group="tear",
            role="核心",
            fallback_name="凛冬之临",
            fallback_price=2400,
        ),
        _rule(
            "3121",
            tags=("style_tank", "tank_sustain", "hp_stack", "enemy_shield_item"),
            fit_styles=("tank",),
            exclusive_group="tear",
            role="核心",
            fallback_name="末日寒冬",
            fallback_price=2400,
        ),
        _rule(
            "3074",
            tags=("style_ad_bruiser", "anti_poke_sustain", "lifesteal_vamp", "enemy_heal_item"),
            fit_styles=("ad_bruiser",),
            exclusive_group="hydra",
            role="核心",
            fallback_name="贪欲九头蛇",
            fallback_price=3300,
        ),
        _rule(
            "3748",
            tags=("style_ad_bruiser", "hp_stack"),
            fit_styles=("ad_bruiser", "tank"),
            exclusive_group="hydra",
            role="核心",
            fallback_name="巨型九头蛇",
            fallback_price=3300,
        ),
        _rule(
            "6631",
            tags=("style_ad_bruiser", "slow_utility"),
            fit_styles=("ad_bruiser",),
            exclusive_group="hydra",
            role="核心",
            fallback_name="挺进破坏者",
            fallback_price=3300,
        ),
        _rule(
            "6698",
            tags=("style_ad_lethality",),
            fit_styles=("ad_lethality",),
            exclusive_group="hydra",
            role="核心",
            fallback_name="亵渎九头蛇",
            fallback_price=2850,
        ),
        _rule(
            "3078",
            tags=("style_ad_bruiser",),
            fit_styles=("ad_bruiser", "ad_onhit"),
            exclusive_group="spellblade",
            role="核心",
            fallback_name="三相之力",
            fallback_price=3333,
        ),
        _rule(
            "3100",
            tags=("style_ap",),
            fit_styles=("ap_burst",),
            exclusive_group="spellblade",
            role="核心",
            fallback_name="巫妖之祸",
            fallback_price=2900,
        ),
        _rule(
            "6692",
            tags=("style_ad_bruiser", "style_ad_lethality", "enemy_shield_item"),
            fit_styles=("ad_bruiser", "ad_lethality"),
            role="核心",
            fallback_name="星蚀",
            fallback_price=2900,
        ),
        _rule(
            "3142",
            tags=("style_ad_lethality", "mobility"),
            fit_styles=("ad_lethality",),
            role="核心",
            fallback_name="幽梦之灵",
            fallback_price=2800,
        ),
        _rule(
            "6696",
            tags=("style_ad_lethality", "ability_haste"),
            fit_styles=("ad_lethality",),
            role="核心",
            fallback_name="公理圆弧",
            fallback_price=2750,
        ),
        _rule(
            "126697",
            tags=("style_ad_lethality", "ability_haste"),
            fit_styles=("ad_lethality",),
            role="核心",
            fallback_name="狂妄",
            fallback_price=2950,
        ),
        _rule(
            "3161",
            tags=("style_ad_bruiser", "ability_haste"),
            fit_styles=("ad_bruiser",),
            role="核心",
            fallback_name="朔极之矛",
            fallback_price=3100,
        ),
        _rule(
            "123430",
            tags=("style_ap", "style_ad_crit", "crit_core"),
            fit_styles=("ap_burst", "ap_dps", "ad_crit"),
            role="核心",
            fallback_name="毁坏仪式",
            fallback_price=3000,
        ),
        _rule(
            "4646",
            tags=("style_ap", "magic_pen_flat", "burst_kill", "mobility"),
            fit_styles=("ap_burst",),
            role="核心",
            fallback_name="风暴狂涌",
            fallback_price=2800,
        ),
        _rule(
            "6699",
            tags=("style_ad_lethality", "burst_kill", "slow_utility"),
            fit_styles=("ad_lethality",),
            role="核心",
            fallback_name="电震涡流剑",
            fallback_price=3000,
        ),
        _rule(
            "3179",
            tags=("style_ad_lethality", "aram_low_value"),
            fit_styles=("ad_lethality",),
            role="针对",
            fallback_name="黯影阔剑",
            fallback_price=2800,
        ),
    ]
)

# Curated ARAM champion traits keyed by Riot alias (case-insensitive).
# Champions not listed here automatically fall back to tags + core_builds.
_CHAMPION_TRAITS_RAW: dict[str, dict[str, object]] = {
    # Heavy healers / drain tanks
    "aatrox": {"ad": 0.95, "ap": 0.05, "style": "ad_bruiser", "heal": 1.0, "frontline": True, "tank": 0.55},
    "drmundo": {"ad": 0.7, "ap": 0.3, "style": "tank", "heal": 1.0, "frontline": True, "tank": 0.95},
    "soraka": {"ad": 0.05, "ap": 0.95, "style": "enchanter", "heal": 1.0, "cc": 0.4},
    "vladimir": {"ad": 0.05, "ap": 0.95, "style": "ap_dps", "heal": 0.95, "burst": 0.7, "tank": 0.35},
    "swain": {"ad": 0.05, "ap": 0.95, "style": "ap_dps", "heal": 0.9, "frontline": True, "tank": 0.55, "aoe_ah": True},
    "sylas": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "heal": 0.85, "burst": 0.75, "tank": 0.35},
    "warwick": {"ad": 0.6, "ap": 0.4, "style": "ad_bruiser", "heal": 0.95, "cc": 0.6, "frontline": True, "tank": 0.65},
    "briar": {"ad": 0.95, "ap": 0.05, "style": "ad_bruiser", "heal": 0.95, "burst": 0.65, "frontline": True, "tank": 0.5},
    "zac": {"ad": 0.05, "ap": 0.95, "style": "tank", "heal": 0.85, "cc": 0.9, "frontline": True, "tank": 0.9},
    "fiora": {"ad": 0.95, "ap": 0.05, "style": "ad_bruiser", "heal": 0.8, "tank": 0.4},
    "darius": {"ad": 0.95, "ap": 0.05, "style": "ad_bruiser", "heal": 0.75, "frontline": True, "tank": 0.65},
    "illaoi": {"ad": 0.95, "ap": 0.05, "style": "ad_bruiser", "heal": 0.85, "frontline": True, "tank": 0.65},
    "olaf": {"ad": 0.95, "ap": 0.05, "style": "ad_bruiser", "heal": 0.8, "frontline": True, "tank": 0.55},
    "redkayn": {"ad": 0.95, "ap": 0.05, "style": "ad_bruiser", "heal": 0.85, "frontline": True, "tank": 0.55},
    "kayn": {"ad": 0.95, "ap": 0.05, "style": "ad_bruiser", "allowed": ("ad_bruiser", "ad_lethality"), "heal": 0.65, "burst": 0.7},
    "trundle": {"ad": 0.95, "ap": 0.05, "style": "ad_bruiser", "heal": 0.75, "frontline": True, "tank": 0.65},
    "maokai": {"ad": 0.05, "ap": 0.95, "style": "tank", "allowed": ("tank", "ap_dps"), "hybrid": True, "heal": 0.8, "cc": 0.85, "frontline": True, "tank": 0.85, "aoe_ah": True},
    "yuumi": {"ad": 0.05, "ap": 0.95, "style": "enchanter", "heal": 0.85, "shield": 0.75},
    "sona": {"ad": 0.05, "ap": 0.95, "style": "enchanter", "heal": 0.85, "shield": 0.8},
    "nami": {"ad": 0.05, "ap": 0.95, "style": "enchanter", "heal": 0.8, "cc": 0.65},
    "milio": {"ad": 0.05, "ap": 0.95, "style": "enchanter", "heal": 0.85, "shield": 0.8},
    "seraphine": {"ad": 0.05, "ap": 0.95, "style": "enchanter", "allowed": ("enchanter", "ap_dps", "ap_burst"), "heal": 0.75, "shield": 0.8, "cc": 0.7, "poke": 0.75, "aoe_ah": True},
    "senna": {"ad": 0.95, "ap": 0.05, "style": "ad_crit", "allowed": ("ad_crit", "ad_lethality"), "heal": 0.65, "poke": 0.7, "crit": 0.75},
    "nilah": {"ad": 0.95, "ap": 0.05, "style": "ad_crit", "heal": 0.75, "crit": 0.85, "shield": 0.4},
    "samira": {"ad": 0.95, "ap": 0.05, "style": "ad_crit", "heal": 0.65, "crit": 0.9, "burst": 0.75},
    "viego": {"ad": 0.92, "ap": 0.08, "style": "ad_bruiser", "allowed": ("ad_bruiser", "ad_crit"), "heal": 0.6, "crit": 0.55},
    "belveth": {"ad": 0.9, "ap": 0.1, "style": "ad_onhit", "as": 0.95, "heal": 0.45},
    "masteryi": {"ad": 0.95, "ap": 0.05, "style": "ad_onhit", "as": 0.95, "burst": 0.65},
    "gwen": {"ad": 0.1, "ap": 0.9, "style": "ap_dps", "heal": 0.7, "as": 0.6, "tank": 0.35},
    "volibear": {"ad": 0.55, "ap": 0.45, "style": "tank", "allowed": ("tank", "ad_bruiser", "ap_dps"), "hybrid": True, "heal": 0.75, "shield": 0.65, "frontline": True, "tank": 0.8},
    "nunu": {"ad": 0.05, "ap": 0.95, "style": "tank", "allowed": ("tank", "ap_burst"), "hybrid": True, "heal": 0.75, "cc": 0.7, "frontline": True, "tank": 0.75},
    "renata": {"ad": 0.05, "ap": 0.95, "style": "enchanter", "shield": 0.7, "cc": 0.75},
    # Heavy shielders
    "karma": {"ad": 0.05, "ap": 0.95, "style": "enchanter", "allowed": ("enchanter", "ap_burst"), "shield": 0.95, "poke": 0.8, "heal": 0.4},
    "lulu": {"ad": 0.05, "ap": 0.95, "style": "enchanter", "shield": 0.95, "cc": 0.65},
    "janna": {"ad": 0.05, "ap": 0.95, "style": "enchanter", "shield": 0.9, "heal": 0.6, "cc": 0.6},
    "ivern": {"ad": 0.05, "ap": 0.95, "style": "enchanter", "shield": 0.9, "cc": 0.6},
    "tahmkench": {"ad": 0.25, "ap": 0.75, "style": "tank", "shield": 0.95, "heal": 0.6, "frontline": True, "tank": 0.95, "cc": 0.65},
    "mordekaiser": {"ad": 0.1, "ap": 0.9, "style": "ap_dps", "shield": 0.85, "heal": 0.45, "frontline": True, "tank": 0.65},
    "sett": {"ad": 0.95, "ap": 0.05, "style": "ad_bruiser", "shield": 0.9, "frontline": True, "tank": 0.7, "cc": 0.6},
    "shen": {"ad": 0.45, "ap": 0.55, "style": "tank", "shield": 0.85, "frontline": True, "tank": 0.9, "cc": 0.65},
    "skarner": {"ad": 0.8, "ap": 0.2, "style": "tank", "shield": 0.7, "frontline": True, "tank": 0.9, "cc": 0.85},
    "riven": {"ad": 0.95, "ap": 0.05, "style": "ad_bruiser", "shield": 0.75, "burst": 0.7, "cc": 0.55},
    "ambessa": {"ad": 0.95, "ap": 0.05, "style": "ad_bruiser", "shield": 0.75, "burst": 0.7},
    "vi": {"ad": 0.95, "ap": 0.05, "style": "ad_bruiser", "shield": 0.65, "cc": 0.85, "frontline": True, "tank": 0.55},
    "leeSin": {"ad": 0.95, "ap": 0.05, "style": "ad_bruiser", "allowed": ("ad_bruiser", "ad_lethality"), "shield": 0.6, "burst": 0.65},
    "leesin": {"ad": 0.95, "ap": 0.05, "style": "ad_bruiser", "allowed": ("ad_bruiser", "ad_lethality"), "shield": 0.6, "burst": 0.65},
    "orianna": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "shield": 0.7, "poke": 0.75, "cc": 0.65},
    "lux": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "shield": 0.7, "poke": 0.9, "cc": 0.65, "burst": 0.75},
    "taric": {"ad": 0.35, "ap": 0.65, "style": "tank", "allowed": ("tank", "enchanter"), "heal": 0.8, "shield": 0.75, "frontline": True, "tank": 0.8, "cc": 0.65},
    "udyr": {"ad": 0.4, "ap": 0.6, "style": "tank", "allowed": ("tank", "ap_dps", "ad_bruiser"), "hybrid": True, "shield": 0.75, "heal": 0.55, "frontline": True, "tank": 0.85},
    # Hybrid / Multi-build champions (very important in ARAM Mayhem)
    "malphite": {"ad": 0.15, "ap": 0.85, "style": "tank", "allowed": ("tank", "ap_burst"), "hybrid": True, "frontline": True, "tank": 0.8, "cc": 0.85, "burst": 0.65},
    "kaisa": {"ad": 0.6, "ap": 0.4, "style": "ad_onhit", "allowed": ("ad_onhit", "ad_crit", "ap_burst"), "hybrid": True, "as": 0.8, "poke": 0.6, "burst": 0.65},
    "kogmaw": {"ad": 0.45, "ap": 0.55, "style": "ad_onhit", "allowed": ("ad_onhit", "ap_burst"), "hybrid": True, "as": 0.9, "poke": 0.65},
    "varus": {"ad": 0.75, "ap": 0.25, "style": "ad_lethality", "allowed": ("ad_lethality", "ad_onhit", "ap_burst"), "hybrid": True, "poke": 0.85, "as": 0.6, "cc": 0.65},
    "lucian": {"ad": 0.8, "ap": 0.2, "style": "ad_crit", "allowed": ("ad_crit", "ap_burst"), "hybrid": True, "crit": 0.8, "burst": 0.7},
    "twitch": {"ad": 0.8, "ap": 0.2, "style": "ad_crit", "allowed": ("ad_crit", "ad_onhit", "ap_dps"), "hybrid": True, "crit": 0.85, "as": 0.85},
    "kayle": {"ad": 0.3, "ap": 0.7, "style": "ap_dps", "allowed": ("ap_dps", "ad_onhit"), "hybrid": True, "as": 0.85, "heal": 0.45},
    "ezreal": {"ad": 0.75, "ap": 0.25, "style": "ad_lethality", "allowed": ("ad_lethality", "ad_bruiser", "ap_burst"), "hybrid": True, "poke": 0.9},
    "missfortune": {"ad": 0.85, "ap": 0.15, "style": "ad_crit", "allowed": ("ad_crit", "ad_lethality", "ap_burst"), "hybrid": True, "crit": 0.75, "poke": 0.7, "aoe_ah": True},
    "shaco": {"ad": 0.35, "ap": 0.65, "style": "ap_burst", "allowed": ("ap_burst", "ad_lethality"), "hybrid": True, "cc": 0.6, "burst": 0.75},
    "shyvana": {"ad": 0.35, "ap": 0.65, "style": "ap_burst", "allowed": ("ap_burst", "ad_bruiser", "tank"), "hybrid": True, "poke": 0.75, "tank": 0.45},
    "gragas": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "allowed": ("ap_burst", "tank"), "hybrid": True, "cc": 0.75, "burst": 0.75, "frontline": True, "tank": 0.55},
    "chogath": {"ad": 0.15, "ap": 0.85, "style": "tank", "allowed": ("tank", "ap_burst"), "hybrid": True, "frontline": True, "tank": 0.95, "cc": 0.75},
    "amumu": {"ad": 0.05, "ap": 0.95, "style": "tank", "allowed": ("tank", "ap_burst"), "hybrid": True, "frontline": True, "tank": 0.85, "cc": 0.95},
    "galio": {"ad": 0.05, "ap": 0.95, "style": "tank", "allowed": ("tank", "ap_burst"), "hybrid": True, "frontline": True, "tank": 0.8, "cc": 0.85},
    "nasus": {"ad": 0.75, "ap": 0.25, "style": "ad_bruiser", "allowed": ("ad_bruiser", "tank", "ap_burst"), "hybrid": True, "heal": 0.7, "frontline": True, "tank": 0.75},
    "twistedfate": {"ad": 0.35, "ap": 0.65, "style": "ap_burst", "allowed": ("ap_burst", "ad_onhit"), "hybrid": True, "cc": 0.75, "poke": 0.65},
    "katarina": {"ad": 0.25, "ap": 0.75, "style": "ap_burst", "allowed": ("ap_burst", "ad_onhit", "ad_bruiser"), "hybrid": True, "burst": 0.85},
    "jax": {"ad": 0.7, "ap": 0.3, "style": "ad_bruiser", "allowed": ("ad_bruiser", "ap_burst"), "hybrid": True, "as": 0.7, "frontline": True, "tank": 0.55},
    "blitzcrank": {"ad": 0.2, "ap": 0.8, "style": "tank", "allowed": ("tank", "ap_burst"), "hybrid": True, "frontline": True, "tank": 0.75, "cc": 0.9, "shield": 0.5},
    "jarvaniv": {"ad": 0.9, "ap": 0.1, "style": "ad_bruiser", "allowed": ("ad_bruiser", "tank", "ad_lethality"), "frontline": True, "tank": 0.6, "cc": 0.75},
    "sion": {"ad": 0.85, "ap": 0.15, "style": "tank", "allowed": ("tank", "ad_lethality"), "frontline": True, "tank": 0.95, "cc": 0.85, "shield": 0.6},
    # Pure crit & attack-speed threats
    "jinx": {"ad": 0.95, "ap": 0.05, "style": "ad_crit", "crit": 1.0, "as": 0.95},
    "caitlyn": {"ad": 0.95, "ap": 0.05, "style": "ad_crit", "allowed": ("ad_crit", "ad_lethality"), "crit": 0.95, "poke": 0.7},
    "yasuo": {"ad": 0.92, "ap": 0.08, "style": "ad_crit", "allowed": ("ad_crit", "ad_bruiser"), "crit": 1.0, "as": 0.85, "shield": 0.45},
    "yone": {"ad": 0.75, "ap": 0.25, "style": "ad_crit", "allowed": ("ad_crit", "ad_bruiser"), "crit": 1.0, "as": 0.85, "shield": 0.45},
    "tryndamere": {"ad": 0.95, "ap": 0.05, "style": "ad_crit", "crit": 1.0, "as": 0.85, "heal": 0.5},
    "tristana": {"ad": 0.95, "ap": 0.05, "style": "ad_crit", "crit": 0.95, "as": 0.9, "burst": 0.65},
    "draven": {"ad": 0.95, "ap": 0.05, "style": "ad_crit", "crit": 0.95, "burst": 0.7},
    "aphelios": {"ad": 0.95, "ap": 0.05, "style": "ad_crit", "crit": 0.95, "as": 0.85},
    "xayah": {"ad": 0.95, "ap": 0.05, "style": "ad_crit", "crit": 0.95, "as": 0.8},
    "sivir": {"ad": 0.95, "ap": 0.05, "style": "ad_crit", "crit": 0.95, "as": 0.85},
    "jhin": {"ad": 0.95, "ap": 0.05, "style": "ad_crit", "allowed": ("ad_crit", "ad_lethality"), "crit": 0.9, "poke": 0.65},
    "zeri": {"ad": 0.8, "ap": 0.2, "style": "ad_crit", "crit": 0.9, "as": 0.9},
    "yunara": {"ad": 0.9, "ap": 0.1, "style": "ad_crit", "allowed": ("ad_crit", "ad_onhit"), "crit": 0.85, "as": 0.9},
    "vayne": {"ad": 0.95, "ap": 0.05, "style": "ad_onhit", "as": 0.95, "crit": 0.4},
    "kalista": {"ad": 0.95, "ap": 0.05, "style": "ad_onhit", "as": 0.95},
    "ashe": {"ad": 0.9, "ap": 0.1, "style": "ad_onhit", "allowed": ("ad_onhit", "ad_crit"), "as": 0.85, "crit": 0.65, "cc": 0.8, "poke": 0.7},
    "kindred": {"ad": 0.95, "ap": 0.05, "style": "ad_crit", "allowed": ("ad_crit", "ad_onhit"), "crit": 0.85, "as": 0.85},
    "akshan": {"ad": 0.95, "ap": 0.05, "style": "ad_onhit", "allowed": ("ad_onhit", "ad_crit"), "as": 0.8, "crit": 0.7, "burst": 0.65},
    "graves": {"ad": 0.95, "ap": 0.05, "style": "ad_crit", "allowed": ("ad_crit", "ad_lethality"), "crit": 0.85, "burst": 0.75},
    "gangplank": {"ad": 0.9, "ap": 0.1, "style": "ad_crit", "crit": 0.9, "burst": 0.8},
    "corki": {"ad": 0.85, "ap": 0.15, "style": "ad_crit", "allowed": ("ad_crit", "ad_lethality"), "crit": 0.8, "poke": 0.75},
    "smolder": {"ad": 0.85, "ap": 0.15, "style": "ad_crit", "allowed": ("ad_crit", "ad_bruiser"), "poke": 0.75},
    # Heavy CC / Engage tanks
    "nautilus": {"ad": 0.1, "ap": 0.9, "style": "tank", "frontline": True, "tank": 0.9, "cc": 1.0, "shield": 0.55},
    "leona": {"ad": 0.1, "ap": 0.9, "style": "tank", "frontline": True, "tank": 0.95, "cc": 1.0},
    "alistar": {"ad": 0.1, "ap": 0.9, "style": "tank", "frontline": True, "tank": 0.95, "cc": 0.95, "heal": 0.45},
    "rell": {"ad": 0.1, "ap": 0.9, "style": "tank", "frontline": True, "tank": 0.9, "cc": 0.95, "shield": 0.5},
    "ornn": {"ad": 0.3, "ap": 0.7, "style": "tank", "frontline": True, "tank": 1.0, "cc": 0.9},
    "sejuani": {"ad": 0.25, "ap": 0.75, "style": "tank", "frontline": True, "tank": 0.95, "cc": 0.95},
    "braum": {"ad": 0.2, "ap": 0.8, "style": "tank", "frontline": True, "tank": 0.9, "cc": 0.85},
    "thresh": {"ad": 0.2, "ap": 0.8, "style": "tank", "frontline": True, "tank": 0.8, "cc": 0.9, "shield": 0.5},
    "rammus": {"ad": 0.15, "ap": 0.85, "style": "tank", "frontline": True, "tank": 0.95, "cc": 0.85},
    "poppy": {"ad": 0.9, "ap": 0.1, "style": "tank", "frontline": True, "tank": 0.9, "cc": 0.8, "shield": 0.5},
    "ksante": {"ad": 0.9, "ap": 0.1, "style": "tank", "frontline": True, "tank": 0.95, "cc": 0.8, "shield": 0.55},
    "morgana": {"ad": 0.05, "ap": 0.95, "style": "ap_dps", "cc": 0.95, "shield": 0.55, "aoe_ah": True},
    "lissandra": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "cc": 0.95, "burst": 0.75},
    "malzahar": {"ad": 0.05, "ap": 0.95, "style": "ap_dps", "cc": 0.9, "aoe_ah": True},
    "annie": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "cc": 0.85, "burst": 0.85},
    "veigar": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "cc": 0.85, "burst": 0.85},
    "neeko": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "cc": 0.85, "burst": 0.8},
    "fiddlesticks": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "cc": 0.85, "heal": 0.65, "burst": 0.8},
    # Heavy Poke & AoE Anti-Heal carriers
    "brand": {"ad": 0.05, "ap": 0.95, "style": "ap_dps", "poke": 0.75, "aoe_ah": True, "burst": 0.7},
    "lillia": {"ad": 0.05, "ap": 0.95, "style": "ap_dps", "cc": 0.75, "aoe_ah": True, "heal": 0.5},
    "zyra": {"ad": 0.05, "ap": 0.95, "style": "ap_dps", "poke": 0.85, "cc": 0.7, "aoe_ah": True},
    "karthus": {"ad": 0.05, "ap": 0.95, "style": "ap_dps", "aoe_ah": True, "burst": 0.75},
    "cassiopeia": {"ad": 0.05, "ap": 0.95, "style": "ap_dps", "aoe_ah": True, "cc": 0.7, "heal": 0.45},
    "xerath": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "poke": 1.0, "cc": 0.55},
    "ziggs": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "poke": 0.95, "aoe_ah": True},
    "velkoz": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "poke": 0.95},
    "hwei": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "poke": 0.9, "cc": 0.65, "aoe_ah": True},
    "mel": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "poke": 0.85, "burst": 0.75},
    "zoe": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "poke": 0.95, "burst": 0.9, "cc": 0.7},
    "nidalee": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "poke": 0.9, "heal": 0.55, "burst": 0.75},
    "jayce": {"ad": 0.92, "ap": 0.08, "style": "ad_lethality", "poke": 0.9, "burst": 0.8},
    "teemo": {"ad": 0.1, "ap": 0.9, "style": "ap_dps", "poke": 0.75, "aoe_ah": True},
    "aurelionsol": {"ad": 0.05, "ap": 0.95, "style": "ap_dps", "aoe_ah": True, "cc": 0.6},
    "anivia": {"ad": 0.05, "ap": 0.95, "style": "ap_dps", "aoe_ah": True, "cc": 0.75},
    "singed": {"ad": 0.05, "ap": 0.95, "style": "ap_dps", "allowed": ("ap_dps", "tank"), "aoe_ah": True, "frontline": True, "tank": 0.7, "cc": 0.65},
    "rumble": {"ad": 0.05, "ap": 0.95, "style": "ap_dps", "aoe_ah": True, "burst": 0.7},
    "viktor": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "poke": 0.8, "aoe_ah": True},
    # Assassins / High burst
    "zed": {"ad": 0.95, "ap": 0.05, "style": "ad_lethality", "burst": 0.95},
    "talon": {"ad": 0.95, "ap": 0.05, "style": "ad_lethality", "burst": 0.95},
    "qiyana": {"ad": 0.95, "ap": 0.05, "style": "ad_lethality", "burst": 0.95, "cc": 0.7},
    "khazix": {"ad": 0.95, "ap": 0.05, "style": "ad_lethality", "burst": 0.95},
    "rengar": {"ad": 0.92, "ap": 0.08, "style": "ad_lethality", "allowed": ("ad_lethality", "ad_bruiser", "ap_burst"), "burst": 0.95, "heal": 0.5},
    "naafiri": {"ad": 0.95, "ap": 0.05, "style": "ad_lethality", "burst": 0.9},
    "pyke": {"ad": 0.95, "ap": 0.05, "style": "ad_lethality", "burst": 0.85, "cc": 0.75},
    "akali": {"ad": 0.1, "ap": 0.9, "style": "ap_burst", "burst": 0.95},
    "leblanc": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "burst": 0.95, "poke": 0.7},
    "fizz": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "burst": 0.95, "cc": 0.6},
    "ekko": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "burst": 0.9, "heal": 0.4},
    "evelynn": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "burst": 0.95, "cc": 0.55},
    "kassadin": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "burst": 0.9},
    "syndra": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "burst": 0.9, "cc": 0.7, "poke": 0.75},
    "ahri": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "burst": 0.8, "cc": 0.7},
    "diana": {"ad": 0.05, "ap": 0.95, "style": "ap_burst", "allowed": ("ap_burst", "ap_dps", "tank"), "burst": 0.85, "shield": 0.55},
    "nocturne": {"ad": 0.95, "ap": 0.05, "style": "ad_bruiser", "allowed": ("ad_bruiser", "ad_lethality"), "burst": 0.85, "cc": 0.55},
    "pantheon": {"ad": 0.95, "ap": 0.05, "style": "ad_bruiser", "allowed": ("ad_bruiser", "ad_lethality"), "burst": 0.85, "cc": 0.7},
}

# Augment keyword -> synergy tags used to adjust item scores in ARAM: Mayhem.
AUGMENT_SYNERGY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("crit_spell", ("珠光护手", "会心", "暴击")),
    ("hp_stack", ("坦克引擎", "歌利亚巨人", "钢化你心", "重量级打击手", "狂徒豪气", "最大生命")),
    ("on_hit", ("双刀流", "唯快不破", "秘术冲拳", "攻击速度", "普攻")),
    ("burn_dot", ("炼狱导管", "升级：献祭", "灼烧", "献祭")),
    ("heal_shield", ("风语者的祝福", "急救用具", "咏叹奏鸣", "蛋白粉奶昔", "拯救", "护盾", "治疗")),
    ("ability_haste", ("尤里卡", "无限循环", "循环往复", "技能急速", "冷却")),
    ("magic_to_ad", ("魔法转物理",)),
    ("ad_to_magic", ("物理转魔法",)),
)


def is_shop_purchasable(item_id: str, item_ref: ItemRef | None = None) -> bool:
    sid = str(item_id or "").strip()
    if not sid or sid in EXCLUDED_SHOP_ITEM_IDS:
        return False
    try:
        numeric = int(sid)
        if numeric <= 0 or numeric >= 200000:
            return False
    except ValueError:
        return False
    if item_ref is not None:
        if item_ref.total >= 5000:
            return False
        if "Consumable" in item_ref.types:
            return False
    return True


def is_boot_item(item_id: str, item_ref: ItemRef | None = None) -> bool:
    sid = str(item_id)
    if sid in BOOT_ITEM_IDS:
        return True
    return bool(item_ref is not None and "Boots" in item_ref.types and item_ref.total >= 800)


def infer_item_rule(item_id: str, item_ref: ItemRef | None = None) -> ItemRule:
    """Return curated rule for ``item_id``, or infer one safely from ``ItemRef``."""

    sid = str(item_id)
    existing = ITEM_RULES.get(sid)
    if existing is not None:
        return existing

    types = set(item_ref.types) if item_ref else set()
    price = item_ref.total if item_ref else 0
    tags: list[str] = []
    fit: list[str] = []
    exclusive = ""
    role = "核心"

    if "Boots" in types and price >= 800:
        tags.append("boots")
        exclusive = "boots"
        role = "鞋子"
    if "SpellDamage" in types:
        tags.append("style_ap")
        fit.extend(("ap_burst", "ap_dps"))
    if "CriticalStrike" in types:
        tags.extend(("style_ad_crit", "enemy_crit_item"))
        fit.append("ad_crit")
    if "OnHit" in types or "AttackSpeed" in types:
        tags.extend(("style_ad_onhit", "enemy_as_item"))
        fit.extend(("ad_onhit", "ad_crit"))
    if "ArmorPenetration" in types and "Damage" in types and "Health" not in types:
        tags.append("style_ad_lethality")
        fit.append("ad_lethality")
    if "Damage" in types and "Health" in types:
        tags.append("style_ad_bruiser")
        fit.append("ad_bruiser")
    if "Armor" in types:
        tags.extend(("armor_def", "enemy_armor_item"))
    if "SpellBlock" in types or "MagicResist" in types:
        tags.extend(("mr_def", "enemy_mr_item"))
    if "Health" in types and ("Armor" in types or "SpellBlock" in types or "MagicResist" in types):
        tags.extend(("style_tank", "enemy_tank_item"))
        fit.extend(("tank", "ad_bruiser"))
    if "ManaRegen" in types and price <= 2600:
        tags.append("style_enchanter")
        fit.append("enchanter")
    if "LifeSteal" in types or "SpellVamp" in types:
        tags.append("enemy_heal_item")
    if "Tenacity" in types:
        tags.append("tenacity")

    if not fit:
        fit = list(ALL_STYLES)
    dedup_fit = tuple(dict.fromkeys(fit))
    return ItemRule(
        id=sid,
        tags=tuple(dict.fromkeys(tags)),
        fit_styles=dedup_fit,
        exclusive_group=exclusive,
        is_component=bool(item_ref and item_ref.category != "complete_equipment" and exclusive != "boots"),
        role=role,
        fallback_name=item_ref.name if item_ref else f"装备 {sid}",
        fallback_price=price,
    )


_SUPPRESSION_ALIASES: frozenset[str] = frozenset({"malzahar", "warwick", "skarner"})

# Fraction of a champion's hard CC that is Airborne / Knockup / Displacement
# (immune to both QSS cleanse and Tenacity duration reduction).
_KNOCKUP_RATIO_BY_ALIAS: dict[str, float] = {
    "malphite": 1.0,
    "yasuo": 1.0,
    "wukong": 1.0,
    "monkeyking": 1.0,
    "reksai": 1.0,
    "alistar": 0.95,
    "yone": 0.95,
    "vi": 0.95,
    "leesin": 0.95,
    "kalista": 0.95,
    "blitzcrank": 0.90,
    "zac": 0.90,
    "gragas": 0.90,
    "janna": 0.90,
    "xinzhao": 0.90,
    "jarvaniv": 0.90,
    "aatrox": 0.90,
    "velkoz": 0.90,
    "azir": 0.90,
    "taliyah": 0.90,
    "chogath": 0.85,
    "ornn": 0.85,
    "ksante": 0.85,
    "ambessa": 0.85,
    "kayn": 0.85,
    "redkayn": 0.85,
    "shyvana": 0.85,
    "tristana": 0.85,
    "draven": 0.85,
    "poppy": 0.80,
    "sion": 0.80,
    "sett": 0.80,
    "jayce": 0.80,
    "quinn": 0.80,
    "rell": 0.75,
    "riven": 0.75,
    "vayne": 0.75,
    "singed": 0.75,
    "darius": 0.75,
    "nautilus": 0.65,
    "zyra": 0.65,
    "nami": 0.65,
    "thresh": 0.60,
    "pyke": 0.55,
    "qiyana": 0.55,
    "braum": 0.45,
    "lulu": 0.45,
    "swain": 0.45,
}

_TRUE_DMG_BY_ALIAS: dict[str, float] = {
    "vayne": 0.90,
    "fiora": 0.90,
    "camille": 0.85,
    "gwen": 0.75,
    "chogath": 0.75,
    "velkoz": 0.70,
    "darius": 0.65,
    "sett": 0.65,
    "masteryi": 0.65,
    "olaf": 0.60,
    "garen": 0.55,
    "lillia": 0.50,
    "pyke": 0.50,
    "ahri": 0.45,
    "smolder": 0.45,
    "gangplank": 0.45,
    "reksai": 0.45,
    "belveth": 0.45,
    "syndra": 0.35,
    "zoe": 0.35,
    "kogmaw": 0.35,
    "yone": 0.30,
    "twitch": 0.30,
    "ambessa": 0.30,
}

_AP_ASSASSIN_ALIASES: frozenset[str] = frozenset(
    {
        "akali",
        "fizz",
        "ekko",
        "kassadin",
        "evelynn",
        "leblanc",
        "katarina",
        "shaco",
        "diana",
        "sylas",
        "nidalee",
        "elise",
    }
)

_AD_ASSASSIN_ALIASES: frozenset[str] = frozenset(
    {
        "zed",
        "talon",
        "qiyana",
        "khazix",
        "rengar",
        "naafiri",
        "pyke",
        "nocturne",
    }
)

_RANGED_MARKSMAN_ALIASES: frozenset[str] = frozenset(
    {
        "jinx",
        "caitlyn",
        "tristana",
        "draven",
        "aphelios",
        "xayah",
        "sivir",
        "jhin",
        "zeri",
        "yunara",
        "vayne",
        "kalista",
        "ashe",
        "kindred",
        "akshan",
        "graves",
        "corki",
        "smolder",
        "kaisa",
        "kogmaw",
        "varus",
        "lucian",
        "twitch",
        "ezreal",
        "missfortune",
        "senna",
        "quinn",
    }
)

_MELEE_FIGHTER_ALIASES: frozenset[str] = frozenset(
    {
        "aatrox",
        "warwick",
        "briar",
        "fiora",
        "darius",
        "illaoi",
        "olaf",
        "redkayn",
        "kayn",
        "trundle",
        "viego",
        "belveth",
        "masteryi",
        "gwen",
        "volibear",
        "mordekaiser",
        "sett",
        "riven",
        "ambessa",
        "vi",
        "leesin",
        "udyr",
        "shyvana",
        "nasus",
        "jax",
        "jarvaniv",
        "yasuo",
        "yone",
        "tryndamere",
        "nilah",
        "gangplank",
        "pantheon",
        "irelia",
        "camille",
        "renekton",
        "garen",
        "wukong",
        "monkeyking",
        "xinzhao",
        "reksai",
        "yorick",
        "kled",
        "gnar",
        "urgot",
        "singed",
        "rumble",
    }
)


def _infer_prior_role_and_range(
    alias_key: str,
    default_style: str,
    tags: set[str],
    frontline: bool,
) -> tuple[str, bool]:
    """Return ``(base_role, is_melee)`` from champion alias, default style and Riot tags."""

    if alias_key in _RANGED_MARKSMAN_ALIASES:
        return "marksman", False
    if alias_key in _AD_ASSASSIN_ALIASES or alias_key in _AP_ASSASSIN_ALIASES:
        is_ranged_assassin = alias_key in {"leblanc", "nidalee", "elise"}
        return "assassin", not is_ranged_assassin
    if alias_key in _MELEE_FIGHTER_ALIASES:
        return "fighter", True
    if default_style == "enchanter":
        return "enchanter", alias_key in {"taric", "rakan"}
    if default_style == "tank":
        return "tank", alias_key not in {"thresh"}
    if "marksman" in tags:
        return "marksman", False
    if "assassin" in tags and "tank" not in tags:
        return "assassin", "mage" not in tags or alias_key not in {"ahri", "leblanc"}
    if default_style == "ad_bruiser" or ("fighter" in tags and default_style != "ap_burst"):
        return "fighter", True
    if default_style == "ad_lethality":
        return "assassin", "marksman" not in tags
    if default_style in ("ad_crit", "ad_onhit"):
        is_melee = "fighter" in tags or "assassin" in tags
        return ("fighter" if is_melee and "marksman" not in tags else "marksman"), is_melee
    if "tank" in tags:
        return "tank", True
    return "mage", frontline


def champion_profile(
    champion: Champion | None,
    build: ChampionBuild | None = None,
) -> ChampionProfile:
    """Build a prior combat profile for a champion from curated traits + tags/builds."""

    if champion is None:
        return ChampionProfile()

    alias_key = (champion.alias or "").strip().casefold()
    tags = {tag.casefold() for tag in champion.tags}
    knockup_ratio = _KNOCKUP_RATIO_BY_ALIAS.get(alias_key, 0.0)
    has_suppression = alias_key in _SUPPRESSION_ALIASES
    true_dmg = _TRUE_DMG_BY_ALIAS.get(alias_key, 0.0)

    raw = _CHAMPION_TRAITS_RAW.get(alias_key)
    if raw is not None:
        default_style = str(raw.get("style", "ap_burst"))
        allowed = tuple(raw.get("allowed") or (default_style,))  # type: ignore[arg-type]
        if default_style not in allowed:
            allowed = (default_style, *allowed)
        frontline = bool(raw.get("frontline", False))
        base_role, is_melee = _infer_prior_role_and_range(alias_key, default_style, tags, frontline)
        return ChampionProfile(
            ad_ratio=float(raw.get("ad", 0.5)),  # type: ignore[arg-type]
            ap_ratio=float(raw.get("ap", 0.5)),  # type: ignore[arg-type]
            default_style=default_style,
            allowed_styles=allowed,
            base_role=base_role,
            tankiness=float(raw.get("tank", 0.0)),  # type: ignore[arg-type]
            heal_score=float(raw.get("heal", 0.0)),  # type: ignore[arg-type]
            shield_score=float(raw.get("shield", 0.0)),  # type: ignore[arg-type]
            crit_score=float(raw.get("crit", 0.0)),  # type: ignore[arg-type]
            as_score=float(raw.get("as", 0.0)),  # type: ignore[arg-type]
            cc_score=float(raw.get("cc", 0.0)),  # type: ignore[arg-type]
            knockup_ratio=knockup_ratio,
            has_suppression=has_suppression,
            true_dmg_score=true_dmg,
            burst_score=float(raw.get("burst", 0.0)),  # type: ignore[arg-type]
            poke_score=float(raw.get("poke", 0.0)),  # type: ignore[arg-type]
            frontline=frontline,
            is_melee=is_melee,
            aoe_anti_heal=bool(raw.get("aoe_ah", False)),
            is_hybrid=bool(raw.get("hybrid", False)),
        )

    # Automatic fallback for champions not explicitly listed above: infer from
    # core builds (actual ARAM stats) + Riot role tags.
    ad_votes = 0.0
    ap_votes = 0.0
    tank_votes = 0.0
    crit_votes = 0.0
    as_votes = 0.0
    leth_votes = 0.0
    ench_votes = 0.0

    if build and build.core_builds:
        for idx, core in enumerate(build.core_builds[:3]):
            weight = 1.5 if idx == 0 else 1.0
            for item in core.items:
                rule = infer_item_rule(item.id, item)
                rtags = set(rule.tags)
                itypes = set(item.types)
                if "style_ap" in rtags or "SpellDamage" in itypes:
                    ap_votes += weight
                if "style_ad_crit" in rtags or "CriticalStrike" in itypes:
                    ad_votes += weight
                    crit_votes += weight
                if "style_ad_onhit" in rtags or "AttackSpeed" in itypes or "OnHit" in itypes:
                    ad_votes += weight * 0.8
                    as_votes += weight
                if "style_ad_lethality" in rtags:
                    ad_votes += weight
                    leth_votes += weight
                if "style_ad_bruiser" in rtags or ("Damage" in itypes and "Health" in itypes):
                    ad_votes += weight
                    tank_votes += weight * 0.4
                if "style_tank" in rtags:
                    tank_votes += weight * 1.2
                if "style_enchanter" in rtags:
                    ench_votes += weight * 1.2
                    ap_votes += weight * 0.5

    if "tank" in tags:
        tank_votes += 2.5
    if "mage" in tags:
        ap_votes += 2.0
    if "marksman" in tags:
        ad_votes += 2.2
        crit_votes += 1.0
        as_votes += 1.0
    if "fighter" in tags:
        ad_votes += 1.8
        tank_votes += 0.8
    if "assassin" in tags:
        if "mage" in tags:
            ap_votes += 1.5
        else:
            ad_votes += 1.5
            leth_votes += 1.2
    if "support" in tags and "mage" not in tags and "tank" not in tags:
        ench_votes += 2.5
        ap_votes += 1.0

    total_dmg = ad_votes + ap_votes
    ad_ratio = ad_votes / total_dmg if total_dmg > 0 else 0.5
    ap_ratio = 1.0 - ad_ratio

    if ench_votes >= max(ad_votes, ap_votes, tank_votes) and "support" in tags:
        default_style = "enchanter"
        allowed: tuple[str, ...] = ("enchanter", "ap_burst")
    elif tank_votes >= max(ad_votes, ap_votes) and ("tank" in tags or tank_votes >= 3.0):
        default_style = "tank"
        allowed = ("tank", "ad_bruiser") if ad_ratio >= 0.45 else ("tank", "ap_dps")
    elif ap_ratio >= 0.55:
        default_style = "ap_dps" if ("fighter" in tags or tank_votes >= 1.5) else "ap_burst"
        allowed = (default_style, "ap_burst" if default_style == "ap_dps" else "ap_dps")
    elif crit_votes >= max(leth_votes, as_votes) and "marksman" in tags:
        default_style = "ad_crit"
        allowed = ("ad_crit", "ad_onhit", "ad_lethality")
    elif as_votes > crit_votes and as_votes >= 2.0:
        default_style = "ad_onhit"
        allowed = ("ad_onhit", "ad_crit")
    elif leth_votes >= 2.0 and "assassin" in tags:
        default_style = "ad_lethality"
        allowed = ("ad_lethality", "ad_bruiser")
    else:
        default_style = "ad_bruiser"
        allowed = ("ad_bruiser", "tank", "ad_lethality")

    is_hybrid = (0.3 <= ad_ratio <= 0.7) and ("mage" in tags and ("marksman" in tags or "fighter" in tags or "tank" in tags))
    frontline = ("tank" in tags) or (default_style == "tank") or (default_style == "ad_bruiser" and tank_votes >= 1.5)
    base_role, is_melee = _infer_prior_role_and_range(alias_key, default_style, tags, frontline)
    return ChampionProfile(
        ad_ratio=round(ad_ratio, 2),
        ap_ratio=round(ap_ratio, 2),
        default_style=default_style,
        allowed_styles=tuple(dict.fromkeys(allowed)),
        base_role=base_role,
        tankiness=min(1.0, tank_votes / 4.0),
        heal_score=0.45 if "support" in tags else 0.15,
        shield_score=0.45 if "support" in tags else 0.1,
        crit_score=min(1.0, crit_votes / 3.0),
        as_score=min(1.0, as_votes / 3.0),
        cc_score=0.7 if "tank" in tags else (0.5 if "support" in tags else 0.25),
        knockup_ratio=knockup_ratio,
        has_suppression=has_suppression,
        true_dmg_score=true_dmg,
        burst_score=0.75 if "assassin" in tags else (0.55 if "mage" in tags else 0.25),
        poke_score=0.6 if "mage" in tags else 0.2,
        frontline=frontline,
        is_melee=is_melee,
        aoe_anti_heal=default_style == "ap_dps",
        is_hybrid=is_hybrid,
    )


def extract_augment_synergies(augment_names: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """Map selected/detected augment names into build synergy tags."""

    found: list[str] = []
    for name in augment_names:
        text = str(name or "").strip()
        if not text:
            continue
        for tag, keywords in AUGMENT_SYNERGY_KEYWORDS:
            if any(keyword in text for keyword in keywords) and tag not in found:
                found.append(tag)
    return tuple(found)
