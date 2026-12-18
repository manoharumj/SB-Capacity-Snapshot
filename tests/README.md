# Regression tests

Each test pins a bug that already reached a GlidePath build once. The test
name and docstring name the commit that fixed it, so a failure says which
mistake came back.

Run from the repo root (no database or `data/` files needed):

    .venv\Scripts\python.exe -m pip install -r requirements-dev.txt
    .venv\Scripts\python.exe -m pytest

| File | Guards |
|---|---|
| `test_cache_freshness.py` | Empty or unreadable pickle served as a fresh cache (4b895e4); location master cache with no TTL (e1ae70e) |
| `test_divergence_screen.py` | Commitment duplicated across sites (acf58ce); duplicate-account flag and the NaN-is-truthy trap (acf58ce); landed commitments (2026-11-17); `_book_evidence` crash without `ETA_original` (fc23060) |
| `test_engine_settings.py` | "Receive what you ship" floor switched back on (200d490) |
| `test_sql_guards.py` | Text checks on SQL fixes that can't run without Synapse (acf58ce, 4b895e4, fc23060, 200d490) |

The SQL checks only catch a fix being reverted or edited away. They do not
prove the query returns the right numbers; that needs a test database.
