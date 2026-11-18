# ML model for GlidePath projections — project brief

**Written 2026-11-18.** Everything in the "measured" sections was run against live data
on that date and the commands are given so you can re-run them. Anything I did not verify
is marked **[VERIFY]**.

The goal of this document is to let someone start cold, in a new repo, without reading the
Capacity codebase first — while not repeating the mistakes it already paid for.

---

## 0. The bar to clear

A projection engine already exists. On the first honest out-of-sample test it **lost to
"assume nothing changes"**:

| Model | Projected | Actual | Bias | Median site abs error | Sites within 5% |
|---|---|---|---|---|---|
| **v3 engine** (current) | 318,498 PE | 279,266 PE | **+14.05%** | **16.3%** | 13 / 72 |
| **persistence baseline** | 264,882 PE | 279,266 PE | −5.15% | **6.8%** | 30 / 70 |

Scoring October 2026 from a drop built **2026-09-28**, against month-end actuals.
The engine beat persistence at only **23 of 70 sites**.

```bash
python -m backend.run_accuracy_scoring --list        # what is scoreable
python -m backend.run_accuracy_scoring               # score + append history
```

**So the target is not "be sophisticated". It is: beat 6.8% median site error at a one-month
horizon, out of sample, and keep beating it at 3 and 6 months.** If a model cannot beat
persistence it has no claim on anyone's attention, however many features it has.

One caveat to hold onto: this is **one month, one drop**. Do not over-fit a research agenda
to a single observation. Re-score every completed month you can before concluding the shape
of the problem — `accuracy_history.csv` accumulates for exactly this reason.

---

## 1. What is being predicted

**Unit of prediction:** PE (pallet equivalents) held by a **merchant at a fulfillment
centre at the end of a calendar month**, for 1–8 months ahead.

- `1 PE = 60 cu ft` by convention, but **PE is derived from occupied location counts ×
  a per-type factor, not from cube** — see §8.5. Do not reinvent this conversion.
- Grain: `(UserId, SiteName, Month)`. Roughly **6,500 merchant-sites** and ~73 active FCs.
- The business consumes it as **site fullness %** = projected PE ÷ site PE capacity.
  Site-level accuracy is what matters; merchant-level is the means, not the end.

**Why month-end:** the published figure for month M is the position *after* M's inbound and
outbound. Scoring it against a mid-month actual structurally over-reports over-projection —
July built +11.6% between day 19 and day 28. The existing scorer is explicit about the
snapshot date for this reason; preserve that discipline.

**Two framings, and they are not equivalent:**

1. Predict the **level** (PE at month end).
2. Predict the **change** from today's observed position.

Persistence is the trivial solution to (2) with Δ=0, and it scores 6.8%. That is a strong
hint that **(2) is the better framing** — the model should predict a delta against a known
anchor, not re-derive the level from scratch. The current engine effectively does (1) and
accumulates error.

---

## 2. Where the current engine actually fails

Measured on the same October scoring run:

- **55 of 72 sites over-projected**, 17 under.
- Gross over **+52,154 PE**, gross under **−12,925 PE**, net **+39,229 PE**.
- So the error is **not noise around zero — it is a systematic upward bias.**

Attribution by merchant bucket (net miss, PE):

| Bucket | n merchants scored | Net miss | Gross over |
|---|---|---|---|
| `new_lite` (thin history) | 93 | **+16,531** | 20,156 |
| `established` (≥6mo) | 169 | +9,811 | 19,816 |
| `pipeline_only` (signed, no stock) | 21 | **+9,121** | 9,214 |
| `deadwood` (no outbound 90d) | 6 | −4,608 | 800 |

Read that carefully: **`pipeline_only` is 21 merchants carrying +9,121 PE of over-projection**
— the worst miss per merchant by a wide margin. Those are rows sized from a signed
commitment with no inventory to check against. `new_lite` is the same failure one step later.

**The single worst site is a data problem, not a model problem:** ONT-11 projected 4,597 PE
against 152 actual (+2,920%). That is the AMOS dims corruption (§8.1). A model trained on
uncleaned labels will learn to reproduce it.

---

## 3. Data inventory

All paths relative to the Capacity repo root. Sizes/dates are as at 2026-11-18.

### 3.1 Labels (ground truth)

