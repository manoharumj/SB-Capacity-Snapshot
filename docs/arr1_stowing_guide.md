# ARR-1 stowing guide

For agents that count or reason about ARR-1 (FC 169, North Aurora IL). Built 2026-10-27 from the occupancy heatmap work, the FC map `ARR-1 17.xlsx` and the WMS location pull. Structured version: `data/arr1_stowing_rules.json`. Aisle-level numbers: `data/arr1_heatmap_intel.json`. Bay and level detail: `data/arr1_bay_intel.json`.

Every statement is tagged. **[Data]** comes from the WMS and the map and was checked. **[Tracker]** is a rule already in force in `backend/arr1_daily_snapshot.py`. **[Confirm]** is an assumption that ops should confirm before an agent relies on it.

## How to count

1. One location is one ShelfId. A location with several inventory rows (several SKUs or lots) is still one location. _[Data]_
2. Occupied means the location holds stock (LocStatus = Occupied). Empty means no stock. _[Data]_
3. Reachable is the WMS IsReachable flag on the location. Do not infer it from the level letter alone. _[Data]_
4. Aisles 100, 101, 102 and 103 are OTAY return aisles. Their **reachable** locations are excluded from every tracker number; their unreachable locations (pallets above ground level) still count. _[Tracker: EXCLUDE_AISLES, vuori_view]_ (Changed 2026-11-02 and extended to aisle 103 on 2026-11-05; until then aisles 100, 102 and 103 were excluded whole.)
   Aisle 50 (a new ground-level pallet aisle) is mapped to Left / Regular as of 2026-11-05. Aisles 190 and 213 are mapped to their own side, **Temp**, and are NOT part of the left side (their own part `temp`, ceiling 6,330; still in the building roll-up). _[Tracker: data/arr1_aisle_map.json, NODES]_
5. Vuori view drops any location occupied by another merchant, so what is left is what Vuori holds or could use. _[Tracker: vuori_view]_
6. A pick face is one SKU in a reachable location. Each reachable location is one slot, Comingle included. _[Tracker: pick_faces]_
7. A Comingle location is in use only when its stock cube is at or above 80% of the bin or shelf. Below that it is still open. _[Tracker: COMINGLE_CUBE_FULL]_ The tracker has a toggle ("Pick slots") to switch the open-slot count to the stricter rule where a location is open only while it holds no SKU (`pick_empty_any`).
8. The WMS allows 3 SKUs in a Comingle location and 1 SKU in every other location. Extra SKUs are reported as over the rule, never netted off. _[Tracker: COMINGLE_SLOTS, OTHER_SLOTS]_
9. VNA fullness is boxes divided by (VNA locations x 12 boxes), the grid fit of a 24x16x12.5 in case in a VNA opening. _[Tracker: VNA_BOX_PER_BAY]_
10. The ELF zone is left out of the building roll-up and out of pick faces. _[Tracker: tracker]_
11. A location in the WMS but not on the map is real if it holds stock. Count it, and flag the map. _[Data]_
12. Aisles not in arr1_aisle_map.json are not guessed. They appear in the building total but in no side or zone until the map is updated. _[Tracker: enrich]_

## Reading a location name

`P-01-A-<aisle>-<level>-<position>`, for example `P-01-A-100-A-1001`. [Data]
- The aisle is three digits. The level is a letter, A at the ground. The position starts at 1001 and rises along the aisle.
- Odd positions are one side of the aisle and even positions the other. A bay spans 30 position numbers, so one bay on one side holds 15 positions per level.
- Which positions belong to which bay, and which bay type a bay uses, come from the FC map (`FCMap` and `BayConfiguration` sheets).

## Sections at a glance

