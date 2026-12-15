# Design: consumption series

Status: approved (2026-11-03); midnight index and daily consumption implemented (#6), interval flow
implemented (#7) and removed (2026-12-15, see *Interval flow*), night interval and daily minimum flow implemented (#8). Revision
approved (2026-11-06, #6): one index series of current and midnight readings, drop rule, transducer
flag (sections marked *revised*). Revision approved (2026-11-14, #7): register steps, rises and
persistent drops alike, are marked `step` and never start a segment; segments start only at a serial
change (sections marked *steps*)
Issue: #5 (implemented by #6, #7, #8)

## Goals and non-goals

**Goals.** Turn canonical readings (`core/readings.py`) into clean, typed series that detectors can
use directly:

| Series | One row per | Source |
| --- | --- | --- |
| Midnight index | meter, day | midnight readings (L1) |
| Daily consumption | meter, day | consecutive midnight indices |
| Night interval | meter, day | night interval readings (Li) |
| Daily minimum flow | meter, day | minimum flow readings (Lmin) |

Every value that is not used is kept in a **rejected** frame with a reason code, so that the thesis
can report how much data each rule removes and the rules can be audited.

**Non-goals.** Detecting anomalies; filling long gaps with estimates; deciding which values a detector
should trust (flags are provided, the detector decides); the daily FTPS adapter (M5).

## Facts this design rests on

Measured on the extraction of 2026-10-15 (78.9 M readings, 18,212 meters with midnight readings) on
2026-11-03. Clean midnights below means non-negative and without conflicting copies.

| Fact | Value |
| --- | --- |
| Consecutive clean midnights one day apart | 15.08 M of 15.29 M steps (98.6%) |
| Gaps of 2 / 3 / 4–10 / > 10 days | 106 k / 33 k / 57 k / 12.3 k; 761 k missing midnights in all |
| Missing midnights with a current reading on both sides within 24 h | 1,728 (0.2%): when a midnight is missing, the whole packet is |
| Days where two transducers report the same midnight | 4,057 on 194 meters; median 3 days per meter, up to 754. Short overlaps (171 meters, up to 7 days) are transducer swaps: on 2,574 of 3,230 overlap days one of the two is stopped. 13 meters overlap for more than 60 days, 9 of them with one transducer frozen throughout |
| Device serial changes inside a meter's history | 451 on 388 meters; index step across them from −819 to +575 m³/day (1st–99th percentile) |
| Index decreases with the same serial | 21,500; median 1 litre (the resolution), 90th percentile 10 l, 99th 120 l; 69 above 1 m³ |
| Daily consumption, one-day steps | median 235 l, 99th percentile 4.8 m³, 99.99th 40 m³; 175 days above 100 m³ |
| Negative midnight values | 4,408; median −0.02 m³, 1st percentile −10.3 m³ |
| Conflicting midnight copies | 5,793 keys; present in Smart Metering's own CSV files. Cause (Smart Metering, 2026-11-03): occasional manipulation errors in the handheld/concentrator software; in their database most copies of such a midnight are right and one is spurious. Current readings are not affected |
| Li ≥ 32,768 / 20,000–32,767 / 9,000–19,999 litres | 39 / 12 / 32 |
| Lmin, consecutive readings in a day where the later is higher | 21,735 of 11.25 M pairs (0.2%) |
| Li readings (measured 2026-11-14, #8) | 13.53 M on 18,212 meters, all at 05:00, exactly one per meter and day (no copies, never two serials); whole litres, 60% zero, 99th percentile 218 l, maximum 64,923 l; no negatives |
| Lmin readings (measured 2026-11-14, #8) | 21.70 M on 15,831 meters, at any time of day: 1 to 3 per meter and day, up to 6 or more; whole l/h, 93% zero, 99th percentile 23 l/h; no negatives; 38 readings with two disagreeing copies; 1,991 meter-days with two serials (transducer swaps) |
| Hours between consecutive current readings | median 10.1; 1st percentile 3 minutes; 99th 69.5 h; 374 k intervals under 10 minutes |
| Current readings lower than the previous one | 31,190 of 28.4 M (0.1%) |

Measured on 2026-11-06 on the **index series**: current readings and clean midnights of each meter and
transducer, in time order (43.69 M readings on 26,554 transducers; see *Index series* below).

| Fact | Value |
| --- | --- |
| Decreases between consecutive readings, by type pair (current–current, current–midnight, midnight–current, midnight–midnight) | median 1 l and 90th percentile 8–10 l for every pair: the two types are one register |
| **Drops** (decrease of more than 10 l) | 2,589, 0.006% of steps |
| Current readings less than 15 minutes apart | 112 decreases, 49 of them drops, 90th percentile 24,151 l |
| Time until the series is back at the level before the drop | ≤ 1 day 61%, ≤ 2 days 72%, ≤ 3 days 78%, ≤ 7 days 86%, ≤ 1 month 93%; later or never 195 |
| Drops still unresolved after 7 days | about 375: 218 of 11–50 l and 158 above 50 l. The 102 small ones not back within 30 days sit on near-idle meters (median use 1 l/day, 79% under 20 l/day) |
| Drops above 5 m³ not back within 30 days | 37 on 35 meters; 29 never back. Several round sizes (30.0, 300.0, 1,000.4 m³), one exact factor of 10 (5,820.0 → 582.0 m³), one register rollover (999,937 → 0.6 m³). List sent to Smart Metering |
| Transducers with at least 1 / 2 / 3 / 10 drops | 345 / 130 / 96 / 45 of 26,554; the 96 with 3 or more hold 89% of all drops, the top 50 hold 80% |
| Old outlier rule (single midnight, original neighbours) | 432 of its 796 rejections are adjacent pairs: a moderate dip or spike also rejects the honest neighbour |
| Guessing which of an adjacent pair is wrong from the shape around it | right 43 of 76 (57%), below the 63% of always choosing the first |

Measured on 2026-11-14 on the **interval flow** (#7), where the problem showed up: 12 intervals
above 100 m³/h, up to 11,000 m³/h, far beyond any water meter (a DN15 tops out at 3.125 m³/h, a DN150
at about 300 m³/h).

| Fact | Value |
| --- | --- |
| The 12 jumps above 100 m³/h | +180 m³ to +171,504 m³ in 1–29 hours; consumption after the jump equal to before (17,895 → 17,858 l/day, 1,280 → 1,277 l/day), so not a leak; 5 of exact round size (+1,000 or +3,000 m³ plus the hours' real use); 2 come back down by the same amount after 77 and 213 days (a register offset carried for months); none on a flagged transducer. List for Smart Metering: `data/exports/large_rises.csv` |
| Meters by usual daily consumption (median day) | 16,070 under 0.5 m³, 1,785 at 0.5–2, 316 at 2–10, 29 above 10 m³ |
| Intervals above 3.125 m³/h, against both neighbouring intervals | 871: 714 under 2× (sustained: big meters at work, on 33 meters), 56 at 2–5×, 22 at 5–20×, 6 at 20–100×, 73 above 100× (isolated) |
| A flat cap at 3.125 m³/h / 20 m³/h | marks 871 / 24 intervals; 9 / 1 of the 29 meters above 10 m³/day |
| Above 3.125 m³/h and 20× / 50× / 100× both neighbours | marks 79 / 76 / 73 intervals on about 75 meters, 1 of them above 10 m³/day; all 12 jumps caught by every variant |
| Starting a segment at each marked rise | 76 new breaks; 61 meters would lose their single segment |

Timestamps are Europe/Rome local time (see `../architecture.md`, constraints).

## Interfaces and data contracts

All functions live in `egeria.core`, take and return dataframely-typed lazy frames, and do no I/O.

*Revised:* current and midnight readings are cleaned together into one index series, which both
`midnight_index` reads, so every rejection is reported once.

```python
def batches_for(readings: int, available_bytes: int, share: float = 0.5) -> int
def index_series(readings: LazyFrame[Readings], batches: int = 1) -> tuple[LazyFrame[IndexSeries], LazyFrame[Rejected]]
def midnight_index(series: LazyFrame[IndexSeries]) -> LazyFrame[MidnightIndex]
def daily_consumption(index: LazyFrame[MidnightIndex]) -> LazyFrame[DailyConsumption]
def night_interval(readings: LazyFrame[Readings]) -> tuple[LazyFrame[NightInterval], LazyFrame[Rejected]]
def daily_min_flow(readings: LazyFrame[Readings]) -> tuple[LazyFrame[DailyMinFlow], LazyFrame[Rejected]]
```

| Schema | Columns |
| --- | --- |
| `IndexSeries` | `meter_id`, `device_serial`, `measured_at` (datetime, Rome), `reading_type` (current or midnight), `index_l` (Int64, litres), `copies` (Int32, 1 for current readings), `segment` (Int32, a new one at each serial change), `flagged` (bool), `step` (bool, *steps*) |
| `MidnightIndex` | `meter_id`, `device_serial`, `day` (date of the midnight), `index_l` (Int64, litres), `copies` (Int32), `segment` (Int32), `flagged` (bool), `step` (bool: a register step since the previous midnight, *steps*) |
| `DailyConsumption` | `meter_id`, `day`, `consumption_l` (Int64), `spread_days` (Int16, 1 = no gap), `day_hours` (Int8: 23, 24 or 25), `decrease` (bool), `flagged` (bool), `step` (bool, *steps*) |
| `NightInterval` | `meter_id`, `day`, `litres` (Int64), `window_hours` (Int8: 2, 3 or 4), `implausible` (bool) |
| `DailyMinFlow` | `meter_id`, `day`, `min_flow_l_h` (Float64), `readings` (Int32) |
| `Rejected` | `meter_id`, `reading_type`, `measured_at`, `value`, `reason` (enum below) |

Rejection reasons: `NEGATIVE`, `CONFLICTING_COPY`, `SERIAL_OVERLAP`, `OUTLIER`, `AMBIGUOUS`,
`PENDING`, `OVERFLOW`, `TOO_CLOSE`. `AMBIGUOUS` and `PENDING` are new in the revision (see *Drops*).

Indices are stored as integer litres (`round(m³ × 1000)`), so differences are exact.

## Design

### Index series (#6, revised)

Current readings (L0) and midnight readings (L1) are two samplings of the same register: their
decreases have the same distribution (facts above). They are cleaned together, as one series per
meter and transducer in time order, so that every reading is checked against its closest neighbours
whatever their type, and against the other midnight when current readings are missing. The steps run
in this order:

1. **Negative values are rejected** (`NEGATIVE`). Smart Metering attributes them to overflow or
   transmission errors.
2. **Copies are merged.** Readings with the same meter and midnight collapse into one row; `copies`
   counts them. When copies disagree, the right one is chosen against the **current readings**, which
   Smart Metering confirms are clean: the midnight index must lie between the last current reading
   before midnight and the first one after it (within the 10-litre tolerance). The other copies are
   rejected (`CONFLICTING_COPY`). If no copy, or more than one, fits, or there is no current reading on
   both sides within a day, the whole midnight is rejected and the day becomes a gap. The test below
   must hold whatever the daily file's redundancy (every copy resent, or only after a failure).
3. **Overlapping transducers: keep the one that continues.** On days when two serials report the same
   midnight (two different counts, not copies), the serial seen last in the meter's history is kept and
   the other's readings, current readings included, are rejected (`SERIAL_OVERLAP`).
4. **A change of device serial starts a new segment, and nothing else does** (*steps*). The serial
   identifies Smart Metering's transducer, the meter id the water meter; a serial change is a
   transducer swap on the same meter. The index is still not continuous across the 451 changes in
   the data (the new transducer starts from its own count), so no consumption is computed across
   them. A meter keeps one history per transducer, which is what a detector's baseline needs.
5. **Current readings less than 1 hour after the previous kept current reading are skipped**
   (`TOO_CLOSE`), before the drop rule: readings minutes apart carry the largest drops in the data
   (90th percentile 24 m³), and with a 1-litre resolution they say nothing about flow.
6. **Drops are resolved** (`OUTLIER`, `AMBIGUOUS`, `PENDING`, or marked as a register step), below.
7. **Register steps are marked** (`step`), below (*steps*).
8. **Transducers are flagged** for quality, below.

#### Running on the whole history

The steps run as three streaming passes, each joining only against small results already
computed (copy counts and transducer ids; disputed copies and overlaps; the drop rule's input,
sorted by transducer and time), so that no part of the query waits on another fed by the same scan.
The drop rule then walks a narrow numeric input in Python (integer transducer ids, numbered in
meter and serial order). Meters are independent, so `batches` > 1 runs all of this on contiguous
ranges of meter ids, one after the other, and concatenates them in order: the result is the same
(property test), memory is bounded by a range. `batches_for(readings, available_bytes)` sizes the
batches to the machine: readings (counted from the files' metadata) × 80 bytes, the measured cost,
against a share of the memory available when the run starts: half by default, leaving the rest to
the caller's own frames; a machine dedicated to these runs sets `EGERIA_MEMORY_SHARE` higher. The daily job is one small batch. See the
decision log (2026-11-14) for the measurements and the Polars runtime settings.

#### Drops

The rule walks each transducer's series in time order and compares every reading with the
**reference**, the last reading kept.

- **A reading at most 10 litres below the reference is kept.** That covers the resolution noise: 90%
  of decreases are 10 l or less, half are exactly 1 l. It is a small decrease, kept as it is.
- **A reading more than 10 litres below is a drop.** The register cannot run backwards, so one side
  is wrong: either the readings from here on are too low (a **dip**), or the reference, and possibly
  readings before it, are too high (a **spike**). The readings after the drop tell which. There are
  two candidate fixes, each valid only if the good reading that closes it is within **H = 7 days**
  of the drop:
  - *dip fix:* reject this reading and the following ones, up to the first that is back within 10 l
    of the reference, which must come at most 7 days after the drop;
  - *spike fix:* reject the reference and the kept readings before it, back to the last one at most
    10 l above this reading, which must lie at most 7 days before the drop.
- **The fix that rejects fewer readings wins.** On a tie, the one that rejects fewer midnight readings
  wins: a current reading is worth less than a midnight. The rejected readings get `OUTLIER`. If the
  two fixes still tie, the readings of both are rejected as `AMBIGUOUS`: the data cannot say which
  is wrong, and a guess from the shape of the series was right 57% of the time, below the 63% of
  always picking the first. This is the case of a lone midnight dip with no current readings
  around it: 100.000, 100.100, 100.080, 100.300 rejects both 100.100 and 100.080. With current
  readings between the midnights the counts differ and only the wrong reading goes.
- **No valid fix: the drop is persistent.** If it is **50 litres or less** it is kept as a decrease
  (`decrease = true` on that day). If it is **more than 50 litres** the reading is kept and marked
  as a **register step** (*steps*: it used to start a new segment, as an index reset). Either way
  the series goes on in the same segment.
- **Rises are never touched.** The rule acts only on a reading below the reference, so a leak (the
  index climbing faster, and staying up) is never rejected, whatever the size of its jump. What can be
  rejected is a high value that the meter itself takes back afterwards, which is not water that
  passed.
- **Chains are one drop.** The readings of a dip are rejected together by its fix, and the walk goes
  on from the next kept reading.

**When a drop is decided.** As soon as later readings cannot change the choice: a spike fix of b
readings is final once b + 1 readings from the drop on are in without the series coming back, or
earlier if the dip fix turns out shorter. A one-reading spike is decided at the next reading. Without
a spike fix the drop waits for the series to come back, or for 7 days. Until then the drop and every
later reading of the transducer are left out and reported as `PENDING`; the next run, with more
readings, decides them.

H = 7 days resolves 86% of drops (2 days would resolve 72%; the curve flattens after a week) and
costs a wait only on transducers with a drop actually pending. D = 50 l keeps the small persistent
drops of near-idle meters as plain decreases: with H = 7 days about 218 drops are kept as decreases
and 158 are register steps.

#### Register steps (*steps*)

A **register step** is a jump of the index that is not water: the register moves by an amount that
no flow through the meter explains. Every bad measurement that the meter does not take back is
handled the same way: the reading is **kept, its value untouched, and marked `step`**; the series
stays in its segment. (Readings the meter does take back within 7 days are still rejected by the
drop rule: they break nothing and the volume is conserved across them.)

- **Down:** a persistent drop of more than 50 l (*Drops*).
- **Up:** a reading that closes an interval, from the previous kept reading of either type, whose
  flow is above **3,125 l/h** (Q4 of a DN15, the usual domestic size) **and more than 50 times the
  flow of both neighbouring intervals**. An interval shorter than one hour counts as one hour, the
  resolution below which a current reading says nothing about flow (step 5).

Why this rule, without meter sizes (which Aset may never provide): a leak raises the flow and keeps
it raised, so its neighbouring intervals are high too and it is never marked, whatever its size; a
big meter at work has high neighbours for the same reason. Only an interval that is huge against the
meter's own behaviour on both sides is marked, and on a domestic meter above 3.125 m³/h it cannot
be water at all. Measured on the extraction (facts above), the ratio barely matters (20× to 100×
mark 79 to 73 intervals) because almost nothing lies between sustained and isolated, and a flat cap
would mark a third of the meters above 10 m³ a day. The blind spot: a one-off event on a large meter
lasting a single interval between two quiet ones; it is marked, and stays visible as a step.

The step changes no value. It is carried to `MidnightIndex` (a step since the previous midnight),
and `DailyConsumption` (the day, or every day of a spread gap, whose consumption holds the step).
The phantom volume therefore stays in the raw series:
the detector excludes step days from its band and from scoring (#10), and anything that sums
consumption (reports, thesis totals) must skip them too. A permanent offset touches only that one
day, because consumption after the step is the same as before.

**Known limitation, accepted (2026-11-14).** The end of a long dip is not marked: when a persistent
drop comes back to its earlier level after more than 7 days, the rise back is usually slower than
3.125 m³/h and its day carries the phantom volume unmarked. On the extraction 104 of the 148
persistent drops come back later, 98 of them that way: 98 days in 3.75 years on 18,214 meters. It
is not new (before, the rise landed unmarked at the start of a new segment). Two fixes were set
aside: a third rule matching each return to its drop (rules piling up for a small sample), and a
30-day window H, which would make the last 30 days of every series provisional.

#### Transducer flag

Drops concentrate on a few transducers: 96 of 26,554 have 3 or more and hold 89% of them. A
**drop event** is a step between consecutive readings of the series (after steps 1–5) that goes down
by more than 10 l, whatever its fix. A transducer is **flagged** at a time t when it has at least
**3 drop events in the 90 days up to t**. The flag only reads the past, so it never changes when
later readings arrive, and it clears on its own when a transducer behaves again (for example after a
repair). With these values 93 transducers are flagged at some point, on 0.10% of transducer-days; a
single drop is too common to mean anything (216 transducers have exactly one).

The flag changes no value. It is carried to `MidnightIndex` (flag at the midnight),
and `DailyConsumption` (flag of the midnight that closes the day, or its gap). What a detector does with it is the detector's decision (see non-goals).

### Midnight index (#6)

The midnight readings of the index series, one row per meter and day, with their segment and flag,
and `step` when a register step happened since the previous midnight of the segment (*steps*).

### Daily consumption (#6)

- Consumption of day D is the index at midnight D+1 minus the index at midnight D, in litres, within a
  segment. A day is local: `day_hours` is 23 or 25 on clock-change days.
- **Gaps are spread evenly.** If k midnights are missing, the total over the k+1 days is divided equally
  (integer litres, truncated towards zero, remainder on the last day) and each day carries
  `spread_days = k+1`. This keeps consumption conserved. No profile-based split: a missing midnight
  almost never has other real data around it, so any other split would be invented from the meter's
  past and would make gap days look normal to the band by construction. The detector excludes spread
  days from the band and judges a gap on its total (#10).
- **Decreases are kept as they are** with `decrease = true`, not clipped to zero, so that sums stay
  exact: resolution noise of up to 10 l per step, and persistent drops of up to 50 l (*revised*).
- **Register steps are marked, not removed** (*steps*): a day whose consumption holds a step, or
  every day of a spread gap that holds one, has `step = true`, with the raw difference as its
  consumption. A large persistent drop therefore shows as one negative day with `step` and
  `decrease`, no longer as the end of a segment.
- **No upper cap.** Non-domestic meters legitimately reach tens of m³ a day; isolated jumps are marked
  as register steps, and other implausible values are a detector concern once meter class is known.

### Interval flow (#7)

*Removed 2026-12-15.* No pipeline read it. Checked as a third source for the minimum flow (the
lowest interval of a day bounds any continuous flow): it contradicts the reported minimum flow on
486 of 662,774 days where the night agrees, and capping at it moves the band from 8,702 to 8,701
alarms with the same labelled leaks raised. The current readings still feed the index series. The
design below and its results (2026-11-13) are kept as history.

- Consecutive current readings of the same segment of the index series give litres, real elapsed
  hours (computed in UTC, so clock changes are handled) and flow in l/h.
- Readings less than 1 hour apart are already skipped in the index series (`TOO_CLOSE`): with a
  1-litre resolution a 3-minute interval moves by 20 l/h per litre. The interval runs to the next
  kept reading. Negative values and drops are resolved there too (*revised*).
- `step` is true when a register step lies inside the interval (*steps*): the reading that carries it
  may be a midnight between the two current readings.

### Night interval (#8)

- One value per day, measured at 05:00 over 02:00–05:00 local: `window_hours` is 3, but 2 on the spring
  clock-change day and 4 on the autumn one.
- Values ≥ 32,768 are rejected (`OVERFLOW`).
- Values above `window_hours` × 3,125 litres are kept with `implausible = true`: the window at the
  maximum flow of a DN15 meter (Q4 = 3.125 m³/h), the usual domestic size, the same limit as register
  steps: 9,375 l for 3 hours, 6,250 l and 12,500 l on the clock-change nights.
- The day of the value is the date of its 05:00 reading, the day whose consumption it belongs to.

### Daily minimum flow (#8)

- A later reading in a day can be higher than an earlier one (0.2% of pairs): the local minimum rose in
  that interval, so the value is not a pure running minimum. The daily value is the **minimum** of the
  day's readings, the lowest flow the meter reached that day: a leak keeps it above zero.
- `readings` counts the day's distinct reading times, so a resent copy is not counted twice; copies
  that disagree (38 in the extraction) take part in the minimum like any reading.
- On a day with two serials (a transducer swap, 1,991 meter-days) the minimum is over both: a new
  transducer starting at zero can hide a leak for that one day. Accepted: it is one day per swap.

### Time and availability

- These functions only transform the readings they receive. Point-in-time correctness comes from the
  caller passing only readings available by `as_of` (see `evaluation.md`, to be written).
- Two consequences to keep in mind: consumption of day D exists only once midnight D+1 is available,
  and the drop rule needs later readings, so **the last 7 days of a series are provisional**
  (*revised*): a rise is a spike only if the meter takes it back, which a spike fix may show up to
  7 days later (most spikes are one reading and show at the next one), and a pending drop holds
  back the readings after it for up to 7 days.
- The transducer flag at a time reads only readings up to that time, so it is never provisional.

## Results on the extraction (#6, 2026-11-13)

With the drop rule (revision of 2026-11-06), on the whole 2026-10-15 extraction (2023-01-01 to
2026-09-30); pinned in `tests/test_consumption_real_data.py`.

| Measure | Current readings | Midnight readings |
| --- | --- | --- |
| Clean readings in the index series | 27,739,112 | 15,315,564 |
| Rejected: negative | 8,092 | 4,408 |
| Rejected: conflicting copy | — | 2,083 |
| Rejected: serial overlap | 5,639 | 3,983 |
| Rejected: too close | 624,811 | — |
| Rejected: outlier (dip or spike) | 2,756 | 1,341 |
| Rejected: ambiguous / pending | 406 / 57 | 142 / 24 |

| Measure | Value |
| --- | --- |
| Clean midnights (meters) | 15,315,564 (18,212) |
| Conflicting midnights settled by current readings | 1,462 of 1,766 (83%) |
| Daily consumption rows | 16,043,522, of which 954,824 spread (6.0%) and 22,348 decreases (small ones and the days of persistent drops) |
| Days of 23 / 25 hours | 44,636 / 35,428 |
| Meters with 1 / 2 / 3+ segments (distinct segments per meter) | 17,774 / 330 / 110; were 17,696 / 386 / 132 when persistent drops started a segment |
| Register steps (*steps*) | 235 readings on 160 meters: 148 persistent drops, 87 isolated rises; 1,423 step days (a step in a long gap marks every spread day) |
| Flagged transducers (meters) | 92 of 18,678 (91); 14,127 flagged days |
| Conservation per meter | exact for every meter |
| Run time, whole history (real-data tests, runtime settings of the decision log) | Batches sized to the machine: 2 on Marco's laptop (15.3 GB, ~9.7 GB free); both real-data tests 63 s, peak 7.8 GB RAM (10.6 GB committed), no paging. Same profile with 1, 2 and 4 batches: 45, 49 and 49 s, `index_series` at 7.1, 5.5 and 4.4 GB RAM: the batch count changes memory, not speed. Was 7.5 minutes and 19.1 GB committed on 2026-11-13 |

Against the first rule (one midnight against its original neighbours, 2026-11-03): 711 fewer clean
midnights (15,316,275 before); midnight outliers 796 → 1,341, plus 166 ambiguous or pending; meters
with 3+ segments 78 → 66 and with 2 segments 432 → 407, since drops now resolve as dips or spikes
instead of starting segments.

### Interval flow (#7, 2026-11-13)

| Measure | Value |
| --- | --- |
| Intervals (meters) | 27,720,197 (18,200); 27,720,066 when persistent drops started a segment |
| Hours per interval | median 10.3; 1st percentile 1.5, 99th 70.2; 259,565 over 3 days, 43 over a year |
| Flow | median 8.6 l/h, 99th percentile 222 l/h, 99.99th 2,067 l/h |
| Intervals with a decrease (negative litres) | 26,057 |
| Flagged intervals / with a register step | 20,084 / 214 |
| Flow above 3,125 l/h (Q4 of a DN15 meter) / above 100 m³/h | 871 on 117 meters / 12 on 12 meters |
| Conservation per segment | exact: interval litres add up to the span of the current readings |
| Run time, from the index series | about 4 seconds |

The 12 intervals above 100 m³/h are permanent jumps up, mostly of round sizes (+1,000, +3,000,
+30,010, +120,706, +171,504 m³), the rising counterpart of the large drops sent to Smart Metering.
Rises are never rejected (see *Drops*), so they reach the series as they are; 10 of the 12 also
show as a day above 100 m³ in daily consumption (232 such days on 37 meters). They are now marked as
register steps (*steps*), with the other isolated rises.

### Night interval and daily minimum flow (#8, 2026-11-14)

| Measure | Value |
| --- | --- |
| Night intervals (rejected as overflow) | 13,532,245 (39) |
| Nights of 2 / 4 hours (clock changes) | 39,235 / 24,842 |
| Implausible nights (above the window at 3,125 l/h) | 37 |
| Daily minimum flow: days (meters) | 10,447,419 (15,831); 714,231 days above zero |
| Li ≤ daily consumption (days without gap or step) | 99.87% |
| Lmin × 24 ≤ daily consumption | 99.43% |
| Lmin × window ≤ Li | 98.99% strictly; 99.63% within the 10-litre resolution tolerance. Of the strict failures, half exceed Li by 1 to 3 litres (Li counts whole litres) and 61,944 have Li = 0; 8,231 exceed it by more than 500 l, as if Lmin's window did not hold that night (open question) |
| Run time | both real-data tests 95 s, 8.2 GB peak RAM, unchanged by #8 |

## Alternatives considered

| Alternative | Why not |
| --- | --- |
| Clip negative consumption to zero | Breaks conservation: the next day absorbs the difference twice |
| Drop gap days instead of spreading | Loses the volume consumed during a gap, which may be exactly a leak |
| Keep, on overlap days, the transducer whose index moves (tried 2026-11-03) | Decided day by day it switches back and forth between transducers; each fix (tie-breaks, a choice per meter, dropping frozen transducers) solved one case and opened another, and meters with 3+ segments rose from 78 to 106–116. Keeping the one that continues is simpler and more stable |
| Split a gap following the meter's usual profile | Adds no information (no real data in gaps) and makes gap days look normal to the band; possible M3 experiment |
| Drop every conflicting midnight | Loses ~5,800 days when the current readings show which copy is right |
| Choose the copy that matches the previous day | Wrong exactly when the spurious copy is the previous day's value, the most common pattern |
| Cap daily consumption | Non-domestic meters would be truncated; meter class is not in the data yet |
| Cleaning at load time | Rejected system-wide (decision log, 2026-10-29) |
| Outliers as single midnights against their original neighbours (first rule, 2026-11-03) | A moderate dip or spike also rejects the honest neighbour (432 of 796 rejections are pairs); blind to dips of 2+ days; current readings ignored |
| Clean midnights and current readings separately | They are one register; separately, a midnight cannot use the current readings around it as neighbours |
| Pick the wrong one of an ambiguous pair from the shape of the series | Right 57% of the time, below the 63% of a constant choice; a guess would hide strange behaviour |
| Minimal removal over the whole series (fewest rejections making the series consistent, solved globally) | Same answers on isolated drops, which are almost all of them; a solver is harder to explain and test. The walk with H covers chains |
| H = 2 days | Resolves 72% of drops instead of 86%; about 280 segments instead of 158 |
| Every persistent drop starts a segment (D = 10 l) | Breaks the series of near-idle meters into segments for drops of a few tens of litres |
| Flag a transducer on its first drop, or on lifetime counts | 216 transducers have a single drop; a lifetime count never clears after a repair |
| Start a new segment at every register step, up or down (as persistent drops did until 2026-11-14) | Cuts a meter's history in two over a register glitch: 76 more breaks, 61 meters losing their single segment; the detector's baseline wants one history per transducer |
| Subtract a step from the later readings (offset correction) | One segment and no phantom volume, but a long spike (up, then down by the same amount months later) would need matching both steps, or the correction creates a false drop; much more logic for about 80 cases a year |
| A flat cap on flow (3.125 or 20 m³/h) | Either marks big meters at work (9 of the 29 above 10 m³/day at 3.125 m³/h) or misses the smaller steps (only 24 intervals above 20 m³/h) |
| Cap the walk by a number of readings instead of a time | Current readings are irregular (median 10 h, 1st percentile 3 minutes); a time span means the same on every meter |

## Testing

- **Regenerated extraction:** Smart Metering is regenerating the files without spurious copies (about a
  week from 2026-11-03). When they arrive, rerun the CSV–Parquet comparison and the `real_data` tests and
  update the pinned counts; the copy rule must still hold for the daily file.

- **Synthetic, per rule:** negative value; consistent copies; conflicting copies resolved by current readings, and unresolvable ones; serial change; 1-litre
  backflow; single spike up and dip down; persistent drop (reset); gaps of 1 and 5 days; clock-change days
  (23 and 25 h, Li windows of 2 and 4 h); readings 3 minutes apart; Li at 32,768 and at 10,000.
- **Synthetic, drop rule (revision, written first):** a dip on one midnight after an honest day,
  with current readings around it, rejects only the dip; a spike rejects only the spike; a dip on a
  current reading between two midnights; the same midnight dip without current readings is an
  ambiguous pair (`AMBIGUOUS`); an ambiguous current–midnight pair rejects the current reading; a dip of 3 readings
  over 3 days rejected together; a dip back after 8 days is persistent; a persistent 30 l drop kept as
  a decrease; a persistent 600 l drop is a register step in the same segment; current readings 3 minutes apart skipped before
  the check; a drop near the end is `PENDING` and resolved when later readings arrive; the flag turns
  on at the third drop event in 90 days and off once fewer than 3 remain.
- **Synthetic, register steps (*steps*):** an isolated jump of 3,000 m³ is a step, its interval and
  its day are marked and the segment goes on; a sustained high flow (a leak, a big meter at work) is
  never marked; a jump under 3.125 m³/h is not marked; a jump landing on a midnight between two
  current readings marks the interval and the day it falls in; a step inside a gap marks every spread
  day; readings minutes apart do not make a 1-litre change a step.
- **Properties (Hypothesis):** conservation (sum of daily consumption in a segment equals the index
  difference between its first and last midnight); extra consistent copies never change the result;
  fixed and variable redundancy give identical results; meter independence; no lookahead (removing
  readings after a date never changes values more than 7 days before it); **a series that never goes
  down rejects nothing**, whatever the size of its jumps (a leak is never removed).
- **Real data (`real_data`):** pinned counts of rejections by reason; Li ≤ daily consumption,
  Lmin × 24 ≤ daily consumption and Lmin × window ≤ Li + 10 l in at least 99% of days without a gap
  or a register step (*#8*).

## Open questions

| Question | Who |
| --- | --- |
| Meter size and class (domestic, non-domestic), to set plausibility limits per meter | Aset (open points #21, #25) |
| Why do 13 meters have two transducers active for months or years (e.g. 1830042077, 2330023164 with serials 190218 and 190219)? | Smart Metering (examples sent 2026-11-03) |
| What are the 37 drops above 5 m³ that do not come back (hand corrections, a change of litres per pulse, a register rollover)? List of 2026-11-06 | Smart Metering |
| What are the 12 rises above 100 m³/h (exact +1,000 and +3,000 m³ steps: transducer aligned to the dial at installation or service?) List `data/exports/large_rises.csv`, 2026-11-14, to send | Smart Metering |
| A change of litres per pulse (one drop is an exact factor of 10) changes the scale of consumption after the step; marking the step day does not cover that | Marco, with Smart Metering's answer |
| On a tie between dip and spike fix, would preferring the side the series comes back to (1100, 6100, 1200, 6200: reject 1200) be right more often than `AMBIGUOUS`? To measure against current readings in the implementation | Marco |
| Do small decreases (each 10 l or less) add up to a large one over time? Not caught by the drop rule; to measure in the implementation | Marco |
| Which window does a minimum-flow reading cover (the hours before the reading, 24 or 48)? 8,231 days have Lmin × 3 above the night's litres by more than 500 l, as if the window missed that night | Smart Metering |
| At what time is the daily file published? Egeria needs it early enough to finish before 07:30 (see `../architecture.md`, quality requirements) | Smart Metering (open point #11) |
