# Gas-Tank V3 Investigation & Decision Log

> **Status:** Living document — captures the reasoning trail behind V3, not just the conclusions.
> **Owner:** Manohar U (mu@shipbob.com)
> **Last updated:** 2026-09-14 (universe sheet was never being refreshed; PE factors corrected + centralized; Excel->live-query migration attempted and reverted — see Investigation 9)

---

## Why this doc exists

Between 2026-08-11 and 2026-08-19 we ran a chain of investigations into why the
gas-tank's storage projections looked "too aggressive" 3+ months out. The
findings and fixes are scattered across chat history and script docstrings. If
someone other than the two of us needs to pick this up — or if either of us
comes back to it in six months — this doc is the map: **what we asked, what we
found, why we decided what we decided, and what's still open.**

Read it top to bottom the first time. After that, use it as a reference —
each section stands alone.

---

## Quick answer, if you only read one section

The gas-tank's two "don't let inventory melt" floors (added 2026-07-06 to fix
a real bug) have a side effect: they also block *genuine seasonal drawdown*
after a peak. That's most of why Jan/Feb/Mar looked inflated. The fix (let
the floor dip during seasonal troughs) was validated in a short-lived v3
fork and has since been **promoted into the mainline engine**
(`build_gastank_v2.py`) — there is one engine now, and its output is branded
"v3" everywhere. See [Decision 1](#decision-1-promote-v3-or-shelve-it--promoted).

---

## Investigation 1: Why do Jan/Feb/Mar projections look inflated?

### Background — why the floors exist in the first place

`backend/build_gastank_v2.py` has two safety floors, both added **2026-07-06**
to stop established merchants from projecting to zero inventory when their
outbound forecast briefly exceeded inbound:

| Floor | Level | Rule |
|---|---|---|
| `STEADY_STATE_FOR_ALL_ESTABLISHED` | flow | `in_units[month] = max(in_units[month], organic_out[month])` |
| `INVENTORY_FLOOR_AT_CURRENT` | stock | `running_vol` never allowed to drop below `start_vol` (today's inventory) |

Both were the right call at the time — merchants were genuinely melting to
zero in the model, which is not physically realistic for a stable business.

### The problem this created

Neither floor knows what month it is. A merchant that legitimately draws down
40% of its inventory every January (post-holiday-peak sell-through) gets
pinned at "never below today's level" — so the model can't show the trough it
should show. Multiply that across enough established merchants and the
network-level projection for Jan–Mar sits artificially high.

### How we found it

Traced it code-first, not data-first: read `build_gastank_v2.py`'s established-
bucket logic line by line, found the two floors, and reasoned about what
they'd do to a merchant with real seasonality. Then validated with real data
(see below) rather than trusting the code-reading alone.

### The fix — `backend/build_gastank_v3.py`

V3 is a **full copy of V2** with one change: the inventory floor now scales
with the merchant's own seasonality index instead of being a flat "never below
today":

```python
SEASONAL_FLOOR_MIN_RATIO = 0.5   # floor can dip to 50% of today's level in a trough month

base_floor_vol = (start_vol if (INVENTORY_FLOOR_AT_CURRENT
                                and bucket != "pipeline_only"
                                and start_vol > 0) else 0.0)

if bucket == "established" and base_floor_vol > 0:
    inv_floor_vol_by_month = {
        fm: base_floor_vol * min(max(seas_in.get(fm, 1.0), SEASONAL_FLOOR_MIN_RATIO), 1.0)
        for fm in future_months
    }
else:
    inv_floor_vol_by_month = {fm: base_floor_vol for fm in future_months}
```

`seas_in` is the merchant's own prior-year-same-month seasonality index
(already computed elsewhere in the engine). The `min(max(...), 1.0)` clip is
load-bearing on both ends:
- **Lower clip (0.5):** floor can't disappear entirely — still a safety net.
- **Upper clip (1.0):** floor can't rise *above* today's level in a
  build-up month. **We got this wrong on the first pass** — see the bug note
  below.

### Bug we caught before shipping V3

First patch only had the lower clip (`max(seas_in, 0.5)`). Result: in
build-up months (idx > 1, seasonality > 1.0), the floor rose *above* today's
level — the opposite of what we wanted, and it made V3's Aug–Nov projections
*higher* than V2's, backwards from the intent. Caught by our own V2-vs-V3
comparison run (V3 should only ever be ≤ V2, since it's strictly relaxing a
floor, never raising one). Added the `min(..., 1.0)` clip and re-ran; V3 then
came in below V2 in trough-adjacent months as expected.

**Lesson:** when you loosen a constraint, always sanity-check the direction of
the result against the constraint's original purpose — a clip with only one
side is a common way to accidentally introduce a new bug while fixing another.

### Validation

Ran the full downstream chain for both engines (canonical → AMOS overlay → PE
overlay → normalize → momentum overlay) and compared:

- Network Total Fullness: V3 runs **0.43–1.47 percentage points below V2**
  across the Aug 2026–Mar 2027 window.
- Network Reachable Fullness: **0.49–1.68 points below V2** over the same
  window.
- Sites whose projected 100%-full month pushed later under V3: e.g. MDW-4
  Bolingbrook (Feb 2027 → never crosses in the 8-month window), RNO-3 Reno
  (Feb → Mar), ONT-1 Moreno Valley (Oct → Nov).
- Count of sites crossing 100%: Total Fullness 34 → 33, Reachable Fullness
  32 → 32 (mostly unchanged — the fix moves *timing*, not *whether*, for most
  sites).

### Known limitation — be honest about this when presenting V3

The effect is **not cleanly isolated to Jan–Mar**. Because the engine is
path-dependent (each month's projection builds on the prior month's), and
seasonality indices aren't detrended, the floor relaxation also nudges other
months. The validated, defensible claim is: *"V3 lets genuine seasonal
troughs show up instead of flooring them at today's level, and the
network-wide effect is a modest, broad-based softening — not a precise
Jan-Feb-Mar-only correction."* Don't oversell precision that isn't there.

---

## Investigation 2: Is the "over-projection" real, or a measurement artifact?

### The trigger

A Replit/n8n export ("forecast-accuracy-full-export.csv") claimed a
systematic over-projection pattern (median diff 4.5 pts, mean 7.3 pts, max
51.4 pts; network 61.4% vs. 58.0%). Before treating that as evidence the model
is wrong, we checked how the comparison was actually being made.

### What we found

The projection for a given month is **end-of-month state**. The actual being
compared against was a **mid-month snapshot** (`user_breakdown` pulled around
the 17th). That's not an apples-to-apples comparison — the network keeps
building inventory for the rest of the month after the snapshot is taken.

We sized this using real historical data (`backend/score_forecast_accuracy.py`
plus a one-off `timing_adjust.py` scratch script): measured intra-month cube
growth from mid-month to late-month across Mar–Jul 2026. "Building" months
(inbound exceeding outbound) showed **+0.3% to +11.6%** additional build
between day ~17 and month-end, depending on the month/season. July alone was
+11.6%.

Re-running the bias calculation with a realistic "what will August actually
look like by month-end" adjustment (using July's comparable rate as the
proxy) shrinks the apparent over-projection substantially — in some scenarios
close to fully explaining it.

### Conclusion

Some of the "systematic over-projection" story is a **measurement-timing
artifact**, not a model defect. That doesn't mean the model is perfect — the
`score_forecast_accuracy.py` harness (built this session) still shows a real
positive bias (V2 +11.36%, V3 +10.89% against a mid-month actual) — but the
size of the problem is smaller than the raw Replit export implied, and any
future accuracy scoring **must** compare like-for-like time points (end-of-
month projection vs. end-of-month actual, or an explicitly time-adjusted
actual) or it will keep manufacturing a false "model is too aggressive"
signal.

### Methodology decision: pick one canonical accuracy metric

We were being asked to reconcile three different fullness numbers (n8n's,
the xlsx's, and score_forecast_accuracy's) that each define "network fill %"
differently (PE-weighted vs. location-weighted vs. different denominators).
Decision: **use PE-weighted momentum as the single canonical metric** for
external reporting; treat the others as internal sensitivity checks, not
alternate truths to reconcile every time they disagree by a point or two.
Rationale: PE is the unit the business actually plans against (pallet
equivalents), and location-count-based fill % is inflated by type-mix
(a site full of bins reads very differently than a site full of pallets at
the same physical fullness).

**Status: decided, not yet written into a standing methodology doc separate
from this one.** If this becomes a recurring point of confusion with
Replit/n8n, it's worth a short, dedicated one-pager so external consumers
stop re-deriving their own definition.

---

## Investigation 3: Merchant relocation — a real blind spot, and a false-positive lesson

### Why we looked

Pipeline rows (new merchants) have an explicit arrival mechanism. **Established
merchants moving from one live site to another do not** — the engine has no
concept of "this merchant's inventory at Site A is going to Site B," so a
relocation reads as an unexplained decline at the origin and an unexplained
increase at the destination, with no link between them.

### v1 detector — flawed

First pass (`backend/detect_merchant_relocation.py`) paired *any* merchant
decline at one site with *any* increase at another site for the same
merchant, above a size threshold. This is naive pattern-matching, not a real
relocation signal.

### The catch — user-caught, not self-caught

We were shown a specific case: merchant 255732 (SBLY), decline at SYD-2
(Sydney, 86→0) paired against increases at ONT-10 (Ontario, CA, 0→87) *and*
ORD-1 (Yorkville, IL, 154→207). Flagged as **incorrect**.

Why it was wrong, once we looked:
1. **No geography gate.** Pairing an Australia decline with US increases
   ignored that these are different regions serving different demand — this
   is much more likely two independent things happening to the same merchant
   than one relocation.
2. **It wasn't a relocation at all** — total footprint *grew* (net +150 PE
   across the three sites). Departures didn't roughly offset arrivals; this
   reads as organic growth into new sites, with Sydney separately churning
   down, not "SBLY moved from Sydney to Ontario."