| Section | Aisles | Bays | Locations | Occupied | Reachable | What it is |
|---|---|---:|---:|---:|---:|---|
| Left VNA | 065 to 081 (17 aisles) | 608 | 7,161 | 88% | 0% | Replenishment racks on the D2C side. Reserve stock held high and deep, not picked from. |
| Left Comingle | 100 to 107 (8 aisles) | 168 | 8,109 | 44% | 81% | D2C pick area where one location may hold several SKUs (the WMS allows 3). |
| Left Regular | 108 to 132 (24 aisles) | 610 | 17,791 | 78% | 92% | D2C pick area, one SKU per location. |
| Left Temp | 190, 213 | 30 | 432 | 62% | 100% | Temporary pallet positions on the D2C side. |
| Right Regular | 200 to 800 (14 aisles) | 540 | 17,690 | 86% | 66% | B2B side: pallets and shelves, one SKU per location. |
| ELF zone | 308 to 312 (5 aisles) | 82 | 4,716 | 58% | 100% | The e.l.f. zone. Kept out of the building roll-up in the tracker. |
| Unplaced aisles | 050, 999 | 8 | 69 | 94% | 97% | Aisles the WMS has locations in that arr1_aisle_map.json does not know yet. |

Occupied and reachable are shares of all WMS locations in the section, including excluded aisles. [Data] The side and zone of each aisle come from `data/arr1_aisle_map.json`. [Tracker]

## How stowing is laid out in each section

### Left VNA

Replenishment racks on the D2C side. Reserve stock held high and deep, not picked from. Aisles 065 to 081 (17 aisles). 608 bays, 7,161 locations, 88% occupied, 0% reachable. [Data]

- **Shelf**: 7,159 locations, 88% occupied, 0% reachable. No level is reachable. Not reachable levels: A, B, C, G, H, I, J, K, L, M, N, O. [Data]
- **Bin**: 2 locations, 100% occupied, 0% reachable. No level is reachable. Not reachable levels: B. [Data]

- Bay type `ARR-1-14` used in 576 bays: A: 1 Shelf; B: 1 Shelf; C: 1 Shelf; G: 1 Shelf; H: 1 Shelf; I: 1 Shelf; J: 1 Shelf; K: 1 Shelf; L: 1 Shelf; M: 1 Shelf; N: 1 Shelf; O: 1 Shelf [Data]
- Bay type `ARR-1-15` used in 32 bays: G: 1 Shelf; H: 1 Shelf; I: 1 Shelf; J: 1 Shelf; K: 1 Shelf; L: 1 Shelf [Data]

- No VNA location is reachable, so VNA has no pick faces. Its fullness is measured by box fill against 12 boxes per location, not by occupied or empty. [Tracker]
- Every VNA bay is shelves only, one location per level. [Data]

### Left Comingle

D2C pick area where one location may hold several SKUs (the WMS allows 3). Aisles 100 to 107 (8 aisles). 168 bays, 8,109 locations, 44% occupied, 81% reachable. [Data]
Aisles 100, 101, 102 and 103 here are OTAY return aisles. Their reachable locations are excluded from every tracker number; their unreachable locations still count. [Tracker]

- **Bin**: 5,279 locations, 21% occupied, 100% reachable. Reachable levels: A, B, C, D. Every level is reachable. [Data]
- **Pallet**: 1,734 locations, 87% occupied, 9% reachable. Reachable levels: A. Not reachable levels: G, H, I, J, K. [Data]
- **Shelf**: 1,096 locations, 81% occupied, 100% reachable. Reachable levels: E. Every level is reachable. [Data]

- Bay type `ARR-1-10` used in 80 bays: A: 2 Pallet; E: 7 Shelf; G: 2 Pallet; H: 2 Pallet; I: 2 Pallet; J: 2 Pallet; K: 2 Pallet [Data]
- Bay type `ARR-1-24` used in 72 bays: A: 15 Bin; B: 15 Bin; C: 15 Bin; D: 15 Bin; E: 7 Shelf; G: 2 Pallet; H: 2 Pallet; I: 2 Pallet; J: 2 Pallet; K: 2 Pallet [Data]
- Bay type `ARR-1-25` used in 8 bays: A: 15 Bin; B: 15 Bin; C: 15 Bin; D: 15 Bin [Data]
- Bay type `ARR-1-26` used in 8 bays: A: 15 Bin; B: 15 Bin; C: 15 Bin; D: 15 Bin [Data]

