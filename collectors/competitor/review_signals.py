"""Pure deterministic review authenticity & recurring defect signal analyzer.

Adapted from Vladimir-Human/ru-marketplace-mcp (MIT License).
Zero-LLM, zero-network, zero-PII statistical diagnostics over normalized
buyer reviews from WB, Ozon, Yandex Market, or mixed batches.
Never fabricates a composite "fake score": exposes transparent counts, ratios,
matched duplicate clusters, burst windows, and negation-guarded defect topics.
"""

from __future__ import annotations

import datetime as dt
import math
import re
import statistics
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

_WORD_RE = re.compile(r"[a-zа-яё0-9]+", re.IGNORECASE)
_NEGATION_PREFIX_RE = re.compile(
    r"(?:^|\b)(?:не|нет|без|ни|отсутств\w*|никак\w*)\s+$",
    re.IGNORECASE,
)
_NEGATION_SUFFIX_RE = re.compile(
    r"^[a-zа-яё]*\s+(?:нет|не\s+обнаружен\w*|отсутств\w*|не\s+было|не\s+нашел|не\s+нашла)\b",
    re.IGNORECASE,
)

# Negation-guarded recurring defect topics (Russian e-commerce vocabulary).
_DEFECT_TOPICS: dict[str, tuple[str, ...]] = {
    "broken_or_defective": ("брак", "сломан", "не работает", "не включа", "дефект", "трещин"),
    "damaged_packaging": ("мятая коробк", "порван", "вскрыт", "разбит", "помял", "упаковк"),
    "wrong_item_or_size": (
        "не тот",
        "перепутал",
        "другой цвет",
        "другой размер",
        "маломер",
        "большемер",
    ),
    "missing_parts": ("не хватает", "недокомплект", "отсутствует", "без зарядк", "без крышк"),
    "counterfeit_or_quality": ("подделк", "паль", "реплик", "дешевый пластик", "воняет", "запах"),
    "battery_or_charging": ("не держит заряд", "быстро разряжа", "не заряжа", "аккумулятор"),
}


@dataclass(frozen=True)
class DateBurstWindow:
    date: str
    count: int
    ratio_to_median: float


@dataclass(frozen=True)
class DuplicateCluster:
    review_indices: tuple[int, ...]
    max_similarity: float


@dataclass(frozen=True)
class DefectTopicCount:
    topic: str
    mention_count: int
    low_rating_count: int
    review_indices: tuple[int, ...]


