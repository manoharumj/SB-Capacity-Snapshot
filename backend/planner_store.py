"""
planner_store.py — persistence for Network Planner scenarios.

Stored in data/planner_scenarios.json. No auth (internal tool).
Thread-safe via a module-level lock; atomic writes via tempfile→rename.
Mirrors admin_notes.py's storage pattern.

A scenario is a named list of interventions (launch / exit / move / resize)
plus free-text notes. The projection itself is NOT stored — it's recomputed
from the live baseline via network_planner.simulate() whenever the scenario
is loaded, so saved scenarios stay current as the underlying forecast moves.
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

_FILE = Path(__file__).resolve().parent.parent / "data" / "planner_scenarios.json"
_lock = threading.Lock()


def _load() -> list[dict]:
    try:
        if _FILE.exists():
            return json.loads(_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("planner_store: failed to load %s: %s", _FILE, e)
    return []


def _save(items: list[dict]) -> None:
    _FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = _FILE.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(_FILE)
    except Exception as e:
        logger.error("planner_store: failed to save: %s", e)
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        raise


def list_scenarios() -> list[dict]:
    with _lock:
        return _load()


def get_scenario(scenario_id: str) -> dict | None:
    with _lock:
        for s in _load():
            if s["id"] == scenario_id:
                return s
    return None


def create_scenario(name: str, interventions: list[dict],
                    notes: str = "", author: str = "Admin") -> dict:
    now = datetime.utcnow().isoformat()
    scenario = {
        "id":            str(uuid.uuid4()),
        "name":          (name or "Untitled scenario").strip(),
        "interventions": interventions or [],
        "notes":         (notes or "").strip(),
        "author":        (author or "Admin").strip() or "Admin",
        "created_at":    now,
        "updated_at":    now,
    }
    with _lock:
        items = _load()
        items.append(scenario)
        _save(items)
    return scenario


def update_scenario(scenario_id: str, **fields) -> dict | None:
    allowed = {"name", "interventions", "notes", "author"}
    with _lock:
        items = _load()
        for s in items:
            if s["id"] == scenario_id:
                for k, v in fields.items():
                    if k in allowed and v is not None:
                        s[k] = v
                s["updated_at"] = datetime.utcnow().isoformat()
                _save(items)
                return s
    return None


def delete_scenario(scenario_id: str) -> bool:
    with _lock:
        items = _load()
        before = len(items)
        items = [s for s in items if s["id"] != scenario_id]
        if len(items) < before:
            _save(items)
            return True
    return False
