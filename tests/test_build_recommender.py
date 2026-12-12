"""Regression fixture tests for the four-stage contextual build recommender."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.data.build_recommender import recommend_build
from src.data.models import (
    ActivePlayerStats,
    DeathDamageProfile,
    DeathEventSummary,
    ItemSnapshot,
    LiveGameSnapshot,
    PlayerSnapshot,
    TeamSnapshot,
)
from src.data.store import StatsRepository

SEED_PATH = Path(__file__).resolve().parents[1] / "data" / "seed_16.23.json"


@pytest.fixture(scope="module")
def real_repo(tmp_path_factory: pytest.TempPathFactory) -> StatsRepository:
    if not SEED_PATH.exists():
        pytest.skip("bundled seed_16.23.json not available")
    db = tmp_path_factory.mktemp("seed_db") / "stats.sqlite3"
    repository = StatsRepository(db)
    repository.import_json_file(SEED_PATH)
    try:
        yield repository
    finally:
        repository.close()


def _item(repo: StatsRepository, item_id: str, slot: int = 0) -> ItemSnapshot:
    ref = repo.get_item(item_id)
    return ItemSnapshot(
        id=str(item_id),
        name=ref.name,
        price=ref.total,
        slot=slot,
        types=ref.types,
        category=ref.category,
    )


def _player(
    repo: StatsRepository,
    alias: str,
    *,
    items: tuple[str, ...] = (),
    kills: int = 2,
    deaths: int = 2,
    assists: int = 4,
    level: int = 10,
    is_self: bool = False,
    is_enemy: bool = False,
) -> PlayerSnapshot:
    matches = [c for c in repo.champions() if c.alias.casefold() == alias.casefold()]
    assert matches, f"champion alias not found in seed: {alias}"
    champ = matches[0]
    return PlayerSnapshot(
        champion_id=champ.id,
        champion_name=champ.name,
        raw_champion_name=f"game_character_displayname_{champ.alias}",
        team="CHAOS" if is_enemy else "ORDER",
        level=level,
        kills=kills,
        deaths=deaths,
        assists=assists,
        items=tuple(_item(repo, iid, idx) for idx, iid in enumerate(items)),
        is_self=is_self,
        is_enemy=is_enemy,
    )


def _match(
    self_p: PlayerSnapshot,
    allies: list[PlayerSnapshot],
    enemies: list[PlayerSnapshot],
    *,
    gold: float = 1200.0,
    in_game: bool = True,
    source: str = "live_client",
    hidden_enemies: int = 0,
    stats: ActivePlayerStats | None = None,
) -> LiveGameSnapshot:
    return LiveGameSnapshot(
        available=True,
        in_game=in_game,
        source=source,
        game_mode="KIWI",
        game_time=480.0 if in_game else 0.0,
        map_number=12,
        current_gold=gold,
        active_stats=stats,
        self_player=self_p,
        my_team=TeamSnapshot(team_id="ORDER", is_enemy=False, players=(self_p, *allies), hidden_count=0),
        enemy_team=TeamSnapshot(
            team_id="CHAOS",
            is_enemy=True,
            players=tuple(enemies),
            hidden_count=hidden_enemies,
        ),
    )


def test_champ_select_hidden_enemies_hybrid_balances_all_ap_team(real_repo: StatsRepository) -> None:
    """Scenario 1: Hidden enemies in champ select + 4 AP allies -> hybrid switches to AD."""
    me = _player(real_repo, "Kayle", is_self=True)
    allies = [
        _player(real_repo, "Ahri"),
        _player(real_repo, "Lux"),
        _player(real_repo, "Brand"),
        _player(real_repo, "Xerath"),
    ]
    snap = _match(me, allies, [], in_game=False, source="lcu_champ_select", hidden_enemies=5)
    rec = recommend_build(snap, real_repo)
    assert rec is not None
    assert rec.stage == "champ_select"
    assert rec.context.enemy_known_count == 0
    assert rec.context.enemy_hidden_count == 5
    assert rec.recommended_route == "ad_onhit"
    assert "AD" in rec.recommended_route_label
    assert "AP" in rec.route_reason


def test_off_meta_ap_malphite_updates_enemy_profile_and_warns(real_repo: StatsRepository) -> None:
    """Scenario 2: Malphite building Malignance + Sorcerer's Shoes is detected as AP burst."""
    me = _player(real_repo, "Ornn", items=("3068",), is_self=True)
    allies = [_player(real_repo, "Jinx"), _player(real_repo, "Ahri")]
    enemies = [
        _player(real_repo, "Malphite", items=("3118", "3020", "4645"), kills=7, deaths=2, is_enemy=True),
        _player(real_repo, "Lux", items=("6655", "3020"), kills=5, deaths=2, is_enemy=True),
        _player(real_repo, "Xerath", items=("6655",), kills=4, deaths=3, is_enemy=True),
        _player(real_repo, "Jhin", items=("6676",), kills=1, deaths=6, is_enemy=True),
        _player(real_repo, "Karma", items=("6617",), kills=1, deaths=4, is_enemy=True),
    ]
    rec = recommend_build(_match(me, allies, enemies, gold=1400.0), real_repo)
    assert rec is not None
    assert rec.context.enemy_ap_share >= 0.70
    malph_threat = next(t for t in rec.context.enemy_threats if t.champion_name == "墨菲特")
    assert malph_threat.off_meta is True
    assert malph_threat.detected_style == "ap_burst"
    assert any("非常规" in alert.title and "墨菲特" in alert.detail for alert in rec.alerts)
    # Tank facing heavy AP should prioritize MR boots and MR items
    assert rec.boots[0].id == "3111"