3. **The most diagnostic signal (net balance) was underweighted.** A true
   relocation should have departures ≈ arrivals in size. That property
   existed in the code but wasn't weighted enough to catch this case.

### The fix

Rebuilt with:
- **Region gate** — only consider pairing sites in the same region (via
  `RegionName` lookup) as *candidate* relocations. Cross-region pairs still get
  surfaced, but explicitly labeled `cross-region` rather than `relocation`.
- **Classification, not a single yes/no:** `relocation` / `growth` /
  `reduction` / `cross-region`, based on `net_balance_ratio =
  abs(net_change) / offsetting_pe` (default threshold 0.35 — net change must
  be small relative to the size of the offsetting moves to count as a true
  relocation).
- **Reweighted confidence score:** 0.40 net-balance + 0.30 origin-emptied +
  0.20 destination footprint-share + 0.10 absolute size (previously balance
  was underweighted at 0.20).

### Result after the fix

SBLY now correctly classifies as `cross-region` (excluded from the
relocation list). The corrected run found **8 real relocations**: SokIt
(MKE-1→MKE-2, confidence 0.98), Hommey, BetterMe, AlgaeCal (MKE-1→MKE-2),
Nordic Socks, Nood, Alkaline Herb, Totally Bamboo.

**Lesson for future detector-style work:** when a signal can have multiple
causes (decline+increase = relocation OR growth OR two unrelated events),
build the classifier to output *which* cause first, and only surface the
narrow case as an actionable alert. A single confidence score without a
geography/logic gate will find "matches" that are really just coincidences of
timing.

**Status: detector built and validated, output written to `..._v2.xlsx` so it
never overwrote your own manually-triaged candidate file. Not yet wired into
the standard refresh chain — still a manually-run script.**

---

## Investigation 4: The GlidePath export (Replit ingest file)

### What it is

A hand-built `.xlsb` file you upload to Replit — `Gastank GlidePath
<date> Floored Reach.xlsb`. Three sheets (Total Fullness, Reachable
Fullness, Occ), each with a specific row/column layout: row 0 growth-share
formula, row 1 network totals, row 2 header, row 3+ per-site data, PE values
then a `.1`-suffixed `%` block.

### Two things we found by reverse-engineering it

1. **The month-column axis was stale** — it didn't shift with the calendar
   roll (this is the same root cause documented in `backend/gastank_window.py`
   as the reason that module exists at all: nothing consuming it derived the
   window automatically, so every consumer hardcoded month labels and drifted
   out of sync).
2. **The capacity reference numbers (`Total_reachable_locs`-equivalent PE
   capacity per site) do not reconcile to anything in the gas-tank.** Tested
   against the momentum twin's own `Site_Reach_PE_Capacity` (0/65 sites
   matched), and against `historical.sql`'s reachable-location counts under
   every PE-factor variant we tried (no match). Conclusion: **this capacity
   number is a static, hand-maintained input from somewhere outside the
   gas-tank pipeline**, not something we can derive. We treated it as an
   external join key (`data/site_pe_capacity.csv`, seeded once from your
   `.xlsb`), not something to overwrite or "fix."

### The fix — `backend/build_glidepath_export.py`

Automates the export, sourcing the month axis from `gastank_window` (fixes
finding #1 at the root — it can no longer drift) and joining the external
capacity CSV (doesn't attempt to "fix" finding #2, since we have no
reproducible source for those numbers — flags any site missing from the CSV
instead of silently guessing).

Supports `--engine {v2,v3}` and auto-discovers the latest momentum-twin build
date if you don't pass one. Output is `.xlsx` (pandas/openpyxl can't write
`.xlsb`) — if Replit specifically needs the binary format, an Excel Save-As
is still a manual step after this runs.