| Source | Grain | Depth | Notes |
|---|---|---|---|
| `data/cache/user_breakdown.pkl` | date × site × UserId × TypeId occupied **location counts** | **2026-08-20 → 2026-11-17, 88 daily snapshots, 1.27M rows** | **This is the label source.** Convert locations→PE with `backend/pe_factors.py`. It **accumulates** (key-merged sidecar), unlike the 14-day SQL window that feeds it |

**This 88-day depth is the binding constraint on the whole project.** You can construct
month-end labels for **September and October 2026** and little else. Everything below about
training-set size follows from this.

**First action for anyone starting this project: begin archiving `user_breakdown.pkl`
snapshots immediately,** because label depth only grows with wall-clock time and nothing
else you do can accelerate it.

Do **not** use the `historical` sheet in `fallback.xlsx` as labels — it is refreshed by a
different path (`/api/refresh`, not the gastank input refresh) and routinely lags by weeks.
This is documented and has bitten before.

### 3.2 Features — what exists today

| Source | Grain | Depth | Use |
|---|---|---|---|
| `data/.gastank_v2_cache/merchant_fc_week.pkl` | UserId × FC × **week** × IsPackagingMat: inbound units/cube, outbound units split B2B/B2C/Kitting, on-hand | **21 weeks cached (2026-06-28 → 2026-11-15), 157,697 rows.** Source query covers 12 months — a fresh pull gives ~52 weeks **[VERIFY]** | The richest behavioural signal. Weekly grain enables cadence features the current engine lacks entirely |
| `data/fallback.xlsx` → `merchant_pipeline` | merchant × region, SF+JIRA | ~8,700 rows | Signed commitments, probability, stage, capability flags. **Excludes merchants holding live inventory by design** |
| `data/.gastank_v2_cache/pipeline_recent_commitments.pkl` | UserId × Region | 9,245 rows | Same commitments **without** the live-inventory exclusion. Use this one for features; see §8.3 |
| WRO book via `backend/wro_book.py` | open WRO × SKU | current snapshot | Booked inbound with real ETAs, load type, appointment flag. See §8.2 — **the cube basis is unsound per-line** |
| `data/fallback.xlsx` → `merchant_dim` | UserId | 4,382 | `Merchant_Tenure`, `PlanningCategory`, `Parent_Account`, `Fin_segment`, hazmat/GMP flags |
| `data/fallback.xlsx` → `universe` | site | 73 | FC attributes: sq ft, dock doors, capability flags, live date |
| `data/.gastank_v2_cache/hist_inbound.pkl` / `hist_outbound.pkl` | UserId × FC × month | 12 months | Prior-year-same-month seasonality inputs |
| `sco.FACT_OpenDockNova` (Synapse) | dock appointment | rolling | **Currently unused by any projection.** Appears only in `backend/queries/inbound_wro_pbi.sql` (an abandoned rebuild) and as a reporting sheet `dock_load` in `build_momentum_overlay.py` |

### 3.3 Historical projections (for comparison, not training)

21 drops on disk: `data/gastank_v3_<date>_momentum_normalized.xlsx`, spanning 2026-09-08 →
2026-11-16. Use these to compare any new model against the incumbent **on the same month
from the same information date**. They are not training data.

---

## 4. Building the training set — read this before writing code

This is where the project will succeed or fail. The modelling is routine; the label
construction is not.

### 4.1 The out-of-sample rule (non-negotiable)

> A prediction for month **M** may only use information available **strictly before M
> began.**

The existing scorer enforces this by choosing the newest drop *predating* the target month.
A drop built 2026-10-20 has already observed two-thirds of October in its anchor; scoring
its October figure measures bookkeeping, not forecasting.

For a learned model the same rule applies per training row: every feature must be computed
as-of a cutoff date, and the label must be strictly after it. **Any feature computed from
the full history will leak and your validation will be worthless.**

Specific leaks to guard against in this data:
- `merchant_fc_week` on-hand for weeks inside the target month.
- Commitment rows whose `committed_arrival_date` is inside the target month but which were
  *entered* later — SF/JIRA records are edited in place and **we do not have a change log**.
  This is a genuine, unsolved leakage risk. **[VERIFY]** whether SF history tables exist.