def test_heavy_heal_recommends_affordable_component_and_respects_ally_coverage(real_repo: StatsRepository) -> None:
    """Scenario 3: Heavy healing recommends 800G anti-heal component; ally Brand covering it lowers urgency."""
    me = _player(real_repo, "Ahri", items=("3118",), is_self=True)
    enemies = [
        _player(real_repo, "Aatrox", items=("6610",), kills=6, deaths=2, is_enemy=True),
        _player(real_repo, "Soraka", items=("6617",), kills=0, deaths=2, assists=14, is_enemy=True),
        _player(real_repo, "Vladimir", items=("4633",), kills=5, deaths=3, is_enemy=True),
        _player(real_repo, "Jinx", items=("3031",), kills=3, deaths=4, is_enemy=True),
        _player(real_repo, "Nautilus", items=("3068",), kills=1, deaths=5, is_enemy=True),
    ]
    allies_no_ah = [_player(real_repo, "Brand", items=("6653",)), _player(real_repo, "Jinx")]
    rec_no_ah = recommend_build(_match(me, allies_no_ah, enemies, gold=950.0), real_repo)
    assert rec_no_ah is not None
    # Style-matched 800G Oblivion Orb (3916), marked affordable at 950G
    assert any(item.id == "3916" and item.affordable for item in rec_no_ah.quick_components)
    assert any("暂无重伤" in alert.title for alert in rec_no_ah.alerts)

    # Now ally AoE Brand already owns Oblivion Orb (3916)
    allies_with_ah = [_player(real_repo, "Brand", items=("6653", "3916")), _player(real_repo, "Jinx")]
    rec_with_ah = recommend_build(_match(me, allies_with_ah, enemies, gold=950.0), real_repo)
    assert rec_with_ah is not None
    assert "布兰德" in rec_with_ah.context.ally_anti_heal_carriers
    assert any("队友已覆盖重伤" in alert.title for alert in rec_with_ah.alerts)
    # Score of Morellonomicon (3165) should drop when ally already covers anti-heal
    score_without = next((i.score for i in rec_no_ah.next_items if i.id == "3165"), 0.0)
    score_with = next((i.score for i in rec_with_ah.next_items if i.id == "3165"), 0.0)
    assert score_with <= score_without


