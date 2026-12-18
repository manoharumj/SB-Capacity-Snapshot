"""Commitment-vs-projection divergence screen.

Four numbers, one row per merchant-site, in this order:

    Committed PE   what they signed for, per Salesforce opportunity or JIRA ticket
    Current PE     what they hold today, from the location master
    Booked WRO PE  what is on the books to arrive, from the open WRO book
    Projected PE   what the engine says they reach, and in which month

Read left to right it is a story about one merchant, and the place where the
story stops making sense is visible without reading a model. Be Finch at MDW-10
on the 2026-11-10 build reads 30 / 195 / 357 / 525: they signed for 30 pallets,
already hold six times that, and have ten times that much booked.

WHY IT WAS INVISIBLE, AND WHY IT NEED NOT HAVE BEEN.

`merchant_pipeline.sql` excludes any merchant holding live inventory, so a
signed commitment leaves that sheet the moment the merchant receives their
first unit. Reading only that sheet, there is no commitment to compare against
and the first column cannot be filled.

But the figure is not lost. `queries/pipeline_recent_commitments.sql` already
reproduces the same SF/JIRA commitment WITHOUT that exclusion — it was written
in 2026-08 so `NEW_LITE_PIPELINE_RAMP` could bridge "committed to 1,500
pallets, received 10 so far", and the gastank chain already loads and caches
it every build. Be Finch is in it: 30.0 PE, salesforce, dated 2026-08-05. The
commitment was sitting in the chain the whole time, read by the ramp and by
nothing else. This screen is the second reader.

GRAIN. Commitments are per (UserId, Region); this screen is per (SiteName,
UserId). The region's committed PE is split across that region's sites by each
site's share of the merchant's CURRENT position — the identical rule
`build_gastank_v2` applies to the ramp target, and deliberately so: a screen
that allocated differently from the engine would flag merchants for a
disagreement it had invented itself. A region with one live site, the common
case, takes the whole commitment.

VERDICTS. Three, each a different failure and a different owner:

  * `over signed`  — projection runs far past the commitment. Either the
                     merchant genuinely grew and the commercial record went
                     stale (Be Finch: both ticket and opportunity froze in
                     August), or the WRO book is wrong. `Booked WRO PE` tells
                     you which: if it is already past the commitment, the
                     record is stale and sales should revise it.
  * `under signed` — the commitment dwarfs the projection. Space was held for
                     inventory that never came. This is the ramp-expiry case
                     seen from the capacity side, and it is the one that
                     quietly wastes a building.
  * `no record`    — a materially large projection with no commitment on file
                     at all. Nothing to reconcile against; someone has to say
                     whether that is expected.

This moves no PE and changes no projection. It is an evidence sheet, following
the standing rule on this project: prove and surface the specific record,
never damp the aggregate. Thresholds below are floors on MATERIALITY, not
statistical cutoffs.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

import pandas as pd

logger = logging.getLogger(__name__)

# A commitment is only a yardstick while it is still the operative plan. The
# engine already draws that line: RAMP_LOOKBACK_DAYS is the deadline after which
# NEW_LITE_PIPELINE_RAMP stops treating a commitment as a live target and flags
# it expired. The same window applies here, for the same reason — comparing a
# merchant's position today against a site-access ticket from two years ago
# measures elapsed time, not divergence. Without it the screen returned 370 rows
# on the 2026-11-10 build, most of them mature merchants who had long since and
# uncontroversially outgrown an old small ticket.
COMMITMENT_WINDOW_DAYS = 120   # == build_gastank_v2.RAMP_LOOKBACK_DAYS

# Buckets where a commitment on file would be expected at all. Used only to
# count the unreconciled population for the build log — a merchant with years
# of operating history is not expected to have an open access request, so a
# missing one says nothing.
NO_RECORD_BUCKETS = {"new_lite", "pipeline_only"}

OVER_MULTIPLE = 2.0    # projected at or past 2x the signed commitment
UNDER_FRACTION = 0.5   # projected at or below half of it
MIN_GAP_PE = 100.0     # and the gap has to be worth a conversation
UNRECONCILED_PE = 250.0   # a projection this big with no live commitment to compare

# How far past the deadline an unmaterialized commitment is still worth raising.
# A JUDGEMENT, not a measurement: beyond about a year the space was long since
# re-let or re-planned and the row is archaeology, not a capacity finding. On the
# 2026-11-10 build this is the difference between 77 under-signed rows (reaching
# back 1,464 days, to commitments four years stale) and a reviewable list.
UNDER_REVIEW_DAYS = 365

# Record links. Bases rather than full URLs so a sandbox or a tenant move is a
# one-line change. The JIRA key (SCO-39591) is stored as-is, so it slots
# straight into /browse/; Salesforce needs the 18-char opportunity Id.
JIRA_BASE = "https://shipbob.atlassian.net/browse/"
SF_BASE = "https://shipbob.lightning.force.com/lightning/r/Opportunity/"

COLS = ["Region", "Code", "SiteName", "UserId", "CompanyName", "bucket",
        "Committed PE", "Committed Source", "Committed Date",
        "Current PE", "Booked WRO PE", "Projected PE", "Peak Month",
        "Projected vs Committed", "Gap PE", "Verdict", "Committed Age (d)",
        "Record", "Record Link", "SF PE", "JIRA PE",
        "Open WROs", "Past-Due WRO PE", "Oldest WRO ETA", "WroIds"]


CACHE = Path(__file__).resolve().parent.parent / "data" / ".gastank_v2_cache" / "pipeline_recent_commitments.pkl"


def load_commitments() -> pd.DataFrame | None:
    """The SF/JIRA commitment book, cache first.

    The gastank chain already queries and caches this for the new_lite ramp, so
    the screen reads that pickle rather than re-running the query. It avoids
    importing `build_gastank_v2` as well: that module pulls in `config`, and a
    heavyweight import chain is a poor reason for an evidence sheet to fail.
    """
    if CACHE.exists():
        try:
            return pd.read_pickle(CACHE)
        except Exception as exc:
            logger.warning("commitments cache unreadable (%s), querying", exc)
    try:
        from backend.build_gastank_v2 import load_pipeline_recent_commitments
        return load_pipeline_recent_commitments()
    except Exception as exc:
        logger.warning("no commitments available (%s)", exc)
        return None


def build_screen(mm: pd.DataFrame,
                 commitments: pd.DataFrame | None = None,
                 book: pd.DataFrame | None = None,
                 as_of: pd.Timestamp | str | None = None,
                 window_days: int = COMMITMENT_WINDOW_DAYS,
                 over_multiple: float = OVER_MULTIPLE,
                 under_fraction: float = UNDER_FRACTION,
                 min_gap_pe: float = MIN_GAP_PE,
                 under_review_days: int = UNDER_REVIEW_DAYS,
                 unreconciled_pe: float = UNRECONCILED_PE) -> pd.DataFrame:
    """Flagged merchant-sites, widest absolute gap first.

    `mm`           a `merchant_mom` frame.
    `commitments`  `build_gastank_v2.load_pipeline_recent_commitments()` output
                   — (UserId, Region, committed_PEs, committed_arrival_date,
                   committed_source). Omitted, every row reads `no record`.
    `book`         `wro_book.load_wro_book()[0]`, for the WRO evidence columns.

    Returns an empty, correctly-columned frame when nothing qualifies, so the
    caller can write the sheet unconditionally.
    """
    if mm is None or mm.empty:
        return pd.DataFrame(columns=COLS)

    df = mm.copy()
    df["Month"] = df["Month"].astype(str)
    df["PE"] = pd.to_numeric(df["PE"], errors="coerce").fillna(0.0)
    key = ["SiteName", "UserId"]

    now = df[df["Month"] == "Now"].groupby(key)["PE"].sum()
    fwd = df[df["Month"] != "Now"]
    if fwd.empty or now.empty:
        return pd.DataFrame(columns=COLS)

    out = pd.DataFrame({
        "Current PE": now,
        "Projected PE": fwd.groupby(key)["PE"].max(),
    }).dropna(subset=["Projected PE"])
    out["Peak Month"] = fwd.loc[fwd.groupby(key)["PE"].idxmax()].set_index(key)["Month"]

    for col in ("Region", "Code", "CompanyName", "bucket"):
        out[col] = df.groupby(key)[col].first() if col in df.columns else None

    out = out.join(_committed_by_site(commitments, out))
    out = out.join(_book_evidence(book, out.index))

    # Commitment age decides WHICH divergence is meaningful, so it is recorded
    # rather than used to discard. An UNDATED commitment is dropped outright: it
    # cannot be placed on either side of the deadline, and is usually an old
    # access request whose date was never recorded (Dossier @ ABE-3 read 18 PE
    # committed against 1,490 held).
    asof = pd.Timestamp(as_of) if as_of is not None else pd.Timestamp.today().normalize()
    cdate = pd.to_datetime(out["Committed Date"], errors="coerce")
    out["Committed Age (d)"] = (asof - cdate).dt.days
    undated = cdate.isna()
    if undated.any():
        logger.info("divergence screen: %d undated commitment(s) ignored", int(undated.sum()))
    out.loc[undated, ["Committed PE", "Committed Source", "Committed Date"]] = None

    committed = out["Committed PE"].fillna(0.0)
    projected = out["Projected PE"].fillna(0.0)
    out["Gap PE"] = projected - committed
    out["Projected vs Committed"] = projected.div(committed.where(committed > 0))
    age = pd.to_numeric(out["Committed Age (d)"], errors="coerce")
    out["Verdict"] = [_verdict(c, p, a, window_days, under_review_days,
                               over_multiple, under_fraction, min_gap_pe)
                      for c, p, a in zip(committed, projected, age)]

    # DUPLICATE ACCOUNT (2026-11-25). A third finding, independent of the
    # commitment ratio, so it is applied after _verdict rather than inside it.
    out = _flag_duplicate_accounts(out)

    # Rows with no live commitment are NOT findings — there is nothing to
    # reconcile them against, and a merchant holding 4,723 PE whose access
    # request expired long ago is not evidence of anything. Counted so the
    # blind spot stays visible, never written as a row.
    bucket = (out["bucket"].astype(str).str.lower() if "bucket" in out.columns
              else pd.Series("", index=out.index))
    unrec = int(((committed <= 0) & (projected >= unreconciled_pe)
                 & bucket.isin(NO_RECORD_BUCKETS)).sum())
    if unrec:
        logger.info("divergence screen: %d thin-history merchant-site(s) over %.0f PE "
                    "carry no live commitment to compare", unrec, unreconciled_pe)

    # An unrouted row has no site to act on, so it is not a finding here. Those
    # belong to the pipeline-hygiene track, which already reports them.
    out = _attach_links(out)
    out = out[out["Verdict"].notna() & out.index.get_level_values("SiteName").notna()]
    if out.empty:
        return pd.DataFrame(columns=COLS)

    out = out.reset_index()
    for c in COLS:
        if c not in out.columns:
            out[c] = None
    out = out[COLS]
    out = out.reindex(out["Gap PE"].abs().sort_values(ascending=False).index)
    for c in ("Committed PE", "Current PE", "Booked WRO PE", "Projected PE",
              "Gap PE", "Past-Due WRO PE"):
        out[c] = pd.to_numeric(out[c], errors="coerce").round(1)
    out["Projected vs Committed"] = pd.to_numeric(
        out["Projected vs Committed"], errors="coerce").round(2)
    return out.reset_index(drop=True)


def _attach_links(out: pd.DataFrame) -> pd.DataFrame:
    """Name the record the committed figure came from, and link to it.

    `Record` is the human-readable key — a JIRA ticket (several, comma-joined,
    when one region carried more than one) or a Salesforce opportunity id — and
    `Record Link` is a URL that opens it. Excel turns a bare URL in a cell into
    a clickable link, so no formula is needed.
    """
    src = out["Committed Source"].astype(str) if "Committed Source" in out.columns else pd.Series("", index=out.index)
    tix = out["ticket_ids"].astype(str) if "ticket_ids" in out.columns else pd.Series("", index=out.index)
    opp = out["sf_opp_id"].astype(str) if "sf_opp_id" in out.columns else pd.Series("", index=out.index)

    def one(s, t, o):
        if s == "jira" and t and t != "nan":
            first = t.split(",")[0].strip()
            return t, (JIRA_BASE + first if first else None)
        if s == "salesforce" and o and o != "nan":
            return o, SF_BASE + o + "/view"
        return None, None

    pairs = [one(a, b, c) for a, b, c in zip(src, tix, opp)]
    out["Record"] = [p[0] for p in pairs]
    out["Record Link"] = [p[1] for p in pairs]
    # Both sides' figures, so a reconciler can see the record that LOST the
    # GREATEST() as well as the one that won — where they disagree, that
    # disagreement is the next question.
    for col, name in (("sf_PEs", "SF PE"), ("ticket_PEs", "JIRA PE")):
        out[name] = pd.to_numeric(out[col], errors="coerce").round(1) if col in out.columns else None
    return out


def _verdict(committed: float, projected: float, age_days: float,
             window_days: int, review_days: int, over: float, under: float,
             min_gap: float) -> str | None:
    """Only a row with a commitment can diverge from one, and age decides how.

    The two findings sit on opposite sides of the ramp deadline, which is the
    same line `NEW_LITE_PIPELINE_RAMP` draws:

      * Before it, the commitment is the OPERATIVE PLAN. Projecting far past it
        is the finding; holding less than it is simply inventory that has not
        arrived yet, which is what a ramp period is for. Flagging that would
        report every merchant mid-onboarding as a problem — Hugh & Grace at
        MKE-2 was caught this way on a commitment dated two days in the FUTURE.
      * After it, the plan has expired. Projecting past it is ordinary growth
        against a record nobody expects to still be current. Still holding far
        less is the finding: space was held for inventory that never came.
    """
    if committed <= 0 or age_days != age_days:
        return None
    gap = projected - committed
    if age_days <= window_days:
        return "over signed" if (projected >= committed * over and gap >= min_gap) else None
    if age_days > review_days:
        return None   # past the review horizon: archaeology, not a finding
    return "under signed" if (projected <= committed * under and -gap >= min_gap) else None


def _committed_by_site(commitments: pd.DataFrame | None,
                       frame: pd.DataFrame) -> pd.DataFrame:
    """The (UserId, Region) commitment, split across that region's sites.

    Split by each site's share of the merchant's CURRENT position within the
    region — the same rule `build_gastank_v2` uses for the ramp target, so the
    screen and the engine cannot disagree about who was committed to what. A
    region with one live site takes the whole commitment; a region where the
    merchant currently holds nothing anywhere splits evenly, since there is no
    position to weight by.
    """
    cols = ["Committed PE", "Committed Source", "Committed Date",
            "sf_opp_id", "ticket_ids", "sf_PEs", "ticket_PEs"]
    blank = pd.DataFrame(index=frame.index, columns=cols)
    if commitments is None or commitments.empty:
        return blank
    need = {"UserId", "Region", "committed_PEs"}
    if not need <= set(commitments.columns):
        logger.warning("commitments frame missing %s - first column left blank",
                       sorted(need - set(commitments.columns)))
        return blank

    com = commitments.copy()
    com["committed_PEs"] = pd.to_numeric(com["committed_PEs"], errors="coerce").fillna(0.0)
    com = com[com["committed_PEs"] > 0]
    if com.empty:
        return blank
    passthru = [c for c in ("sf_opp_id", "ticket_ids", "sf_PEs", "ticket_PEs")
                if c in com.columns]
    extra = {c: (c, "first") for c in passthru}
    com = com.groupby(["UserId", "Region"]).agg(
        _pe=("committed_PEs", "sum"),
        _src=("committed_source", "first") if "committed_source" in com.columns else ("committed_PEs", "size"),
        _date=("committed_arrival_date", "min") if "committed_arrival_date" in com.columns else ("committed_PEs", "size"),
        **extra,
    )

    f = frame.reset_index()[["SiteName", "UserId", "Region", "Current PE"]].copy()
    f["Current PE"] = pd.to_numeric(f["Current PE"], errors="coerce").fillna(0.0)
    tot = f.groupby(["UserId", "Region"])["Current PE"].transform("sum")
    n = f.groupby(["UserId", "Region"])["Current PE"].transform("size")
    # Divide only where there is a denominator: `.where()` evaluates both sides,
    # so the masked form still raises once the frame is big enough for numexpr.
    f["_share"] = f["Current PE"].div(tot.where(tot > 0)).fillna(1.0 / n)

    j = f.join(com, on=["UserId", "Region"])
    j["Committed PE"] = j["_pe"] * j["_share"]
    j["Committed Source"] = j["_src"]
    j["Committed Date"] = j["_date"]
    for c in cols:
        if c not in j.columns:
            j[c] = None
    return j.set_index(["SiteName", "UserId"])[cols].reindex(frame.index)


# Legal-form and geography tokens stripped before comparing company names.
# GEO IS DELIBERATELY SEPARATE and only stripped for the *candidate* test, never
# used to merge two names that differ ONLY by geography -- "Bartesian CA" and
# "Bartesian US", "Mixtiles BV (EU)" and "Mixtiles BV (UK)", "TREST Care (US)"
# and "(UK)" are separate legal entities that legitimately share a site.
_LEGAL_RE = re.compile(
    r"\b(llc|l\.l\.c|inc|incorporated|ltd|limited|corp|corporation|co|company|"
    r"gmbh|bv|b\.v|srl|s\.r\.l|pty|plc|ag|sa|sas|ab|aps|oy|kft|dba|the)\b")
_GEO_RE = re.compile(
    r"\b(us|usa|uk|eu|ca|can|canada|au|aus|australia|nz|nl|de|fr|es|it|global|"
    r"intl|international)\b")


def _norm_company(name: object) -> tuple[str, str]:
    """(name without legal forms, name without legal forms AND geography).

    The first is what we compare; the second only decides whether two names are
    *candidates*. Keeping them apart is what stops Bartesian CA/US merging.
    """
    s = re.sub(r"[^a-z0-9 ]", " ", str(name).lower())
    legal = re.sub(r"\s+", " ", _LEGAL_RE.sub(" ", s)).strip()
    geo = re.sub(r"\s+", " ", _GEO_RE.sub(" ", legal)).strip()
    return legal, geo


def _flag_duplicate_accounts(out: pd.DataFrame) -> pd.DataFrame:
    """Mark a zero-stock pipeline_only row whose merchant is ALREADY at that site
    under a different UserId.

    Added 2026-11-25 after a same-site/similar-name sweep. The engine treats two
    UserIds as two merchants, so one onboarding booked under two accounts is
    projected twice into the same building:

        Saatva @ MKE-2   431973 pipeline_only 329.0 PE   (ticket SCO-45104, Done)
                       + 434024 pipeline_only 308.8 PE   (SF opp, Implementing)
                       = 637.8 PE projected for a ~329 PE onboarding

    WHY THE TEST IS THIS NARROW. It fires only when the row has NO CURRENT STOCK
    and is `pipeline_only` -- i.e. nothing physical backs it -- and a sibling
    with the same legal-form-stripped name sits at the same site. Two accounts
    that BOTH hold inventory (Containers Plus at ABE-1, Truvani at MDW-14) are
    NOT flagged: that PE is really in the building, so it is an account-hygiene
    problem, not a projection error, and flagging it here would be wrong.

    Geography is NOT stripped when comparing, so Bartesian CA/US, Mixtiles
    BV (EU)/(UK), Wagwear AU/(US,CA), REMplenish US/CA, Arc EU/UK and
    TREST Care (US)/(UK) stay separate -- all real pairs that share a site.
    Sibling brands under one parent (EZ Melts / Barimelts / Renzo's - Solara
    Labs at EWR-9) differ in the compared part of the name and are untouched.

    EVIDENCE ONLY -- MOVES NO PE. It adds a verdict so the row appears on the
    sheet; the duplicate must be resolved by merging the merchant accounts,
    which is a record fix, not something to net out here.
    """
    if out.empty or "bucket" not in out.columns:
        return out

    sites = out.index.get_level_values("SiteName")
    uids = out.index.get_level_values("UserId")
    cur = pd.to_numeric(out.get("Current PE"), errors="coerce").fillna(0.0)
    bucket = out["bucket"].astype(str).str.lower()
    names = [_norm_company(n) for n in out.get("CompanyName", pd.Series(index=out.index))]
    legal = [n[0] for n in names]
    geo = [n[1] for n in names]

    # Index every (site, geo-stripped name) -> the legal-form names and uids there.
    by_site: dict[tuple, list] = {}
    for i, (s, u, lg, gg) in enumerate(zip(sites, uids, legal, geo)):
        if s is None or (isinstance(s, float) and s != s) or len(gg) < 3:
            continue
        by_site.setdefault((s, gg), []).append((i, u, lg))

    # NaN IS TRUTHY IN PYTHON. _verdict returns None for an unflagged row, but
    # pandas stores an all-None column as float NaN, so `.tolist()` hands back
    # nan -- and `not nan` is False. A `not verdict[i]` guard therefore never
    # fires and nothing is ever flagged (observed 2026-11-25: 0 rows flagged
    # while the data plainly contained Saatva's pair). Same family as the
    # documented `float(x) or 0.0` trap. Normalise to None up front and test
    # against that, rather than relying on truthiness.
    verdict = [None if v is None or (isinstance(v, float) and v != v) else v
               for v in out["Verdict"].tolist()]
    hits = 0
    for (s, gg), members in by_site.items():
        if len({u for _, u, _ in members}) < 2:
            continue
        # Require the COMPARED (geography-retained) names to agree, so a pair
        # differing only by country is not treated as one merchant.
        if len({lg for _, _, lg in members}) > 1:
            continue
        for i, _u, _lg in members:
            if (bucket.iloc[i] == "pipeline_only" and cur.iloc[i] <= 0.01
                    and verdict[i] is None):
                verdict[i] = "duplicate account"
                hits += 1
    if hits:
        logger.info("divergence screen: %d duplicate-account row(s) flagged", hits)
    out["Verdict"] = verdict
    return out


def materialised_commitments(mm: pd.DataFrame,
                             commitments: pd.DataFrame | None = None,
                             as_of: pd.Timestamp | str | None = None) -> pd.DataFrame:
    """Per (SiteName, UserId): the signed commitment, and whether it has LANDED.

    Added 2026-11-17 for the Hope Pass / DFW-15 double count.

    THE PROBLEM THIS ANSWERS. A commitment is counted twice the moment it
    materialises, if two different views each claim it:

      * the gastank already absorbed it -- NEW_LITE_PIPELINE_RAMP floors a
        barely-arrived merchant at their committed cube, which is what turns
        Hope Pass (UserId 431761, DFW-15) from 16.8 PE now into 349.4 forward;
      * a separately-maintained pipeline/forecast list still carries the same
        signing as FUTURE demand -- Hope Pass showed as "Planned 600 PE, lands
        Sep 26" alongside that 349, against a 300 PE commitment dated
        2026-09-29 that had already arrived two months earlier.

    `merchant_pipeline.sql` prevents exactly this by dropping a merchant the
    instant they hold live inventory, so OUR pipeline sheet is clean. Any
    consumer maintaining its own list has no such guard, and nothing in the
    export told it which signings were already in the Existing numbers. This
    column does.

    `Commitment Materialised` is True when the merchant holds stock at the site
    AND the commitment was due on or before `as_of`. A consumer should suppress
    its own pipeline row for those pairs: the PE is already in the projection.

    MOVES NO PE. It is a label on rows that already exist. The allocation reuses
    `_committed_by_site`, the same region->site split the ramp and the
    divergence screen use, so this cannot disagree with either about who was
    committed to what.

    A commitment NOT yet due stays False -- that is genuine future demand and
    belongs in a pipeline view.
    """
    cols = ["Committed PE", "Committed Date", "Committed Source",
            "Commitment Materialised"]
    if mm is None or mm.empty:
        return pd.DataFrame(columns=["SiteName", "UserId", *cols])

    df = mm.copy()
    df["Month"] = df["Month"].astype(str)
    df["PE"] = pd.to_numeric(df["PE"], errors="coerce").fillna(0.0)
    key = ["SiteName", "UserId"]

    frame = pd.DataFrame({"Current PE": df[df["Month"] == "Now"].groupby(key)["PE"].sum()})
    if frame.empty:
        return pd.DataFrame(columns=["SiteName", "UserId", *cols])
    frame["Region"] = df.groupby(key)["Region"].first() if "Region" in df.columns else None

    com = _committed_by_site(commitments, frame)
    out = frame.join(com[[c for c in ("Committed PE", "Committed Date",
                                      "Committed Source") if c in com.columns]])

    now = pd.Timestamp(as_of) if as_of is not None else pd.Timestamp.today().normalize()
    due = pd.to_datetime(out.get("Committed Date"), errors="coerce") <= now
    has_pe = pd.to_numeric(out["Committed PE"], errors="coerce").fillna(0.0) > 0
    holds = pd.to_numeric(out["Current PE"], errors="coerce").fillna(0.0) > 0
    out["Commitment Materialised"] = (due & has_pe & holds).fillna(False)

    return out.reset_index()[["SiteName", "UserId", *cols]]


def _book_evidence(book: pd.DataFrame | None, idx) -> pd.DataFrame:
    """Open-WRO facts for each pair: how much is booked, and which WROs.

    Evidence only — nothing here feeds a projection. `Past-Due WRO PE` is the
    portion the book's overdue policy RE-DATED rather than anyone scheduling,
    which is the first thing to check when a booked figure looks too big: a
    wave of re-dated backlog lands as one month's spike on its own.
    """
    cols = ["Booked WRO PE", "Open WROs", "Past-Due WRO PE", "Oldest WRO ETA", "WroIds"]
    blank = pd.DataFrame(index=idx, columns=cols)
    if book is None or book.empty or "SiteName" not in book.columns:
        return blank

    b = book.copy()
    b["_pe"] = pd.to_numeric(b.get("Inbound_Cube"), errors="coerce").fillna(0.0) / 60.0
    # ONLY THE POWER BI BOOK CARRIES THE ORIGINAL ETA. The `inbound_wro` sheet has
    # already snapped past-due rows to the current week in SQL, so by the time the
    # book reaches here the original date is GONE — not zero, unknowable. Report it
    # as NA rather than 0, which would read as "nothing is past due" on a book where
    # a third of it usually is. (Before 2026-12-09 this line raised AttributeError:
    # b.get() on a missing column returns None, and pd.to_datetime(None) is a scalar
    # NaT with no .notna() — so the sheet path had never run end to end.)
    has_eta = "ETA_original" in b.columns
    eta = (pd.to_datetime(b["ETA_original"], errors="coerce") if has_eta
           else pd.Series(pd.NaT, index=b.index))
    carried = pd.to_datetime(b.get("Date"), errors="coerce")
    # Re-dated by the overdue policy: the original ETA sits before the carried date.
    b["_overdue_pe"] = (b["_pe"].where(eta.notna() & carried.notna() & (eta < carried), 0.0)
                        if has_eta else pd.Series(pd.NA, index=b.index, dtype="Float64"))
    b["_eta"] = eta

    grp = b.groupby(["SiteName", "UserId"])
    ev = pd.DataFrame({
        "Booked WRO PE": grp["_pe"].sum(),
        "Open WROs": grp["WroId"].nunique() if "WroId" in b.columns else grp.size(),
        # min_count=1: a plain .sum() turns an all-NA group into 0.0, which
        # undid the NA above and still read "nothing is past due" on the sheet
        # path (found by tests/test_divergence_screen.py, 2026-12-18).
        "Past-Due WRO PE": grp["_overdue_pe"].sum(min_count=1),
        "Oldest WRO ETA": grp["_eta"].min(),
    })
    ev["WroIds"] = (grp["WroId"].apply(
        lambda s: ", ".join(str(int(v)) for v in sorted(s.dropna().unique())[:40]))
        if "WroId" in b.columns else None)
    return ev.reindex(idx)
