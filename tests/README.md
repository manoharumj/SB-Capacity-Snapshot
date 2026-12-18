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


## Chat agent (2026-12-18)

Not bug pins like the files above: these cover the new `backend/chat_agent/` and `evals/` code before it ships.

- `test_chat_tools.py` — every tool on a hand-built `ChatContext`: site resolution (code, name, case, Site Plan names like `CJ Logistics (PA: ABE-5)`), unknown and ambiguous sites return errors, invalid input returns `INVALID_JSON`, stale pipeline is excluded, snapshots round-trip and drop e-mails, DataFrames are accepted (a real crash found on the live data).
- `test_chat_agent.py` — the streaming loop with a scripted fake client (no API cost): tool round-trip, request settings per model, refusals, the 8-round limit, and the invented-site-code check.
- `test_chat_eval_scoring.py` — the eval scorers, since a scorer bug moves every score silently.