def test_fed_crit_carries_prioritize_randuins_and_steelcaps(real_repo: StatsRepository) -> None:
    """Scenario 4: Fed Jinx (10/1) + Yasuo vs 0/6 mage -> tank prioritizes Randuin's & Plated Steelcaps."""
    me = _player(real_repo, "Ornn", items=("3084",), is_self=True)
    allies = [_player(real_repo, "Ahri"), _player(real_repo, "Jhin")]
    enemies = [
        _player(real_repo, "Jinx", items=("3031", "3085", "3006"), kills=10, deaths=1, assists=5, is_enemy=True),
        _player(real_repo, "Yasuo", items=("3031", "6672", "3006"), kills=7, deaths=2, assists=4, is_enemy=True),
        _player(real_repo, "Caitlyn", items=("6676", "3031"), kills=5, deaths=2, is_enemy=True),
        _player(real_repo, "Ahri", items=("3802",), kills=0, deaths=6, assists=2, is_enemy=True),
        _player(real_repo, "Braum", items=("3190",), kills=0, deaths=4, assists=9, is_enemy=True),
    ]
    rec = recommend_build(_match(me, allies, enemies, gold=2800.0), real_repo)
    assert rec is not None
    assert rec.context.enemy_ad_share >= 0.70
    assert rec.boots[0].id == "3047"
    top_ids = [item.id for item in rec.next_items[:3]]
    assert "3143" in top_ids  # Randuin's Omen
    assert any(item.id == "3082" for item in rec.quick_components)  # Warden's Mail


def test_exclusive_groups_owned_items_and_no_special_items(real_repo: StatsRepository) -> None:
    """Scenario 5: Owned LDR + Steelcaps -> never recommends Mortal/Serylda/Cleaver, other boots, AP or 6000G items."""
    me = _player(real_repo, "Jinx", items=("3031", "3036", "3047"), is_self=True)
    allies = [_player(real_repo, "Ornn"), _player(real_repo, "Ahri")]
    enemies = [
        _player(real_repo, "Aatrox", items=("6610", "3075"), is_enemy=True),
        _player(real_repo, "Ornn", items=("3068", "3075"), is_enemy=True),
        _player(real_repo, "Soraka", items=("6617",), is_enemy=True),
    ]
    rec = recommend_build(_match(me, allies, enemies, gold=3500.0), real_repo)
    assert rec is not None
    assert rec.style_locked is True
    assert rec.boots_owned is True
    next_ids = {item.id for item in rec.next_items}
    # No already-owned items
    assert not (next_ids & {"3031", "3036", "3047"})
    # No mutually exclusive % armor pen items
    assert not (next_ids & {"3033", "6694", "3071", "3302"})
    # No AP items for locked AD crit carry
    assert not (next_ids & {"3165", "3135", "3089", "4645", "3157"})
    # Never recommend 6000G / special items
    assert not (next_ids & {"994403", "223069", "226668", "228002"})


def test_heavy_shields_boost_serpents_fang_for_ad_only(real_repo: StatsRepository) -> None:
    """Scenario 6: Karma + Lulu + Tahm -> Serpent's Fang for AD lethality, never for AP mage."""
    enemies = [
        _player(real_repo, "Karma", items=("6617",), is_enemy=True),
        _player(real_repo, "Lulu", items=("3504",), is_enemy=True),
        _player(real_repo, "TahmKench", items=("3084",), is_enemy=True),
        _player(real_repo, "Jinx", items=("3031",), is_enemy=True),
        _player(real_repo, "Sett", items=("3053",), is_enemy=True),
    ]
    zed = _player(real_repo, "Zed", items=("3142",), is_self=True)
    rec_zed = recommend_build(_match(zed, [_player(real_repo, "Ahri")], enemies, gold=2600.0), real_repo)
    assert rec_zed is not None
    assert "6695" in [item.id for item in rec_zed.next_items[:3]]

    lux = _player(real_repo, "Lux", items=("6655",), is_self=True)
    rec_lux = recommend_build(_match(lux, [_player(real_repo, "Ornn")], enemies, gold=2600.0), real_repo)
    assert rec_lux is not None
    assert "6695" not in [item.id for item in rec_lux.next_items]


