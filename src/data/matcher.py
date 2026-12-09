"""Fuzzy name matching and champion-aware recommendation queries.

OCR output is noisy: card titles may contain spaces, punctuation, a rarity
prefix, or a single wrong glyph.  Matching therefore goes through a normalized
index with a conservative similarity fallback.  False positives are worse than
"no card detected" because they would recommend the wrong augment.
"""

from __future__ import annotations

import difflib
import logging
import re
import threading
import unicodedata
from collections.abc import Iterable, Sequence
from functools import lru_cache
from typing import ClassVar

try:
    from pypinyin import lazy_pinyin
except Exception:  # pragma: no cover - optional at import time
    lazy_pinyin = None

try:
    from rapidfuzz import fuzz as rapid_fuzz
except Exception:  # pragma: no cover - optional at import time
    rapid_fuzz = None

from .models import (
    Augment,
    AugmentEvaluation,
    AugmentMatch,
    Champion,
    ChampionSummary,
    OCRLine,
)
from .scoring import evaluate_candidate, tags_for_candidate
from .store import StatsRepository

log = logging.getLogger(__name__)

_PUNCT_RE = re.compile(r"[\s·•・:：,，.。!！?？/\\|()（）\[\]【】<>《》\"'“”‘’_\-—++=*#~`^%&;；]+")
_RARITY_TOKENS = ("棱彩", "黄金", "白银", "银色", "金色", "prismatic", "gold", "silver")
_GENERIC_PREFIXES = ("海克斯强化", "海克斯", "强化", "新")
_TRADITIONAL = str.maketrans(
    {
        "爾": "尔",
        "劍": "剑",
        "龍": "龙",
        "戰": "战",
        "術": "术",
        "傷": "伤",
        "擊": "击",
        "體": "体",
        "強": "强",
        "無": "无",
        "聖": "圣",
        "靈": "灵",
        "風": "风",
        "電": "电",
        "魔": "魔",
        "獸": "兽",
        "獵": "猎",
        "殺": "杀",
        "機": "机",
        "槍": "枪",
        "彈": "弹",
        "護": "护",
        "衛": "卫",
        "飲": "饮",
        "血": "血",
        "藥": "药",
        "劑": "剂",
        "虧": "亏",
        "損": "损",
        "癒": "愈",
        "復": "复",
        "歸": "归",
        "來": "来",
        "個": "个",
        "點": "点",
        "級": "级",
        "層": "层",
        "疊": "叠",
        "轉": "转",
        "換": "换",
        "質": "质",
        "變": "变",
        "階": "阶",
        "終": "终",
        "極": "极",
        "喚": "唤",
        "醒": "醒",
        "環": "环",
        "繞": "绕",
        "鏡": "镜",
        "準": "准",
        "備": "备",
        "遠": "远",
        "離": "离",
        "衝": "冲",
        "鋒": "锋",
        "陷": "陷",
        "阱": "阱",
        "陣": "阵",
        "營": "营",
        "勢": "势",
        "勳": "勋",
        "章": "章",
        "獎": "奖",
        "勵": "励",
        "寶": "宝",
        "藏": "藏",
        "詛": "诅",
        "咒": "咒",
        "獻": "献",
        "祭": "祭",
        "犧": "牺",
        "牲": "牲",
        "審": "审",
        "判": "判",
        "斷": "断",
        "鏈": "链",
        "鎖": "锁",
        "顆": "颗",
        "癮": "瘾",
        "戮": "戮",
        "時": "时",
        "間": "间",
        "開": "开",
        "關": "关",
        "閉": "闭",
        "啟": "启",
        "動": "动",
        "態": "态",
        "總": "总",
        "結": "结",
        "算": "算",
        "數": "数",
        "據": "据",
        "輸": "输",
        "贏": "赢",
        "敗": "败",
        "勝": "胜",
        "負": "负",
        "場": "场",
        "對": "对",
        "局": "局",
        "隊": "队",
        "員": "员",
        "選": "选",
        "擇": "择",
        "推": "推",
        "薦": "荐",
        "價": "价",
        "值": "值",
        "優": "优",
        "劣": "劣",
        "樣": "样",
        "本": "本",
        "穩": "稳",
        "健": "健",
        "險": "险",
        "避": "避",
        "坑": "坑",
        "英": "英",
        "雄": "雄",
        "契": "契",
        "合": "合",
        "熱": "热",
        "門": "门",
        "首": "首",
    }
)