- Bins on the low levels and shelves are reachable and are the Comingle pick faces. Pallets above ground level are not reachable. [Data]
- Comingle is counted by cube: a location is in use at 80% cube, and may hold up to 3 SKUs. Most Comingle bins are empty, so this zone reads low. [Tracker]

### Left Regular

D2C pick area, one SKU per location. Aisles 108 to 132 (24 aisles). 610 bays, 17,791 locations, 78% occupied, 92% reachable. [Data]

- **DrawerBinL**: 15,248 locations, 76% occupied, 100% reachable. Reachable levels: A, B, C, D. Every level is reachable. [Data]
- **Pallet**: 1,653 locations, 91% occupied, 15% reachable. Reachable levels: A. Not reachable levels: G, H, I, J, K. [Data]
- **Shelf**: 890 locations, 92% occupied, 100% reachable. Reachable levels: E. Every level is reachable. [Data]

- Bay type `ARR-1-4` used in 470 bays: A: 8 DrawerBinL; B: 8 DrawerBinL; C: 8 DrawerBinL; D: 8 DrawerBinL [Data]
- Bay type `ARR-1-13` used in 127 bays: A: 2 Pallet; E: 7 Shelf; G: 2 Pallet; H: 2 Pallet; I: 2 Pallet; J: 2 Pallet; K: 2 Pallet [Data]
- Bay type `ARR-1-23` used in 13 bays: A: 4 DrawerBinL; B: 4 DrawerBinL; C: 4 DrawerBinL; D: 4 DrawerBinL; G: 2 Pallet; H: 2 Pallet; I: 2 Pallet; J: 2 Pallet; K: 2 Pallet [Data]

- Mostly large drawer bins on the low levels, all reachable. One SKU per location. [Data]

### Left Temp

Temporary pallet positions on the D2C side. Aisles 190, 213. 30 bays, 432 locations, 62% occupied, 100% reachable. [Data]

- **Pallet**: 432 locations, 62% occupied, 100% reachable. Reachable levels: A. Every level is reachable. [Data]

- Bay type `ARR-1-19` used in 20 bays: A: 15 Pallet [Data]
- Bay type `ARR-1-27` used in 8 bays: A: 15 Pallet [Data]
- Bay type `ARR-1-29` used in 2 bays: A: 6 Pallet [Data]


### Right Regular

B2B side: pallets and shelves, one SKU per location. Aisles 200 to 800 (14 aisles). 540 bays, 17,690 locations, 86% occupied, 66% reachable. [Data]

- **Shelf**: 10,808 locations, 89% occupied, 90% reachable. Reachable levels: A, C, E. Not reachable levels: G, H, I, J, K, L, M, N. [Data]
- **Pallet**: 5,222 locations, 84% occupied, 7% reachable. Reachable levels: A. Not reachable levels: G, H, I, J, K, O. [Data]
- **Bin**: 1,576 locations, 78% occupied, 100% reachable. Reachable levels: A, B, C, D, E, F. Every level is reachable. [Data]
- **DrawerBinS**: 84 locations, 86% occupied, 86% reachable. Reachable levels: A, B, C, D, E, F. Not reachable levels: G. [Data]

- Bay type `ARR-1-8` used in 429 bays: A: 7 Shelf; C: 7 Shelf; E: 7 Shelf; G: 2 Pallet; H: 2 Pallet; I: 2 Pallet; J: 2 Pallet; K: 2 Pallet [Data]
- Bay type `ARR-1-9` used in 23 bays: A: 7 Shelf; C: 7 Shelf; E: 7 Shelf; G: 2 Pallet; H: 2 Pallet; I: 2 Pallet [Data]
- Bay type `ARR-1-13` used in 23 bays: A: 2 Pallet; E: 7 Shelf; G: 2 Pallet; H: 2 Pallet; I: 2 Pallet; J: 2 Pallet; K: 2 Pallet [Data]
- Bay type `ARR-1-16` used in 20 bays: A: 12 Bin; B: 12 Bin; C: 12 Bin; D: 12 Bin; E: 12 Bin; F: 12 Bin; G: 7 Shelf; H: 7 Shelf; I: 7 Shelf; J: 7 Shelf; K: 7 Shelf; L: 7 Shelf; M: 7 Shelf; N: 7 Shelf; O: 2 Pallet [Data]