def test_augment_synergy_and_ally_aura_deduplication(real_repo: StatsRepository) -> None:
    """Scenario 7: Mayhem augments boost synergistic items and ally Frozen Heart prevents duplication."""
    me = _player(real_repo, "Ornn", items=("3068",), is_self=True)
    allies = [_player(real_repo, "Braum", items=("3110",))]  # Ally owns Frozen Heart
    enemies = [
        _player(real_repo, "Vayne", items=("3153", "3124"), kills=6, deaths=2, is_enemy=True),
        _player(real_repo, "Jinx", items=("3031", "3085"), kills=5, deaths=2, is_enemy=True),
    ]
    rec_base = recommend_build(_match(me, allies, enemies, gold=3100.0), real_repo)
    rec_aug = recommend_build(
        _match(me, allies, enemies, gold=3100.0),
        real_repo,
        selected_augments=("坦克引擎", "歌利亚巨人"),
    )
    assert rec_base is not None and rec_aug is not None
    assert any("光环" in alert.title for alert in rec_base.alerts)
    # Ally Frozen Heart (3110) must not be top recommendation
    assert rec_base.next_items[0].id != "3110"
    # HP-stacking augments boost Warmog's / Heartsteel / Overlord's
    hp_items = {"3083", "3084", "2501", "3748"}
    assert any(item.id in hp_items for item in rec_aug.next_items[:3])
    assert any("海克斯" in reason for item in rec_aug.next_items for reason in item.reasons)


def test_single_carry_enemy_prioritizes_core_and_dive_instead_of_defense(real_repo: StatsRepository) -> None:
    """Scenario 8: Only ONE fed enemy carry -> advise kill/dive single carry, prioritize core items."""
    me = _player(real_repo, "Ahri", items=("3118",), is_self=True)
    allies = [_player(real_repo, "Ornn"), _player(real_repo, "Jhin")]
    enemies = [
        _player(real_repo, "Jinx", items=("3031", "3085", "3006"), kills=10, deaths=1, assists=4, is_enemy=True),
        _player(real_repo, "Lux", items=("3802",), kills=0, deaths=6, assists=2, is_enemy=True),
        _player(real_repo, "Soraka", items=("6617",), kills=0, deaths=4, assists=10, is_enemy=True),
        _player(real_repo, "Braum", items=("3190",), kills=0, deaths=5, assists=9, is_enemy=True),
        _player(real_repo, "Malphite", items=("3068",), kills=1, deaths=5, assists=6, is_enemy=True),
    ]
    rec = recommend_build(_match(me, allies, enemies, gold=2000.0), real_repo)
    assert rec is not None
    assert rec.context.threat_pattern == "single_carry"
    assert "单核" in rec.context.threat_pattern_label
    assert "金克丝" in rec.context.carry_threats
    assert "先杀" in rec.context.strategy_advice or "切" in rec.context.strategy_advice
    # Core items must stay at the top; no defensive detour or distracting components.
    assert rec.next_items[0].role == "核心"
    assert rec.next_items[1].role == "核心"
    assert rec.quick_components == ()


