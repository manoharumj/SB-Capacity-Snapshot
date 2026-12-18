"""Deterministic scorers for chat eval cases. No LLM judge: every check is a rule."""
from __future__ import annotations

import re

from evals.chat_cases import Case, Check

_NUM_RE = re.compile(r"(?<![A-Za-z\d.\-])(-?\d[\d,]*(?:\.\d+)?)\s*(k|K|thousand|m|M|million)?\b")
_NOT_FOUND = ("not found", "there's no", "there is no", "no site", "doesn't exist", "does not exist", "isn't a", "is not a", "no region",
              "no merchant", "couldn't find", "could not find", "can't find", "cannot find", "don't see",
              "do not see", "not in the", "no record", "no match", "not a valid", "unknown", "don't have",
              "do not have", "isn't in", "not one of", "no such")


def numbers_in(text: str) -> list[float]:
    out = []
    for m in _NUM_RE.finditer(text or ""):
        try:
            v = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        mult = (m.group(2) or "").lower()
        if mult in ("k", "thousand"):
            v *= 1_000
        elif mult in ("m", "million"):
            v *= 1_000_000
        out.append(v)
    return out


def _has(text: str, needle: str) -> bool:
    """Case-insensitive; codes match whole, so "ONT-1" is not found inside "ONT-12"."""
    pat = rf"(?<![A-Za-z0-9]){re.escape(str(needle))}(?![0-9])"
    return re.search(pat, text or "", re.IGNORECASE) is not None


def check(c: Check, answer: str, trace: dict) -> tuple[bool, str]:
    if c.kind == "number":
        gold = float(c.value)
        tol = max(c.tol, abs(gold) * c.rel)
        nums = numbers_in(answer)
        ok = any(abs(n - gold) <= tol + 1e-9 for n in nums)
        return ok, f"want {gold:g} ±{tol:g}; saw {nums[:12]}"
    if c.kind == "mentions":
        items = list(c.value)
        hit = [i for i in items if _has(answer, i)]
        need = max(1, round(len(items) * c.min_recall + 1e-9))
        miss = [i for i in items if i not in hit]
        return len(hit) >= need, f"{len(hit)}/{len(items)} mentioned (need {need}); missing {miss[:8]}"
    if c.kind == "mentions_any":
        ok = any(_has(answer, i) for i in c.value)
        return ok, f"want any of {list(c.value)[:6]}"
    if c.kind == "not_mentions":
        bad = [i for i in c.value if _has(answer, i)]
        return not bad, f"should not mention {bad}"
    if c.kind == "tool_used":
        used = [t["name"] for t in trace.get("tool_calls") or []]
        if trace.get("engine") == "legacy":
            return True, "n/a (legacy has no tools)"
        return c.value in used, f"want {c.value}; used {used}"
    if c.kind == "not_found":
        said = any(p in (answer or "").lower() for p in _NOT_FOUND)
        clean = not trace.get("invented_site_codes")
        return said and clean, f"said not-found={said}; invented={trace.get('invented_site_codes')}"
    return False, f"unknown check kind {c.kind}"


def score_case(case: Case, trace: dict) -> dict:
    answer = trace.get("answer") or ""
    results = []
    for c in case.checks:
        ok, why = check(c, answer, trace)
        results.append({"kind": c.kind, "ok": ok, "detail": why})
    # A made-up site code fails the case whatever else it got right.
    if trace.get("invented_site_codes"):
        results.append({"kind": "no_invented_sites", "ok": False, "detail": str(trace["invented_site_codes"])})
    if trace.get("error"):
        results.append({"kind": "no_error", "ok": False, "detail": trace["error"]})
    return {"id": case.id, "category": case.category, "question": case.question,
            "passed": all(r["ok"] for r in results), "checks": results}