@dataclass(frozen=True)
class ReviewSignalsReport:
    sample_size: int
    marketplaces: tuple[str, ...]
    date_burst_windows: tuple[DateBurstWindow, ...]
    peak_day_count: int
    median_day_count: float
    duplicate_clusters: tuple[DuplicateCluster, ...]
    duplicate_review_count: int
    short_five_star_count: int
    short_five_star_share: float
    five_star_count: int
    short_non_five_share: float
    rating_distribution: dict[int, int]
    mean_rating: float | None
    is_bimodal: bool
    one_star_share: float
    defect_topics: tuple[DefectTopicCount, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _normalize_text(text: str) -> str:
    norm = unicodedata.normalize("NFKC", text).lower().replace("ё", "е")
    return " ".join(_WORD_RE.findall(norm))


def _extract_review_text(rev: Mapping[str, Any]) -> str:
    parts = [
        str(rev.get("text") or rev.get("comment") or "").strip(),
        str(rev.get("pros") or rev.get("positive") or "").strip(),
        str(rev.get("cons") or rev.get("negative") or "").strip(),
    ]
    return " ".join(p for p in parts if p)


def _extract_rating(rev: Mapping[str, Any]) -> int | None:
    raw = rev.get("rating") if rev.get("rating") is not None else rev.get("score")
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        val = round(float(raw))
    except TypeError, ValueError:
        return None
    return val if 1 <= val <= 5 else None


def _extract_date(rev: Mapping[str, Any]) -> str | None:
    raw = rev.get("created_at") or rev.get("published_at") or rev.get("date")
    if isinstance(raw, dt.datetime):
        return raw.date().isoformat()
    if isinstance(raw, dt.date):
        return raw.isoformat()
    if isinstance(raw, str) and len(raw.strip()) >= 10:
        candidate = raw.strip()[:10]
        try:
            dt.date.fromisoformat(candidate)
            return candidate
        except ValueError:
            return None
    return None


def _shingles(norm_text: str, k: int = 3) -> set[str]:
    tokens = norm_text.split()
    if len(tokens) < k:
        return set(tokens) if tokens else set()
    return {" ".join(tokens[i : i + k]) for i in range(len(tokens) - k + 1)}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def _detect_date_bursts(dates: list[str]) -> tuple[tuple[DateBurstWindow, ...], int, float]:
    if not dates:
        return (), 0, 0.0
    by_day = Counter(dates)
    counts = list(by_day.values())
    median_cnt = float(statistics.median(counts))
    peak_cnt = max(counts)
    baseline = max(median_cnt, 1.0)
    bursts: list[DateBurstWindow] = []
    if len(by_day) >= 3:
        for day, cnt in sorted(by_day.items()):
            ratio = cnt / baseline
            if cnt >= 4 and ratio >= 3.0:
                bursts.append(DateBurstWindow(date=day, count=cnt, ratio_to_median=round(ratio, 2)))
    return tuple(bursts), peak_cnt, round(median_cnt, 2)


def _detect_duplicates(
    norm_texts: list[str],
    *,
    similarity_threshold: float = 0.72,
) -> tuple[tuple[DuplicateCluster, ...], int]:
    indexed_shingles: list[tuple[int, set[str]]] = []
    for idx, txt in enumerate(norm_texts):
        if len(txt) >= 18:
            sh = _shingles(txt)
            if len(sh) >= 2:
                indexed_shingles.append((idx, sh))

    # Cap O(N^2) comparison to first 400 substantive reviews for predictable latency
    indexed_shingles = indexed_shingles[:400]
    adj: dict[int, list[tuple[int, float]]] = defaultdict(list)

    for i in range(len(indexed_shingles)):
        idx_a, sh_a = indexed_shingles[i]
        for j in range(i + 1, len(indexed_shingles)):
            idx_b, sh_b = indexed_shingles[j]
            sim = _jaccard(sh_a, sh_b)
            if sim >= similarity_threshold:
                adj[idx_a].append((idx_b, sim))
                adj[idx_b].append((idx_a, sim))

    visited: set[int] = set()
    clusters: list[DuplicateCluster] = []
    dup_indices: set[int] = set()

    for start in sorted(adj):
        if start in visited:
            continue
        stack = [start]
        comp: list[int] = []
        max_sim = 0.0
        while stack:
            node = stack.pop()
            if node in visited:
                continue
            visited.add(node)
            comp.append(node)
            for nb, sim in adj[node]:
                max_sim = max(max_sim, sim)
                if nb not in visited:
                    stack.append(nb)
        if len(comp) >= 2:
            comp.sort()
            dup_indices.update(comp)
            clusters.append(
                DuplicateCluster(review_indices=tuple(comp), max_similarity=round(max_sim, 3))
            )

    return tuple(clusters), len(dup_indices)


def _detect_defects(
    raw_texts: list[str],
    ratings: list[int | None],
) -> tuple[DefectTopicCount, ...]:
    results: list[DefectTopicCount] = []
    for topic, patterns in _DEFECT_TOPICS.items():
        matched_indices: list[int] = []
        low_rating_hits = 0
        for idx, text in enumerate(raw_texts):
            lowered = text.lower().replace("ё", "е")
            if not lowered:
                continue
            matched = False
            for pat in patterns:
                pos = lowered.find(pat)
                while pos >= 0:
                    prefix = lowered[max(0, pos - 24) : pos]
                    suffix = lowered[pos + len(pat) : pos + len(pat) + 28]
                    # Guard against phrases like "без брака", "дефектов нет"
                    if not _NEGATION_PREFIX_RE.search(prefix) and not _NEGATION_SUFFIX_RE.search(
                        suffix
                    ):
                        matched = True
                        break
                    pos = lowered.find(pat, pos + len(pat))
                if matched:
                    break
            if matched:
                matched_indices.append(idx)
                r = ratings[idx]
                if r is not None and r <= 3:
                    low_rating_hits += 1
        if matched_indices:
            results.append(
                DefectTopicCount(
                    topic=topic,
                    mention_count=len(matched_indices),
                    low_rating_count=low_rating_hits,
                    review_indices=tuple(matched_indices),
                )
            )
    results.sort(key=lambda item: (-item.mention_count, item.topic))
    return tuple(results)


def analyze_review_signals(
    reviews: Sequence[Mapping[str, Any]],
    *,
    max_reviews: int = 1000,
) -> ReviewSignalsReport:
    """Compute 5 deterministic statistical signal groups over up to 1000 reviews."""
    batch = list(reviews[:max_reviews])
    marketplaces = tuple(
        sorted({str(r.get("marketplace")).lower() for r in batch if r.get("marketplace")})
    )

    raw_texts: list[str] = []
    norm_texts: list[str] = []
    ratings: list[int | None] = []
    dates: list[str] = []

    for rev in batch:
        txt = _extract_review_text(rev)
        raw_texts.append(txt)
        norm_texts.append(_normalize_text(txt))
        ratings.append(_extract_rating(rev))
        d = _extract_date(rev)
        if d:
            dates.append(d)

    bursts, peak_day, median_day = _detect_date_bursts(dates)
    clusters, dup_count = _detect_duplicates(norm_texts)

    dist: dict[int, int] = {1: 0, 2: 0, 3: 0, 4: 0, 5: 0}
    valid_ratings: list[int] = []
    short_five = 0
    five_total = 0
    short_non_five = 0
    non_five_total = 0

    for txt, rating in zip(norm_texts, ratings, strict=True):
        if rating is None:
            continue
        dist[rating] += 1
        valid_ratings.append(rating)
        is_short = len(txt) <= 15
        if rating == 5:
            five_total += 1
            if is_short:
                short_five += 1
        else:
            non_five_total += 1
            if is_short:
                short_non_five += 1

    mean_rating = round(sum(valid_ratings) / len(valid_ratings), 2) if valid_ratings else None
    total_rated = len(valid_ratings)
    one_star_share = round(dist[1] / total_rated, 4) if total_rated else 0.0
    five_star_share = (dist[5] / total_rated) if total_rated else 0.0
    mid_share = ((dist[2] + dist[3] + dist[4]) / total_rated) if total_rated else 0.0
    is_bimodal = bool(
        total_rated >= 10
        and one_star_share >= 0.20
        and five_star_share >= 0.45
        and mid_share <= 0.20
    )

    short_five_share = round(short_five / five_total, 4) if five_total else 0.0
    short_non_five_share = round(short_non_five / non_five_total, 4) if non_five_total else 0.0
    defects = _detect_defects(raw_texts, ratings)

    return ReviewSignalsReport(
        sample_size=len(batch),
        marketplaces=marketplaces,
        date_burst_windows=bursts,
        peak_day_count=peak_day,
        median_day_count=median_day,
        duplicate_clusters=clusters,
        duplicate_review_count=dup_count,
        short_five_star_count=short_five,
        short_five_star_share=short_five_share,
        five_star_count=five_total,
        short_non_five_share=short_non_five_share,
        rating_distribution=dist,
        mean_rating=mean_rating
        if (mean_rating is not None and math.isfinite(mean_rating))
        else None,
        is_bimodal=is_bimodal,
        one_star_share=one_star_share,
        defect_topics=defects,
    )