def test_normal_balanced_match_strictly_prioritizes_core_items(real_repo: StatsRepository) -> None:
    """Scenario 9: Early/normal match with no multi-carry overwhelm -> pure core build priority."""
    me = _player(real_repo, "Yasuo", items=(), is_self=True)
    allies = [_player(real_repo, "Ahri"), _player(real_repo, "Braum")]
    enemies = [
        _player(real_repo, "Jinx", items=(), kills=1, deaths=1, assists=1, is_enemy=True),
        _player(real_repo, "Lux", items=(), kills=1, deaths=1, assists=2, is_enemy=True),
        _player(real_repo, "LeeSin", items=(), kills=1, deaths=1, assists=1, is_enemy=True),
        _player(real_repo, "Nautilus", items=(), kills=0, deaths=1, assists=2, is_enemy=True),
        _player(real_repo, "Nami", items=(), kills=0, deaths=1, assists=2, is_enemy=True),
    ]
    rec = recommend_build(_match(me, allies, enemies, gold=1400.0), real_repo)
    assert rec is not None
    assert rec.context.threat_pattern == "normal"
    assert "优先核心装" in rec.context.threat_pattern_label
    assert rec.quick_components == ()
    assert all(item.role == "核心" for item in rec.next_items[:3])


def test_fighters_and_tanks_never_get_qss_even_vs_heavy_cc_and_suppression(real_repo: StatsRepository) -> None:
    """Scenario 10: Fighters & Tanks never waste gold on QSS/Mercurial; rely on Tenacity/Sterak's instead."""
    enemies = [
        _player(real_repo, "Malzahar", items=("6653", "3020"), kills=7, deaths=2, is_enemy=True),
        _player(real_repo, "Lissandra", items=("3118", "3157"), kills=6, deaths=2, is_enemy=True),
        _player(real_repo, "Leona", items=("3068",), kills=1, deaths=3, assists=14, is_enemy=True),
        _player(real_repo, "Morgana", items=("6653",), kills=3, deaths=3, assists=10, is_enemy=True),
        _player(real_repo, "Jinx", items=("3031",), kills=4, deaths=3, is_enemy=True),
    ]
    aatrox = _player(real_repo, "Aatrox", items=("6610",), is_self=True)
    rec_fighter = recommend_build(
        _match(aatrox, [_player(real_repo, "Ornn"), _player(real_repo, "Ahri")], enemies, gold=1800.0),
        real_repo,
    )
    assert rec_fighter is not None
    assert rec_fighter.detected_role == "fighter"
    assert all(i.id != "3140" for i in rec_fighter.quick_components)
    assert all(i.id != "3139" for i in rec_fighter.next_items)
    assert rec_fighter.boots[0].id == "3111"  # Mercury's Treads for real non-knockup CC + AP

    ornn = _player(real_repo, "Ornn", items=("3084",), is_self=True)
    rec_tank = recommend_build(
        _match(ornn, [_player(real_repo, "Jinx"), _player(real_repo, "Ahri")], enemies, gold=1800.0),
        real_repo,
    )
    assert rec_tank is not None
    assert rec_tank.detected_role == "tank"
    assert all(i.id != "3140" for i in rec_tank.quick_components)
    assert all(i.id != "3139" for i in rec_tank.next_items)


