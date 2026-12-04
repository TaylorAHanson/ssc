"""Discover star rating: one 0–5 score per data asset from admin-weighted signals.

The signals are stored on the asset by the catalog sync (``asset_signals``) or
read straight off it (certified, description, tags, owner), so the rating can
be computed for every card in a list without another call. Weights live in
Admin -> Settings and apply as soon as they're saved, which is why the rating
itself is computed when the asset list is served rather than stored.

Each signal scores 0..1, or ``None`` when it isn't known for the asset (no ADOC
rules, lineage not readable, freshness meaningless for a view). Unknown signals
are skipped and the weights of the known ones renormalised. Counting an unknown
as zero would rank an asset nobody runs quality checks on below one that fails
half of them. When the known signals carry too little of the total weight the
asset gets no stars ("not enough data") rather than a score built on one signal.

Everything here is pure: no DB, no settings reads except in ``weights_from``.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional


@dataclass(frozen=True)
class RatingSignal:
    key: str
    label: str
    setting: str
    default_weight: int


SIGNALS: tuple[RatingSignal, ...] = (
    RatingSignal("certified", "Certified", "DISCOVER_RATING_WEIGHT_CERTIFIED", 30),
    RatingSignal("quality", "Quality", "DISCOVER_RATING_WEIGHT_QUALITY", 25),
    RatingSignal("popularity", "Popularity", "DISCOVER_RATING_WEIGHT_POPULARITY", 25),
    RatingSignal("freshness", "Freshness", "DISCOVER_RATING_WEIGHT_FRESHNESS", 20),
    RatingSignal("documented", "Documented", "DISCOVER_RATING_WEIGHT_DOCUMENTED", 0),
    RatingSignal("owner", "Has owner", "DISCOVER_RATING_WEIGHT_OWNER", 0),
)

# Below this share of the total weight, the known signals don't say enough.
MIN_KNOWN_WEIGHT_SHARE = 0.5

# Asset types whose "last altered" time tracks data changes. A view's or metric
# view's only moves when its definition changes, so freshness is unknown there.
_FRESHNESS_TYPES = frozenset({"MANAGED", "EXTERNAL", "TABLE", "MATERIALIZED_VIEW", "STREAMING_TABLE",
                              "FOREIGN", "MANAGED_SHALLOW_CLONE", "EXTERNAL_SHALLOW_CLONE"})


def weights_from(settings: Any) -> Dict[str, float]:
    """Each signal's weight from settings, clamped to >= 0."""
    out: Dict[str, float] = {}
    for s in SIGNALS:
        try:
            value = float(getattr(settings, s.setting, s.default_weight))
        except (TypeError, ValueError):
            value = float(s.default_weight)
        out[s.key] = max(0.0, value)
    return out


# ---------------------------------------------------------------------------
# Signal scores (each 0..1, or None = unknown)
# ---------------------------------------------------------------------------
def popularity_raw(readers: Optional[int], dashboards: Optional[int]) -> Optional[float]:
    """Usage on a log scale: distinct readers plus the dashboards built on the asset.

    ``None`` readers means lineage couldn't be read, so popularity is unknown.
    A dashboard counts for a few readers: everyone who opens it reads the table.
    """
    if readers is None:
        return None
    return math.log1p(max(0, int(readers))) + 1.5 * math.log1p(max(0, int(dashboards or 0)))


def popularity_scores(raw_by_id: Mapping[str, Optional[float]]) -> Dict[str, Optional[float]]:
    """Rank usage across the catalog so one very busy table doesn't flatten the rest.

    Unused assets score 0. Used ones score 0.2..1 by percentile rank among the
    used ones (ties share their average rank), so the most-read asset is 1.0
    and "read by someone" always beats "read by nobody".
    """
    out: Dict[str, Optional[float]] = {k: (None if v is None else 0.0) for k, v in raw_by_id.items()}
    used = sorted(((v, k) for k, v in raw_by_id.items() if v is not None and v > 0))
    n = len(used)
    i = 0
    while i < n:
        j = i
        while j + 1 < n and used[j + 1][0] == used[i][0]:
            j += 1
        avg_rank = (i + j) / 2 + 1  # 1-based
        for _, key in used[i:j + 1]:
            out[key] = round(0.2 + 0.8 * (avg_rank / n), 4)
        i = j + 1
    return out


def _parse_time(value: Any) -> Optional[datetime]:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00").replace(" ", "T", 1))
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def tracks_data_changes(asset_type: Optional[str]) -> bool:
    """Whether the asset type's "last altered" time moves when its data does."""
    return (asset_type or "").upper() in _FRESHNESS_TYPES


