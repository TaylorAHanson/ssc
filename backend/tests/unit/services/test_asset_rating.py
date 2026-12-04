"""Discover star rating: scoring, the refresh-time signal queries, and the served shape."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.config import settings
from app.services import asset_rating as r
from app.services import asset_signals as sig

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
DEFAULT_WEIGHTS = {s.key: float(s.default_weight) for s in r.SIGNALS}


# ---------------------------------------------------------------------------
# Combining signals
# ---------------------------------------------------------------------------
def test_unknown_signals_are_skipped_not_counted_as_zero():
    """No ADOC rules shouldn't rank below failing half of them."""
    unchecked = r.compute_rating({"certified": 1.0, "quality": None, "popularity": 1.0, "freshness": 1.0},
                                 DEFAULT_WEIGHTS)
    assert unchecked["score"] == 1.0
    assert unchecked["stars"] == 5.0
    half_failing = r.compute_rating({"certified": 1.0, "quality": 0.5, "popularity": 1.0, "freshness": 1.0},
                                    DEFAULT_WEIGHTS)
    assert half_failing["score"] < unchecked["score"]


def test_weights_are_renormalised_over_known_signals():
    out = r.compute_rating({"certified": 0.0, "quality": None, "popularity": 1.0, "freshness": None},
                           DEFAULT_WEIGHTS)
    # Known: certified 30 (0) + popularity 25 (1) -> 25/55.
    assert out["score"] == pytest.approx(25 / 55, abs=1e-4)
    assert out["known_weight_share"] == pytest.approx(0.55)
    assert out["enough_data"] is True


def test_too_little_known_weight_gives_no_stars():
    out = r.compute_rating({"certified": 1.0, "quality": None, "popularity": None, "freshness": None},
                           DEFAULT_WEIGHTS)
    assert out["enough_data"] is False
    assert out["stars"] is None and out["score"] is None


def test_all_zero_weights_turn_the_rating_off():
    out = r.compute_rating({"certified": 1.0}, {k: 0 for k in DEFAULT_WEIGHTS})
    assert out == {"stars": None, "score": None, "enough_data": False, "known_weight_share": 0.0, "signals": []}


def test_zero_weight_signals_are_not_listed():
    keys = [s["key"] for s in r.compute_rating({}, DEFAULT_WEIGHTS)["signals"]]
    assert keys == ["certified", "quality", "popularity", "freshness"]


@pytest.mark.parametrize("score,stars", [(0, 0), (0.04, 0), (0.05, 0.5), (0.5, 2.5), (0.94, 4.5), (0.96, 5), (1, 5)])
def test_stars_are_half_steps(score, stars):
    assert r.to_stars(score) == stars


def test_weights_come_from_settings_and_negative_is_zero(monkeypatch):
    monkeypatch.setattr(settings, "DISCOVER_RATING_WEIGHT_QUALITY", -5, raising=False)
    monkeypatch.setattr(settings, "DISCOVER_RATING_WEIGHT_DOCUMENTED", 10, raising=False)
    w = r.weights_from(settings)
    assert w["quality"] == 0 and w["documented"] == 10


# ---------------------------------------------------------------------------
# Individual signals
# ---------------------------------------------------------------------------
def test_popularity_is_ranked_and_unused_scores_zero():
    raw = {"a": 0.0, "b": r.popularity_raw(1, 0), "c": r.popularity_raw(500, 3), "d": None}
    out = r.popularity_scores(raw)
    assert out["a"] == 0.0
    assert out["d"] is None
    assert out["c"] == 1.0
    assert 0.2 < out["b"] < out["c"]


def test_popularity_ties_share_a_rank():
    out = r.popularity_scores({"a": 2.0, "b": 2.0, "c": 5.0})
    assert out["a"] == out["b"] < out["c"]


def test_popularity_is_unknown_when_lineage_could_not_be_read():
    assert r.popularity_raw(None, 4) is None


def test_freshness_decays_by_half_life_and_is_unknown_for_views():
    assert r.freshness_score("MANAGED", NOW, 30, NOW) == 1.0
    assert r.freshness_score("MANAGED", (NOW - timedelta(days=30)).isoformat(), 30, NOW) == pytest.approx(0.5)
    assert r.freshness_score("EXTERNAL", "2026-10-02 00:00:00", 30, NOW) == pytest.approx(0.25, abs=1e-3)
    assert r.freshness_score("VIEW", NOW, 30, NOW) is None
    assert r.freshness_score("METRIC_VIEW", NOW, 30, NOW) is None
    assert r.freshness_score("MANAGED", None, 30, NOW) is None


