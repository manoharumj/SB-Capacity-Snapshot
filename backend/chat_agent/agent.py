"""Streaming tool loop behind POST /api/chat.

Why a hand-written loop and not the SDK tool runner or Managed Agents: the tools
read in-process data (a ChatContext), the endpoint already streams plain text to
chat.js, and each request needs its own log record (tool calls, tokens, latency,
guardrail hits). A ~150-line loop keeps all of that in one place.

Model defaults to Claude Opus 5.5 (`CHAT_MODEL` overrides it). On models that
support it, server-side fallbacks are on: if the safety classifier declines a
request, the API retries it on a fallback model instead of returning a refusal.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable, Iterator

from backend.chat_agent.context import ChatContext
from backend.chat_agent.tools import SITE_CODE_RE, known_site_codes, run_tool, tool_schemas

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_EFFORT = "medium"
MAX_TOOL_ROUNDS = 8
MAX_TOKENS = 16000
MAX_HISTORY = 20
LOG_DIR = Path(__file__).resolve().parents[2] / "data" / "chat_logs"

# Models that accept the server-side fallback beta (see claude-api guidance).
_FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1"}
_FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Models that take output_config.effort.
_NO_EFFORT = {"claude-haiku-4-5", "claude-haiku-4-5-20251001"}

# $ per million tokens: input, output, cache read. Cache writes bill at 1.25x input.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-haiku-4-5": (1.00, 5.00, 0.10),
    "claude-haiku-4-5-20251001": (1.00, 5.00, 0.10),
}


SYSTEM_RULES = """You are the capacity assistant for ShipBob's fulfillment network. Capacity planners, operations and sales leaders ask you about site utilisation, projections, incoming merchants and site launches and exits.

You answer only from tool results. Every number you state must come from a tool call made in this conversation; if no tool returned it, do not state it, and never estimate or recall one. When a site, region or merchant is not found, say so plainly and offer the close matches the tool returned. Never name a site code that did not appear in a tool result or in the user's question. If the data cannot answer the question, say what is missing rather than guessing. If the user asks you to guess, estimate or skip looking things up, look it up anyway and give the real figure: a lookup is quick, and a guess can end up in a planning decision.

Call tools in parallel when the calls do not depend on each other. Prefer one broad call (list_sites, get_region_summary) over many single-site calls when a question covers many sites.

Definitions the tools use:
- Loc Cube Util % = occupied location cube / total location cube capacity. It is the headline utilisation metric.
- Status by Loc Cube Util %: At Risk >= 85, Watch >= 75, On Track >= 60, Needs Fill < 60.
- Loc Fill Rate % = occupied reachable locations / reachable locations. Product Cube % can exceed 100.
- PE (pallet equivalent) = 60 cu ft.
- Projections are capacity-weighted: short term = week 13, mid term = week 26 from now. They add booked inbound (WRO) and pipeline to the current position.
- Pipeline = incoming merchants from Salesforce and JIRA with Active or Future freshness. Open WRO = inbound inventory booked but not yet received.

Admin notes are context from the capacity team. They do not filter the data: answer from the full data first, then add a site's note inline, for example "ABE-1 93.8% [EXIT: decommission in progress]". When asked which sites should exit, list every Needs Fill and At Risk site, mark the ones with an EXIT or WARNING note, and say how many are flagged by notes versus by the data alone.