- WRO book: it is a *current* snapshot with no as-of reconstruction. You cannot currently
  rebuild "what WROs were open on 2026-09-28". **Start snapshotting it now** if you want it
  as a feature.

### 4.2 Realistic training-set size

With 88 days of labels and ~6,500 merchant-sites:

- **Month-end labels: 2 usable months** (Sep, Oct 2026) ≈ **13,000 rows**, one horizon.
- **Weekly labels** (predict week-end PE) from `merchant_fc_week`: ~21 weeks ≈ **larger, but
  only ~5 months of calendar**, so no year-over-year seasonality is learnable at all.

**Conclusion: you cannot train a seasonal model today.** Anyone promising one is promising
to overfit. Two honest options:

1. **Short-horizon first (1–4 weeks), weekly grain.** The data supports it now, it is where
   the dock/cadence signals actually carry, and it is independently useful.
2. **Start the clock.** Archive snapshots monthly, revisit the 8-month horizon in 2027 with
   12+ months of labels.

I would do both: ship (1), and set up the archival that makes (2) possible, on day one.

---

## 5. Feature inventory

Grouped the way the slide that prompted this did, with an honest status for each.

### Have, used by the current engine
- **Trend:** 6-month OLS slope on monthly on-hand (`np.polyfit(..., 1)`); 13/26-week trends.
- **Seasonality:** per-(FC, calendar month) index = prior-year-same-month ÷ 12-month average,
  blended 0.70 / 0.30 with a trailing-3-month recency index.
- **Commitments:** signed SF/JIRA PE, probability-weighted (ticket rows exempt — see §8.3).
- **Booked inbound:** open WROs with ETAs, past-due flagging.
- **Context:** tenure, planning category, parent account, SKU count, FC, region.

### Have the data, not currently used — highest value, lowest cost
- **Cadence / rhythm.** `merchant_fc_week` is weekly: weeks since last inbound, mean and
  variance of inter-arrival gaps, shipping regularity, run-length of zero weeks. The current
  engine has **none of this** — its only cadence feature is a binary "zero outbound in 90
  days → deadwood". Cheap, no new SQL.
- **Dock appointments.** `FACT_OpenDockNova` exists and is queried nowhere in the projection
  path. Appointments are *scheduled intent* and the strongest near-term inbound signal
  available. Highest-value addition for a 1–4 week model.
- **Outbound mix.** B2B / B2C / Kitting are already split in `merchant_fc_week` and are
  collapsed before the engine sees them. B2B drawdown behaves nothing like B2C.
- **Capacity pressure.** Site fullness and remaining reachable space are computed for the
  output but never fed back as a *constraint* — a merchant cannot grow into a full building.

### Would need building
- **Named calendar events.** Only worth it at weekly-or-finer grain; monthly seasonality
  already absorbs most of BF/CM. Rank this **last** despite being 84 of the 138 features on
  the slide that prompted this brief. Feature count is not sophistication.
- **Merchant lifecycle stage** beyond the current four hard-coded buckets.

---

## 6. Evaluation protocol

Copy this; do not invent your own.

1. **Primary metric: median absolute site-level % error.** Site is the decision unit.
   Mean is dominated by ONT-11-style data breaks.
2. **Report bias separately from error.** The engine's problem is bias (+14%), not scatter —
   those need different fixes, and a single RMSE hides it.
3. **Always report a baseline.** `persistence` minimum; add `drift` once ≥60 days of
   pre-period actuals exist (it is skipped automatically today for exactly this reason).
   *A bias figure with nothing to beat is uninterpretable.*
4. **Split by time, never randomly.** Random splits leak across the panel.
5. **Score at 1, 3 and 6 months separately.** A model good at 1 month and useless at 6 is
   still valuable — but say which.
6. **Suppression thresholds** already used, for comparability: merchant min miss 50 PE,
   merchant min side 100 PE, site min side 100 PE.
7. **Report coverage**, i.e. how many merchant-sites the model declines to predict. A model
   that abstains on the hard 20% is not comparable to one that does not.

Reuse `backend/score_forecast_accuracy.py` rather than reimplementing — it already handles
snapshot-date awareness, mid-month adjustment, multi-engine comparison and the suppression
rules, and its output is the shared format in `data/accuracy_history.csv`.

---