**Status: built and validated. Wired into the standard "Gastank Full refresh"
chain as step 7 (2026-08-19) — see Decision 3 below.**

---

## Investigation 5: the new_lite pipeline ramp couldn't reach the merchants it was built for

### The trigger

User noticed Baerskin/DIV Brand (UserId 421758) — a real merchant with a
1,500-3,500 PE SF/JIRA commitment — projecting at ~5 PE after receiving only
~10 pallets at EWR-9, despite `NEW_LITE_PIPELINE_RAMP` existing specifically
to hold a barely-arrived merchant at their committed size instead of their
thin actual receipt.

### What we found

`merchant_pipeline.sql`'s `#liveAtSite` exclusion (the mechanism that keeps
"pipeline" meaning "not yet live") has **no minimum-quantity threshold** — one
unit of inventory anywhere is enough to drop a UserId from the pipeline output
entirely. Since `merchant_pipeline` gets re-pulled fresh on every refresh, a
merchant's full commitment vanishes from the *only* source the ramp read from
on the same refresh cycle they go live — before the ramp, which exists
specifically for this transition, ever sees it. Confirmed by querying the raw
SF Opportunity and JIRA ticket tables directly: Baerskin's 1,500-3,500 PE
commitment was real and current, but already absent from `merchant_pipeline`.