def normalize_text(value: str) -> str:
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", str(value)).translate(_TRADITIONAL)
    text = text.casefold()
    return _PUNCT_RE.sub("", text)


def _strip_generic(text: str) -> str:
    result = text
    changed = True
    while changed:
        changed = False
        for prefix in (*_RARITY_TOKENS, *_GENERIC_PREFIXES):
            prefix_n = normalize_text(prefix)
            if prefix_n and result.startswith(prefix_n) and len(result) > len(prefix_n) + 1:
                result = result[len(prefix_n) :]
                changed = True
        for suffix in ("强化", "海克斯", "新", "棱彩", "黄金", "白银"):
            suffix_n = normalize_text(suffix)
            if suffix_n and result.endswith(suffix_n) and len(result) > len(suffix_n) + 1:
                result = result[: -len(suffix_n)]
                changed = True
    return result


def text_variants(value: str) -> set[str]:
    normalized = normalize_text(value)
    variants = {normalized}
    stripped = _strip_generic(normalized)
    if stripped:
        variants.add(stripped)
    # OCR often emits a leading/trailing number or a rarity word on its own.
    bare = re.sub(r"^[0-9]+|[0-9]+$", "", stripped)
    if bare:
        variants.add(bare)
    return {item for item in variants if item}


def _similarity(left: str, right: str) -> float:
    if left == right:
        return 1.0
    if not left or not right:
        return 0.0
    if len(left) >= 3 and len(right) >= 3 and (left in right or right in left):
        shorter = min(len(left), len(right))
        longer = max(len(left), len(right))
        return 0.94 + 0.06 * (shorter / longer)
    return difflib.SequenceMatcher(None, left, right, autojunk=False).ratio()


@lru_cache(maxsize=4096)
def _pinyin_key(text: str) -> str:
    if not text:
        return ""
    if lazy_pinyin is None:
        return text
    try:
        return "".join(lazy_pinyin(text, errors="ignore"))
    except Exception:
        return text


def closed_text_score(left: str, right: str) -> float:
    """0–1 score combining glyph similarity and pinyin similarity."""

    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    if rapid_fuzz is not None:
        glyph = rapid_fuzz.ratio(left, right) / 100.0
        pinyin = rapid_fuzz.ratio(_pinyin_key(left), _pinyin_key(right)) / 100.0
    else:
        glyph = difflib.SequenceMatcher(None, left, right, autojunk=False).ratio()
        pinyin = difflib.SequenceMatcher(
            None, _pinyin_key(left), _pinyin_key(right), autojunk=False
        ).ratio()
    return 0.6 * glyph + 0.4 * pinyin


class NameMatcher:
    """Generic normalized-name index with conservative fuzzy fallback."""

    def __init__(self, entries: Iterable[tuple[int, str, Sequence[str]]], *, threshold: float = 0.72) -> None:
        self.threshold = threshold
        self._entries: list[tuple[int, str, set[str]]] = []
        for key, name, aliases in entries:
            variants: set[str] = set()
            for value in (name, *aliases):
                variants.update(text_variants(value))
            variants = {value for value in variants if value}
            if variants:
                self._entries.append((int(key), str(name), variants))

    def match(self, text: str) -> tuple[int, str, float] | None:
        normalized = normalize_text(text)
        if not normalized:
            return None
        best: tuple[int, str, float] | None = None
        candidates = text_variants(text)
        for key, name, variants in self._entries:
            for candidate in candidates:
                for variant in variants:
                    if candidate == variant:
                        score = 1.0
                    elif len(candidate) >= 3 and len(variant) >= 3 and (
                        candidate in variant or variant in candidate
                    ):
                        # A partial title ("命运之") is not enough on its own;
                        # the detector can still join adjacent OCR lines.
                        score = min(len(candidate), len(variant)) / max(len(candidate), len(variant))
                    elif min(len(candidate), len(variant)) <= 2:
                        continue
                    else:
                        score = _similarity(candidate, variant)
                    if best is None or score > best[2]:
                        best = (key, name, score)
                    if score == 1.0:
                        return best
        if best is not None and best[2] >= self.threshold:
            return best
        return None

    def closed_match(self, text: str, *, threshold: float = 0.65) -> tuple[int, str, float] | None:
        """Closed-set OCR correction with glyph + pinyin similarity."""

        normalized = normalize_text(text)
        if len(normalized) < 2:
            return None
        candidates = text_variants(text)
        if not candidates:
            return None
        best: tuple[int, str, float] | None = None
        for key, name, variants in self._entries:
            for candidate in candidates:
                for variant in variants:
                    if len(variant) < 2:
                        continue
                    score = closed_text_score(candidate, variant)
                    if best is None or score > best[2]:
                        best = (key, name, score)
                    if score >= 0.999:
                        return best
        if best is not None and best[2] >= threshold:
            return best
        return None

    def __len__(self) -> int:
        return len(self._entries)