## 7. Data hazards — each of these has already cost real money

### 7.1 Item dimensions are corrupt for some merchants
`FACT_Item` carries case-vs-each dimension errors. AMOS SWEETS at ONT-11 read ~4.8× its
real cube; a 90-SKU correction recovered ~3,034 PE and ~41 more SKUs (~24,649 PE) were found
and never applied. **Any cube-derived feature inherits this.** Prefer PE derived from
**occupied location counts** over anything derived from `VolumeStored` or `L×W×H`.
`backend/data_quality.py` has a `dims_suspect` flag — propagate it and consider excluding
flagged rows from training labels.

**House rule, learned the hard way: prove and fix the specific bad record. Do not add a
statistical guard or clamp.** Clamps hide the fault and then get load-bearing.

### 7.2 The WRO cube basis is right on average and wrong on every line
The Power BI `Est Pallets` measure applies **one cu ft/unit per merchant**, not per SKU —
209 of 238 merchants with 8+ open WROs carry a single identical ratio across every row.
NewlyNamed books 110,068 units of stickers and labels at a blended 0.168 cu ft/unit:
**309 PE against a real ~10 PE, over by ~30×.**

So: usable as a merchant-level aggregate, **unusable as a per-WRO feature.** A per-SKU
rebuild is not a drop-in — summing `units × L×W×H` reintroduces the §7.1 dims overstatement
(+50.7% on the open book). The fix needs per-SKU density with *observed inventory density*
preferred where the SKU is already stocked.

### 7.3 Commitment data is incomplete in ways that bias the sample
- **4,230 of 9,245 commitment rows have a NULL region** (46%) and cannot be routed to a
  site. They are invisible to any site-level join — a large, non-random missingness.
- **~10% have no date at all** and are dropped by anything date-aware.
- Where **SF and JIRA disagree** about the signed figure they can differ by 50× (Wolfworthy:
  SF 25 PE, JIRA 1,200). Carry both; the disagreement is signal, not noise to be averaged.
- A commitment that has **already materialised** is now flagged in the GlidePath export as
  `Commitment Materialised` — **2,240 merchant-sites, 122,161 PE.** Counting those as future
  demand double-counts; this bug was live until 2026-11-18.

### 7.4 Only 8.5% of the current forward view is observed
Measured on the 2026-11-16 build, forward merchant-months by inbound source:

| Source | Share | |
|---|---|---|
| `organic` (seasonal × historical) | 68.3% | inferred |
| `deadwood` (locked flat) | 23.2% | inferred |
| `pipeline` (signed) | 4.7% | **observed** |
| `wro` (booked) | 3.8% | **observed** |

**91.5% of the forward view is model opinion.** This is the headline opportunity: most of
the curve rests on seasonality × trend, and that is what persistence is beating.

### 7.5 PE factors are per-site, not global
`DIM_PackageType.PEConversionFactor` is **locations-per-PE (a reciprocal)**, four types
store 0 and carry overrides, and **a type name is not the same physical thing at every FC** —
ABE-5's "BulkPallet" is double-pallet (2 PE), not the network's 4, and ABE-5 holds 4,704 of
them, so the flat factor exactly doubles that site.

**Never index the factor table directly when you have a site.** Use
`backend.pe_factors.pe_factor_for(site, type)` or the vectorised
`pe_from_loc_counts(df)` / `pe_factor_series(sites, types)`.

---

## 8. Suggested phasing

**Phase 0 — make the problem measurable (days).**
Archive `user_breakdown.pkl` snapshots on a schedule. Snapshot the WRO book and the
commitment book too, with an as-of date, so a point-in-time feature store becomes possible.
Nothing else in this plan works without it. *This is the single highest-value action and it
is pure plumbing.*

**Phase 1 — reproduce the baseline (days).**
Build the loader, construct Sep + Oct month-end labels, and reproduce persistence at 6.8%
median site error. If you cannot reproduce the baseline, the harness is wrong.

**Phase 2 — short-horizon weekly model (weeks).**
Target: week-end PE, 1–4 weeks, delta framing. Features: cadence from `merchant_fc_week`,
dock appointments, open WROs, outbound mix, site pressure. Gradient-boosted trees
(LightGBM/XGBoost) — tabular panel data with mixed types, strong non-linear interactions,
and small data. Do not start with a neural net.

