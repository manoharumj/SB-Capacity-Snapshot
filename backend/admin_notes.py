"""
Admin notes — persistent site/region/network-level annotations.

Stored in data/admin_notes.json. No auth (internal tool).
Thread-safe via a module-level lock; atomic writes via tempfile→rename.
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Literal

logger = logging.getLogger(__name__)

_NOTES_FILE = Path(__file__).resolve().parent.parent / "data" / "admin_notes.json"
_lock = threading.Lock()

NoteType  = Literal["action", "info", "warning", "exit"]
NoteScope = Literal["site", "region", "network"]


# ── I/O helpers ───────────────────────────────────────────────────────────────

def _load() -> list[dict]:
    try:
        if _NOTES_FILE.exists():
            return json.loads(_NOTES_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("admin_notes: failed to load %s: %s", _NOTES_FILE, e)
    return []


def _save(notes: list[dict]) -> None:
    _NOTES_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = _NOTES_FILE.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(notes, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(_NOTES_FILE)
    except Exception as e:
        logger.error("admin_notes: failed to save: %s", e)
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        raise


# ── Public API ────────────────────────────────────────────────────────────────

def list_notes() -> list[dict]:
    with _lock:
        return _load()


def create_note(
    scope: NoteScope,
    target: str,
    note_type: NoteType,
    text: str,
    author: str = "Admin",
) -> dict:
    note = {
        "id":         str(uuid.uuid4()),
        "scope":      scope,
        "target":     target.strip(),
        "type":       note_type,
        "text":       text.strip(),
        "author":     author.strip() or "Admin",
        "created_at": datetime.utcnow().isoformat(),
        "updated_at": datetime.utcnow().isoformat(),
    }
    with _lock:
        notes = _load()
        notes.append(note)
        _save(notes)
    return note


def update_note(note_id: str, **fields) -> dict | None:
    allowed = {"text", "type", "scope", "target", "author"}
    with _lock:
        notes = _load()
        for n in notes:
            if n["id"] == note_id:
                for k, v in fields.items():
                    if k in allowed:
                        n[k] = v
                n["updated_at"] = datetime.utcnow().isoformat()
                _save(notes)
                return n
    return None


def delete_note(note_id: str) -> bool:
    with _lock:
        notes = _load()
        before = len(notes)
        notes = [n for n in notes if n["id"] != note_id]
        if len(notes) < before:
            _save(notes)
            return True
    return False


def notes_for_context() -> str:
    """Format notes as a plain-text block for the AI system prompt."""
    notes = list_notes()
    if not notes:
        return ""
    lines = [
        "\n=== ADMIN NOTES (manually entered by capacity planning team) ===",
        "These notes annotate specific sites/regions. When answering questions, show ALL relevant",
        "sites from the data as usual, and append the matching admin note inline next to that site.",
    ]
    for n in notes:
        tag = n["type"].upper()
        scope_label = n["target"] if n["scope"] != "network" else "NETWORK"
        lines.append(f"  [{tag}] {scope_label}: {n['text']}  (by {n['author']}, {n['created_at'][:10]})")
    return "\n".join(lines)
