# Design: consumption series

Status: approved (2026-11-03); midnight index and daily consumption implemented (#6)
Issue: #5 (implemented by #6, #7, #8)

## Goals and non-goals

**Goals.** Turn canonical readings (`core/readings.py`) into clean, typed series that detectors can
use directly:

| Series | One row per | Source |
| --- | --- | --- |
| Midnight index | meter, day | midnight readings (L1) |
| Daily consumption | meter, day | consecutive midnight indices |
| Interval flow | meter, interval between two current readings | current readings (L0) |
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
| Hours between consecutive current readings | median 10.1; 1st percentile 3 minutes; 99th 69.5 h; 374 k intervals under 10 minutes |
| Current readings lower than the previous one | 31,190 of 28.4 M (0.1%) |

Timestamps are Europe/Rome local time (see `../architecture.md`, constraints).

## Interfaces and data contracts

All functions live in `egeria.core`, take and return dataframely-typed lazy frames, and do no I/O.

```python
def midnight_index(readings: LazyFrame[Readings]) -> tuple[LazyFrame[MidnightIndex], LazyFrame[Rejected]]
def daily_consumption(index: LazyFrame[MidnightIndex]) -> LazyFrame[DailyConsumption]
def interval_flow(readings: LazyFrame[Readings]) -> tuple[LazyFrame[IntervalFlow], LazyFrame[Rejected]]
def night_interval(readings: LazyFrame[Readings]) -> tuple[LazyFrame[NightInterval], LazyFrame[Rejected]]
def daily_min_flow(readings: LazyFrame[Readings]) -> LazyFrame[DailyMinFlow]
```

| Schema | Columns |
| --- | --- |
| `MidnightIndex` | `meter_id`, `device_serial`, `day` (date of the midnight), `index_l` (Int64, litres), `copies` (Int32), `segment` (Int32) |
| `DailyConsumption` | `meter_id`, `day`, `consumption_l` (Int64), `spread_days` (Int16, 1 = no gap), `day_hours` (Int8: 23, 24 or 25), `decrease` (bool) |
| `IntervalFlow` | `meter_id`, `start`, `end` (datetimes, Rome), `litres` (Int64), `hours` (Float64), `flow_l_h` (Float64) |
| `NightInterval` | `meter_id`, `day`, `litres` (Int64), `window_hours` (Int8: 2, 3 or 4), `implausible` (bool) |
| `DailyMinFlow` | `meter_id`, `day`, `min_flow_l_h` (Float64), `readings` (Int32) |
| `Rejected` | `meter_id`, `reading_type`, `measured_at`, `value`, `reason` (enum below) |

Rejection reasons: `NEGATIVE`, `CONFLICTING_COPY`, `SERIAL_OVERLAP`, `OUTLIER`, `OVERFLOW`, `TOO_CLOSE`.

Indices are stored as integer litres (`round(m³ × 1000)`), so differences are exact.

## Design

### Midnight index (#6)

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
   the other's readings are rejected (`SERIAL_OVERLAP`).
4. **A change of device serial starts a new segment.** The serial identifies Smart Metering's
   transducer, the meter id the water meter; a serial change is a transducer swap on the same meter.
   The index is still not continuous across the 451 changes in the data (the new transducer starts from
   its own count), so no consumption is computed across them.
5. **Single-point outliers are rejected** (`OUTLIER`). Within a segment the index must not decrease by
   more than a tolerance of 10 litres (covers 90% of observed decreases, half of which are exactly the
   1-litre resolution). A midnight that breaks this, and whose removal makes its neighbours consistent
   again, is rejected. A decrease that persists (every later value lower) starts a new segment instead,
   as an index reset.

### Daily consumption (#6)

- Consumption of day D is the index at midnight D+1 minus the index at midnight D, in litres, within a
  segment. A day is local: `day_hours` is 23 or 25 on clock-change days.
- **Gaps are spread evenly.** If k midnights are missing, the total over the k+1 days is divided equally
  (integer litres, truncated towards zero, remainder on the last day) and each day carries
  `spread_days = k+1`. This keeps consumption conserved. No profile-based split: a missing midnight
  almost never has other real data around it, so any other split would be invented from the meter's
  past and would make gap days look normal to the band by construction. The detector excludes spread
  days from the band and judges a gap on its total (#10).
- **Small decreases are kept as they are** (negative consumption down to −10 l) with `decrease = true`,
  not clipped to zero, so that sums stay exact.
- **No upper cap.** Non-domestic meters legitimately reach tens of m³ a day; implausible values are a
  detector concern once meter class is known.

### Interval flow (#7)

- Consecutive valid current readings of the same segment give litres, real elapsed hours (computed in
  UTC, so clock changes are handled) and flow in l/h.
- **Readings less than 1 hour after the previous kept one are skipped** (`TOO_CLOSE`): with a 1-litre
  resolution a 3-minute interval moves by 20 l/h per litre. The interval then runs to the next reading.
- Negative values and decreases follow the midnight rules (`NEGATIVE`, `OUTLIER`).

### Night interval (#8)

- One value per day, measured at 05:00 over 02:00–05:00 local: `window_hours` is 3, but 2 on the spring
  clock-change day and 4 on the autumn one.
- Values ≥ 32,768 are rejected (`OVERFLOW`).
- Values above 9,375 litres are kept with `implausible = true`: that is 3 hours at the maximum flow of a
  DN15 meter (Q4 = 3.125 m³/h), the usual domestic size.

### Daily minimum flow (#8)

- A later reading in a day can be higher than an earlier one (0.2% of pairs): the local minimum rose in
  that interval, so the value is not a pure running minimum. The daily value is the **minimum** of the
  day's readings, the lowest flow the meter reached that day: a leak keeps it above zero.

### Time and availability

- These functions only transform the readings they receive. Point-in-time correctness comes from the
  caller passing only readings available by `as_of` (see `evaluation.md`, to be written).
- Two consequences to keep in mind: consumption of day D exists only once midnight D+1 is available,
  and the outlier rule needs the following midnight, so **the last midnight of a series is provisional**
  and may be rejected when the next one arrives.

## Results on the extraction (#6, 2026-11-03)

| Measure | Value |
| --- | --- |
| Clean midnights | 15,316,275 |
| Rejected: negative / conflicting copy / serial overlap / outlier | 4,408 / 2,083 / 3,983 / 796 |
| Conflicting midnights settled by current readings | 1,464 of 1,766 (83%) |
| Daily consumption rows | 16,041,539, of which 952,682 spread (5.9%) and 20,530 small decreases |
| Days of 23 / 25 hours | 44,635 / 35,426 |
| Meters with 1 / 2 / 3+ segments | 17,669 / 432 / 78 |
| Conservation per meter | exact for every meter |
| Run time, whole history | about 2 minutes |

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

## Testing

- **Regenerated extraction:** Smart Metering is regenerating the files without spurious copies (about a
  week from 2026-11-03). When they arrive, rerun the CSV–Parquet comparison and the `real_data` tests and
  update the pinned counts; the copy rule must still hold for the daily file.

- **Synthetic, per rule:** negative value; consistent copies; conflicting copies resolved by current readings, and unresolvable ones; serial change; 1-litre
  backflow; single spike up and dip down; persistent drop (reset); gaps of 1 and 5 days; clock-change days
  (23 and 25 h, Li windows of 2 and 4 h); readings 3 minutes apart; Li at 32,768 and at 10,000.
- **Properties (Hypothesis):** conservation (sum of daily consumption in a segment equals the index
  difference between its first and last midnight); extra consistent copies never change the result;
  fixed and variable redundancy give identical results; meter independence; no lookahead (removing
  readings after a date never changes values before its provisional last midnight).
- **Real data (`real_data`):** pinned counts of rejections by reason; Li ≤ daily consumption and
  Lmin × 24 ≤ daily consumption in at least 99% of days.

## Open questions

| Question | Who |
| --- | --- |
| Meter size and class (domestic, non-domestic), to set plausibility limits per meter | Aset (open points #21, #25) |
| Why do 13 meters have two transducers active for months or years (e.g. 1830042077, 2330023164 with serials 190218 and 190219)? | Smart Metering (examples sent 2026-11-03) |
| At what time is the daily file published? Egeria needs it early enough to finish before 07:30 (see `../architecture.md`, quality requirements) | Smart Metering (open point #11) |