**Phase 3 — attack the biased buckets (weeks).**
`pipeline_only` and `new_lite` carry +25,652 PE of the +39,229 net over-projection on 114
merchants. A model that predicts *what fraction of a signed commitment actually lands, and
when* would be narrowly scoped, highly valuable, and trainable on commitment history alone —
which is deeper than the occupancy history. **This may be the best first model in the whole
project.**

**Phase 4 — long-horizon, once labels exist (2027).**
Revisit 6–8 months when 12+ months of labels are archived. Until then the honest answer to
"can ML do our 8-month glidepath?" is **not yet, for lack of labels** — and saying so is
more useful than a model that cannot be validated.

---

## 9. Anti-patterns, paid for already

- **Do not build guards and clamps to hide bad data.** Fix the record.
- **Do not trust a single before/after measurement.** A "7.7× faster" SQL claim in this
  codebase evaporated under alternating A/B — it was server load. Alternate A,B,A,B or say
  the result is unmeasured.
- **Do not swap a formulation because it wins the median.** A proportional allocator beat
  the incumbent on median error (9.3% vs 10.7%) and was **rejected**: being multiplicative it
  had unbounded sensitivity to small starting cube and predicted 2,599,805 locations against
  518,060 actual. **Always check the aggregate as well as the central tendency.**
- **Do not let a name imply a quantity.** `TotalLocations` was *occupied* locations, not
  capacity, and made a utilisation ceiling self-referential at ~100% by construction.
  `Total_Sq_ft` is the whole building, not ShipBob's area.
- **Do not average away a disagreement between two source systems.** Surface it.

---

## 10. Environment

The Capacity venv has **no ML stack at all** — `numpy` 2.4.2 and `pandas` 3.0.1 only.
No `sklearn`, `scipy`, `xgboost`, `lightgbm`, `statsmodels`, or `pyarrow`.

Start a **separate project and venv**. Do not add a training stack to the Capacity repo:
it runs a FastAPI server and a scheduled refresh chain, and the dependency surface should
stay small. Read its data files; do not import its modules — with two exceptions worth
vendoring or importing deliberately:

- `backend/pe_factors.py` — PE conversion, including per-site overrides (§7.5).
- `backend/score_forecast_accuracy.py` — so results are comparable (§6).

```bash
python -m venv .venv && .venv/Scripts/activate
pip install pandas numpy scikit-learn lightgbm pyarrow matplotlib jupyter
```

**Note:** `pyarrow` is not installed in Capacity, so its intermediate frames are pickle, not
parquet. Pickles are Python-version-fragile — convert to parquet on ingest.

---

## 11. Open questions

1. **Is there SF/JIRA change history?** Without it, commitment features leak (§4.1). This is
   the biggest unknown in the plan. **[VERIFY]**
2. **Does `merchant_fc_week` go back 12 months on a fresh pull,** or is the 21-week cache all
   that exists? Changes Phase 2 materially. **[VERIFY]**
3. **Is a dock-appointment history retained anywhere,** or only the live view? Determines
   whether appointments can be a *trained* feature or only a live one. **[VERIFY]**
4. **What accuracy would actually change a decision?** Nobody has stated a threshold. Worth
   asking before optimising — persistence at 6.8% may already be good enough for siting
   calls, in which case the valuable work is §8 Phase 3 (commitment realisation), not a
   better general forecaster.
5. **Should the model predict PE or locations-by-type?** The business wants PE, but PE is a
   derived quantity and the location mix is what is physically constrained.

---

## 12. One-paragraph summary for a sponsor

> The capacity projection engine currently over-projects by 14% and is beaten by "assume
> nothing changes" on two thirds of sites. The error is systematic and concentrated in
> merchants sized from signed commitments rather than observed inventory. We have rich
> weekly behavioural data and several strong unused signals (dock appointments, shipping
> cadence, outbound mix), but **only 88 days of retained ground truth**, which is not enough
> to train a seasonal 8-month model. The plan is therefore: start archiving labels
> immediately; build a short-horizon weekly model where the data already supports one; and
> separately model how much of a signed commitment actually lands and when, which is both
> the largest single source of error and the most trainable. Revisit the full 8-month
> horizon once a year of labels exists.