def test_knockup_cc_mordekaiser_and_cleanse_do_not_falsely_recommend_qss(real_repo: StatsRepository) -> None:
    """Scenario 11: Knockups (Malphite/Yasuo/Vi/Alistar) + Mordekaiser never trigger QSS; Cleanse skips QSS unless suppressed."""
    # 11A: Pure knockup + Mordekaiser -> QSS is useless against both!
    knockup_enemies = [
        _player(real_repo, "Yasuo", items=("3031", "3006"), kills=8, deaths=2, is_enemy=True),
        _player(real_repo, "Vi", items=("6610", "3071"), kills=6, deaths=2, is_enemy=True),
        _player(real_repo, "Malphite", items=("3068",), kills=2, deaths=3, assists=10, is_enemy=True),
        _player(real_repo, "Alistar", items=("3190",), kills=1, deaths=4, assists=12, is_enemy=True),
        _player(real_repo, "Mordekaiser", items=("4633",), kills=5, deaths=3, is_enemy=True),
    ]
    jinx = _player(real_repo, "Jinx", items=("3031",), is_self=True)
    rec_knockup = recommend_build(
        _match(jinx, [_player(real_repo, "Ornn"), _player(real_repo, "Ahri")], knockup_enemies, gold=1600.0),
        real_repo,
    )
    assert rec_knockup is not None
    assert rec_knockup.detected_role == "marksman"
    assert all(i.id != "3140" for i in rec_knockup.quick_components)
    assert all(i.id != "3139" for i in rec_knockup.next_items)
    assert any("击飞" in a.title for a in rec_knockup.alerts)

    # 11B: Stun/Root pick CC (Leona + Lissandra + TwistedFate), ADC WITHOUT Cleanse -> recommends QSS; WITH Cleanse -> skips QSS!
    pick_enemies = [
        _player(real_repo, "Lissandra", items=("3118", "4645"), kills=7, deaths=2, is_enemy=True),
        _player(real_repo, "TwistedFate", items=("3100", "3094"), kills=6, deaths=2, is_enemy=True),
        _player(real_repo, "Leona", items=("3068",), kills=1, deaths=3, assists=12, is_enemy=True),
        _player(real_repo, "Jhin", items=("3031",), kills=4, deaths=3, is_enemy=True),
    ]
    rec_no_cleanse = recommend_build(
        _match(jinx, [_player(real_repo, "Ornn")], pick_enemies, gold=1600.0),
        real_repo,
    )
    assert rec_no_cleanse is not None
    assert any(i.id == "3140" for i in rec_no_cleanse.quick_components)

    jinx_cleanse = PlayerSnapshot(
        champion_id=jinx.champion_id,
        champion_name=jinx.champion_name,
        raw_champion_name=jinx.raw_champion_name,
        team=jinx.team,
        level=jinx.level,
        kills=jinx.kills,
        deaths=jinx.deaths,
        assists=jinx.assists,
        summoner_spells=("闪现", "净化"),
        items=jinx.items,
        is_self=True,
        is_enemy=False,
    )
    rec_with_cleanse = recommend_build(
        _match(jinx_cleanse, [_player(real_repo, "Ornn")], pick_enemies, gold=1600.0),
        real_repo,
    )
    assert rec_with_cleanse is not None
    assert all(i.id != "3140" for i in rec_with_cleanse.quick_components)

    # 11C: True Suppression (Malzahar) STILL triggers QSS even when carrying Cleanse!
    supp_enemies = [
        _player(real_repo, "Malzahar", items=("6653", "3116"), kills=7, deaths=2, is_enemy=True),
        *pick_enemies[:3],
    ]
    rec_supp = recommend_build(
        _match(jinx_cleanse, [_player(real_repo, "Ornn")], supp_enemies, gold=1600.0),
        real_repo,
    )
    assert rec_supp is not None
    assert any(i.id == "3140" for i in rec_supp.quick_components)


def test_holistic_role_switches_from_early_component_and_fighter_frontline_context(
    real_repo: StatsRepository,
) -> None:
    """Scenario 12: 1200G Lost Chapter Malphite switches to AP dive assassin; Fighter adapts to team frontline."""
    # Malphite starting with only Lost Chapter (3802, 1200G) -> detected as AP dive assassin, not tank!
    ap_malph = _player(real_repo, "Malphite", items=("3802",), is_self=True)
    enemies = [
        _player(real_repo, "Jinx", items=("3031",), is_enemy=True),
        _player(real_repo, "Lux", items=("6655",), is_enemy=True),
    ]
    rec_malph = recommend_build(
        _match(ap_malph, [_player(real_repo, "Ornn"), _player(real_repo, "Jhin")], enemies, gold=1600.0),
        real_repo,
    )
    assert rec_malph is not None
    assert rec_malph.recommended_route == "ap_burst"
    assert rec_malph.detected_role == "assassin"
    assert "法系" in rec_malph.detected_role_label

    # Fighter with tank ally -> vamp DPS; Fighter with 0 frontline allies -> frontline mitigation
    aatrox = _player(real_repo, "Aatrox", items=("6610",), is_self=True)
    rec_with_tank = recommend_build(
        _match(aatrox, [_player(real_repo, "Ornn"), _player(real_repo, "Jinx"), _player(real_repo, "Lux")], enemies),
        real_repo,
    )
    rec_solo_front = recommend_build(
        _match(aatrox, [_player(real_repo, "Jinx"), _player(real_repo, "Lux"), _player(real_repo, "Xerath")], enemies),
        real_repo,
    )
    assert rec_with_tank is not None and rec_solo_front is not None
    assert "吸血" in rec_with_tank.detected_role_label
    assert "抗伤" in rec_solo_front.detected_role_label