- The B2B side. Shelves reachable only on the low levels; pallets reachable only at ground level A. One SKU per location. [Data]

### ELF zone

The e.l.f. zone. Kept out of the building roll-up in the tracker. Aisles 308 to 312 (5 aisles). 82 bays, 4,716 locations, 58% occupied, 100% reachable. [Data]

- **Bin**: 1,967 locations, 53% occupied, 100% reachable. Reachable levels: G, H. Every level is reachable. [Data]
- **DrawerBinS**: 1,949 locations, 53% occupied, 100% reachable. Reachable levels: C, D, E, F. Every level is reachable. [Data]
- **DrawerBinL**: 800 locations, 84% occupied, 100% reachable. Reachable levels: A, B. Every level is reachable. [Data]

- Bay type `ARR-1-22` used in 82 bays: A: 5 DrawerBinL; B: 5 DrawerBinL; C: 6 DrawerBinS; D: 6 DrawerBinS; E: 6 DrawerBinS; F: 6 DrawerBinS; G: 12 Bin; H: 12 Bin [Data]

- Small bins and drawer bins, all reachable. Reported on its own and left out of the building roll-up. [Tracker]

### Unplaced aisles

Aisles the WMS has locations in that arr1_aisle_map.json does not know yet. Aisles 050, 999. 8 bays, 69 locations, 94% occupied, 97% reachable. [Data]

- **Pallet**: 67 locations, 94% occupied, 100% reachable. Reachable levels: A. Every level is reachable. [Data]
- **Shelf**: 2 locations, 100% occupied, 0% reachable. No level is reachable. Not reachable levels: H. [Data]

- Bay type `ARR-1-27` used in 4 bays: A: 15 Pallet [Data]
- Bay type `ARR-1-29` used in 2 bays: A: 6 Pallet [Data]

- These locations are in the building total but in no side or zone. Aisle 050 is a new pallet aisle (ground level only). Aisle 999 is two shelf locations that are not on the map and are not reachable. [Data]

## Reachable levels, pick sections

| Type | Reachable levels | Not reachable levels |
|---|---|---|
| DrawerBinL | A, B, C, D | none |
| Shelf | A, C, E | G, H, I, J, K, L, M, N |
| Pallet | A | G, H, I, J, K, O |
| Bin | A, B, C, D, E, F, G, H | none |
| DrawerBinS | A, B, C, D, E, F | G |

This table covers every section except Left VNA and the unplaced aisles. Pattern: pallets are reachable only at ground level A, and anything stacked above is reserve. Bins, drawer bins and the low shelf levels are reachable. Left VNA is separate: its shelves are not reachable at any level. [Data]

## Map against WMS (ARR-1)

- 55,847 locations on the map, 55,968 in the WMS, 55,800 match exactly. 47 are on the map but not in the WMS, and 168 are in the WMS but not on the map (all hold stock). [Data]
- Treat a WMS location that is not on the map as real. The map is the thing to fix. [Data]

## To confirm with ops before relying on it

1. **Aisle 050** (67 pallet locations, ground level, created 2026-10-12): which side and zone? It holds ground-level pallets only, and nothing in the data says which side or zone it belongs to. [Confirm]
2. **Aisle 999** (2 shelf locations on level H, created 2026-10-19, Vuori stock, not reachable, not on the map): a real location or a placeholder? [Confirm]
3. **VNA box fill.** The tracker tooltip says "bays times 12 boxes per bay" while the code divides boxes by the number of VNA locations times 12. On the map each VNA bay has about 12 shelf locations (one per level). Confirm that 12 boxes per VNA location (one shelf opening) is the intended capacity, not 12 per bay. [Confirm]
4. **Aisles 133, 134 and 500** are in the aisle map but have no WMS locations. Retired, or not built yet? [Confirm]
5. **How stock is physically put away** in each section (who stows, what equipment, which cases go where) is not in the data. Add it here as plain statements so the agent can use it. [Confirm]