def test_quality_needs_rules():
    assert r.quality_score(None) is None
    assert r.quality_score({"rules": 0, "pass_rate": None}) is None
    assert r.quality_score({"rules": 20, "pass_rate": 0.95}) == 0.95


def test_documented_and_owner():
    assert r.documented_score("Orders", ["pii=no"]) == 1.0
    assert r.documented_score("  ", []) == 0.0
    assert r.owner_score("owner_tag") == 1.0
    assert r.owner_score("object_owner") == 0.5
    assert r.owner_score(None) == 0.0


def test_rate_asset_carries_the_facts_behind_the_score():
    stored = {"readers": 42, "dashboards": 2, "popularity": 0.9, "last_altered": NOW.isoformat(),
              "lookback_days": 30, "computed_at": NOW.isoformat(),
              "quality": {"rules": 25, "failed": 1, "pass_rate": 0.96, "last_checked": "2026-11-30", "failing": []}}
    out = r.rate_asset(asset_type="MANAGED", certified=True, description="d", tags=[], owner_source=None,
                       stored=stored, weights=DEFAULT_WEIGHTS, half_life_days=30, now=NOW)
    assert out["enough_data"] and out["stars"] == 5.0
    assert out["facts"]["readers"] == 42 and out["facts"]["quality"]["pass_rate"] == 0.96


def test_rate_asset_before_the_first_signal_sync():
    out = r.rate_asset(asset_type="METRIC_VIEW", certified=True, description=None, tags=None, owner_source=None,
                       stored=None, weights=DEFAULT_WEIGHTS, half_life_days=30, now=NOW)
    # Only certified (30 of 100) is known.
    assert out["enough_data"] is False


def test_views_do_not_report_a_data_change_time():
    stored = {"last_altered": NOW.isoformat()}
    view = r.rate_asset(asset_type="VIEW", certified=False, description=None, tags=None, owner_source=None,
                        stored=stored, weights=DEFAULT_WEIGHTS, half_life_days=30, now=NOW)
    table = r.rate_asset(asset_type="MANAGED", certified=False, description=None, tags=None, owner_source=None,
                         stored=stored, weights=DEFAULT_WEIGHTS, half_life_days=30, now=NOW)
    assert view["facts"]["last_altered"] is None
    assert table["facts"]["last_altered"] == NOW.isoformat()


# ---------------------------------------------------------------------------
# Refresh-time queries
# ---------------------------------------------------------------------------
def test_readers_query_counts_people_in_scope():
    q = sig.build_readers_query(["sales", "o'neil"], 30)
    assert "COUNT(DISTINCT created_by)" in q
    assert "created_by LIKE '%@%'" in q
    assert "INTERVAL 30 DAYS" in q
    assert "source_table_catalog IN ('sales', 'o\\'neil')" in q
    assert "'METRIC_VIEW'" in q
    assert "NOT IN ('system', 'samples')" in sig.build_readers_query(None, 7)


def test_quality_query_rolls_up_latest_result_per_rule_item():
    q = sig.build_quality_query("adoc.hist", 14)
    for table in ("adoc_dq_history", "adoc_freshness_history", "adoc_schema_drift_history"):
        assert f"adoc.hist.{table}" in q
    assert "PARTITION BY assetUid, ruleItemId ORDER BY processed_at DESC" in q
    assert "date_sub(current_date(), 14)" in q
    assert "WHERE rn = 1" in q and "GROUP BY assetUid" in q
    # Every result counts, not just failures.
    assert "AND resultPercent < threshold\n" not in q


def test_asset_uid_matching_is_by_whole_name():
    wanted = {"main.sales.orders": "main.sales.orders", "main.sales.orders_v2": "main.sales.orders_v2"}
    assert sig.match_asset_uid("snowflake_ds.main.sales.orders", wanted) == "main.sales.orders"
    assert sig.match_asset_uid("42:main.sales.orders_v2", wanted) == "main.sales.orders_v2"
    assert sig.match_asset_uid("MAIN.SALES.ORDERS", wanted) == "main.sales.orders"
    assert sig.match_asset_uid("main.sales.order", wanted) is None
    assert sig.match_asset_uid(None, wanted) is None


