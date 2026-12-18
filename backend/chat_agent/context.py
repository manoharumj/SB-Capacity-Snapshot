"""ChatContext: the data the chat tools read, as one serialisable snapshot.

Two ways to build one:

* `ChatContext.from_live()` — inside the running server, from the same
  accessors the dashboard uses. Cached for `LIVE_TTL_S` seconds.
* `ChatContext.load(path)` — from a JSON snapshot written by `save()`.
  Evals run against a frozen snapshot so gold answers do not drift as the
  data refreshes.

The snapshot keeps only the columns the tools use. Merchant e-mail addresses
are dropped on purpose: the agent never needs them and snapshots are files.
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

LIVE_TTL_S = 300
HISTORY_WEEKS = 12  # weeks of per-site history kept in the snapshot

SITE_COLS = [
    "SiteName", "regionname", "weekstart", "SiteStatus", "FulfillmentCenterTypeDesc",
    "loc_cube_util_pct", "loc_fill_pct", "product_cube_pct",
    "PE_util_pct", "PE_capacity", "PE_stored",
    "Total_cube_capacity", "Occ_loc_cube", "Product_cube_stored", "SB_Sq_ft",
    "GMP_GFSI_flag", "WC_Haz_flag", "WC_DG_flag", "WC_Class2_flag", "WC_Class3_flag",
    "WC_Class4_9_flag", "WC_TempControl_flag", "WC_B2B_flag",
    "launch_date", "CloseOrContractEndDate",
]
HISTORY_COLS = ["SiteName", "weekstart", "loc_cube_util_pct", "loc_fill_pct", "product_cube_pct"]
PIPELINE_COLS = [
    "UserId", "SiteName", "Region", "CompanyName", "PEs", "EstimatedCube",
    "expected_arrival", "stage", "forecast_category", "Probability", "input_source",
    "pipeline_freshness", "merchant_type", "ticket_ids",
    "needs_hazmat", "needs_tempControl", "needs_gfsi", "needs_DG", "is_B2B", "needs_kitting",
]
MERCHANT_COLS = ["UserId", "CompanyName", "PlanningCategory", "Fin_segment", "Parent_Account"]
WRO_COLS = ["Date", "SiteName", "UserId", "Inbound_Units", "Inbound_Cube"]
# Pipeline rows the legacy prompt counted as live. Stale/Unknown rows are
# excluded the same way forecast_ts excludes them.
LIVE_PIPELINE = {"Active", "Future"}


def _clean(v: Any) -> Any:
    """Make one value JSON-safe: NaN/NaT -> None, dates -> ISO strings, numpy -> python."""
    if v is None:
        return None
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    if isinstance(v, (datetime, date)):
        return v.isoformat()[:10]
    if hasattr(v, "item") and not isinstance(v, (str, bytes)):  # numpy scalar
        try:
            return _clean(v.item())
        except Exception:
            pass
    if hasattr(v, "isoformat"):  # pandas Timestamp
        try:
            return v.isoformat()[:10]
        except Exception:
            return None
    try:
        import pandas as pd
        if pd.isna(v):
            return None
    except Exception:
        pass
    return v


def _records(rows, cols: list[str]) -> list[dict]:
    """Keep `cols` (those present) from a list of dicts or a DataFrame."""
    if rows is None:
        return []
    if hasattr(rows, "to_dict"):  # DataFrame (never use `rows or []`: DataFrames have no truth value)
        rows = rows.to_dict("records")
    out = []
    for r in rows:
        out.append({c: _clean(r.get(c)) for c in cols if c in r})
    return out


def _deep_clean(obj):
    if isinstance(obj, dict):
        return {str(k): _deep_clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_deep_clean(v) for v in obj]
    return _clean(obj)


@dataclass
class ChatContext:
    built_at: str
    sites: list[dict] = field(default_factory=list)
    site_history: list[dict] = field(default_factory=list)
    regions: list[dict] = field(default_factory=list)
    pipeline: list[dict] = field(default_factory=list)
    merchants: list[dict] = field(default_factory=list)
    planning: dict = field(default_factory=dict)
    site_forecast: dict = field(default_factory=dict)
    inbound_wro: list[dict] = field(default_factory=list)
    admin_notes: list[dict] = field(default_factory=list)
    data_source: str = "unknown"

    # ── construction ──────────────────────────────────────────────────────
    @classmethod
    def from_parts(cls, *, payload: dict, pipeline_rows=None, planning=None,
                   site_forecast=None, inbound_wro=None, merchants=None,
                   admin_notes=None, built_at: str | None = None) -> "ChatContext":
        payload = payload or {}
        history = _records(payload.get("site_history"), HISTORY_COLS)
        if history:
            # weekstart is weekly, then daily for the last 14 days; cut on date, not row count.
            latest = max((h["weekstart"] for h in history if h.get("weekstart")), default=None)
            if latest:
                from datetime import timedelta
                cutoff = (date.fromisoformat(latest[:10]) - timedelta(weeks=HISTORY_WEEKS)).isoformat()
                history = [h for h in history if (h.get("weekstart") or "") >= cutoff]
        pipe = [r for r in _records(pipeline_rows, PIPELINE_COLS)
                if (r.get("pipeline_freshness") or "Unknown") in LIVE_PIPELINE]
        sf = site_forecast or {}
        return cls(
            built_at=built_at or datetime.now().isoformat(timespec="seconds"),
            sites=_records(payload.get("sites"), SITE_COLS),
            site_history=history,
            regions=_deep_clean(payload.get("regions") or []),
            pipeline=pipe,
            merchants=_records(merchants, MERCHANT_COLS),
            planning=_deep_clean({k: (planning or {}).get(k) for k in
                                  ("network", "regions", "sites", "short_term", "mid_term")
                                  if (planning or {}).get(k) is not None}),
            site_forecast=_deep_clean({k: sf.get(k) for k in
                                       ("launches", "closing_2026", "closing_2027") if k in sf}),
            inbound_wro=_records(inbound_wro, WRO_COLS),
            admin_notes=_deep_clean(admin_notes or []),
            data_source=str(payload.get("data_source") or "unknown"),
        )

    @classmethod
    def from_live(cls) -> "ChatContext":
        """Build from the running server's accessors. Cached for LIVE_TTL_S."""
        with _live_lock:
            hit = _live_cache.get("ctx")
            if hit and time.monotonic() - _live_cache["at"] < LIVE_TTL_S:
                return hit
        from backend import main as m  # late import: main imports this package

        payload = m.get_payload()

        def _try(label, fn, default):
            try:
                return fn()
            except Exception as exc:  # one missing source must not kill chat
                logger.warning("chat context: %s unavailable: %s", label, exc)
                return default

        pipeline = _try("pipeline", lambda: m.get_merchant_pipeline().get("data", []), [])
        site_fc = _try("site forecast", m.get_site_forecast, {})

        def _planning():
            from backend.planning import build_planning_data
            return build_planning_data(
                m.get_forecast_ts(),
                launches=m._filter_launches(site_fc.get("launches", [])))
        planning = _try("planning", _planning, {})

        def _wro():
            from backend.db import load_inbound_wro_from_excel
            return load_inbound_wro_from_excel()
        wro = _try("inbound WRO", _wro, [])

        def _merchants():
            import pandas as pd
            xl = Path(m.__file__).parent.parent / "data" / "fallback.xlsx"
            return pd.read_excel(xl, sheet_name="merchant_dim", usecols=lambda c: c in MERCHANT_COLS)
        merchants = _try("merchant_dim", _merchants, [])

        def _notes():
            from backend.admin_notes import list_notes
            return list_notes()
        notes = _try("admin notes", _notes, [])

        ctx = cls.from_parts(payload=payload, pipeline_rows=pipeline, planning=planning,
                             site_forecast=site_fc, inbound_wro=wro, merchants=merchants,
                             admin_notes=notes)
        with _live_lock:
            _live_cache.update(ctx=ctx, at=time.monotonic())
        return ctx

    # ── persistence ───────────────────────────────────────────────────────
    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}

    def save(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), default=str), encoding="utf-8")
        return path

    @classmethod
    def load(cls, path: str | Path) -> "ChatContext":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(**{k: raw[k] for k in cls.__dataclass_fields__ if k in raw})


_live_lock = threading.Lock()
_live_cache: dict = {"ctx": None, "at": 0.0}


def clear_live_cache() -> None:
    with _live_lock:
        _live_cache.update(ctx=None, at=0.0)