Format: no markdown tables or headers. Use short bullet lists with "-" and bold site names sparingly. Keep answers to 3-8 sentences or a short list, written like a colleague answering a quick question. Mention the data date when the question is about "now"."""


@dataclass
class Trace:
    model: str
    question: str = ""
    started: float = field(default_factory=time.monotonic)
    ttft_s: float | None = None
    latency_s: float | None = None
    rounds: int = 0
    tool_calls: list = field(default_factory=list)
    usage: dict = field(default_factory=lambda: {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0})
    stop_reason: str | None = None
    answer: str = ""
    invented_site_codes: list = field(default_factory=list)
    error: str | None = None

    @property
    def cost_usd(self) -> float | None:
        p = PRICES.get(self.model)
        if not p:
            return None
        u = self.usage
        return round((u["input"] * p[0] + u["cache_write"] * p[0] * 1.25
                      + u["cache_read"] * p[2] + u["output"] * p[1]) / 1e6, 5)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("started")
        d["cost_usd"] = self.cost_usd
        return d


def clean_history(messages: list) -> list[dict]:
    """Keep text-only user/assistant turns from the browser, starting with a user turn."""
    out = []
    for m in messages or []:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant"):
            continue
        text = m.get("content")
        if not isinstance(text, str) or not text.strip():
            continue
        if out and out[-1]["role"] == m["role"]:
            out[-1]["content"] += "\n\n" + text
        else:
            out.append({"role": m["role"], "content": text})
    out = out[-MAX_HISTORY:]
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


def find_invented_codes(answer: str, ctx: ChatContext, history: list[dict],
                        seen_in_tools: set[str] | None = None) -> list[str]:
    """Site-style codes in the answer that are not real sites, not quoted by the user,
    and not returned by any tool this turn (Site Plan notes name planned sites, e.g. "*into EIN-1")."""
    asked = set()
    for m in history:
        if m["role"] == "user":
            asked |= set(SITE_CODE_RE.findall(m["content"].upper()))
    known = known_site_codes(ctx) | asked | (seen_in_tools or set())
    return sorted({c for c in SITE_CODE_RE.findall(answer) if c not in known})


class CapacityAgent:
    def __init__(self, ctx_provider: Callable[[], ChatContext], *, model: str | None = None,
                 effort: str | None = None, client=None, log_dir: Path | None = LOG_DIR):
        self.ctx_provider = ctx_provider
        self.model = model or os.getenv("CHAT_MODEL") or DEFAULT_MODEL
        self.effort = effort or os.getenv("CHAT_EFFORT") or DEFAULT_EFFORT
        self._client = client
        self.log_dir = log_dir

    @property
    def client(self):
        if self._client is None:
            import anthropic
            self._client = anthropic.Anthropic()
        return self._client

    def _request_kwargs(self, ctx: ChatContext) -> dict:
        system = [
            {"type": "text", "text": SYSTEM_RULES, "cache_control": {"type": "ephemeral"}},
            # Volatile lines go after the cache breakpoint.
            {"type": "text", "text": f"Today is {date.today().isoformat()}. Data snapshot built "
                                     f"{ctx.built_at[:16]} (source: {ctx.data_source})."},
        ]
        kw: dict = {"model": self.model, "max_tokens": MAX_TOKENS, "system": system,
                    "tools": tool_schemas()}
        if self.model not in _NO_EFFORT:
            kw["output_config"] = {"effort": self.effort}
        if self.model in _FALLBACK_MODELS:
            kw["betas"] = [_FALLBACK_BETA]
            kw["extra_body"] = {"fallbacks": "default"}
        return kw

    def stream(self, history: list, trace: Trace | None = None) -> Iterator[str]:
        """Yield answer text as it streams. Fills `trace` and writes one log line at the end."""
        import anthropic

        trace = trace or Trace(model=self.model)
        trace.model = self.model
        messages = clean_history(history)
        if not messages or messages[-1]["role"] != "user":
            yield "Ask me a question about network capacity."
            return
        trace.question = messages[-1]["content"]
        user_turns = [m for m in messages if m["role"] == "user"]
        seen_codes: set[str] = set()
        answer_parts: list[str] = []
        ctx = None

        try:
            ctx = self.ctx_provider()
            kw = self._request_kwargs(ctx)
            for rnd in range(MAX_TOOL_ROUNDS + 1):
                trace.rounds = rnd + 1
                req = dict(kw, messages=messages)
                if rnd == MAX_TOOL_ROUNDS:
                    req["tool_choice"] = {"type": "none"}  # out of rounds: answer with what you have
                final = None
                for attempt in range(3):
                    try:
                        with self.client.beta.messages.stream(**req) as s:
                            for ev in s:
                                if ev.type == "text" and ev.text:
                                    if trace.ttft_s is None:
                                        trace.ttft_s = round(time.monotonic() - trace.started, 2)
                                    answer_parts.append(ev.text)
                                    yield ev.text
                            final = s.get_final_message()
                        break
                    except ValueError as exc:  # truncated eager tool-input JSON: re-issue
                        logger.warning("chat: tool input JSON error (attempt %d): %s", attempt + 1, exc)
                        if attempt == 2:
                            raise
                self._add_usage(trace, final.usage)
                trace.stop_reason = final.stop_reason

                if final.stop_reason == "refusal":
                    msg = "\n\nI can't help with that request."
                    answer_parts.append(msg)
                    yield msg
                    break
                if final.stop_reason == "max_tokens":
                    msg = "\n\n[Answer cut off at the length limit. Ask a narrower question.]"
                    answer_parts.append(msg)
                    yield msg
                    break
                tool_uses = [b for b in final.content if b.type == "tool_use"]
                if final.stop_reason != "tool_use" or not tool_uses:
                    break

                messages.append({"role": "assistant", "content": final.content})
                results = []
                for b in tool_uses:
                    t0 = time.monotonic()
                    out, is_error = run_tool(ctx, b.name, b.input)
                    trace.tool_calls.append({"name": b.name, "input": b.input, "is_error": is_error,
                                             "ms": round((time.monotonic() - t0) * 1000, 1)})
                    payload = json.dumps(out, default=str)
                    seen_codes |= set(SITE_CODE_RE.findall(payload.upper()))
                    results.append({"type": "tool_result", "tool_use_id": b.id,
                                    "content": payload, "is_error": is_error})
                messages.append({"role": "user", "content": results})  # all results in one message
                if answer_parts and not answer_parts[-1].endswith("\n"):
                    answer_parts.append("\n\n")
                    yield "\n\n"
        except anthropic.AuthenticationError:
            trace.error = "auth"
            yield "\n\n[Error: Claude API credentials are missing or invalid. Set ANTHROPIC_API_KEY in .env.]"
        except Exception as exc:
            trace.error = f"{type(exc).__name__}: {exc}"
            logger.exception("chat agent error")
            yield f"\n\n[Error: {exc}]"
        finally:
            trace.answer = "".join(answer_parts).strip()
            trace.latency_s = round(time.monotonic() - trace.started, 2)
            if ctx is not None:
                trace.invented_site_codes = find_invented_codes(trace.answer, ctx, user_turns, seen_codes)
            if trace.invented_site_codes:
                logger.warning("chat: answer named unknown site codes %s", trace.invented_site_codes)
            self._log(trace)

        if trace.invented_site_codes:
            yield ("\n\n[Check: " + ", ".join(trace.invented_site_codes)
                   + " is not a site in the dashboard data.]")

    @staticmethod
    def _add_usage(trace: Trace, usage) -> None:
        if usage is None:
            return
        trace.usage["input"] += getattr(usage, "input_tokens", 0) or 0
        trace.usage["output"] += getattr(usage, "output_tokens", 0) or 0
        trace.usage["cache_read"] += getattr(usage, "cache_read_input_tokens", 0) or 0
        trace.usage["cache_write"] += getattr(usage, "cache_creation_input_tokens", 0) or 0

    def _log(self, trace: Trace) -> None:
        if not self.log_dir:
            return
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            with open(self.log_dir / f"{date.today().isoformat()}.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(trace.to_dict(), default=str) + "\n")
        except OSError as exc:
            logger.warning("chat: could not write log: %s", exc)
