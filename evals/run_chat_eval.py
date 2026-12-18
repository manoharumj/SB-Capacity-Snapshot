"""Run the chat eval set against a frozen snapshot and report score, cost and latency.

    python -m evals.run_chat_eval --snapshot data/chat_eval/snapshot_2026-12-18.json
    python -m evals.run_chat_eval --snapshot ... --model claude-sonnet-5-5
    python -m evals.run_chat_eval --snapshot ... --engine legacy      # old prompt-stuffing chat
    python -m evals.run_chat_eval --snapshot ... --dry-run            # list cases + gold, no API calls

Every run that is not --dry-run calls the Claude API and costs money.
Take a snapshot from the running server with GET /api/chat/eval-snapshot.
Results go to data/chat_eval/results/<timestamp>_<engine>_<model>.json;
--record also appends a summary row to docs/EVALS.md.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")  # ANTHROPIC_API_KEY lives there; the SDK reads os.environ

from backend.chat_agent.agent import PRICES, CapacityAgent, Trace, find_invented_codes  # noqa: E402
from backend.chat_agent.context import ChatContext  # noqa: E402
from evals.chat_cases import build_cases  # noqa: E402
from evals.scoring import score_case  # noqa: E402

LEGACY_MODEL = "claude-haiku-4-5-20251001"


def run_agent(ctx, case, model, effort) -> dict:
    agent = CapacityAgent(lambda: ctx, model=model, effort=effort, log_dir=None)
    trace = Trace(model=agent.model)
    for _ in agent.stream([{"role": "user", "content": case.question}], trace):
        pass
    d = trace.to_dict()
    d["engine"] = "agent"
    return d


def run_legacy(ctx, case) -> dict:
    """The pre-agent chat: whole dashboard in the system prompt, no tools."""
    import anthropic
    from backend.main import _build_chat_system_prompt

    system = _build_chat_system_prompt({"sites": ctx.sites, "regions": ctx.regions}, ctx.pipeline,
                                       ctx.planning, ctx.site_forecast, ctx.inbound_wro)
    trace = Trace(model=LEGACY_MODEL, question=case.question)
    parts = []
    try:
        with anthropic.Anthropic().messages.stream(model=LEGACY_MODEL, max_tokens=1024, system=system,
                                                   messages=[{"role": "user", "content": case.question}]) as s:
            for t in s.text_stream:
                if trace.ttft_s is None:
                    trace.ttft_s = round(time.monotonic() - trace.started, 2)
                parts.append(t)
            final = s.get_final_message()
        CapacityAgent._add_usage(trace, final.usage)
        trace.stop_reason = final.stop_reason
    except Exception as exc:
        trace.error = f"{type(exc).__name__}: {exc}"
    trace.answer = "".join(parts).strip()
    trace.latency_s = round(time.monotonic() - trace.started, 2)
    trace.invented_site_codes = find_invented_codes(trace.answer, ctx, [{"role": "user", "content": case.question}])
    d = trace.to_dict()
    d["engine"] = "legacy"
    return d


def _pct(xs, q):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))]


def summarise(scored: list[dict], traces: list[dict]) -> dict:
    by_cat = defaultdict(lambda: [0, 0])
    for s in scored:
        by_cat[s["category"]][0] += s["passed"]
        by_cat[s["category"]][1] += 1
    lat = [t.get("latency_s") for t in traces]
    costs = [t.get("cost_usd") or 0 for t in traces]
    return {
        "cases": len(scored), "passed": sum(s["passed"] for s in scored),
        "pass_rate": round(sum(s["passed"] for s in scored) / max(1, len(scored)), 3),
        "by_category": {k: f"{v[0]}/{v[1]}" for k, v in sorted(by_cat.items())},
        "invented_site_answers": sum(1 for t in traces if t.get("invented_site_codes")),
        "tool_errors": sum(1 for t in traces for c in t.get("tool_calls") or [] if c.get("is_error")),
        "mean_tool_calls": round(statistics.mean(len(t.get("tool_calls") or []) for t in traces), 2) if traces else 0,
        "latency_p50_s": _pct(lat, 0.5), "latency_p95_s": _pct(lat, 0.95),
        "ttft_p50_s": _pct([t.get("ttft_s") for t in traces], 0.5),
        "cost_total_usd": round(sum(costs), 4), "cost_per_question_usd": round(sum(costs) / max(1, len(costs)), 4),
        "input_tokens": sum(t["usage"]["input"] + t["usage"]["cache_read"] + t["usage"]["cache_write"] for t in traces),
        "output_tokens": sum(t["usage"]["output"] for t in traces),
    }


def record(summary: dict, meta: dict) -> None:
    doc = ROOT / "docs" / "EVALS.md"
    row = (f"| {meta['date']} | {meta['engine']} | {meta['model']} | {meta.get('effort') or '-'} | "
           f"{summary['passed']}/{summary['cases']} | {summary['invented_site_answers']} | "
           f"{summary['latency_p50_s']} / {summary['latency_p95_s']} | ${summary['cost_per_question_usd']} | "
           f"{meta['snapshot']} |\n")
    with open(doc, "a", encoding="utf-8") as f:
        f.write(row)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--snapshot", required=True)
    ap.add_argument("--engine", choices=["agent", "legacy"], default="agent")
    ap.add_argument("--model", default=None, help="agent model (default CHAT_MODEL or claude-opus-5-5)")
    ap.add_argument("--effort", default=None, help="low | medium | high | xhigh | max")
    ap.add_argument("--only", nargs="*", help="case ids to run")
    ap.add_argument("--dry-run", action="store_true", help="print cases and gold checks; no API calls")
    ap.add_argument("--record", action="store_true", help="append a summary row to docs/EVALS.md")
    a = ap.parse_args(argv)

    ctx = ChatContext.load(a.snapshot)
    cases, skipped = build_cases(ctx)
    if a.only:
        cases = [c for c in cases if c.id in a.only]
    print(f"{len(cases)} cases, skipped {len(skipped)} (snapshot lacks data): {skipped}")

    if a.dry_run:
        for c in cases:
            print(f"\n[{c.category}] {c.id}: {c.question}")
            for ch in c.checks:
                print(f"    {ch.kind}: {ch.value!r}" + (f" tol={ch.tol} rel={ch.rel}" if ch.kind == "number" else ""))
        return 0

    model = LEGACY_MODEL if a.engine == "legacy" else (a.model or CapacityAgent(lambda: ctx).model)
    if model not in PRICES:
        print(f"note: no price for {model}; cost will read 0")
    traces, scored = [], []
    for i, c in enumerate(cases, 1):
        t = run_legacy(ctx, c) if a.engine == "legacy" else run_agent(ctx, c, model, a.effort)
        s = score_case(c, t)
        traces.append(t)
        scored.append(s)
        mark = "PASS" if s["passed"] else "FAIL"
        print(f"{i:>2}/{len(cases)} {mark} {c.id:<26} {t.get('latency_s')}s ${t.get('cost_usd')} "
              f"tools={[x['name'] for x in t.get('tool_calls') or []]}")
        if not s["passed"]:
            for r in s["checks"]:
                if not r["ok"]:
                    print(f"        x {r['kind']}: {r['detail']}")

    summary = summarise(scored, traces)
    meta = {"date": datetime.now().strftime("%Y-%m-%d %H:%M"), "engine": a.engine, "model": model,
            "effort": None if a.engine == "legacy" else (a.effort or "medium"),
            "snapshot": Path(a.snapshot).name, "skipped": skipped}
    out = ROOT / "data" / "chat_eval" / "results" / f"{datetime.now():%Y%m%d_%H%M%S}_{a.engine}_{model}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"meta": meta, "summary": summary, "cases": scored, "traces": traces},
                              indent=1, default=str), encoding="utf-8")
    print("\n" + json.dumps(summary, indent=1))
    print(f"results: {out}")
    if a.record:
        record(summary, meta)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
