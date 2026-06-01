# Capacity Dashboard Standard Work <> Ops

> **Status:** Working draft — capturing raw thoughts, will be reorganized for audience.
> **Owner:** Manohar U (mu@shipbob.com)
> **Last updated:** 2026-05-22

---

## Purpose

_To be written — what is the dashboard for, and what does Ops owe back to it._

---

## Audience (TBD)

- [ ] Ops leaders (RDs, site GMs) — decision-readable
- [ ] Ops analysts / planners — procedural SOP
- [ ] Both — layered doc

---

## Raw thoughts (capture zone)

_Dump thoughts here as they come. We will reorganize into the structured sections below once the picture is complete._

### Weekly FC audits (per region)

Two parallel weekly audits per FC, run by the Capacity team:

**A. Current-state audit — with the OSM** _(Operations Site Manager)_
Reviewed for **storage accuracy** (does the system match the floor?):
- **Total Space Available** (per FC)
- **Total Space Occupied** (per FC)
- **Reachable Space Available** — all **ground-level pallet positions that are unoccupied** (per FC)
- **Top 5 Merchants by *Current* Occupied Space** (per FC)

**B. Forward-looking audit — with Revenue / Sales**
Reviewed for **pipeline size & forecast estimation accuracy** (is what we expect to land real?):
- **Top 5 Merchants by *Projected* Occupied Space** (per FC) — pipeline + forecast

Cadence: every week, within a region.

### Capacity Team — roles & to-do's
- **2 hours per site audit**
- **3 site audits per week** per capacity team member
- Share the data set above ahead of each audit

### Path to 100% network audit coverage — the math

| Input | Value |
|---|---|
| Active FCs in network | **70** |
| Audits / week / person | **3** |
| Hours / audit | **2** |
| Capacity team members on audits | **2** |
| **Audits / week (team)** | **6** |
| **Weeks for one full network sweep** | **~12 weeks (1 quarter)** |
| Audit time / week / person | 6 hours (leaves room for other Capacity Planning work) |

This is **one of several Capacity Planning workstreams** — the 2-hr × 3/wk budget is sized so each team member keeps ~75% of the week free for forecasting, slotting, planning reviews, ad-hoc requests, etc.

**Sequencing has two dimensions: Priority (regional runway) and Tier (FC size).** Priority is sorted first, Tier second.

#### Priority — regional reachable-pallet runway

The capacity-weighted **reachable-pallet % occupied** at the region level governs how much runway we have for new merchant onboarding. Tighter regions get audited first each cycle to ensure the floor matches the system before we commit new merchants.

| Band | Threshold | Current regions |
|---|---|---|
| **P1 Critical** | ≥75% | Southeast Region (81.6%) |
| **P2 Watch** | 65–75% | West Coast (68.1%), Northeast (65.5%) |
| **P3 Healthy** | <65% | Australia, Midwest, Canada, Southwest, UK, Europe |

> Thresholds align with the dashboard's existing capacity-status framework (`status.py`: At Risk ≥85, Watch ≥75, On Track ≥60), shifted down because reachable-pallet occupancy runs structurally lower than overall location occupancy.

- **Adhoc override** — for cases where physical reality and system numbers diverge (e.g. **RTM-1 in Europe**: Ops reports the building is 90% full despite the system showing it as P3 Healthy). Capacity team needs a way to manually flag and bump such an FC to the top of the audit queue regardless of calculated priority.

#### Tier — FC size

| Tier | Threshold | Count |
|---|---|---|
| **A (Large)** | 20K+ locations OR 150+ merchants | 20 FCs |
| **B (Mid)** | 5–20K locations OR 50–150 merchants | 36 FCs |
| **C (Small)** | <5K locations AND <50 merchants | 14 FCs |

- **Isolate big whales in a building** — Tier captures FC size but not *what dominates inside*. Same-tier FCs can have very different audit conversations depending on the whale profile. Notable patterns:
  - **Our Place** — big bulky items, takes up the whole cube of the warehouse
  - **Vuori / apparel merchants** — takes up all the reachable locations, no new onboarding possible
  - **Evry Jewels** — location-heavy (small, dense)
  - **Ryze** — cube-heavy (nutrition / pallet-dominant)
  - **Tonies (B2B)** — mechanical / processing capacity becomes the constraint, not storage

  **Auto-detected from the data** (tracker `Building_Constraints` sheet + `Constraint_Profile` column on master/cycle sheets):
  - **Cube whale** — top merchant ≥30% of cube at the FC
  - **Locations whale** — top merchant ≥30% of reachable locations at the FC
  - **B2B-Processing** — FC name contains "B2B" (dedicated B2B building)
  - **Currently flagged: 46 of 70 FCs** (24 clean, 18 dual cube+loc, 16 cube only, 10 locations only, 2 all-three / B2B)

  Surfaced on the auditor's row so the OSM conversation focuses on the right kind of constraint (cube vs locations vs throughput) before they walk into the building.

#### Cycle sequence
1. **Priority** (P1 → P2 → P3) — tightest regions first
2. **Tier** (A → B → C) — largest FCs within a band first
3. **Total_Locations desc** — final tiebreaker

### Tracker

The working tracker lives at **[`data/audit_tracker.xlsx`](../data/audit_tracker.xlsx)** and has seven sheets:

1. **README** — purpose, cadence, sequencing logic, how to use
2. **Region_Health** — per-region reachable-pallet saturation + priority band
3. **Building_Constraints** — per-FC auto-detected constraint flags (Cube / Locations / B2B-Processing) with whale name + share
4. **FC_Audit_Master** — one row per FC; system of record. Includes `Constraint_Type` + `Constraint_Profile` columns.
5. **Cycle_Plan** — sequenced 12-week schedule, 6 slots/week, two owners. Includes `Constraint_Profile`.
6. **Top5_Merchants_per_FC** — pre-pulled top-5 merchants by location count for every FC
7. **Glossary** — definitions

> **Adhoc override** is still documented as a **requirement** above; not yet implemented in the tracker. Whale isolation is now data-driven (this iteration).

**Refresh procedure** at the start of each cycle:
1. Re-pull `Total WMS Locations.xlsx`, `Reachable% all WMS locations.xlsx`, and `All Merchant Current Inventory Snapshot.xlsx`
2. Rebuild Region_Health → priority bands may shift as runway changes
3. Re-sequence Cycle_Plan
4. Reset `Status`, `Date_Audited`, `Findings`, `Reconciled?` in FC_Audit_Master

### Forecast — Projected Storage Capacity

Inputs that feed projected storage capacity, who owns each, and where the gaps are today:

#### 1. Current Occupancy %
- **Owners:** Regional Directors + OSMs
- **Standard work:** Keep `Excel Map ↔ WMS locations` 100% reconciled
- **Operational difficulties that break this**:
  - Floor storage (inventory parked on the floor, not in a mapped location)
  - Inbound overage (received cube exceeds what was committed → stowed wherever there's space)
  - …others to capture as they come up

#### 2. Incoming WROs
- **Limitation today:** estimating the incoming load using *avg cube per merchant × existing SKU catalog* is noisy. Cube alone doesn't predict how much *work* the WRO is.
- **Open question — should we convert to a mechanical-capacity metric?** Candidates worth pressure-testing:
  - **Stow tags / hour** — incoming SKU-level stow events (best proxy for inbound labor friction)
  - **Parcels / hour** — outbound-throughput equivalent for downstream impact
  - **Trucks / hr** or **WROs received / day** — dock-level capacity
  - **Cube received per labor hour** — bridges the two views
  - …others to evaluate. The right metric probably depends on which step is the actual bottleneck (receive / putaway / pick-stage).

#### 3. Incoming Sales Pipeline
Two parallel sources, both feed the same forecast — and they should agree but often don't:

- **Salesforce (Upper Mid Market)**
  - **Owners:** Revenue Teams + OIM Team _(OIM = **Operations Implementation Manager**)_
  - **Standard work:** Supply Chain readiness input accuracy at the SF Opportunity level
- **JIRA tickets**
  - **Owner:** Capacity Team
  - **Standard work:** Should have **100% overlap with Salesforce Opportunity** — but sometimes doesn't. Reconciling the two is itself a workstream (parallel to the Planning Sandbox's outbound STUCK/PENDING reconciliation, but on the inbound side).

#### 4. Sourcing Plan
- **Definition:** Our fulfillment network site **launches, exits, and consolidations**.
- **Standard work:** _(to be filled in — what does Capacity Team owe to this, who else owns inputs)_

#### Parked / future work
- **Mechanical-capacity metric** for incoming WROs — prototype "stow tags per merchant per inbound" coefficient against actual WRO receipt times from `Hist_ShipbobLive`. Test whether mechanical metrics predict friction better than cube.

### Sources of truth (Power BI)
Two Power BI dashboards are the canonical data sources backing the audit:
1. **[New Capacity Dashboard](https://app.powerbi.com/groups/2d109391-2721-42a9-8627-a2e9c80acae5/reports/469acdeb-4302-4af6-bb8b-5cf859b6be8f/ReportSection872049e1c447711cb447?experience=power-bi)**
2. **[Current Inventory Snapshot](https://app.powerbi.com/groups/me/reports/5b72a2d4-ca2c-424c-8554-7ddf63b779c6/952608bf9e9e68e94dba?experience=power-bi)** — specific section within this report _(Note: report lives in a personal workspace — confirm sharing/permissions for the wider team)_

> Capacity dashboard numbers should reconcile to these two PBI reports. If they diverge, PBI wins until investigated.

---

## Proposed structure (will fill in as we go)

### 1. What the dashboard is

### 2. What Ops uses it for
- Daily / weekly / monthly cadence
- Decisions it informs (slotting, launches, exits, escalations)

### 3. Standard Work — daily
- What to check
- Where to look
- What "good" looks like

### 4. Standard Work — weekly
- Capacity review cadence
- Plan vs Sandbox vs Site Occupancy — when to use which
- Escalation triggers (At Risk, Watch thresholds)

### 5. Standard Work — monthly (MBR)
- Scorecard review
- Hazmat / OtPP
- Forecast accuracy reconciliation

### 6. Data hygiene Ops owes back
- Pipeline reconciliation (STUCK / PENDING rows)
- Site Plan accuracy (open / close dates, sq ft)
- Notes / annotations

### 7. Roles & responsibilities
- Who runs the cadence
- Who owns each input

### 8. Glossary
- Loc Cube Util %, Product Cube %, Loc Fill Rate %
- At Risk / Watch / On Track / Needs Fill
- Phantom cube, Genuine At Risk vs Phantom-Only At Risk

### 9. Appendix
- Dashboard URL
- Where to file issues
- Contact

---