class ChampionMatcher:
    # Riot internal/display alias variants observed in Live Client Data / LCU.
    _ALIAS_EQUIVALENTS: ClassVar[dict[str, str]] = {
        "wukong": "monkeyking",
        "monkeyking": "monkeyking",
        "fiddlesticks": "fiddlesticks",
        "nunuwillump": "nunu",
        "nunuandwillump": "nunu",
        "renataglasc": "renata",
        "mundo": "drmundo",
        "drmundo": "drmundo",
        "jarvan4": "jarvaniv",
        "jarvaniv": "jarvaniv",
    }

    def __init__(self, champions: Iterable[Champion], *, threshold: float = 0.7) -> None:
        champ_list = list(champions)
        self._by_id = {champion.id: champion for champion in champ_list}
        self._exact_index: dict[str, Champion] = {}
        for champion in champ_list:
            keys = [champion.alias, champion.name, champion.title]
            if champion.title and champion.name:
                keys.append(f"{champion.title}{champion.name}")
                keys.append(f"{champion.name}{champion.title}")
            for raw_key in keys:
                norm = normalize_text(raw_key)
                if norm and norm not in self._exact_index:
                    self._exact_index[norm] = champion
        for variant, canonical in self._ALIAS_EQUIVALENTS.items():
            target = self._exact_index.get(canonical)
            if target is not None and variant not in self._exact_index:
                self._exact_index[variant] = target
        self._matcher = NameMatcher(
            ((c.id, c.name, (c.alias, c.title)) for c in champ_list if c.name or c.alias),
            threshold=threshold,
        )

    def by_id(self, champion_id: int | str | None) -> Champion | None:
        try:
            return self._by_id.get(int(champion_id or 0))
        except (TypeError, ValueError):
            return None

    def by_exact(self, name: str) -> Champion | None:
        """Deterministic exact lookup by normalized alias, Chinese name or title.

        Intended for structured API payloads (Live Client Data / LCU) where
        fuzzy matching could mis-map generic tokens such as ``Name`` -> ``Nami``.
        """

        norm = normalize_text(name)
        if not norm:
            return None
        direct = self._exact_index.get(norm)
        if direct is not None:
            return direct
        mapped = self._ALIAS_EQUIVALENTS.get(norm)
        if mapped:
            return self._exact_index.get(mapped)
        return None

    def by_name(self, name: str) -> Champion | None:
        exact = self.by_exact(name)
        if exact is not None:
            return exact
        found = self._matcher.match(name)
        return self._by_id.get(found[0]) if found else None

    def match(self, name: str) -> tuple[Champion, float] | None:
        exact = self.by_exact(name)
        if exact is not None:
            return (exact, 1.0)
        found = self._matcher.match(name)
        if not found:
            return None
        champion = self._by_id.get(found[0])
        return (champion, found[2]) if champion else None