def test_quality_rows_fold_into_pass_rates():
    wanted = {"main.sales.orders": "main.sales.orders"}
    rows = [
        {"assetUid": "ds1.main.sales.orders", "rules": "20", "failed": "1", "last_checked": "2026-11-29 10:00:00",
         "failing": '[{"score": 80.0, "threshold": 95.0, "rule": "nulls", "dimension": "Completeness"}]'},
        {"assetUid": "ds2.main.sales.orders", "rules": "5", "failed": "0", "last_checked": "2026-11-30 09:00:00",
         "failing": "[]"},
        {"assetUid": "ds1.other.unknown.table", "rules": "3", "failed": "3", "last_checked": None, "failing": None},
    ]
    out = sig.quality_by_asset(rows, wanted)
    q = out["main.sales.orders"]
    assert q["rules"] == 25 and q["failed"] == 1 and q["pass_rate"] == 0.96
    assert q["last_checked"] == "2026-11-30 09:00:00"
    assert q["failing"][0]["rule"] == "nulls" and q["failing"][0]["threshold"] == 95.0
    assert list(out) == ["main.sales.orders"]


def _provider(readers_rows=None, quality_rows=None, readers_error=None, quality_error=None):
    async def execute_sql(query, **_kw):
        if "table_lineage" in query:
            if readers_error:
                raise readers_error
            return {"rows": readers_rows or []}
        if quality_error:
            raise quality_error
        return {"rows": quality_rows or []}
    provider = MagicMock()
    provider.execute_sql = AsyncMock(side_effect=execute_sql)
    return provider


def test_collect_signals_end_to_end(monkeypatch):
    monkeypatch.setattr(settings, "DATA_QUALITY_ADOC_SCHEMA", "adoc.hist", raising=False)
    monkeypatch.setattr(settings, "DISCOVER_RATING_LOOKBACK_DAYS", 30, raising=False)
    provider = _provider(
        readers_rows=[{"fqn": "main.sales.orders", "readers": "12"}],
        quality_rows=[{"assetUid": "x.main.sales.orders", "rules": 4, "failed": 1, "last_checked": "t", "failing": "[]"}],
    )
    assets = [{"id": "main.sales.orders", "last_altered": "2026-11-30"}, {"id": "main.sales.unused", "last_altered": None}]
    out = asyncio.run(sig.collect_rating_signals(provider, assets, ["main"], {"main.sales.orders": [{"id": "d"}]}))
    assert out["main.sales.orders"]["readers"] == 12
    assert out["main.sales.orders"]["dashboards"] == 1
    assert out["main.sales.orders"]["popularity"] == 1.0
    assert out["main.sales.orders"]["quality"]["pass_rate"] == 0.75
    assert out["main.sales.unused"]["readers"] == 0 and out["main.sales.unused"]["popularity"] == 0.0
    assert out["main.sales.unused"]["quality"] is None
    assert provider.execute_sql.await_count == 2


def test_collect_signals_degrades_when_sources_are_unreadable(monkeypatch):
    monkeypatch.setattr(settings, "DATA_QUALITY_ADOC_SCHEMA", "adoc.hist", raising=False)
    provider = _provider(readers_error=RuntimeError("no grant"), quality_error=RuntimeError("no table"))
    out = asyncio.run(sig.collect_rating_signals(provider, [{"id": "a.b.c", "last_altered": None}], None, {}))
    assert out["a.b.c"]["readers"] is None and out["a.b.c"]["popularity"] is None
    assert out["a.b.c"]["quality"] is None


def test_quality_is_skipped_without_an_adoc_schema(monkeypatch):
    monkeypatch.setattr(settings, "DATA_QUALITY_ADOC_SCHEMA", "", raising=False)
    provider = _provider()
    asyncio.run(sig.collect_rating_signals(provider, [{"id": "a.b.c", "last_altered": None}], None, {}))
    assert provider.execute_sql.await_count == 1  # readers only


# ---------------------------------------------------------------------------
# Served shape
# ---------------------------------------------------------------------------
def test_list_endpoints_serve_a_rating(db_session):
    from app.api.v1.data_assets import list_data_assets, list_metric_views
    from app.db.data_asset import DataAssetModel

    db_session.add_all([
        DataAssetModel(id="main.sales.orders", catalog="main", schema="sales", table_name="orders", type="MANAGED",
                       certified=True, tags=[], rating_signals={
                           "readers": 3, "dashboards": 0, "popularity": 1.0, "last_altered": datetime.now(timezone.utc).isoformat(),
                           "quality": None, "lookback_days": 30, "computed_at": "t"}),
        DataAssetModel(id="main.sales.mv", catalog="main", schema="sales", table_name="mv", type="METRIC_VIEW",
                       certified=False, tags=[]),
    ])
    db_session.commit()
    orders = next(a for a in list_data_assets(db=db_session) if a["id"] == "main.sales.orders")
    assert orders["rating"]["enough_data"] is True
    assert orders["rating"]["stars"] == 5.0
    assert orders["rating"]["facts"]["readers"] == 3
    mv = list_metric_views(db=db_session)[0]
    assert mv["rating"]["enough_data"] is False
