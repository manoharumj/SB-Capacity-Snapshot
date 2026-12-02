# Replit: stop double counting commitments that have already landed

**Date:** 2026-11-25
**Applies to:** the "Incoming pipeline" / "Planned incoming PE" block on the Glide path view
**Source file:** `Gastank GlidePath <MM.DD.YYYY> Floored Reach V3 build.xlsx`, sheet **`Occ`**

## The bug, as reported

ONT-1 shows **Tin Can** twice:

| where | what it shows |
|---|---|
| Incoming pipeline | `Tin Can — lands Oct 26 — Planned 2,000 PE` |
| Forecast client row | `Tin Can — New (light) — 285 now → 1,058` |

These are the **same signing**. Tin Can received their stock in October; they hold
293 locations at ONT-1 today. The engine already folded the commitment into their
own forecast row — that is exactly what the 285 → 1,058 jump is. Showing a
separate 2,000 PE arrival on top counts it a second time, and inflates the site.

## The rule

The `Occ` sheet already carries the answer, one row per `(SiteName, UserId)`:

| column | meaning |
|---|---|
| `Commitment Materialised` | **bool** — the commitment was due on or before the build date **and** the merchant holds stock at that site |
| `Committed PE` | the signed amount |
| `Committed Date` | when it was due |
| `Committed Source` | which record it came from (SF opportunity / JIRA ticket) |

**If `Commitment Materialised` is `True` for a `(SiteName, UserId)`, do not render
an incoming-pipeline row for that merchant at that site.** The PE is already in
the projection — it is inside that merchant's own Now→forward trajectory.

**If it is `False`, keep showing it.** That is genuine future demand: either not
yet due, or due but nothing has arrived.

Do not special-case merchants by name or id. The flag is computed per build.

## Scale

On the 2026-11-25 build: **2,250 of 6,687** merchant-site pairs are `True`.
This is not an edge case — it is roughly a third of the rows on the sheet.

## Worked example

Tin Can, UserId `432736`:

| Site | Now PE | Committed PE | Committed Date | Materialised |
|---|---|---|---|---|
| ONT-1 Moreno Valley (CA) | 284.5 | 1,200.0 | 2026-10-05 | **True** |
| RDG-1 Bethlehem 4 (PA) | 146.0 | 800.0 | 2026-09-28 | **True** |

Both suppressed. Their forward PE (1,057.6 and 813.4) already reflects the
commitment.

## Two related things worth checking on your side

1. **The ONT-1 block reads `Apr 2025 – Nov 2026`.** A commitment dated April 2025
   is 19 months old. Whatever it was, it has either landed or died; it is not
   incoming. Consider dropping anything older than ~120 days from the incoming
   list regardless of the flag — that is the same window our own pipeline
   freshness check uses.

2. **The block summed Tin Can's 2,000 PE at ONT-1**, but the commitment is
   1,200 at ONT-1 and 800 at RDG-1 — two different regions. If the incoming list
   is keyed on merchant rather than merchant-site, it is also putting another
   site's commitment on this one.

## What changed on our side at the same time

`merchant_pipeline.sql`'s live-inventory exclusion was reading a live table with
no load marker, so a refresh landing mid-reload emitted merchants who have held
stock for years as fresh pipeline (~39,500 PE on the 2026-11-25 10:00 build).
That is fixed separately, at source. It is **not** a substitute for the rule
above: even with a perfectly clean pipeline sheet, a commitment the engine has
already absorbed must not be drawn a second time as an arrival.