def freshness_score(asset_type: Optional[str], last_altered: Any, half_life_days: float,
                    now: Optional[datetime] = None) -> Optional[float]:
    """Exponential decay on days since the data last changed; unknown for views."""
    if not tracks_data_changes(asset_type):
        return None
    when = _parse_time(last_altered)
    if when is None:
        return None
    now = now or datetime.now(timezone.utc)
    age_days = max(0.0, (now - when).total_seconds() / 86400)
    half_life = max(0.1, float(half_life_days or 30))
    return round(0.5 ** (age_days / half_life), 4)


def quality_score(quality: Optional[Mapping[str, Any]]) -> Optional[float]:
    """ADOC pass rate. No rules checked in the window = unknown, not zero."""
    if not quality or not quality.get("rules"):
        return None
    rate = quality.get("pass_rate")
    try:
        return max(0.0, min(1.0, float(rate)))
    except (TypeError, ValueError):
        return None


def documented_score(description: Optional[str], tags: Optional[Iterable[str]]) -> float:
    """A description is most of it; any tags are the rest."""
    score = 0.7 if (description or "").strip() else 0.0
    if tags and any(str(t).strip() for t in tags):
        score += 0.3
    return round(score, 4)


def owner_score(owner_source: Optional[str]) -> float:
    """A named business owner or data-owner tag is full marks; only the raw
    Unity Catalog object owner (often a service principal) is half."""
    if owner_source in ("subdomain", "domain", "owner_tag"):
        return 1.0
    if owner_source == "object_owner":
        return 0.5
    return 0.0


# ---------------------------------------------------------------------------
# Combining
# ---------------------------------------------------------------------------
def to_stars(score: float) -> float:
    """0..1 -> 0..5 in half steps."""
    # Half up, not Python's half-to-even, so 0.05 is half a star rather than none.
    return math.floor(max(0.0, min(1.0, score)) * 10 + 0.5) / 2


def compute_rating(scores: Mapping[str, Optional[float]], weights: Mapping[str, float]) -> Dict[str, Any]:
    """Weighted mean over the known signals, renormalised.

    Returns ``{stars, score, enough_data, known_weight_share, signals}``.
    ``stars``/``score`` are ``None`` when the known signals carry less than
    ``MIN_KNOWN_WEIGHT_SHARE`` of the total weight, or every weight is zero.
    ``signals`` lists every weighted signal (weight > 0) with its score.
    """
    total = sum(w for w in weights.values() if w > 0)
    signals: List[Dict[str, Any]] = []
    known_weight = 0.0
    weighted = 0.0
    for s in SIGNALS:
        w = float(weights.get(s.key, 0) or 0)
        if w <= 0:
            continue
        value = scores.get(s.key)
        signals.append({"key": s.key, "label": s.label, "weight": w,
                        "score": None if value is None else round(float(value), 4)})
        if value is not None:
            known_weight += w
            weighted += w * float(value)
    share = (known_weight / total) if total else 0.0
    enough = total > 0 and known_weight > 0 and share >= MIN_KNOWN_WEIGHT_SHARE
    score = round(weighted / known_weight, 4) if enough else None
    return {
        "stars": to_stars(score) if score is not None else None,
        "score": score,
        "enough_data": enough,
        "known_weight_share": round(share, 4),
        "signals": signals,
    }


def rate_asset(
    *,
    asset_type: Optional[str],
    certified: bool,
    description: Optional[str],
    tags: Optional[Iterable[str]],
    owner_source: Optional[str],
    stored: Optional[Mapping[str, Any]],
    weights: Mapping[str, float],
    half_life_days: float,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """The rating for one asset, plus the raw facts behind each signal.

    ``stored`` is the asset's ``rating_signals`` from the catalog sync; before
    the first sync that fills it, quality and popularity are unknown.
    """
    stored = stored or {}
    quality = stored.get("quality") if isinstance(stored.get("quality"), Mapping) else None
    scores = {
        "certified": 1.0 if certified else 0.0,
        "quality": quality_score(quality),
        "popularity": stored.get("popularity"),
        "freshness": freshness_score(asset_type, stored.get("last_altered"), half_life_days, now),
        "documented": documented_score(description, tags),
        "owner": owner_score(owner_source),
    }
    rating = compute_rating(scores, weights)
    rating["facts"] = {
        "certified": bool(certified),
        "quality": dict(quality) if quality else None,
        "readers": stored.get("readers"),
        "dashboards": stored.get("dashboards"),
        "lookback_days": stored.get("lookback_days"),
        # Only where it tracks the data: a view's moves when its definition changes.
        "last_altered": stored.get("last_altered") if tracks_data_changes(asset_type) else None,
        "computed_at": stored.get("computed_at"),
    }
    return rating