def test_last_death_damage_recap_ocr_and_event_fallback_prompt_counter_items(
    real_repo: StatsRepository,
) -> None:
    """Scenario 13: Last-death high magic share prompts explicit dominant label & MR survival items."""
    me = _player(real_repo, "Aatrox", items=("6610",), kills=3, deaths=3, is_self=True)
    allies = [_player(real_repo, "Jinx"), _player(real_repo, "Ahri")]
    malph = _player(real_repo, "Malphite", items=("3118", "4645"), kills=6, deaths=2, is_enemy=True)
    lux = _player(real_repo, "Lux", items=("6655",), kills=5, deaths=2, is_enemy=True)
    jinx = _player(real_repo, "Jinx", items=("3031",), kills=2, deaths=4, is_enemy=True)

    # 13A: Event attribution fallback (killed by AP Malphite + Lux assist)
    base_snap = _match(me, allies, [malph, lux, jinx], gold=1500.0)
    event_snap = LiveGameSnapshot(
        **{
            **base_snap.__dict__,
            "last_death_event": DeathEventSummary(
                event_id=9,
                event_time=310.0,
                killer_name="EnemyMalph",
                killer_champion_id=malph.champion_id,
                killer_champion_name=malph.champion_name,
                assister_champion_ids=(lux.champion_id,),
                assister_champion_names=(lux.champion_name,),
            ),
        }
    )
    rec_ev = recommend_build(event_snap, real_repo)
    assert rec_ev is not None
    assert rec_ev.last_death is not None and rec_ev.last_death.available is True
    assert rec_ev.last_death.source == "event_attribution"
    assert rec_ev.last_death.dominant_type == "magic"
    assert "魔法伤害最高" in rec_ev.last_death.dominant_label
    assert any(name in ("玛莫提乌斯之噬", "振奋盔甲", "海克斯饮魔刀") for name in rec_ev.last_death.recommended_item_names)
    assert "推荐补" in rec_ev.last_death.recommended_focus

    # 13B: Left-screen OCR physical dominance overrides and recommends physical mitigation (Death's Dance / Sterak's)
    ocr_snap = LiveGameSnapshot(
        **{
            **event_snap.__dict__,
            "death_recap_ocr": DeathDamageProfile(
                available=True,
                source="ocr_left_panel",
                physical_share=0.78,
                magic_share=0.18,
                true_share=0.04,
                total_damage=1980,
                dominant_type="physical",
                dominant_label="物理伤害最高（物理 78% / 魔法 22%）",
                confidence=0.92,
            ),
        }
    )
    rec_ocr = recommend_build(ocr_snap, real_repo)
    assert rec_ocr is not None
    assert rec_ocr.last_death is not None
    assert rec_ocr.last_death.source == "hybrid"
    assert rec_ocr.last_death.dominant_type == "physical"
    assert any(name in ("死亡之舞", "斯特拉克的挑战护手", "兰顿之兆") for name in rec_ocr.last_death.recommended_item_names)
    assert any(i.id in ("6333", "3053") for i in rec_ocr.next_items[:3])


