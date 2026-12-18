"""Cache freshness regressions.

4b895e4 (2026-12-01): an empty merchant_fc_week.pkl was served as a valid
cache, the chain skipped the query, and build_momentum_overlay died three
modules later with KeyError 'lift_feb_pe'.

e1ae70e (2026-12-14): fc_locations.load_location_master() returned any cached
pickle with no age check, so capacity was six weeks old in every build.
"""
from __future__ import annotations

import os
import time

import pandas as pd
import pytest

import backend.build_gastank_v2 as g
import backend.fc_locations as fcl

# A 12h cache with no month-boundary rule, so only emptiness and age matter.
NAME = "universe"


def _age(path, hours: float) -> None:
    t = time.time() - hours * 3600
    os.utime(path, (t, t))


@pytest.fixture
def cache_path(tmp_path):
    return tmp_path / f"{NAME}.pkl"


# ── build_gastank_v2._is_cache_fresh ────────────────────────────────────────

def test_missing_cache_is_stale(cache_path):
    assert g._is_cache_fresh(cache_path) is False


def test_zero_byte_cache_is_stale(cache_path):
    cache_path.write_bytes(b"")
    assert g._is_cache_fresh(cache_path) is False


def test_empty_dataframe_cache_is_stale(cache_path):
    """The 2026-12-01 failure: 0 rows, young file, used to count as fresh."""
    pd.DataFrame(columns=["SiteName", "PE"]).to_pickle(cache_path)
    assert g._is_cache_fresh(cache_path) is False


def test_unreadable_cache_is_stale(cache_path):
    cache_path.write_bytes(b"not a pickle")
    assert g._is_cache_fresh(cache_path) is False


def test_young_nonempty_cache_is_fresh(cache_path):
    pd.DataFrame({"SiteName": ["ABC-1"], "PE": [1.0]}).to_pickle(cache_path)
    assert g._is_cache_fresh(cache_path) is True


def test_nonempty_cache_past_ttl_is_stale(cache_path):
    pd.DataFrame({"SiteName": ["ABC-1"], "PE": [1.0]}).to_pickle(cache_path)
    _age(cache_path, g._ttl_hours(NAME) + 1)
    assert g._is_cache_fresh(cache_path) is False


# ── fc_locations.load_location_master TTL ──────────────────────────────────

CACHED = pd.DataFrame({"SiteName": ["ABC-1"], "Locs": [100]})
LIVE = pd.DataFrame({"SiteName": ["ABC-1", "NEW-1"], "Locs": [140, 50]})


@pytest.fixture
def master(tmp_path, monkeypatch):
    """Point the module at a temp cache and replace the DB with a stub."""
    cache = tmp_path / "fc_locations.pkl"
    monkeypatch.setattr(fcl, "CACHE", cache)
    monkeypatch.delenv("FC_LOCATIONS_TTL_HOURS", raising=False)
    calls = []

    import backend.db as db
    monkeypatch.setattr(db, "load_sql", lambda name: f"-- {name}")
    monkeypatch.setattr(db, "run_query", lambda sql: calls.append(sql) or LIVE.copy())
    CACHED.to_pickle(cache)
    return cache, calls


def test_location_master_serves_young_cache(master):
    cache, calls = master
    out = fcl.load_location_master()
    pd.testing.assert_frame_equal(out, CACHED)
    assert calls == []


def test_location_master_repulls_old_cache(master):
    """The 2026-11-03 pickle was still being served on 2026-12-14."""
    cache, calls = master
    _age(cache, fcl.CACHE_TTL_HOURS + 1)
    out = fcl.load_location_master()
    pd.testing.assert_frame_equal(out, LIVE)
    assert len(calls) == 1
    pd.testing.assert_frame_equal(pd.read_pickle(cache), LIVE)


def test_location_master_ttl_env_override(master, monkeypatch):
    cache, calls = master
    _age(cache, 2)
    monkeypatch.setenv("FC_LOCATIONS_TTL_HOURS", "1")
    fcl.load_location_master()
    assert len(calls) == 1