class StatsMatcher:
    """High-level queries used by the panels and the LCU controller."""

    def __init__(self, repository: StatsRepository, *, threshold: float = 0.72) -> None:
        self.repo = repository
        self.threshold = threshold
        self._lock = threading.RLock()
        self._augment_matcher: NameMatcher | None = None
        self._champion_matcher: ChampionMatcher | None = None
        self._augment_count = -1
        self._champion_count = -1

    # ------------------------------------------------------------ name indexes
    def _ensure_indexes(self) -> None:
        with self._lock:
            augments = self.repo.augments()
            champions = self.repo.champions()
            if self._augment_matcher is None or self._augment_count != len(augments):
                self._augment_matcher = NameMatcher(
                    ((a.id, a.name, ()) for a in augments), threshold=self.threshold
                )
                self._augment_count = len(augments)
            if self._champion_matcher is None or self._champion_count != len(champions):
                self._champion_matcher = ChampionMatcher(champions)
                self._champion_count = len(champions)

    @property
    def augment_matcher(self) -> NameMatcher:
        self._ensure_indexes()
        assert self._augment_matcher is not None
        return self._augment_matcher

    @property
    def champion_matcher(self) -> ChampionMatcher:
        self._ensure_indexes()
        assert self._champion_matcher is not None
        return self._champion_matcher

    def invalidate(self) -> None:
        with self._lock:
            self._augment_matcher = None
            self._champion_matcher = None
            self._augment_count = -1
            self._champion_count = -1

    # --------------------------------------------------------------- matching
    def match_augment(self, text: str, *, confidence: float = 1.0) -> AugmentMatch | None:
        found = self.augment_matcher.match(text)
        if not found:
            return None
        augment = self.repo.get_augment(found[0])
        if not augment:
            return None
        return AugmentMatch(
            augment=augment,
            raw_text=text,
            confidence=max(0.0, min(1.0, confidence)),
            match_score=found[2],
        )

    def match_augment_closed(
        self,
        text: str,
        *,
        confidence: float = 1.0,
        threshold: float = 0.65,
        center_x: float = 0.0,
        center_y: float = 0.0,
    ) -> AugmentMatch | None:
        found = self.augment_matcher.closed_match(text, threshold=threshold)
        if not found:
            return None
        augment = self.repo.get_augment(found[0])
        if not augment:
            return None
        return AugmentMatch(
            augment=augment,
            raw_text=text,
            confidence=max(0.0, min(1.0, confidence)),
            match_score=found[2],
            center_x=center_x,
            center_y=center_y,
        )

    def match_augment_lines(
        self,
        lines: Iterable[OCRLine],
        *,
        min_confidence: float = 0.4,
        threshold: float | None = None,
    ) -> list[AugmentMatch]:
        threshold = self.threshold if threshold is None else threshold
        best: dict[int, AugmentMatch] = {}
        for line in lines:
            if line.confidence < min_confidence:
                continue
            found = self.augment_matcher.match(line.text)
            if not found or found[2] < threshold:
                continue
            augment = self.repo.get_augment(found[0])
            if not augment:
                continue
            match = AugmentMatch(
                augment=augment,
                raw_text=line.text,
                confidence=line.confidence,
                match_score=found[2],
                center_x=line.center_x,
                center_y=line.center_y,
            )
            current = best.get(augment.id)
            if current is None or (match.confidence * match.match_score) > (
                current.confidence * current.match_score
            ):
                best[augment.id] = match
        matches = list(best.values())
        if any(match.center_x for match in matches):
            matches.sort(key=lambda item: (item.center_y, item.center_x))
        return matches

    # ---------------------------------------------------------- recommendations
    def _all_champion_evaluations(self, champion: Champion) -> list[AugmentEvaluation]:
        rows = self.repo.champion_augments(champion.id)
        result: list[AugmentEvaluation] = []
        for augment_id, stats in rows.items():
            augment = self.repo.get_augment(augment_id)
            if not augment:
                continue
            result.append(self._evaluate(champion, augment, stats))
        return result

    def _evaluate(self, champion: Champion, augment: Augment, stats=None) -> AugmentEvaluation:
        if stats is None:
            stats = self.repo.get_champion_augment(champion.id, augment.id)
        adjusted, delta, pick_rate, score = evaluate_candidate(
            global_rate=augment.win_rate,
            global_games=augment.games,
            global_wins=augment.wins,
            champion_rate=stats.win_rate if stats else augment.win_rate,
            champion_games=stats.games if stats else 0,
            champion_wins=stats.wins if stats else 0,
            champion_baseline=champion.win_rate,
            player_games=max(1, champion.games),
            low_sample=bool(stats and stats.low_sample),
        )
        if stats is None:
            # No champion-specific pair: show the global augment rate without
            # pretending it is a champion delta or champion pick rate.
            delta = 0.0
            pick_rate = augment.pick_rate
        tags = tags_for_candidate(
            delta=delta,
            global_tier=augment.tier,
            games=stats.games if stats else augment.games,
            low_sample=bool(stats and stats.low_sample),
            pick_rate=pick_rate,
            is_best=False,
        )
        if stats is None:
            tags = tuple(tag for tag in tags if "契合" not in tag)
        return AugmentEvaluation(
            augment=augment,
            champion_stats=stats,
            adjusted_win_rate=adjusted,
            delta=delta,
            pick_rate=pick_rate,
            score=score,
            tier=augment.tier,
            tags=tags,
        )

    def champion_summary(self, champion_id: int, *, top_n: int = 5) -> ChampionSummary | None:
        champion = self.repo.get_champion(champion_id)
        if not champion:
            return None
        evaluations = [item for item in self._all_champion_evaluations(champion) if item.games >= 30]
        if not evaluations:
            # A brand new champion may only have global data; show the overall
            # best augments rather than an empty panel.
            evaluations = [self._evaluate(champion, augment) for augment in self.repo.augments()]
        evaluations.sort(key=lambda item: (item.score, item.games), reverse=True)
        top = tuple(evaluations[:top_n])
        build = self.repo.get_build(champion_id)
        return ChampionSummary(
            champion=champion,
            top_augments=top,
            build=build,
            style_label=self.style_label(champion, top),
        )

    def evaluate_choices(
        self, champion_id: int, augment_ids: Iterable[int], *, top_n: int | None = None
    ) -> list[AugmentEvaluation]:
        champion = self.repo.get_champion(champion_id)
        if not champion:
            return []
        seen: set[int] = set()
        result: list[AugmentEvaluation] = []
        for augment_id in augment_ids:
            if augment_id in seen:
                continue
            seen.add(augment_id)
            augment = self.repo.get_augment(augment_id)
            if not augment:
                continue
            result.append(self._evaluate(champion, augment))
        result.sort(key=lambda item: (item.score, item.games), reverse=True)
        if top_n is not None:
            result = result[:top_n]
        final: list[AugmentEvaluation] = []
        for index, item in enumerate(result):
            is_best = index == 0
            tags = list(item.tags)
            if is_best and "首选" not in tags:
                tags.insert(0, "首选")
            final.append(
                AugmentEvaluation(
                    augment=item.augment,
                    champion_stats=item.champion_stats,
                    adjusted_win_rate=item.adjusted_win_rate,
                    delta=item.delta,
                    pick_rate=item.pick_rate,
                    score=item.score,
                    tier=item.tier,
                    tags=tuple(tags),
                    rank=index + 1,
                    is_best=is_best,
                )
            )
        return final

    def evaluate_detected(self, champion_id: int, matches: Iterable[AugmentMatch]) -> list[AugmentEvaluation]:
        return self.evaluate_choices(champion_id, (match.augment.id for match in matches))

    def recommended_augment_ids(self, champion_id: int, limit: int = 4) -> list[int]:
        summary = self.champion_summary(champion_id, top_n=limit)
        return [item.augment.id for item in summary.top_augments] if summary else []

    def style_label(self, champion: Champion, top: Sequence[AugmentEvaluation]) -> str:
        keyword_groups = [
            ("攻速", ("攻速", "攻击速度", "普攻", "射击", "弓")),
            ("暴击", ("暴击", "暴击率", "无尽")),
            ("法强", ("法术强度", "法强", "技能伤害", "魔法伤害")),
            ("技能急速", ("技能急速", "终极技能", "冷却", "大招")),
            ("坦克", ("最大生命", "护甲", "魔抗", "抗性", "坦克")),
            ("续航", ("治疗", "护盾", "生命回复", "回复")),
            ("经济", ("金币", "经济", "利息")),
        ]
        scores = {label: 0 for label, _ in keyword_groups}
        for evaluation in top[:4]:
            text = f"{evaluation.augment.name}{evaluation.augment.description}"
            for label, keywords in keyword_groups:
                if any(keyword in text for keyword in keywords):
                    scores[label] += 1
        best = [label for label, score in sorted(scores.items(), key=lambda kv: kv[1], reverse=True) if score]
        if best:
            return " / ".join(best[:2]) + " 取向"
        mapping = {
            "marksman": "持续输出",
            "mage": "法术爆发",
            "assassin": "爆发刺客",
            "tank": "前排承伤",
            "support": "团队增益",
            "fighter": "战士续航",
        }
        for tag in champion.tags:
            if tag in mapping:
                return mapping[tag]
        return "均衡强化"
