# Design: detector and baseline band

Status: approved, implemented; revised 2026-12-22 (daily consumption no longer raises alarms)
Issue: #10 (to be implemented by #11, the interface; #12, #13, #14)

## Goals and non-goals

**Goals.** Turn each meter's daily series (`consumption.md`) into **alarms**: episodes of a likely
hidden leak, each with a start day, the day it is raised, a severity and structured reason codes.

- A `Detector` interface that every model implements: the series as known at `as_of` in, day
  scores and alarms out. The thesis backtest and the daily product job call the same function.
- The **rolling band** μ ± kσ per meter and signal, 60 days, with episode days and values above
  the band kept out of it (#12): the baseline that the thesis measures against the letters, which
  is what Aset does today.
- **Cold start**: a population profile for meters with little history, shrinking to the meter's
  own band, with a `generic_profile` flag (#13).
- **Severity and reason codes** on every alarm, as enums and numbers; no text (#14).

**Non-goals.** Ranking alarms against a daily budget, matching them to labels and computing metrics
(`evaluation.md`, #15); replaying the series under data delay (the caller passes what is known by
`as_of`); what happens to an alarm after it is raised (notified, reminded, closed: the
verification side, see *After the raise*); telling a growing leak from a constant one and catching
slow ramps early (M3, once the evaluation shows they matter); anomalous consumption without
continuous flow (a filled pool, a garden): never an alarm, see *After the raise*; the regulation's
double rule, which settles bills after a leak instead of finding one (*Alternatives*); advanced
models.

## Facts this design rests on

Measured on 2026-11-17 on the labels of both years (`data/labels/labels_claude.parquet`, letters up to
2025-09 reviewed by Marco; `data/labels/labels_tecnici.parquet`, the technicians' year to 2026-09): 574
hidden-leak episodes (*Rottura tipica occulta*) and 311 constant ones (*Rottura costante*) with a
start date. Episodes still open on 2026-09-30 end there.

| Fact | Hidden (occulta) | Constant |
| --- | --- | --- |
| Episode length, days (10th / median / 90th percentile) | 18 / 60 / 206 | 4 / 13 / 73 |
| Letter sent after the leak started, days (10th / median / 90th) | 6 / 31 / 119 | 0 / 4 / 25 |
| Share of episode days with min flow above zero, median episode (10th percentile episode); 430 and 241 episodes with min flow | 98% (89%) | 91% (50%) |
| Meters with min flow above zero on more than half of the 60 days before the leak | 22% | 21% |
| Min flow in the first week (median), against 0 before | 9.25 l/h | 43 l/h |
| Daily consumption in the first week, against the 60 days before (medians) | 731 against 371 l | 2,049 against 356 l |
| First week above the 60 days before by more than 3σ: night litres / daily consumption | 54% / 35% | 78% / 76% |

The night interval reacts to a hidden leak more than daily consumption does (median z 3.5
against 1.9 in the first week), and the minimum flow almost never drops to zero during one. Marco's
domain rule (2026-11-15): a leak loses water continuously, so a minimum flow at zero means the
water stopped, which is consumption, not a leak; a day with zero consumption in all (meter closed,
house empty) is a neutral pause.

Measured on the whole extraction (2023-01-01 to 2026-09-30, 1,369 days), daily min flow and night
interval from `consumption.py`, 27 s and 1.1 GB:

| Fact | Value |
| --- | --- |
| Meters with min flow readings | 15,831 of the 18,212 with midnights: 2,381 have none |
| Meters whose min flow is never above zero / above zero on more than half their days | 9,743 / 788 |
| Runs of consecutive days with min flow above zero, on meters usually at zero: ≥ 3 / 7 / 14 days | 26,546 / 11,318 / 4,577 (19.4 / 8.3 / 3.3 starts a day) |
| Meters with a zero night interval on more than half / 90% of nights | 12,080 / 4,074 of 18,212 |

Measured on 2026-11-17 with a prototype of the walk (Python, per meter) on the 1,188 meters with a
letter, on the 564 hidden leaks starting after the first 75 days of history, k = 3, window 60. An
"alarm outside the labels" is raised on a meter with no labelled episode around it: a false alarm
or an unreported leak, so an upper bound of the false ones.

| Variant | Hidden leaks raised | Days from start to raise (25th / median / 75th) | Raised before the letter | Alarms outside the labels, per meter-year |
| --- | --- | --- | --- | --- |
| Run days enter the band if the run turns out a blip (first draft) | 414 | 7 / 10 / 18 | 317 | 0.15 |
| No value above its band ever enters it (this design), 7 days | 463 | 6 / 9 / 17 | 374 | 0.32 |
| Same, raised after 3 to 7 days by lost volume (≥ 2,000 l, this design) | 500 | 4 / 7 / 14 | 437 | 0.55 |
| Same, 2 to 7 days, ≥ 1,000 l | 509 | 2 / 6 / 13 | 457 | 0.91 |
| Same, 4 to 7 days, ≥ 2,000 l | 494 | 4 / 7 / 14 | 425 | 0.46 |

With a fixed week, leaks losing 1 m³ a day or more are raised a median 10 days after they start;
with the volume rule (3 to 7 days, 2,000 l), 3 days. The price is alarms outside the labels: short
large runs (a refill, a tap left running for a few days) now reach the minimum. The letter meters are not the population, so these rates compare variants; they are not a
forecast of the daily alarm count, which `evaluation.md` measures.

Continuous flow alone, held for a week, already starts about 8 runs a day across the population,
within Aset's budget of about 20 alarms a day, but it is blind on the 788 meters that always have
some flow, on the 22% of leaks that start on top of an existing flow, and on the 2,381 meters
without min flow. A band per signal covers those cases and reduces to the continuity rule on a meter
whose minimum flow is usually zero.

Measured on 2026-11-17 on Aset's register of active supplies (`data/raw/17-11-2026.xlsx`, one row
per meter, read by column; it holds customers' names and addresses): 18,179 of the 18,214 meters
in the extraction have a customer type (*tipologia utilizzo*), household size and estimated annual
consumption. Daily consumption below is the meter's L1 range over its days, a rough figure that
register steps inflate on a few meters.

| Customer type | Meters | Daily consumption, l (median / 90th) | Min flow above zero on most days | Meters with a letter |
| --- | --- | --- | --- | --- |
| Domestico residente | 11,902 | 289 / 560 | 3% | 5.8% |
| Domestico non residente | 3,289 | 126 / 420 | 2% | 5.0% |
| Uso artigianale e commerciale | 1,320 | 113 / 1,587 | 8% | 10% |
| Condominio normale | 939 | 826 / 5,151 | 26% | 8.3% |
| Altri usi uso non domestico | 193 | 6 / 128 | 1% | 3.1% |
| Uso pubblico non disalimentabile | 181 | 2 / 1,900 | 29% | 18% |
| Twelve smaller types (alberghi e campeggi 24, industriale 31, …) and 35 meters without a type | 389 | | | |

Among *domestico residente* meters, daily consumption grows with the household: a median 173 l
for one person, 281 for two, 348 for three, 407 for four. Aset's estimated annual consumption
follows the measured consumption closely (Spearman 0.86), but it is computed from past readings:
a snapshot of today, so using it in the backtest would read the future. The 788 meters that always
have some flow are mostly not condominiums (308 domestic residents, 208 condominiums, 101 shops).
2,006 meters have a contract that started after their first reading: a new customer on the same
meter.

## Interfaces and data contracts

The contracts are in `egeria.core.detector`, the band in `egeria.core.band`; pure, no I/O. Parameters are frozen dataclasses so that a backtest
run can log them as they are.

```python
def detector_input(
    daily: dy.LazyFrame[DailyConsumption],
    night: dy.LazyFrame[NightInterval],
    min_flow: dy.LazyFrame[DailyMinFlow],
) -> dy.LazyFrame[DetectorInput]

class Detection(NamedTuple):
    scores: pl.DataFrame              # detector-specific, one row per meter and day
    alarms: dy.DataFrame[Alarms]

class Detector(Protocol):
    @property
    def name(self) -> DetectorName: ...     # enum: band; later models add to it
    def detect(
        self,
        inputs: dy.DataFrame[DetectorInput],
        meters: dy.DataFrame[MeterProfile],
        as_of: date,
    ) -> Detection: ...

@dataclass(frozen=True)
class BandDetector:                 # implements Detector, name "band"
    window: int = 60                # eligible days in a band
    k: float = 3.0
    persistence: int = 7            # days above the band before an alarm, whatever the loss
    persistence_min: int = 3        # earliest raise, for a large loss
    fast_volume_l: float = 2000.0   # estimated litres lost over the run that raise it early
    end_after: int = 3              # days back within the band that end an episode
    prior_days: int = 7             # cold start: own days at which own band and profile weigh the same
    profile_min_meters: int = 30    # full bands a population profile needs, per type or overall
    floor_consumption_l_day: float = 10.0
    floor_night_l_h: float = 1.0
    floor_min_flow_l_h: float = 1.0
```

`detect` takes a collected frame: the band is a walk over days (see *Running it*), and its input is
narrow (16 M meter-days × 6 columns). It ignores rows after `as_of`; which rows are known by `as_of`
is the caller's business, as for the consumption series.

| Schema | Columns |
| --- | --- |
| `DetectorInput` | `meter_id`, `day`, `consumption_l_day` (Float64, null if missing or not usable, below), `spread_days` (Int16, null with it), `night_l_h` (Float64, null if missing or implausible), `min_flow_l_h` (Float64, null if missing) |
| `MeterProfile` | `meter_id`, `customer_type` (String, null if unknown), `people` (Int16, null if unknown), `contract_start` (Date, null if unknown); written by an adapter that reads only these columns of the register into `data/meters.parquet` |
| `BandScores` | `meter_id`, `day`; for each signal `consumption`, `night`, `min_flow`: `<signal>_mean`, `<signal>_upper` (Float64, null before the band exists), `<signal>_above` (bool) and `<signal>_use` (enum `IN_BAND`: entered the band, which a value above a band still mixed with the profile can do; `ABOVE`: above it, kept out; `HELD`: in an episode, or in a run still open at `as_of`, kept out; `GAP`: a spread day, never in the band; `MISSING`: null in the input; `PAUSE`: a neutral day, kept out), so that the values behind any band can be selected without replaying the walk; `continuous` (bool), `state` (enum `NEUTRAL`, `WITHIN`, `ABOVE`, `EPISODE`), `generic_profile` (bool: a value of the day was scored against a band mixed with the profile) |
| `Alarms` | `meter_id`, `detector` (enum `band`; later models add to it), `start` (first day of the episode), `raised_day` (day whose data completed the rule), `end` (null while open at `as_of`), `reason` (main reason code), `reasons` (list of reason codes above at raise), `value`, `band_mean`, `band_upper` (Float64, of the main reason's signal, median over the days up to the raise), `days_above` (Int32), `severity_l_day` (Float64), `excess_l` (Float64, up to `end` or `as_of`), `generic_profile` (bool: some day of the run up to the raise was), `customer_type` (String, null if unknown) |

Reason codes: `MIN_FLOW_ABOVE_BAND`, `NIGHT_ABOVE_BAND`. Main reason: the first of them, in that order, that holds at the raise. The UI turns
a code and its numbers into a sentence ("minimum flow 12 l/h for 9 days, usually 0–3").

## Design

### Signals

Each meter and day has three signals with a band, each in a unit that does not depend on the length of
the day. **Only night and min flow raise alarms** and count in the loss (decision log, 2026-12-22).
Consumption keeps its band in the scores, for the charts and to study it as a confirmation
(`../detector-ideas.md`, idea 9), and tells a closed meter (*Neutral*):

| Signal | Value | Not used (null) when |
| --- | --- | --- |
| Consumption | `consumption_l × 24 / day_hours`, l/day | `step` or `flagged` (`consumption.md`); spread days get their spread value |
| Night | `litres / window_hours`, l/h, the mean flow between 02:00 and 05:00 | `implausible`, or no reading |
| Min flow | `min_flow_l_h` | no reading |

Register steps carry phantom volume and flagged transducers have unreliable drops, so their days
leave the consumption signal only; night and min flow are separate readings and stay.

### The band

For each meter and signal, the band on day D is built from the last `window` **eligible** values
before D (D itself never in its own band):

- mean μ and standard deviation σ of those values;
- the upper edge is μ + k · max(σ, floor). The floor stands for the resolution (10 l a day, 1 l/h)
  and is what handles near-zero consumers (σ ≈ 0, `architecture.md`, risks): on a meter whose
  minimum flow is always zero the band ends at 3 l/h, so a slow drip of 1–2 l/h does not alarm
  until it grows, which is the priority (hidden leaks grow);
- a value is **above** the band when it is above the upper edge. Only the upper side matters: a
  leak adds water.

A value is eligible when it is not null, is not a spread day (a gap is judged on its total, below,
and never builds the band; agreed on #10, 2026-11-03), is not above its own band (unless the band
is still mixed with the profile, *Cold start*), and its day is
not in an open run or episode (below). Each signal decides for itself: on a blip day the signals
that stayed within their band enter it, the one above does not. Without this rule the days of a
blip (a refill, a few days with a tap left open) enter the band after the run breaks, and a leak
that follows soon after hides inside the widened band (*Facts*: 414 hidden leaks raised against
463). The window counts eligible values, not calendar days: during a long episode the
band keeps the last 60 normal values instead of emptying.

**Gaps.** A spread gap is one measurement: its mean (the total over its days, divided evenly) is
compared with the consumption band once, on its last day. Min flow and night are usually missing
too (the whole packet is missing), so its days are neutral (below): a leak across a gap is neither
extended nor broken by it, and its run goes on after the gap.

### Days, runs and episodes

Each meter-day is one of four states:

- **Neutral**: neither a min flow nor a night reading (nothing to tell a leak from use), or a whole
  day of zero consumption (meter closed, house empty, holidays). It neither extends nor breaks a run or
  an episode, and its values stay out of the bands (`PAUSE`).
- **Above**: continuous flow, and night or min flow above its band. **Continuous flow** means min
  flow above zero; on a day without a min flow reading (and on every day of the 2,381 meters
  without one), night flow above zero, a weaker proxy since any use between 02:00 and 05:00 counts.
  Irrigation is the main case: it is not a continuous flow (the system stops between cycles), so
  min flow tells it from a leak, but it usually runs at night, so on night flow alone it looks
  like one. It repeats at about the same volume every day, a pattern a later model could match;
  the baseline does not.
- **Within**: anything else: neither signal above the band, or night above with the minimum flow at
  zero (use, not a leak).
- **Episode**: an above or within day inside an open episode.

A **run** is a sequence of above days not broken by a within day. Its days are held back from
every band while it lasts. If a within day comes first, the run is a blip: its values within their
band enter it from then on, those above never do. The run becomes an **episode** on the first day
that either

- the run is `persistence` days long, or
- the run is at least `persistence_min` days long and its estimated loss so far (the sum of the
  daily severity, below) reaches `fast_volume_l`.

`start` is the run's first day, `raised_day` the day the rule held, and an alarm is emitted. A
large loss (2,000 l reached in 3 days is about 700 l a day) is raised on the third day; a small one
waits the full week, which costs little since it loses little. While an episode is open no day enters any
band, so a leak never becomes normal. The episode ends at the first of `end_after` within days in
a row (`end` is that day); those within days then enter the bands.

Values that were held back enter the band after the day that decides their fate is scored: a
blip's values after the within day that breaks the run (and before that day's own values), an
episode's last within days on the day that ends it. So the band on day D is made of the last
`window` values marked `IN_BAND` that entered before D.

A leak that goes on for months is one alarm, not one a day. Persistence costs between
`persistence_min − 1` and `persistence − 1` days of delay; against a letter that today comes a
median 31 days after a hidden leak starts, that is cheap, and it drops the one- and two-day episodes
that Aset does not want flagged.

### Severity

`severity_l_day` estimates the water lost per day at the raise: the largest excess over the band
upper edge of night and min flow, as litres per day (× 24),
median over the days up to the raise. The daily value, summed over the run, is what the volume rule
of persistence reads. Min flow is the floor of a leak's flow, and the excess is over the upper edge,
not the mean, so the estimate is a lower bound of the loss. `excess_l` adds the same estimate over
the episode's days. Ranking by lost litres puts large losses first, the other priority; ranking itself is `evaluation.md`'s.

### Cold start (#13)

A meter with n < `window` values in the band of a signal uses a mix of its own band and a
**population profile**: μ = w · μ_own + (1 − w) · μ_pop, σ² = w · σ²_own + (1 − w) · σ²_pop, with
w = n / (n + `prior_days`), so the meter's own values weigh as much as the profile after 7. From
n = `window` on the band is the meter's own alone. `generic_profile` marks a day on which a night
or min flow value was scored against a mixed band, and an alarm whose run had such a day.

The profile on day D, per signal and **customer type** (*tipologia di utenza*, from Aset's meter
register), is the median of μ and the median of σ over the meters of that type whose band is full
on D − 1: point-in-time. A type with fewer than `profile_min_meters` (30) such meters, or a meter
without a type, uses the profile of all meters; with fewer than 30 full bands in all there is no
profile, and a meter without a full band of its own is not scored. A new condominium then starts
from condominiums, not from the median house. For min flow and night the median meter sits at
zero, so a new meter starts with the continuity rule at the floor. The type is also on every alarm,
so the evaluation can report and tune by type; per-type parameters (k, floors) wait until it shows
a type behaving differently. The first `window` days of the history only build bands: nothing is
scored before a population profile exists.

**While the band is mixed, values above it enter it too**, on within days and in blips; runs and
episodes still hold theirs back. Without this exception a meter whose normal sits above its type's
profile never learns it: a steady 4 l/h of min flow is above a profile edge of 3 l/h every day, so
none of its values enters, n stays at 0 and the meter stays on the profile for good. Measured on
the whole history with the exception off: 2,748 of 10,184 alarms on a mixed band, 1,627 of them on
meters more than 90 days old, 1,023 on 134 meters. With it (2026-11-18): 932 of 8,802, 234 on meters older than
90 days, 2 meters with 5 or more. A meter with a constant flow from its first day raises one alarm,
a constant leak by Aset's own definition, which stays open while the flow lasts.

The type and the household size are taken as they are in the register today, for the whole
history: they change rarely, and that is an assumption of the backtest. The household size can
refine the *domestico* profile (median per type and size) if the evaluation shows the type alone
is too coarse. Aset's estimated annual consumption is not used: it comes from past readings and
would leak the future into the backtest.

**A new contract does not restart the bands.** Measured on the 1,683 meters whose contract started
at least 60 days inside their history: median consumption over the 60 days after it is within half
and twice that of the 60 days before on 1,071 (64%); 35 episodes are open on the contract day, 12 of
them still open 90 days later; alarms per 30 days around it stay flat (28, 25, 37 before, 28, 34,
31 after); and 10 labelled leaks span a contract start, which a restart would have closed. The
contract date is often administrative (a *voltura* within the family), so an episode that never
ends is left to the technician's verdict (*After the raise*). `contract_start` stays in
`MeterProfile` for the evaluation to report against.

### Running it

The band is recursive: which days enter it depends on the alarms, which depend on it (decision log,
2026-10-28), and the population profile on D needs every meter's band on D − 1. Polars has no
recursive window, so the walk runs **day by day over all meters at once** in NumPy. Polars sorts the
rows by day, then meter, so each day is one contiguous slice; each signal is a column of those rows,
each meter keeps a ring buffer of its last `window` eligible values with running sums, and every
step of the walk is a vectorised operation on the meters of that day, 1,369 steps in all. A run's
held rows are kept per meter (at most `max(persistence, end_after)`) and enter the band by row
index. This is the second exception to the pipeline rule against Python loops (`CLAUDE.md`, rule
3): the loop is over days, never over meters or rows. Preparing the rows (gap means, continuity,
neutral days) and turning the walk's output back into frames stay in Polars.

Meters are not batched: the population profile reads all of them, and the matrices fit. The daily
product job reruns the walk over the whole history each morning (seconds) instead of keeping state.

### After the raise

The detector says that an episode is open, since when, how large, and whether it has ended; what
Aset does about it is the verification side's (#21, #22) and is recorded here so that the detector
gives it what it needs.

- **Lifecycle.** An alarm is *new* until a technician handles it, then *notified* (the customer was
  told; the alarm moves to an "already alerted" list and leaves the daily list). It comes back as a
  *reminder* when the episode's severity reaches twice the severity at notification, or when it is
  still open T days after it (T to agree with Aset). It is *closed* when the episode ends, or by a
  technician's verdict. A verdict of "not a leak" (a new tenant, a legitimate rise) restarts the
  meter's bands from that day, which is how an episode that never ends gets out of the frozen band.
  The detector supplies the inputs: the open episode, its current severity, `excess_l`, `end`.
- **Background events.** Anomalous consumption without continuous flow (a value above the band on a
  day with min flow at zero) is never an alarm: it does not enter the alarm list, the alarm counts
  or the leak metrics. It can be derived from the scores (`<signal>_above` without `continuous`)
  into a separate background list, consulted when a customer complains about a bill or for very
  anomalous consumption. Too many alerts is what makes Smart Metering's list useless today.

### Time and availability

- Every value on day D is scored against a band built from days before D, and a run or an episode
  on D reads only days up to D. Changing data after D never changes scores or alarm starts and raises
  up to D (property test). An episode's `end` and `excess_l` move as later days arrive.
- The detector scores what it receives. The consumption of D exists once midnight D+1 arrives, the
  night of D at 05:00 on D, and the last 7 days of consumption are provisional (`consumption.md`):
  running the walk again on later data can change recent days, which is why the backtest replays
  `as_of` (`evaluation.md`).

### Parameters

Defaults, and the ranges searched on the first two thirds (#19, `evaluation.md`, *Tuning*). Floors and `end_after` are fixed.

| Parameter | Default | Tuned over |
| --- | --- | --- |
| `window` | 60 eligible days (decision log, 2026-10-12) | 20 to 120 |
| `k` | 3 | 3 to 5, continuous |
| `persistence` | 7 days | 3 to 21 |
| `persistence_min`, `fast_volume_l` | 3 days, 2,000 l | 2 to `persistence` − 1 days, 500 to 5,000 l |
| `prior_days`, `profile_min_meters` | 7, 30 | fixed unless cold start is weak |

## Results

Measured on 2026-12-22 on the whole extraction (`tests/test_band_real_data.py`): 16,072,956
meter-days; time as measured on 2026-11-18, the band with cold start in 54–58 s with a peak of 5.1 GB for the process (the input
frame included; 37–43 s without cold start, whose profile is a median per type each day).

| Result | Value |
| --- | --- |
| Days by state | 11,404,248 within, 4,090,982 neutral, 249,790 above, 327,936 in an episode |
| Alarms | 7,447, 525 still open on 2026-09-30, 958 on a band mixed with the profile |
| Alarms a day, by year, over every day (2023 has bands only after its first 60) | 2.2 / 4.3 / 7.3 / 8.8 |
| Main reason | min flow 4,545, night 2,902 |
| Days above at the raise (25th / median / 75th percentile) | 3 / 7 / 7 |
| Severity at the raise, l a day (25th / median / 75th / 90th) | 88 / 242 / 727 / 2,139 |

**Without consumption (2026-12-22).** The same labels, matched as in `evaluation.md`, data known the next
day, both periods:

| Variant | Alarms | Hidden leaks raised (of 577) | Constant leaks raised (of 314) | New alarms a day since 2025-12 (mean / max; days over 20) |
| --- | --- | --- | --- | --- |
| Three signals | 8,802 | 521 | 248 | 10.4 / 37; 7 of 304 |
| **Night and min flow only** | **7,447** | **521** | **251** | **8.8 / 24; 3 of 304** |

The price is slow ramps. On a synthetic meter at zero, a leak growing 0.5 l/h a day raises on day 13
instead of 9, 0.2 on day 24 instead of 14, and 0.1 never instead of day 23: the band follows it. The
labelled leaks do not show the loss, but nobody would have labelled a leak that slow.

Against the final labels on 2026-11-18, with three signals (`data/labels/`), episodes starting after the first 75 days of history,
an alarm counted when raised between 14 days before the start and the repair:

| Variant | Hidden leaks raised (of 571) | Median days from start | Before the letter | Constant leaks raised (of 312) | Alarms |
| --- | --- | --- | --- | --- | --- |
| No cold start (#12) | 487 | 7 | 430 | 234 | 8,260 |
| Cold start, values above a mixed band kept out | 518 | 6 | 468 | 247 | 10,184 |
| Cold start as designed | 519 | 6 | 466 | 248 | 8,802 |

The prototype (*Facts*) raised 500 of 564 with a median of 7 days, on the labels before their
final review. These are a sanity check; the evaluation protocol is `evaluation.md`'s.

## Alternatives considered

System-level choices (the band itself, its window and no continual learning) are in the decision
log of `../architecture.md`.

| Alternative | Why not |
| --- | --- |
| Raising on daily consumption too (until 2026-12-22) | 15% more alarms for the same 521 hidden leaks (*Results*) |
| A band on daily consumption only | In the first week of a hidden leak consumption is above 3σ in 35% of episodes, the night interval in 54%, and min flow is above zero on 98% of episode days |
| Continuous flow alone (min flow above zero for a week) | Blind on meters that always have some flow (788), on leaks starting on top of a flow (22%) and on meters without min flow (2,381); the band with a floor contains it |
| An alarm per day above the band | A leak of 60 days would be 60 alarms; the budget is about new cases |
| Alarm on the first day above the band | One-day episodes are not wanted; a week of delay is small against today's 31 days |
| A calendar window of 60 days with episode days removed | Empties during an episode longer than 60 days, the median hidden leak |
| Keep values above the band out of it during cold start too | A meter whose normal is above its type's profile never leaves cold start: 1,627 alarms on meters more than 90 days old against 234 (*Cold start*) |
| Restart the bands on a new contract | Consumption does not change at most contract starts, and a restart closes real leaks (*Cold start*) |
| Let blip days enter the band once the run breaks (first draft) | A blip widens the band and a leak soon after hides in it: 414 hidden leaks raised against 463. Keeping values above the band out truncates it at μ + kσ, which narrows σ a little; measured, alarms outside the labels go from 0.15 to 0.32 per meter-year |
| A fixed persistence of 7 days | Large leaks wait as long as drips: a median 10 days to raise one losing 1 m³ a day, against 3 |
| The regulation's double rule (mean daily consumption at least twice that of the same period in the two previous years) as the reference detector | It is the relief rule for billing after a leak is repaired (ARERA, delibera 218/2016/R/idr, Annex A, art. 19), over the bill's period, not a detection rule; it needs two years of history and reacts to a hidden leak only once it doubles the mean |
| CUSUM or EWMA on the minimum flow, for slow ramps | A slow leak takes months to lose much; adding a second model before the evaluation shows that late slow leaks matter risks tuning to the labels |
| Robust band (median and MAD) without exclusions, pure Polars | Not recursive and cheaper, but a leak becomes normal after half a window; a candidate for M3 if the baseline is weak |
| Log of consumption, a band per weekday | More to explain before the simple band is measured; M3 if needed |
| Walk per meter in Python, as the drop rule does | 16 M iterations in Python instead of 1,369 vectorised steps; and the population profile needs all meters on each day |
| Shrinkage forever (w never reaches 1) | Every meter would depend on every other one forever, breaking meter independence |
| Aset's estimated annual consumption as the cold-start prior | Follows real consumption well (Spearman 0.86) but is computed from the readings: a snapshot of today would leak the future into the backtest; usable in the product later |
| Night-flow continuity without matching daily patterns (irrigation) | Accepted for the baseline: night irrigation passes the proxy on the 2,381 meters without min flow; a repeating-pattern model is M3 |
| Population profile as an upper quantile of consumption | Fewer alarms for large new users, but one more choice to defend; the flag and a separate report of flagged alarms come first |

## Testing

- **Synthetic, band:** a step in min flow from 0 to 10 l/h raises after `persistence` days with
  `MIN_FLOW_ABOVE_BAND`, `start` on the step; a slow ramp raises once it crosses the band and the band
  stays frozen during the episode; a one-day spike, and a small run of `persistence − 1` days, raise
  nothing and stay out of the band while the within days around them enter it; a run losing
  `fast_volume_l` in `persistence_min` days raises on that day, one losing it in 2 days waits for
  day `persistence_min`; on a near-zero consumer (σ = 0) a min flow of 2 l/h stays inside its band and
  raises nothing though consumption is above its own, and 5 l/h raises; consumption above the band
  with min flow at zero raises nothing; zero-consumption days in the
  middle of an episode keep it open; `end_after` within days end it; a 5-day gap
  in a leak neither extends nor breaks its run; step and flagged days leave consumption out but not min flow; clock-change days give the
  same signal values as 24-hour days for the same flow.
- **Synthetic, cold start:** a new meter starts on the population profile of its type with
  `generic_profile`, the weights move as `n / (n + 7)`, and the flag switches off at `window`
  values; a meter without a type or of a type with few meters uses the profile of all; nothing is
  scored before enough full bands; a leak on a new meter raises with the flag; a new meter with a
  steady flow above its profile and some quiet days learns its own band without alarms, and one
  with a constant flow raises once.
- **Band from its values:** on every day past cold start, `<signal>_mean` equals the mean of the
  last `window` values marked `IN_BAND` that entered before it (*Days, runs and episodes*).
- **Properties (Hypothesis):** no lookahead (changing or removing rows after D never changes scores,
  alarm starts and raises up to D); meter independence for meters past cold start (changing another
  meter never changes their scores); a series within its band never alarms; adding neutral days never
  changes alarms.
- **Real data (`real_data`):** whole history in one run, time and peak memory recorded; alarms per day
  by state and reason; share of labelled hidden leaks with min flow above zero on their raise day.

## Open questions

| Question | Who |
| --- | --- |
| Lifecycle: does a reminder go to the technician or straight to the customer; T days after notification; is "twice the severity" the right trigger | Aset (meeting) |
| Growth of the minimum flow over the episode tells hidden from constant leaks (Marco's labelling rule); add it to severity or ranking in M3? | Marco |
| Which window does a min flow reading cover (24 or 48 hours)? It decides which day a continuous flow belongs to (`consumption.md`) | Smart Metering |
