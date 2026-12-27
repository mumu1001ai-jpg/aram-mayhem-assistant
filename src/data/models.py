"""Immutable records exchanged between the data layer and the UI."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

TIER_ORDER = ("T0", "T1", "T2", "T3")
TIER_LABELS = {
    "T0": "T0 版本顶尖",
    "T1": "T1 强势",
    "T2": "T2 均衡",
    "T3": "T3 偏弱",
}
RARITY_LABELS = {
    "silver": "白银",
    "gold": "黄金",
    "prismatic": "棱彩",
    "kSilver": "白银",
    "kGold": "黄金",
    "kPrismatic": "棱彩",
}
RARITY_ORDER = {"silver": 0, "gold": 1, "prismatic": 2, "kSilver": 0, "kGold": 1, "kPrismatic": 2}


def _pct(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "--"
    return f"{value * 100:.{digits}f}%"


@dataclass(frozen=True)
class DatasetMeta:
    patch: str = "未知"
    label: str = ""
    source: str = ""
    source_url: str = ""
    license: str = ""
    updated_at: str = ""
    matches: int = 0
    player_games: int = 0
    regions: tuple[str, ...] = ()
    notes: str = ""
    is_demo: bool = False
    schema_version: int = 2

    @property
    def player_games_safe(self) -> int:
        return self.player_games or max(1, self.matches * 10)

    @property
    def updated_label(self) -> str:
        if not self.updated_at:
            return "未知"
        text = self.updated_at.replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
            return parsed.strftime("%Y-%m-%d")
        except ValueError:
            return self.updated_at[:10]

    @property
    def badge(self) -> str:
        bits = [f"{self.patch}"]
        if self.source:
            bits.append(self.source)
        return " · ".join(bits)


@dataclass(frozen=True)
class Champion:
    id: int
    name: str
    title: str = ""
    alias: str = ""
    tags: tuple[str, ...] = ()
    win_rate: float = 0.0
    pick_rate: float = 0.0
    games: int = 0
    wins: int = 0
    rank: int = 0
    tier: str = "T2"

    @property
    def display_name(self) -> str:
        return f"{self.title} {self.name}".strip()

    @property
    def short_name(self) -> str:
        return self.name or self.alias or str(self.id)

    @property
    def win_rate_label(self) -> str:
        return _pct(self.win_rate)

    @property
    def pick_rate_label(self) -> str:
        return _pct(self.pick_rate, 2)

    @property
    def primary_tag(self) -> str:
        return self.tags[0] if self.tags else ""


@dataclass(frozen=True)
class Augment:
    id: int
    name: str
    rarity: str = "gold"
    description: str = ""
    tags: tuple[str, ...] = ()
    win_rate: float = 0.0
    pick_rate: float = 0.0
    games: int = 0
    wins: int = 0
    tier: str = "T2"

    @property
    def rarity_label(self) -> str:
        return RARITY_LABELS.get(self.rarity, self.rarity or "未知")

    @property
    def rarity_rank(self) -> int:
        return RARITY_ORDER.get(self.rarity, 1)

    @property
    def win_rate_label(self) -> str:
        return _pct(self.win_rate)

    @property
    def pick_rate_label(self) -> str:
        return _pct(self.pick_rate, 2)


@dataclass(frozen=True)
class ChampionAugment:
    champion_id: int
    augment_id: int
    games: int = 0
    wins: int = 0
    win_rate: float = 0.0
    low_sample: bool = False


@dataclass(frozen=True)
class ItemRef:
    id: str
    name: str = ""
    total: int = 0
    types: tuple[str, ...] = ()
    category: str = "other"

    @property
    def short_name(self) -> str:
        return self.name or self.id


@dataclass(frozen=True)
class CoreBuild:
    items: tuple[ItemRef, ...] = ()
    games: int = 0
    win_rate: float = 0.0
    pick_rate: float | None = None

    @property
    def item_names(self) -> str:
        return " → ".join(item.short_name for item in self.items)


@dataclass(frozen=True)
class DestinyBuild:
    items: tuple[ItemRef, ...] = ()
    games: int = 0
    win_rate: float = 0.0
    note: str = ""


@dataclass(frozen=True)
class ChampionBuild:
    champion_id: int
    starting_items: tuple[ItemRef, ...] = ()
    core_builds: tuple[CoreBuild, ...] = ()
    boots: tuple[ItemRef, ...] = ()
    skill_priority: tuple[str, ...] = ()
    skill_note: str = ""
    spells: tuple[str, ...] = ()
    destiny: DestinyBuild | None = None
    notes: str = ""


@dataclass(frozen=True)
class AugmentEvaluation:
    augment: Augment
    champion_stats: ChampionAugment | None
    adjusted_win_rate: float
    delta: float
    pick_rate: float
    score: float
    tier: str = "T2"
    tags: tuple[str, ...] = ()
    rank: int = 0
    is_best: bool = False

    @property
    def win_rate_label(self) -> str:
        return _pct(self.adjusted_win_rate)

    @property
    def delta_label(self) -> str:
        if abs(self.delta) < 0.0005:
            return "±0.0"
        return f"{self.delta * 100:+.1f}"

    @property
    def pick_rate_label(self) -> str:
        return _pct(self.pick_rate, 1)

    @property
    def games(self) -> int:
        return self.champion_stats.games if self.champion_stats else self.augment.games

    @property
    def low_sample(self) -> bool:
        return bool(self.champion_stats and self.champion_stats.low_sample) or self.games < 1000


@dataclass(frozen=True)
class ChampionSummary:
    champion: Champion
    top_augments: tuple[AugmentEvaluation, ...] = ()
    build: ChampionBuild | None = None
    style_label: str = ""

    @property
    def tier_label(self) -> str:
        return TIER_LABELS.get(self.champion.tier, self.champion.tier)


@dataclass
class ChampSelectState:
    my_champion_id: int = 0
    bench_champion_ids: tuple[int, ...] = ()
    ally_champion_ids: tuple[int, ...] = ()
    enemy_champion_ids: tuple[int, ...] = ()
    local_cell_id: int = -1
    phase: str = ""
    queue_id: int | None = None
    queue_name: str = ""
    game_mode: str = ""
    is_aram: bool = True
    is_mayhem: bool = True
    mode_label: str = "海克斯大乱斗"
    updated_at: float = 0.0

    @property
    def my_champion(self) -> int:
        return self.my_champion_id


@dataclass(frozen=True)
class ItemSnapshot:
    id: str
    name: str = ""
    count: int = 1
    price: int = 0
    slot: int = 0
    consumable: bool = False
    types: tuple[str, ...] = ()
    category: str = "other"


@dataclass(frozen=True)
class ActivePlayerStats:
    attack_damage: float = 0.0
    ability_power: float = 0.0
    armor: float = 0.0
    magic_resist: float = 0.0
    max_health: float = 0.0
    attack_speed: float = 0.0
    crit_chance: float = 0.0
    ability_haste: float = 0.0
    armor_pen_flat: float = 0.0
    armor_pen_percent: float = 0.0
    magic_pen_flat: float = 0.0
    magic_pen_percent: float = 0.0
    life_steal: float = 0.0
    omnivamp: float = 0.0


@dataclass(frozen=True)
class AugmentSnapshot:
    id: int = 0
    name: str = ""
    raw_name: str = ""
    rarity: str = ""


@dataclass(frozen=True)
class PlayerAugmentRating:
    id: int = 0
    name: str = ""
    rarity: str = "gold"
    rarity_label: str = "黄金"
    tier: str = "T2"
    score: float = 0.0
    adjusted_win_rate: float = 0.5
    delta: float = 0.0
    games: int = 0
    has_champion_sample: bool = False
    source: str = ""  # live_client | scoreboard_cv | manual | match_history


@dataclass(frozen=True)
class PlayerSnapshot:
    champion_id: int = 0
    champion_name: str = ""
    raw_champion_name: str = ""
    summoner_name: str = ""
    riot_id: str = ""
    team: str = ""
    level: int = 1
    kills: int = 0
    deaths: int = 0
    assists: int = 0
    creep_score: int = 0
    is_dead: bool = False
    respawn_timer: float = 0.0
    summoner_spells: tuple[str, ...] = ()
    items: tuple[ItemSnapshot, ...] = ()
    augments: tuple[AugmentSnapshot, ...] = ()
    is_self: bool = False
    is_enemy: bool = False

    @property
    def kda_label(self) -> str:
        return f"{self.kills}/{self.deaths}/{self.assists}"

    @property
    def item_gold(self) -> int:
        return sum(max(0, item.price) * max(1, item.count) for item in self.items if not item.consumable)


@dataclass(frozen=True)
class TeamSnapshot:
    team_id: str = ""
    is_enemy: bool = False
    players: tuple[PlayerSnapshot, ...] = ()
    hidden_count: int = 0


@dataclass(frozen=True)
class DeathEventSummary:
    event_id: int = 0
    event_time: float = 0.0
    killer_name: str = ""
    killer_champion_id: int = 0
    killer_champion_name: str = ""
    assister_names: tuple[str, ...] = ()
    assister_champion_ids: tuple[int, ...] = ()
    assister_champion_names: tuple[str, ...] = ()


@dataclass(frozen=True)
class DeathDamageProfile:
    available: bool = False
    source: str = "none"  # ocr_left_panel | hybrid | event_attribution | none
    event_time: float = 0.0
    physical_share: float = 0.0
    magic_share: float = 0.0
    true_share: float = 0.0
    total_damage: int = 0
    cc_duration: float = 0.0
    dominant_type: str = ""  # physical | magic | true | mixed
    dominant_label: str = ""
    killer_champion_name: str = ""
    assister_champion_names: tuple[str, ...] = ()
    recommended_focus: str = ""
    recommended_item_names: tuple[str, ...] = ()
    confidence: float = 0.0


@dataclass(frozen=True)
class LiveGameSnapshot:
    available: bool = False
    in_game: bool = False
    source: str = "none"  # live_client | lcu_champ_select | none
    game_mode: str = ""
    game_time: float = 0.0
    map_number: int = 0
    current_gold: float = 0.0
    active_stats: ActivePlayerStats | None = None
    self_player: PlayerSnapshot | None = None
    my_team: TeamSnapshot = field(default_factory=lambda: TeamSnapshot(team_id="ALLY", is_enemy=False))
    enemy_team: TeamSnapshot = field(default_factory=lambda: TeamSnapshot(team_id="ENEMY", is_enemy=True))
    last_death_event: DeathEventSummary | None = None
    death_recap_ocr: DeathDamageProfile | None = None
    augment_schema_keys: tuple[str, ...] = ()
    updated_at: float = 0.0
    stale: bool = False
    error: str = ""


@dataclass(frozen=True)
class PlayerThreat:
    champion_id: int
    champion_name: str
    detected_style: str
    detected_style_label: str
    threat_weight: float
    item_gold: int
    kda_label: str
    off_meta: bool = False
    off_meta_note: str = ""
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class MatchupContext:
    stage: str = "none"  # champ_select | in_game | champion_only
    threat_pattern: str = "normal"  # normal | single_carry | multi_carry
    threat_pattern_label: str = "常规对局 · 优先核心装"
    strategy_advice: str = ""
    carry_threats: tuple[str, ...] = ()
    enemy_known_count: int = 0
    enemy_hidden_count: int = 0
    enemy_ad_share: float = 0.5
    enemy_ap_share: float = 0.5
    enemy_tank_pressure: float = 0.0
    enemy_heal_pressure: float = 0.0
    enemy_shield_pressure: float = 0.0
    enemy_crit_pressure: float = 0.0
    enemy_as_pressure: float = 0.0
    enemy_cc_pressure: float = 0.0
    enemy_burst_pressure: float = 0.0
    enemy_poke_pressure: float = 0.0
    ally_ad_share: float = 0.5
    ally_ap_share: float = 0.5
    ally_frontline_count: int = 0
    ally_anti_heal_carriers: tuple[str, ...] = ()
    ally_team_auras: tuple[str, ...] = ()
    enemy_threats: tuple[PlayerThreat, ...] = ()
    threat_badges: tuple[str, ...] = ()


@dataclass(frozen=True)
class RecommendedItem:
    id: str
    name: str
    price: int = 0
    role: str = "核心"  # 路线 | 鞋子 | 小件 | 核心 | 针对 | 保命
    score: float = 0.0
    priority: str = "medium"  # high | medium | low
    affordable: bool = False
    owned: bool = False
    reasons: tuple[str, ...] = ()
    counter_targets: tuple[str, ...] = ()
    upgrade_to: tuple[str, ...] = ()
    types: tuple[str, ...] = ()


@dataclass(frozen=True)
class BuildAlert:
    level: str = "info"  # warn | tip | info
    title: str = ""
    detail: str = ""


@dataclass(frozen=True)
class BuildRecommendation:
    champion_id: int
    champion_name: str
    stage: str
    current_gold: float = 0.0
    detected_role: str = ""
    detected_role_label: str = ""
    detected_style: str = ""
    detected_style_label: str = ""
    style_locked: bool = False
    recommended_route: str = ""
    recommended_route_label: str = ""
    route_reason: str = ""
    boots: tuple[RecommendedItem, ...] = ()
    boots_owned: bool = False
    quick_components: tuple[RecommendedItem, ...] = ()
    next_items: tuple[RecommendedItem, ...] = ()
    alerts: tuple[BuildAlert, ...] = ()
    context: MatchupContext = field(default_factory=MatchupContext)
    last_death: DeathDamageProfile | None = None
    selected_augments: tuple[str, ...] = ()
    note: str = ""


@dataclass(frozen=True)
class PlayerMMR:
    key: str
    puuid: str = ""
    riot_id: str = ""
    summoner_name: str = ""
    display_name: str = ""
    champion_id: int = 0
    champion_name: str = ""
    team: str = ""
    is_self: bool = False
    is_enemy: bool = False
    mmr: int | None = None
    mmr_low: int | None = None
    mmr_high: int | None = None
    sigma: float = 0.0
    status: str = "pending"  # ok | cached | pending | hidden | no_sample | unrevealed | error
    status_label: str = "查询中"
    confidence: str = "none"  # high | medium | low | none
    rank_tier: str = ""
    rank_division: str = ""
    rank_lp: int = 0
    rank_label: str = "无排位"
    rank_queue: str = ""
    rank_anchor: int = 1500
    mayhem_games: int = 0
    mayhem_wins: int = 0
    mayhem_losses: int = 0
    mayhem_win_rate: float | None = None
    mayhem_streak: int = 0
    source: str = "lcu_local"
    updated_at: float = 0.0
    error: str = ""
    diagnostic: str = ""
    # Current-match augment evaluation (ARAM: Mayhem)
    augments: tuple[PlayerAugmentRating, ...] = ()
    augment_total_score: float = 0.0
    augment_avg_score: float | None = None
    augment_delta_avg: float = 0.0
    augment_rank: int = 0
    is_best_augment: bool = False

    @property
    def counts_for_average(self) -> bool:
        return self.mmr is not None and self.status in ("ok", "cached", "hidden")


@dataclass(frozen=True)
class TeamMMRSummary:
    team_id: str = ""
    is_enemy: bool = False
    players: tuple[PlayerMMR, ...] = ()
    hidden_count: int = 0
    average_mmr: float | None = None
    valid_count: int = 0
    total_count: int = 0
    min_mmr: int | None = None
    max_mmr: int | None = None
    augment_total_score: float = 0.0
    augment_avg_score: float | None = None
    augment_valid_count: int = 0


@dataclass(frozen=True)
class MatchMMRSnapshot:
    available: bool = False
    in_game: bool = False
    source: str = "none"  # live_and_lcu | lcu_champ_select | live_only | none
    game_mode: str = ""
    queue_id: int | None = None
    game_id: int = 0
    my_team: TeamMMRSummary = field(default_factory=lambda: TeamMMRSummary(team_id="ALLY", is_enemy=False))
    enemy_team: TeamMMRSummary = field(default_factory=lambda: TeamMMRSummary(team_id="ENEMY", is_enemy=True))
    mmr_diff: float | None = None
    balance_label: str = ""
    augment_status: str = "unavailable"  # ok | partial | champ_select | unavailable
    augment_diff: float | None = None
    augment_best_key: str = ""
    augment_best_name: str = ""
    augment_best_champion: str = ""
    augment_best_total: float = 0.0
    augment_best_avg: float | None = None
    augment_best_delta: float = 0.0
    augment_note: str = ""
    augment_sources: tuple[str, ...] = ()
    augment_icon_count: int = 0
    augment_schema_keys: tuple[str, ...] = ()
    augment_postgame_available: bool = False
    progress_done: int = 0
    progress_total: int = 0
    loading: bool = False
    updated_at: float = 0.0
    refresh_cooldown_left: float = 0.0
    note: str = ""
    error: str = ""


@dataclass(frozen=True)
class OCRLine:
    text: str
    confidence: float = 0.0
    box: tuple[tuple[float, float], ...] = field(default_factory=tuple)

    @property
    def center_x(self) -> float:
        if not self.box:
            return 0.0
        return sum(point[0] for point in self.box) / len(self.box)

    @property
    def center_y(self) -> float:
        if not self.box:
            return 0.0
        return sum(point[1] for point in self.box) / len(self.box)


@dataclass(frozen=True)
class AugmentMatch:
    augment: Augment
    raw_text: str
    confidence: float
    match_score: float
    center_x: float = 0.0
    center_y: float = 0.0
    x_center_ratio: float = 0.0

    @property
    def key(self) -> int:
        return self.augment.id