We also found the flat `RAMP_MAX_PE=550` cap was catching legitimate large
onboards (Baerskin, and separately Truvani/UserId 421152 at 6,001 PE — which
is literally the cap's own original "implausible" example, citing "6,001 PE
committed, 117 received") exactly as hard as genuine data-entry garbage.
Committed size alone doesn't distinguish the two — a merchant that never
materializes and one that's genuinely mid-onboarding can both start with a
huge committed-vs-actual gap.

### The fix

Two parts, `backend/build_gastank_v2.py` + new `backend/queries/
pipeline_recent_commitments.sql`:

1. **New unfiltered commitment source.** `pipeline_recent_commitments.sql`
   reproduces the exact same SF PE-fix formula and JIRA ticket pallet figures
   `merchant_pipeline.sql` computes, but skips the live-exclusion — per UserId,
   `GREATEST(SF-computed PEs, JIRA ticket pallets/SKUs)` plus the winning
   source's commitment date. This feeds `NEW_LITE_PIPELINE_RAMP` *only* — the
   `pipeline_only` bucket and the monthly committed-inbound layer correctly
   keep reading the live-filtered `merchant_pipeline` sheet, since a merchant
   who already has inventory shouldn't get either of those.

2. **Self-correcting ramp instead of a flat size cap.** `RAMP_MAX_PE` is
   retired. Per UserId, actual on-hand (summed across all their sites) is
   compared against the committed cube:
   - `actual / committed >= RAMP_MATERIALIZED_PCT` (0.80) → **graduated**,
     the ramp steps aside — they've effectively arrived, trust the organic
     trend from here.
   - Still short after `RAMP_LOOKBACK_DAYS` (bumped 60 → 120) → **expired**,
     the ramp also steps aside, but the merchant is flagged
     `ramp_expired_unmaterialized` on the export sheet (with
     `ramp_pct_at_expiry`) and logged at build time, so ops sees "committed
     6,001 PE, still at 2% after 120 days" instead of it silently
     disappearing.
   - Otherwise → the floor applies, held at the committed cube.

   This resolves the exact tension the flat cap couldn't: Truvani's 6,001-PE
   commitment still gets caught if it never materializes — just by *outcome*
   (expires unmaterialized) rather than by *size* alone, which no longer
   blocks a genuine large onboard like Baerskin's.

### Known limitation

The ramp target is computed per-UserId, then applied to every (uid, fc) pair
that UserId currently has stock at. A merchant genuinely live at multiple
sites simultaneously could get the *full* committed cube floored at more than
one site independently, rather than the commitment being split across them.
In practice this population (new_lite, thin history, mid-ramp) is usually
single-site, so the risk is low, but it's a real simplification — not
something to reach for machinery to fix unless it shows up in practice.

### Validation

Re-ran the full canonical build and downstream chain with the fix. Confirmed
via the `export` sheet:
- Baerskin (421758): `pipeline_ramped=True`, floored at 210,000 cuft (3,500
  PE, the JIRA-sourced figure), not expired.
- Truvani (421152, the 6,001-PE case): floored at 360,060 cuft at both sites,
  not yet expired (72 days into the 120-day window) — still correctly
  ramping rather than blocked outright.
- Confirmed NOT the cause of a separate, unrelated finding: Poppy & Peonies
  (UserId 421065) showing a `pipeline_only` row at ONT-16 despite their
  Salesforce record showing Midwest — traced to a second, real SF
  Opportunity ("West Coast Expansion," stage "Evaluating Business Case")
  for the same merchant. `pipeline_ramped=False` for this merchant either
  way, confirming the ramp fix was unrelated. Separately worth noting:
  `merchant_pipeline.sql`'s stage filter treats "Evaluating Business Case"
  the same as "Verbal Commitment"/"Implementation" — an early, unapproved
  deal gets the same lump-sum weight as a near-certain one. Flagged, not
  yet actioned.
- Downstream composition confirmed correct: the 12% MoM over-projection cap
  (`normalize_over_projected.py`) still reins in ramp-inflated peaks that
  grow too fast (Truvani's ramped 6,100 PE peak got capped to 262 PE) — the
  two guardrails compose as intended rather than fighting each other.

---

## Investigation 6: "36 sites over Reachable capacity" — real claim, wrong denominator

### The trigger

User attached two region×type WMS occupancy reports (their own reporting
source) and asked us to verify a finding: 36 sites in the GlidePath export
show Reachable Fullness exceeding 100%. Then asked the sharper follow-up:
"is the gastank not refreshing current capacity positions to cross validate?"

### What we found

The 36-37 number was real, but the CAPACITY denominator it was measured
against — `data/site_pe_capacity.csv` — was the problem, not the projection.
That file was adopted back on 2026-08-18 specifically *because* the engine's
own live capacity figure didn't match it (0/65 sites reconciled at the time).
In hindsight that was backwards: the CSV was hand-seeded once and never
touched again (byte-identical across three builds), while the engine's own
`Reach_PE_Capacity` (already computed live in `site_reach_month`, just never
consumed by the GlidePath export) tracks the DB every refresh.

Proof it was the CSV, not the model: 5 sites showed >100% *today* ("Now",
not a projection) using the static file — but "Now" is literally today's
actual on-hand PE, so the only way that's mathematically possible is if the
stated capacity is too low. Cross-checked against the engine's own live
figure: all 5 resolved to a comfortable max of 95%. Cross-checked again
against the user's attached WMS ground truth: real reachable occupancy never
exceeds 96% at the region×type level anywhere in the network — you cannot
physically occupy more locations than exist, so >100% was never going to be
a real physical state.

The engine already had everything needed to self-correct: `Total_reachable_
locs` (reachable-only) AND `CreatedLocations` (all locations) are both live
columns in `historical.sql`, refreshed on every "Gastank Full refresh" — but
only the reachable one was ever converted to a PE capacity
(`Reach_PE_Capacity`), and neither was wired into the GlidePath export at all.

### The fix

Extended the SAME extrapolate-today's-type-mix method the engine already
used for `Reach_PE_Capacity` to a Total (all-locations) equivalent, and wired
BOTH into `build_glidepath_export.py`, replacing the static CSV entirely:

- `backend/build_gastank_v2.py`: `load_reach_capacity()` now returns both
  `Total_reachable_locs` AND `CreatedLocations` (was reachable-only before).
- `backend/build_momentum_overlay.py`: added `Total_PE_Capacity` alongside
  the existing `Reach_PE_Capacity` in `site_reach_month` — same formula,
  just over ALL occupied locations/types instead of reachable-only:
  `capacity_PE = created_or_reachable_locs × (occupied_PE / occupied_locs, today)`.
- `backend/build_glidepath_export.py`: both Fullness sheets now read capacity
  from `site_reach_month` (live) instead of `data/site_pe_capacity.csv`
  (static, now unread by any code — left on disk, not deleted, pending a
  decision on whether to keep it as a reference).

### Validation

Full 7-step chain re-run end to end (also rolled `GASTANK_TODAY` 07-15 →
08-15 for the September calendar roll, since the pin must track the current
month). Result, comparing static vs. live capacity on the same build:

| | Static CSV | Live (this fix) |
|---|---|---|
| Sites over 100% at "Now" | 5 | **0** |
| Sites ever over 100% (Now→horizon-end), Reachable | 37 | 24 |
| Sites ever over 100% (Now→horizon-end), Total | n/a (CSV had this too, untested) | 23 |

The remaining ~23-24 sites are a genuinely more trustworthy forward-capacity
signal now — real today, not an artifact of a file nobody updates. Same
caveat as before, just less severe: it's still today's location-count
snapshot, so it doesn't know about racking/capacity being added before the
projection horizon.

### Known limitation

Same one flagged for `RTM-2`/`LTN-2`/`ATL-14` earlier: sites absent from
`historical` (very new launches) get blank capacity, not zero — visible
rather than silently wrong, but it does mean 4 sites currently show no fill %
in the GlidePath export at all until they get their first `historical`
snapshot.

---

## Investigation 7: "only rely on live data" — a full-pipeline audit, and two fixes it unlocked

### The trigger

After Investigation 6 fixed one static-capacity dependency (the GlidePath CSV),
user asked the sharper, more general question: are there other places in the
pipeline still reading something static instead of the live DB? Standing
instruction given verbatim: "Only rely on live data please."

### How we checked

Ran a systematic audit (Workflow tool, 15 files across the whole capacity
pipeline: `build_gastank_v2.py`, `build_momentum_overlay.py`,
`build_glidepath_export.py`, `build_normalized_canonical.py`,
`normalize_over_projected.py`, `gastank_amos_all_sites_overlay.py`,
`site_occupancy.py`, `capacity_outlook.py`, `network_planner.py`,
`gastank_pivot.py`, `slotting.py`, `export_gastank_to_replit.py`,
`planning.py`, `planning_v2.py`, `status.py`) discover-then-verify for any
remaining hardcoded/static/stale dependency. 107 raw candidates surfaced;
most were legitimate (documented physical-unit constants like `PE_FACTOR`,
deliberate design choices). Three were genuinely actionable:

1. `export_gastank_to_replit.py`'s known `_ceiling()` bug (Decision 2 below,
   previously punted) — now fixable because the live capacity source didn't
   exist yet when it was first punted.
2. `network_planner.py`'s `CUFT_PER_PE=60.0` relief-plan sizing approximation,
   plus a duplicate hardcoded `target_pct=85.0` that could drift from
   `status.py`'s `AT_RISK_PCT`.
3. `planning.py`'s use of `Site Plan.xlsx`-derived capacity for not-yet-open
   sites — flagged as a legitimate judgment call (there's no "live" DB row for
   a site that doesn't exist yet), not a bug. **Left alone per explicit user
   instruction ("Yes 1 and 2") — do not touch without further sign-off.**

### Fix #1 — `export_gastank_to_replit.py`'s ceiling bug (un-punts Decision 2)

Root cause was the same `TotalLocations` naming trap documented elsewhere in
this codebase: `TotalLocations` in `site_summary` is the sum of *currently-
occupied* locations, not physical capacity. `_ceiling()` used it as a capacity
denominator, making the ceiling self-referential — it was built from today's
own occupied PE, so `util_pct` read ~100% for "Now" by construction, for
every site, regardless of actual headroom.

Fix: replaced `_ceiling()` and its `PE_FACTOR` dict entirely with a direct
read of `Total_PE_Capacity` from the momentum-normalized workbook's
`site_reach_month` sheet (the same live capacity column Investigation 6
introduced). Also fixed two smaller staleness bugs found in the same pass:
`SRC` was still looking for `..._fully_normalized.xlsx` (a pre-rename
filename that no longer gets produced, so the script would have silently
matched zero files) — updated to `..._momentum_normalized.xlsx`; `MONTHS`
was a hardcoded list — replaced with `gastank_window.month_labels()`.

**Validation**: ran against real data. `util_pct` at "Now" now ranges 0-94%
(mean ~60) with zero sites over 100% — versus the previous behavior where
every site read ~100% at "Now" by construction.

### Fix #2 — `network_planner.py`'s sizing approximation and duplicate threshold

`build_relief_plan()` sizes real expansion/rebalance proposals using
`total_pe = total_cube / CUFT_PER_PE` (a flat 60 cu ft/PE conversion,
self-documented as "~3% accurate") instead of the site's actual observed PE
mix. Separately, `build_relief_plan()`'s `target_pct` default and
`main.py`'s `ReliefRequest` Pydantic model both hardcoded `85.0` independently
of `status.py`'s `AT_RISK_PCT` — a drift risk if the threshold is ever tuned
in one place and not the other (same class of bug the docstring for
`status.py` exists to prevent).

Fix, three files:
- `backend/site_occupancy.py`: new `load_live_pe_capacity()` — reads
  `Total_PE_Capacity` per site from the newest momentum-normalized workbook's
  `site_reach_month` sheet, cached on file mtime.
- `backend/network_planner.py`: `build_glidepath()` now accepts
  `live_pe_capacity` and prefers it per site, falling back to the
  `total_cube / CUFT_PER_PE` approximation only when a site is missing from
  the live source (e.g. a site so new it has no `historical` row yet — same
  4-site gap as Investigation 6). `build_relief_plan()`'s `target_pct` default
  changed from a literal `85.0` to `AT_RISK_PCT` (imported from `status.py`).
- `backend/main.py`: both `/api/planner/*` route handlers now load and pass
  `live_pe_capacity`; `ReliefRequest.target_pct` changed from `float = 85.0`
  to `float | None = None` so an unset request body defers to
  `build_relief_plan()`'s own `AT_RISK_PCT` default instead of carrying a
  second hardcoded copy of the number.

**Validation**: dev-server-based testing was inconclusive at first — a
browser request to `/api/planner/glidepath` and a `curl` both timed out with
no glidepath-specific error in the logs, while a browser tab was
independently loading the full dashboard concurrently. Isolated the new code
with a standalone in-process script (no HTTP/browser) instead: confirmed
`load_live_pe_capacity()` runs in 0.1s (66 sites, cached), `build_glidepath()`
completes instantly with sane per-site `total_pe`/`free_pe` (e.g. MEL-1
Altona VIC: total_pe=2571, free_pe=776), and `build_relief_plan()` correctly
uses `target_pct=85.0` sourced from `AT_RISK_PCT` (summary: 44 at-risk sites,
44 expansions, 87,068 PE proposed). This also explained the earlier dev-server
timeout: `build_site_occupancy()` alone takes ~65s under a full payload
build — unrelated to the new code, which is a rounding error in comparison.

### Known limitation

Both fixes still fall back to an approximation/blank at the same handful of
brand-new sites (`RTM-2`, `LTN-2`, `ATL-14`, `RDG-1`) that have no
`historical` row yet — same limitation as Investigation 6, not new.

---

## Investigation 8: the new_lite ramp target finally gets the grain right — region, then per-FC share

### The trigger

Two separate real-world checks in the same week: a Knowledgebob (Replit) forecast-accuracy trend showed most regions improving 09-01→09-04 but Midwest stuck around −25%, and the user separately asked "RTM-2, LTN-2, ATL-14 site codes are empty" style diagnostic questions about Baerskin's EWR-9 pipeline looking too small. Both led back to the SAME architectural gap: `NEW_LITE_PIPELINE_RAMP`'s target (see Investigation 5) was computed per-UserId with no FC or region grain at all, then applied identically to every site the merchant currently has stock at.

### Bug 1 — cross-region leak (Baerskin/DIV Brand, UserId 421758)

Baerskin has two real, independent JIRA Site Access tickets: SCO-39871 (Midwest Region, 1,500 pallets, filed first) and SCO-41947 (Northeast Region, 2,000 pallets — their actual EWR-9 launch). `pipeline_recent_commitments.sql` grouped by `UserId` alone, summing both tickets to 3,500 and flooring the WHOLE amount onto EWR-9 — even though 1,500 of it was a different-region commitment Baerskin has no inventory against.

**Fix:** `pipeline_recent_commitments.sql` now groups by `(UserId, Region)` — same region-normalization CASE `merchant_pipeline.sql`'s `#ticketdata`/`#sfoppdata` already use, for both the JIRA and SF sides. `build_gastank_v2.py`'s ramp-target block was rewritten around `(uid, region)` keys instead of `uid` alone, for BOTH candidate sources (`pipeline_full` and `recent_commitments`) — `pipeline_full` had the exact same uid-level collapse bug, just never triggered because most new_lite merchants only ever have one region. Verified live against the DB before touching the build: the query now returns Baerskin's two tickets as separate `Northeast: 2000` / `Midwest: 1500` rows. Confirmed in the rebuilt export: EWR-9's `ramp_committed_cuft` dropped from 210,000 (3,500 PE) to 120,000 (2,000 PE); Baerskin has no Midwest site in `cur`, so the Midwest 1,500 has nowhere to apply and is correctly ignored.

### Bug 2 — same-region, multi-FC duplication (Truvani, UserId 421152)

Region-scoping alone wasn't enough. Truvani's JIRA commitment (two tickets, both Midwest Region: 6,000 + 1 pallets = 6,001 PE total) is genuinely a single-region commitment — but Truvani has ACTUAL inventory at **two** Midwest sites: MDW-10 (99 cuft — a trace amount) and MDW-14 (11,567 cuft — their real receiving site). The region-level fix applied the SAME 6,001-PE commitment independently to both FCs (`inv_floor_vol = ramp_cube` per row, `build_gastank_v2.py:1952-3`), projecting Truvani toward ~6,001 PE at MDW-10 **and** ~6,001 PE at MDW-14 — roughly 12,000 PE combined against a real 6,001-PE total. Confirmed directly in the export sheet before fixing: `ramp_committed_cuft = 360,060` at BOTH sites.

Surfaced by the Knowledgebob accuracy tracker in a very visible way: its bias metric divides by *actual*, so MDW-10's near-zero actual (99 cuft) against a phantom 360,060-cuft floor produced a −177.8% FC-level bias and a −74,991% merchant-level bias for Truvani alone — enough to drag Midwest's entire 10-FC blended bias to −25.5% (stripping out just that one FC dropped it to −10.4%). The accuracy-metric distortion was a symptom; the double-counted projection was the actual bug.

**Fix (user chose proportional split over "largest-site-wins"):** within a region, the committed cube is now divided across the merchant's current FCs by each FC's share of their actual cube in that region — `fc_cube = cube × (fc_actual / total_region_actual)`. A single-FC region (the common case, e.g. Baerskin @ EWR-9) still gets 100% of the cube there, unchanged. Truvani: MDW-10 gets 3,071 cuft (51 PE, ≈0.85% share), MDW-14 gets 356,989 cuft (5,950 PE, ≈99.15% share) — **51 + 5,950 = 6,001 PE**, matching the real commitment exactly instead of duplicating it.

### Known limitation

The materialized/expired check (graduate at `RAMP_MATERIALIZED_PCT`, flag at `RAMP_LOOKBACK_DAYS`) still runs at the REGION level (actual summed across all the region's FCs vs the full committed cube), not per-FC — intentional, since it's the merchant's overall progress against the commitment that matters for that decision, and splitting the graduation check by FC would double-penalize a merchant who's genuinely landed most of their inventory at one site.

Separately, and not fixed here: Truvani's own numbers are a real "is this ever landing?" flag on their own terms — 6,001 PE committed (JIRA, tickets dated 2026-06-12/06-23), SF opportunity closed 2026-07-27, and as of this build only ~194 PE actually received (≈3% materialized) more than two months after the ticket's stated arrival date. The ramp won't flag `ramp_expired_unmaterialized` until `RAMP_LOOKBACK_DAYS` (120, measured from the JIRA ticket's arrival date) elapses — worth a manual follow-up with the account team rather than waiting out the clock, but that's an ops decision, not a code change.

### Bug 3 — the ramp's own correct number gets throttled by an unrelated cap (Truvani, again)

Fixing the ramp attribution (bug 2) exposed a third, separate problem: once MDW-14 correctly carried Truvani's ~5,950-PE share, `normalize_over_projected.py`'s generic 12% MoM over-projection cap (`RATIO_THRESH=2.5×`, `MIN_PE=50`) picked it up as "flagged" — MDW-14's Now (254 PE) qualifies for the ≥50 floor, and peak/now (6,013/254 ≈ 24×) clears the 2.5× trigger — and throttled it down to 12%/month growth, capping the eventual peak to just 630 PE by Feb 2027 (confirmed in `over_projected_audit_2026-09-07.xlsx`: `Peak_Before=6013, Peak_After=630`). MDW-10 never tripped this same cap in either build, purely because its own Now (~2 PE) sits below the 50-PE qualifying floor — which is why the ORIGINAL double-counting bug's erroneous 6,001-PE number leaked through completely unclipped at MDW-10 before bug 2 was fixed, while MDW-14's legitimate share was being suppressed the whole time, both before and after.

**User's explicit direction:** an SF/JIRA-verified commitment should stay visible at its full committed size for the ramp's own `RAMP_LOOKBACK_DAYS` (120-day) window — it's a sourced, real number, not an inferred organic trend, so it shouldn't be treated like unverified over-projection. Once the ramp itself gives up (`ramp_expired_unmaterialized`, past the 120-day deadline), the row should fall back to an ordinary organic/forecast projection under the SAME generic cap as any established client.

**Fix:** `normalize_over_projected.py` now excludes any (UserId, SiteName) pair where the `export` sheet shows `pipeline_ramped=True AND ramp_expired_unmaterialized=False` from the flagged/capped set — mirroring the existing `plan_covered_pairs` (MerchForecast) exclusion pattern that already existed for exactly this reason ("the pin overwrites their rows after this cap anyway"). No new mechanism needed for the fallback: once `RAMP_LOOKBACK_DAYS` passes without materializing, `build_gastank_v2.py`'s ramp block already stops applying the floor for that region (existing behavior from Investigation 5), so the row naturally reverts to an organic/forecast-based projection — which is then correctly subject to this same generic cap, with no special-casing required.

**Same fix needed a second time, one file over — caught during a full validation re-run (2026-09-08).** `build_normalized_canonical.py` (step 3, feeds `gastank_v3_normalized.xlsx`, the **live dashboard's** source — `site_occupancy.py`, `planning_v2.py`, `gastank_pivot.py`, `capacity_outlook.py`, `network_planner.py`) turns out to **independently re-implement the same 12% MoM cap** rather than sharing code with `normalize_over_projected.py`. It did not have the ramp exemption, so Truvani would still have shown throttled to ~1,000 PE on the live dashboard even after the GlidePath-export branch was fixed. Same fix applied there (same `pipeline_ramped`/`ramp_expired_unmaterialized` exclusion, sourced from the same `export` sheet already loaded in that script) — validated: 14 pairs excluded in both scripts on the same rebuild, Truvani confirmed at ~6,020 PE in `gastank_v3_normalized.xlsx` directly. Worth remembering: this cap logic lives in **two independent places**, and a future change to one needs the same change made in the other.

### Validation

Full 7-step chain re-run end to end after each fix (Baerskin fix validated 2026-09-04, Truvani attribution fix validated 2026-09-07, ramp-exemption fix validated 2026-09-08). Confirmed via the `export` sheet: Baerskin EWR-9 = 120,000 cuft (2,000 PE); Truvani MDW-10 + MDW-14 = 360,060 cuft (6,001 PE) total, correctly split. Confirmed via `over_projected_audit_2026-09-08.xlsx`: Truvani no longer appears in the flagged/capped list at all. Confirmed directly in the **final GlidePath deliverable** (`Gastank GlidePath 09.08.2026 Floored Reach V3 build.xlsx`, `Occ` sheet): MDW-14/Truvani holds at 6,012.6 PE Sep–Dec 2026 (their real commitment, not throttled to 319–630 PE), MDW-10 holds at 57.5 PE (its correct small share) — checked in the actual file the user consumes for projections/pipeline, not just an intermediate sheet.

---

## Investigation 9: the cached `universe` sheet nobody refreshed, and a PE factor that was wrong in 15 places

### Trigger

Cross-validating the gastank's occupied-PE total against the user's Power BI
`PALLET_EQUIVALENCE_STORED` measure. Three numbers for "now" that should have
agreed: 224K (Power BI), 254K (cube ÷ 60), 263K (type-weighted). The
type-weighted figure was confirmed correct, which turned the question into
"why doesn't Power BI match" — and reproducing 263,393 from raw fact tables
surfaced two unrelated defects plus a third that was already known but
mis-diagnosed.

### Bug 1 — `universe` was never refreshed by anything in the operational path

Reproducing the number from raw fact tables gave **264,514 PE**; the gastank
reported **263,393**. The 1,121 PE gap was exactly three sites — RTM-2 Rilland
(694 PE), LTN-2 Kettering 2 (291), ATL-14 Conyers (135) — plus ~1 PE of
trace inventory at two closed sites.

First hypothesis was wrong and worth recording: `universe.sql`'s `active_fc`
CTE requires `fc.IsActive = 1`, so a not-yet-activated site would enter only
via the scorecard/building-info UNION with a NULL `SiteName`, and
`attach_merchant_attrs` joins on `SiteName`. The user disproved it in one
screenshot — all three sites had `IsActive=1`, a valid `FulfillmentCenterId`
(316/325/317), and a populated `SiteName` in the **live** query.

The real cause: `build_gastank_v2.load_excel_state()` reads `universe` from
**`data/fallback.xlsx`**, and *nothing in the operational path ever wrote that
sheet*. `/api/refresh` pulls universe live but never persists it;
`_refresh_gastank_inputs` refreshed `user_breakdown`, `merchant_dim`,
`inbound_wro`, `merchant_pipeline`, `unit_forecast_merchant` — not `universe`.
The only writer was `build_fallback.py`, which CLAUDE.md explicitly calls a
dead bootstrap not to be used for refreshes.

A purpose-built `backend/refresh_universe_sheet.py` already existed, and its
own docstring documents this exact failure for the *previous* generation of
sites (MDW-13, MDW-14, MKE-2, ONT-17, ONT-18). It was run once by hand and
never wired in — so it re-broke for the next generation. Same bug, second
occurrence.

**Fix:** refactored that script from top-level code into a callable
`refresh_universe()` (empty-pull guard, graceful handling of an Excel/OneDrive
lock) and wired it in as **step 1/6 of `_refresh_gastank_inputs`** — first,
since it's the dimension everything else joins against.

**Validated:** universe went to 72 rows with all three sites resolved, and the
next build recovered more than the current-position gap — previously invisible
ramp commitments surfaced too: LTN-2 uid 428658 at 90,000 cuft (1,500 PE),
RTM-2 uid 423677 at 60,000 cuft (1,000 PE), RTM-2 uid 421936 at 36,000 cuft
(600 PE), ATL-14 uid 426210 at 600 cuft. Final export: ATL-14 261 PE, LTN-2
492 PE, RTM-2 791 PE.

**Still open:** `historical` has the *identical* refresh gap (CLAUDE.md already
documents it as lagging "by weeks"), which is why those same three sites report
real occupancy with a blank fill % — occupancy known, capacity denominator
missing. `upsert_historical_to_excel` exists in `db.py` and just needs the same
wiring, but see Bug 3 for why the obvious fix isn't safe yet.

### Bug 2 — `PEConversionFactor` overrides were wrong, in ~15 copies

`DIM_PackageType.PEConversionFactor` is **locations per PE** (so
`PE = loc_count / factor`), not PE-per-location and not cu-ft-per-location.
`dim_packagetype.sql`'s own header comment claims "cu-ft equivalent per
location, e.g. 60 for a Pallette" — stale and wrong; the stored value for
Pallette is `1.0`. HalfPallet `2.0` and DoublePallet `0.5` prove the reciprocal
reading unambiguously.

Four types store `0` and need hardcoded overrides or their PE silently
vanishes. The capacity team supplied the authoritative values, and three of
the four in use were wrong:

| type | raw | PE/loc was | PE/loc correct |
|---|---|---|---|
| BulkPallet | 0.25 | 4.0 | 4.0 (unchanged) |
| TallPallet | 0.8 | 2.0 | **1.25** |
| DrawerBinS | 10.5 | 1/36 | **1/10.5** (shelf-class, not bin-class) |
| DrawerBinL | 10.5 | 1/36 | **1/10.5** |

Network effect is small (−57 PE, −0.02%) but **site-level effect is material**:
MDW-14 Bolingbrook 5 **−13.5%** (9,080 → 8,216 PE), MKE-2 Kenosha **+9.7%**,
FTW-1 +3.4%, ARR-1 +2.5%.

The dict was copy-pasted into ~15 backend files, all carrying the wrong values
— the same duplication that made the 12% MoM cap need the identical fix twice
(Investigation 8).

**Fix:** new **`backend/pe_factors.py`** as single source of truth (the
`status.py` convention), with the units trap and the override provenance
documented inline. Nine live-chain consumers repointed to import from it:
`add_pe_to_amos_overlay`, `build_floor_audit`, `build_glidepath_export`,
`build_growth_split_dashboard`, `build_normalized_canonical` (re-exports, since
`build_momentum_overlay` imports `PE_FACTOR` from it), `merchant_forecast`,
`network_planner`, `normalize_over_projected`, `score_forecast_accuracy`.

Seven retired/on-demand scripts still hold stale local copies and will
disagree if anyone runs them: `add_pe_to_merchant_mom`,
`build_capacity_dashboard`, `build_ne_scenarios_pdf`, `fix_pipeline_only_pe`,
`ne_scenarios_pe`, `ne_scenarios_pe_normalized`, `normalize_amos_pe`.

Separately unresolved: the **cu-ft** dicts are a different quantity and now
demonstrably disagree with these factors and with each other —
`build_gastank_v2.CUBE_PER_LOC_BY_TYPE` says TallPallet 60 / BulkPallet 60,
`data_quality.TYPE_CUFT_CAP` says 80 / 120, while the PE factors imply 75 / 240.

### Bug 3 — attempted Excel → live-query migration, reverted by its own A/B

Per a directive to "get away from the UI and rely on live queries", the five
Excel-sourced datasets (`universe`, `merchant_dim`, `merchant_pipeline`,
`inbound_wro`, `historical`) were switched to `_load_or_query` (live SQL + 12h
pickle cache). An A/B against the Excel path before trusting it found three
material mismatches, and the change was **reverted the same day**:

| dataset | live | excel | issue |
|---|---|---|---|
| `historical` | 0 | 41,288 | query fails — ODBC 241 date/time conversion. Root cause unknown; no `__FROM_DATE__` placeholder involved |
| `universe` | 110 | 72 | a hand-rolled Hub/LTS filter was used instead of `transform.clean_universe`, which also drops null/blank SiteName and de-dupes on SiteName |
| `merchant_dim` | 3,719 | 4,429 | Excel is an accumulating key-merge; live-only loses ~710 merchants' name/tenure/category |
| `merchant_pipeline` | 9,605 | 8,286 | +1,319 post-dedup, unexplained (may be live SF/JIRA churn) |

`load_excel_state` carries a `MIGRATION PARKED` comment listing each blocker.
**Lesson: A/B a data-foundation swap against the path it replaces before
trusting it** — all three defects were invisible in code review and obvious in
a row-count comparison.

**Kept from the attempt:** a **stale-cache fallback** in `_load_or_query` — if
Synapse exhausts its retry budget, the build now degrades onto the last good
pickle with a loud warning instead of dying. Benefits the six queries already
going live, and the staleness is *logged*, deliberately unlike the silent
`fallback.xlsx` staleness that hid Bug 1 for weeks.

### Chain shortened (same day)

The refresh ran the engine **twice** — once clean for the dashboard (step 2)
and once with the AMOS outbound override (step 4a) — while steps 4b→7 read
only the overridden build. Since `build_projections` treats each
(site, merchant) row independently, the AMOS override's effect is confined to
its 5 rows plus containing rollups. With the dashboard no longer in use, the
clean canonical and `build_normalized_canonical` are pure overhead for an
export-only workflow: **7 steps → 6, two engine runs → one, ~40 min → ~25.**
Consequence to accept deliberately: `gastank_v3.xlsx` and
`gastank_v3_normalized.xlsx` stop updating, so the dashboard and
`/api/capacity-outlook` serve stale data silently rather than erroring.

### Bonus — RDG-1 "falling off" the GlidePath was correct

HRBeauty LLC (uid 417299) carried the same 30,000 cuft commitment on three
sites (RDG-1, FTW-1, ONT-1) from a stale SF assignment.
`resolve_pipeline_sites()` found they'd begun receiving at ABE-1 Bethlehem
(2 cuft — trace, but enough to identify the real site) and re-routed all three
into a single 500-PE ramp target there — consolidated, not tripled. RDG-1 then
had no inventory and no pipeline, so it correctly dropped out. Same metro, so
the re-route is geographically sane (contrast the SBLY cross-region false
positive in Investigation 3).

---

## Decisions — resolved 2026-08-19

### Decision 1: promote V3, or shelve it? → PROMOTED

The seasonal-floor fix was merged directly into `build_gastank_v2.py` (module
name kept — ~5 files import it, renaming would cascade for no benefit). The
5-file v3 fork (`build_gastank_v3.py` + 4 downstream) was deleted. Going
forward there is one engine, and **every artifact it writes is named "v3"**
(`gastank_v3.xlsx`, `gastank_v3_normalized.xlsx`, the dated overlay/
fully_normalized/momentum_normalized files, `gv3_snap.xlsx`) — this was a
deliberate branding choice (the output name should reflect that it now
contains the fix), not a second engine. All chain scripts and live-app
consumers (`site_occupancy.py`, `planning_v2.py`, `gastank_pivot.py`,
`main.py`, `capacity_outlook.py`) were repointed at the new names — see
`project_gastank_refresh_chain.md` in memory for the full consumer list.
`.gastank_v2_cache/` was deliberately left unrenamed (shared raw-data cache,
not a versioned deliverable).

### Decision 2: fix `export_gastank_to_replit.py`'s ceiling bug? → PUNTED, then FIXED 2026-09-02

Originally punted 2026-08-19 ("Accuracy scorer and this export... all these
can be punted") alongside `score_forecast_accuracy.py` — at the time there
was no live capacity source to fix the ceiling with anyway. Investigation 6
(2026-09-01) created one; Investigation 7's audit revisited this script and
fixed it. `score_forecast_accuracy.py` remains punted, on demand only —
this decision applies only to the export script now.

### Decision 3: wire the GlidePath export into the standard refresh chain? → DONE

`build_glidepath_export.py` is now step 7 of the standard "Gastank Full
refresh" chain (was manual-only). Simplified to drop the `--engine` flag
entirely (there's only one engine now) and always write the
`... Floored Reach V3 build.xlsx` filename, matching what the user asked for
on every run.

### Decision 4: script consolidation → PARTIALLY DONE

The v3 fork (5 files) is gone (Decision 1). `detect_merchant_relocation.py`
was folded into `build_gastank_v2.py` as `detect_relocations()`, dispatched
via `--detect-relocations` (plus `--reloc-weeks`/`--reloc-min-pe`/
`--reloc-net-balance-max`/`--reloc-out`) — one less standalone file, same
behavior, validated against the same 8-relocation / SBLY-excluded result as
before folding. The build's export sheet now also carries `known_relocation`/
`relocation_note` columns, auto-tagged from the newest relocation-candidates
file if one exists — informational only, the engine still does not reroute
cube for a detected relocation (that would be a bigger, riskier change and
was explicitly out of scope for this pass).

`score_forecast_accuracy.py` and `export_gastank_to_replit.py` remain
standalone, on-demand scripts per Decision 2 (punted, not consolidated).

---

## Where to look for the underlying code

| Question | File |
|---|---|
| How does the seasonal floor work? | `backend/build_gastank_v2.py` (search `SEASONAL_FLOOR_MIN_RATIO`) — promoted from the v3 fork 2026-08-19, module name kept |
| How is accuracy scored, and against what actuals? | `backend/score_forecast_accuracy.py` (retired from standard chain, on demand only) |
| How is a relocation classified? | `backend/build_gastank_v2.py` (search `detect_relocations` / `net_balance_ratio`) — folded in 2026-08-19, run via `--detect-relocations` |
| How is the GlidePath file built, and what's the capacity source? | `backend/build_glidepath_export.py` — capacity is LIVE since 2026-09-01 (search `Total_PE_Capacity`/`Reach_PE_Capacity`), sourced from `build_momentum_overlay.py`'s `site_reach_month` sheet. `data/site_pe_capacity.csv` is retired (unread by any code, left on disk) — see Investigation 6 |
| Where does the month window come from? | `backend/gastank_window.py` |
| How does the new_lite pipeline ramp decide who to floor? | `backend/build_gastank_v2.py` (search `NEW_LITE_PIPELINE_RAMP`, `RAMP_MATERIALIZED_PCT`), `backend/queries/pipeline_recent_commitments.sql` — overhauled 2026-08-31, see Investigation 5 |
| Where does live capacity (Total_PE_Capacity / Reach_PE_Capacity) come from? | `backend/build_gastank_v2.py` (search `load_reach_capacity`), `backend/build_momentum_overlay.py` (search `_ratio_total`) — both trace to `historical.sql`'s `Total_reachable_locs`/`CreatedLocations`, see Investigation 6 |
| How does `export_gastank_to_replit.py` compute its ceiling now? | Reads `Total_PE_Capacity` from `site_reach_month` directly — no more `_ceiling()`/`PE_FACTOR`, see Investigation 7 |
| Where does the Network Planner's relief-plan sizing get live PE capacity? | `backend/site_occupancy.py` (search `load_live_pe_capacity`), consumed by `backend/network_planner.py`'s `build_glidepath()` — see Investigation 7 |
| How does the new_lite ramp split a commitment across region/FC? | `backend/build_gastank_v2.py` (search `pf_by_region`, `rc_by_region`, `combined_by_region`, `actual_by_region_fc`) — region grain fixed 2026-09-04 (Baerskin), per-FC proportional split fixed 2026-09-07 (Truvani), see Investigation 8 |
| Why doesn't the generic 12% cap throttle an active ramped commitment? | TWO independent implementations, both fixed 2026-09-08: `backend/normalize_over_projected.py` (GlidePath-export branch) and `backend/build_normalized_canonical.py` (live-dashboard branch) — both search `ramp_active`/`_ramp_active_pairs`; same pattern as the pre-existing `plan_covered_pairs` (MerchForecast) exclusion. See Investigation 8 |
| Where do PE-per-location factors come from? | `backend/pe_factors.py` — SINGLE SOURCE OF TRUTH. Raw `DIM_PackageType.PEConversionFactor` is locations-per-PE (reciprocal); four types store 0 and are overridden there. Do not redeclare the dict; see Investigation 9 |
| Why would a site with real inventory be missing from the gastank? | Stale `universe` sheet in `fallback.xlsx`. Fixed by `backend/refresh_universe_sheet.refresh_universe()`, now step 1/6 of `_refresh_gastank_inputs`. `historical` still has the same gap (blank fill % on new sites) — see Investigation 9 |
| Why is the gastank still reading fallback.xlsx instead of live queries? | Migration attempted 2026-09-14 and reverted — see the `MIGRATION PARKED` comment in `build_gastank_v2.load_excel_state()` and Investigation 9 Bug 3 |
