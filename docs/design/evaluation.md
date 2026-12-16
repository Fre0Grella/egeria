# Design: evaluation protocol

Status: approved (2026-12-15, revised 2026-12-16); matching, metrics and review implemented
(#18, `egeria.eval`) and the backtest harness (#17, `egeria.app.evaluation` and `backtest`)

## Goals and non-goals

**Goals.** Measure a detector against what Aset does today, honestly and the same way every time:

- **What it catches:** the share of the leaks found after a letter that the detector raises, how
  soon after the leak starts, and how long before the letter.
- **What it costs:** how many alarms a day the technician gets, and what they are, as far as the
  labels can tell.
- **Fixed before the test:** parameters are tuned on the first two thirds of the history only, by
  a selection rule written here before the test third is looked at; the test third is scored once.
- **Data delay:** every result as a band from the best case (data of a day known the next morning)
  to the worst (three days late).
- The same functions serve the tuning search (#19), the final report (#20) and later the product's
  monitoring.

**Non-goals.** Running the detector (`detector.md`); replaying the arrival of every reading (the
history has no arrival times, *Design*); the alarm lifecycle and reminders (`detector.md`, *After
the raise*); anomalous consumption without continuous flow, which is never an alarm (decision log,
2026-11-17); advanced models (M3), which this protocol will measure the same way.

## Facts this design rests on

Measured on 2026-11-19 with throwaway code, re-measured by the harness on 2026-12-16 and pinned in
`tests/test_evaluation_real_data.py`: the band as implemented (`detector.md`, *Results*: 8,802
alarms on the whole history) and the final labels (`data/labels/`, `eval/labels.py`). The harness
reproduces the counts; three numbers moved, each noted below. The split date is
2025-07-01 (*Split*); a label belongs to the period of its leak start, or of its letter without one.

| Labels | Tune (to 2025-06) | Test (from 2025-07) |
| --- | --- | --- |
| Hidden leaks / constant leaks | 310 / 148 | 297 / 173 |
| … that can be matched (`coverage` = `matched`) | 293 / 142 | 284 / 172 |
| No leak / anomalous consumption / uncertain or unlabelled | 71 / 54 / 11 | 77 / 27 / 2 |
| Source: technicians / Claude / Claude reviewed by Marco / Marco | 1 / 504 / 78 / 11 | 420 / 104 / 44 / 8 |
| Letters a day | 1.2 | 3.0 |

The two periods are labelled differently: the tune period almost entirely by Claude from the charts
(blind agreement with the technicians, kappa 0.62 on hidden leak yes/no, then Marco's review of the
uncertain rows), the test period mostly by Aset's technicians.

| Band, data known the next day | Tune | Test |
| --- | --- | --- |
| Hidden leaks raised | 266 of 293 (90.8%) | 255 of 284 (89.8%) |
| Days from leak start to the alarm (25th / median / 75th) | 6 / 9 / 20 | 4 / 7 / 10 |
| Days from leak start to the letter (median) | 36 | 28 |
| Hidden leaks seen before their letter (of those with a letter) | 90.3% | 87.7% |
| Constant leaks raised | 119 of 142 (83.8%) | 129 of 172 (75.0%) |
| New alarms a day (mean over every day / 95th percentile / max; days over budget) | 4.5 / 11 / 32; 67 | 10.3 / 18 / 37; 29 |
| Meters with data a day (mean) | 9,029 (3,961 on the first day) | 17,826 |
| New alarms a day per 1,000 meters (mean / 95th percentile) | 0.50 / 1.18 | 0.58 / 1.07 |
| … projected to today's 18,000 meters | 9.0 / 21.2 | 10.5 / 19.2 |

With data three days late, the same alarms are seen two days later: hidden leaks seen before their
letter fall to 81.4% (tune) and 82.1% (test), and constant leaks from 45.8% and 60.3% to 29.7% and
39.7% (their letter comes a median 4–5 days after the start).

What moved on 2026-12-16: the tune mean of alarms a day (4.8 was averaged from day 61, when the
first bands exist; now over every day); seen before the letter in the tune period (1–2 points
lower: the budget of one alarm per 1,000 meters binds on 67 tune days, against 7 with a flat 20,
and the queue adds delay; the test period is unchanged); and 14 / 24 alarms moved into `LEAK` from
the other labelled categories (an alarm now falls in a leak by its raise day, as *Matching* says).

**What the alarms are.** Of the 8,802 alarms, only those near a label can be judged:

| Alarm raised | Tune | Test |
| --- | --- | --- |
| During a labelled leak (14 days before its start to its end) | 457 | 470 |
| Near a letter labelled no leak / anomalous consumption / uncertain | 24 / 15 / 9 | 53 / 12 / 1 |
| On a labelled meter, away from its labels | 864 | 772 |
| On a meter that never had a letter | 2,707 | 3,418 |

About 90% of the alarms fall where no label says anything. The letters measure what the detector
catches of what Aset found; they cannot say how many of the other alarms are real leaks the
current process missed and how many are false. Hence the review sample (*Precision*).

**Matching tolerance.** A label's start is read from a chart and can be a few days late. Hidden
leaks raised, tune / test, by how early before the labelled start an alarm still counts: 261 / 247
at 0 days, 264 / 249 at 7, 266 / 255 at 14, 269 / 260 at 30, 272 / 273 at 60. From 30 days on the
gain comes from alarms raised well before the start, which are more likely earlier, separate
episodes on the same meter.

**Labelled negatives.** Alarms raised from 60 days before to 14 days after a letter: 74% of hidden
leak letters, 80% of constant leak letters, 34% of no leak letters, 27% of anomalous consumption
letters. A letter labelled no leak was sent because Smart Metering saw something; a third of them
also get an alarm from the band.

## Interfaces and data contracts

All in `egeria.eval`, pure, on Polars frames; the backtest harness that wires them with the
adapters and MLflow is in `egeria.app` (#17).

```python
# eval/matching.py
@dataclass(frozen=True)
class Protocol:
    history_start: date = date(2023, 1, 1)
    split: date = date(2025, 7, 1)        # first day of the test period
    history_end: date = date(2026, 9, 30)
    tolerance_days: int = 14              # an alarm this early before a leak's start still counts
    delays: tuple[int, ...] = (1, 3)      # days from a day to when its alarm is seen
    budget_per_1000: float = 1.0          # alarms checked a day per 1,000 meters with data
    tariff_eur_m3: float = 3.0            # placeholder until Aset gives the real values
    check_eur: float = 1.0                # placeholder: from an estimated hourly wage
    negative_window: tuple[int, int] = (60, 14)  # days before / after a letter, for negatives

def match(alarms: Alarms, labels: LabelCoverage, min_flow: pl.LazyFrame,
          protocol: Protocol) -> Matches   # min_flow: meter_id, day, min_flow_l_h
def show(alarms: Alarms, delay: int, meters_active: pl.DataFrame,
         protocol: Protocol) -> ShownAlarms  # meters_active: day, meters

class Matches(NamedTuple):
    leaks: LeakMatches                    # one row per label
    alarms: AlarmMatches                  # one row per alarm

# eval/metrics.py
def metrics(matches: Matches, shown: ShownAlarms, meters_active: pl.DataFrame,
            protocol: Protocol) -> Metrics   # point estimates, for the delay of `shown`
def bootstrap(matches: Matches, shown: ShownAlarms, protocol: Protocol,
              resamples: int = 1000, seed: int = 0) -> Intervals  # label metrics only

# eval/review.py
@dataclass(frozen=True)
class GroupCuts:                          # frozen in data/labels_work/group_cuts.json
    severity_l_day: tuple[float, float]   # terciles
    duration_days: float                  # median

def group_cuts(alarms: AlarmMatches, protocol: Protocol) -> GroupCuts
def review_sample(alarms: AlarmMatches, cuts: GroupCuts, sizes: Mapping[str, int],
                  seed: int, protocol: Protocol) -> ReviewSample
def review_precision(alarms: AlarmMatches, verdicts: Verdicts, cuts: GroupCuts,
                     protocol: Protocol) -> GroupPrecision
def estimate(matches: Matches, shown: ShownAlarms, precision: GroupPrecision,
             verdicts: Verdicts, cuts: GroupCuts, protocol: Protocol) -> Metrics
```

Frames are `dy.DataFrame[...]` of the schema named. `estimate` refuses to run without a judged
verdict (before the first session there is no precision). The Smart Metering comparison is #20's.

| Schema | Columns |
| --- | --- |
| `ShownAlarms` | the `Alarms` columns, `delay` (Int8), `seen_day` (Date: `raised_day` + delay, later when the budget is full), `rank` (Int32, by severity within the day it was raised) |
| `LeakMatches` | the `LabelCoverage` columns, `period` (enum `tune`, `test`), `alarms` (Int32: in its leak window, or a negative's window), `first_raised`, `first_start` (Date: the first alarm and its key, null if missed), `rate_l_day` (Float64: median min flow over the leak × 24) |
| `AlarmMatches` | the `Alarms` columns, `period`, `category` (enum `LEAK`, `NO_LEAK`, `ANOMALOUS_CONSUMPTION`, `UNCERTAIN`, `LABELLED_METER`, `UNLABELLED_METER`), `label_kind` (the matched label's kind, null without one) |
| `ReviewSample` | `draw` (order of review, random across groups and periods, so a session that ends early is still a random sample), `meter_id`, `start` (the alarm's key), `period`, `group`, `group_size` (in its period) |
| `Verdicts` | `meter_id`, `start`, `end` (the reviewed alarm's span, to lend its verdict to overlapping alarms of other runs), `session` (Int8), `verdict` (enum `HIDDEN_LEAK`, `CONSTANT_LEAK`, `TOO_SMALL`, `ANOMALOUS_CONSUMPTION`, `FALSE_ALARM`, `UNCERTAIN`: the review app's six buttons), `reviewed_on` (Date), `source` (the `LabelSource`), `note` |
| `GroupPrecision` | `group`, `group_size` (Int32), `reviewed`, `leaks`, `too_small`, `not_leaks`, `uncertain` (Int32), `precision`, `low`, `high` (Float64: Wilson 95%) |
| `Metrics` | `period`, `delay` (Int8), `metric` (String), `group` (String: a kind, a source or `all`), `value` (Float64), `n` (Int32: the count it is computed on) |
| `Intervals` | the `Metrics` keys, `low`, `high` (Float64: the 2.5th and 97.5th percentiles of the resamples) |

`Metrics` is long so that a run logs it to MLflow as it is and a report pivots it; every metric
carries the count it rests on.

The verdicts are data, not experiments: the review app writes them straight in the `Verdicts`
schema (Italian buttons, English values) to `data/labels/verdicts.parquet`, and a run logs only
the file's hash. `GroupCuts` are frozen in `data/labels_work/group_cuts.json`.

A run is configured by two frozen dataclasses, the detector's own (`BandDetector`) and `Protocol`,
logged to MLflow with `dataclasses.asdict`: configurations come from code (the baseline, Optuna's
trials), never from files to parse, so Pydantic is not needed here.

## Design

### Split

Chronological, as fixed in the decision log (2026-10-12): the test period starts on 2025-07-01,
two thirds of the 1,369 days of history. A label belongs to the period of its leak start (of its
letter when the start is unknown), an alarm to the period of its raise. The detector always runs
over the whole history up to `as_of`, so test-period alarms are raised with bands built from the
tune period, as they would be in production.

**What saw which period.** The parameters (the search, *Tuning*) are chosen on the tune period
only. The model's rule changes are not: the first review session samples both periods (Marco,
2026-12-16: the test period is the most recent and closest to today, so its labels matter most for
a good model). The thesis says so: the parameters were fitted on 2023-01 to 2025-06 and scored on
2025-07 to 2026-09; the rule changes were informed by reviews of both periods.

The two periods differ in more than time: the test period has twice the meters with data (9,029
a day against 17,826, as meters were installed), twice the letters a day, and labels from the technicians instead of
Claude. Every metric is reported per period and per label source, so a difference can be traced to
the labels rather than the detector.

### Visibility and data delay

The history has no arrival times (risk register). The walk has no lookahead (property-tested), so
one run over the whole history gives, for every day, the alarms a run on that morning would have
given with complete data. With delay d an alarm raised on day D is **seen** on D + d: d = 1 is the
best case (the midnight that closes D arrives on D + 1), d = 3 the worst (about 95% of midnights
within three days, Smart Metering). Every metric is computed for both. The model ignores the days
partly delivered by `as_of`, which a full replay would see as missing: a uniform delay is an
approximation, stated as such.

### Budget

A technician checks `budget_per_1000` alarms a day per 1,000 meters with data that day (about 18
today), so the budget follows the fleet: a flat 20 a day would hardly bind in the tune period, when
half today's meters had data, and the tune-period delays would be too optimistic. On a day with
more alarms, the alarms raised that day are ranked by `severity_l_day` and the overflow is seen on
the next days, in rank order, before that day's new ones; the delay this adds counts in the
detection delay. The current band gives 1.20 (tune) and 1.07 (test) alarms per 1,000 meters on the
95th-percentile day (*Facts*), so the queue binds on more than 5% of days. The budget is about new
alarms; reminders of open episodes are the product's (`detector.md`, *After the raise*).

### Matching

- **A leak** (`hidden_leak` or `constant_leak` with `coverage` = `matched`) is **raised** when an
  alarm on its meter is raised from `tolerance_days` before its start to its end (`leak_end`, or the
  end of history while still leaking). The first such alarm is its detection; more than one counts
  as fragmentation, an extra load on the technician.
- **An alarm** gets the category of the label it falls in: `LEAK` during a leak as above; `NO_LEAK`,
  `ANOMALOUS_CONSUMPTION` or `UNCERTAIN` from `negative_window` before to after a letter with that
  label; otherwise `LABELLED_METER` on a meter with some label, `UNLABELLED_METER` on one without.
  When an alarm falls in two windows, `LEAK` wins.
- Labels that cannot be matched (`no_start`, `start_before_history`, `meter_not_read`) and labels
  without a kind are counted and left out of every rate.

### Metrics

Per period, per delay, per leak kind and per label source:

| Metric | Definition | Why |
| --- | --- | --- |
| Recall | Leaks raised / leaks | Goal 2: never miss what the current process finds |
| Detection delay | `seen_day` − `leak_start`, quartiles over raised leaks | Earlier is less water lost |
| Before the letter | Raised leaks seen before `sent_on` / raised leaks with a letter; median lead in days | The phone call that replaces the letter |
| Water against the letter | Σ leak rate × days from `seen_day` to `sent_on` (both capped at the leak's end), in m³; negative for a leak seen after its letter or missed | What calling at the alarm saves or loses against today; a lower bound |
| Load | Alarms seen a day: mean, 95th percentile, max, days over budget; per 1,000 meters with data that day | The technician's time; per 1,000 meters so periods with different fleets compare |
| Composition | Alarms by category | What the load is made of |
| Precision, lower bound | `LEAK` alarms / alarms | What the labels alone can show |
| Labelled negatives | No leak / anomalous consumption letters with an alarm in `negative_window` | The only false alarms the labels show |
| Fragmentation | Leaks with more than one alarm | Extra load on one leak |
| Misses | The list of missed leaks, with their source | Read by hand, not averaged |
| Precision, by review | Alarms that are leaks / alarms, estimated per group (*Precision*) | How much of the load is real leaks, the reported and the unreported |
| Unreported leaks found | Estimated leak alarms outside every label, a day, and their water in m³ | What Egeria adds to what Aset already finds |
| Net value | Water saved × `tariff_eur_m3` − alarms × `check_eur`, in € a day | The tuning objective (*Tuning*): one number Aset can read, which prices the load in |

**Leak rate.** A labelled leak's water is priced at its median minimum flow over the leak × 24
(`rate_l_day`): the continuous flow, a lower bound, the same whether the leak was raised or missed,
so a missed leak, which has no alarm and no severity, is priced too. Unreported leaks have no label:
their water uses the alarm's `severity_l_day`.

`metrics` gives point estimates; `bootstrap` gives their 95% intervals on demand (the baseline,
the plateau check, the final report), not in every trial of the search: 1,000 resamples of the
meters with a fixed seed, a meter with several labels resampled whole, since its leaks share
plumbing and data quality. At about 290 hidden leaks per period the interval on recall is about
±3.5 points: differences smaller than that between two configurations are not differences.

**The current process** is the reference row of every table: by definition it raises every
labelled leak, at its letter, with the letters a day as its load. The detector is compared with it
on delay, on leaks seen before the letter, and on load.

### Precision

About 90% of the alarms fall outside every label, and the labels are reliable but incomplete: they
are not a random sample of the real leaks, the small and quickly repaired ones are missing most.
Reviewed by hand, many alarms raised on minimum flow are real leaks nobody wrote about (the customer
repaired before the letter, too small for Smart Metering's fixed threshold, skipped by the manual
check). Precision on the labels alone is a **lower bound**, and it moves with `k` mostly through
unlabelled real leaks, so precision is measured by review (supervisor's advice, 2026-12-09; decision
log).

1. **Curve with the labels as they are:** recall and precision against `k`, the precision/recall
   curve (one point per `k`) and alarms a day. The precision here is the lower bound.
2. **Groups:** the alarms outside a leak or negative label (`UNCERTAIN`, `LABELLED_METER`,
   `UNLABELLED_METER`) are grouped by rules, with the bands set by the data rather than by hand:
   main reason (minimum flow or other) × severity (`severity_l_day` terciles) × duration (`end` −
   `start`, to the end of history while open; below or above the median), so 12 groups. The cuts
   are computed once on the tune period's alarms of the current band (k = 3, *Order of work*) and then
   frozen (`GroupCuts`), so the groups of the second session are the same as the first's. If the
   model stops raising on reasons other than minimum flow (`detector-ideas.md`, idea 1), the groups
   fall to 6.
3. **Random sample per group and period**, reviewed by Marco with a technician (about 30 alarms an
   hour). The first session draws 150: 90 from the tune period and 60 from the test period, at
   least 5 per group in each; the rest of each period's share goes in proportion to group size,
   with the minimum flow groups counted double. The sample is drawn with
   a fixed seed and in a random order (`draw`), so the alarms reviewed when a session ends early
   are still a random sample of each group. Verdicts are the review app's six: hidden leak,
   constant leak and too small are leaks; anomalous consumption and false alarm are not; uncertain
   is ambiguous.
4. **Estimate:** precision per group with a Wilson 95% interval; the whole load's precision is the
   stratified estimate (each group weighted by its size), with its interval from the per-group
   variances, reported next to the lower bound. Too small is a real leak, but not one worth a call:
   precision is given with and without it, and in the net value its small water makes it count for
   little on its own. Uncertain alarms are left out of the estimate but counted per group, and
   precision is given twice, with all of them as leaks and all as not leaks. Combined with the
   `LEAK` alarms it gives an estimate of the whole load: how many alarms a day are leaks, and how
   many of those leaks Aset never wrote about.

**Two review sessions.** The first (both periods, *Split*) finds systematic false alarms (water
softeners, periodic machinery, night flow without minimum flow, a non-resident coming home),
learns what the technicians want, and decides the model changes. The second (test period) is the
final estimate: a fresh
random sample of the improved model's alarms, drawn once with a fixed seed after the tuning is
closed, reviewed blind (without severity and reason). The first session's samples shaped the model,
so they are not independent and stay out of the final estimate; their verdicts are reused as labels
where the alarm still exists.

**Labels from the reviews.** Verdicts confirmed by the technicians, leak and not a leak, are added
to the labels with a source column. **Recall is computed on the original labels** (what Aset found);
**precision on the extended labels.** Extended labels exist only for alarms the detector raised, so a
recall on them is optimistic by construction. Leaks missed by both Aset and the detector stay
unknown, and the thesis says so.

**Precision of a configuration nobody reviewed.** The search (*Tuning*) tries about 150
configurations, and none can be reviewed one by one. Each configuration's alarms fall into the same
groups (`GroupCuts` are frozen), so its precision is estimated from the reviewed groups' precision,
weighted by its own alarms per group; an alarm that overlaps a reviewed one (same meter,
overlapping period) takes its verdict instead. This assumes a group's precision does not depend on
the parameters. The second session tests it: its fresh sample of the frozen model gives the group
precisions again, and a group that moved outside the first session's interval is reported.

**Which `k`.** Never below 3, since the model is already too sensitive to small leaks; the search
covers 3 to 5. The label-only curve (step 1) spans 2 to 5: it is cheap and shows the trade-off.

**Smart Metering's log.** Marco has the complete log of the fixed-threshold rule (*Consumo
Anomalo*: 02:00–05:00 volume over 90 L, 200 L from 2025-12). It is the reference system of the
thesis and of the report to Aset, scored with `smart_metering` on the same periods: episodes a day
to check, the share that last one day or have minimum flow at zero, letters caught and how early,
technician hours and €; and, from the labels and the review, leaks Egeria finds that the rule never
flagged and labelled leaks the rule flagged that Egeria misses. The rule's recall on the letters is
100% by construction, since the letters come from its log: Egeria's comparison is on load, delay
and the leaks the rule never flagged. The log is neither a label set (most of its episodes are
blips) nor part of the review sample (Marco, 2026-12-15: review time goes to Egeria's alarms).

### Tuning (#19)

On the tune period only, with d = 3 (the worst case, so the choice holds when data are late).

**Search.** The parameters are continuous or nearly so, so a grid is the wrong tool: an Optuna
search (TPE, about 150 trials, about a minute each, so a night) over

| Parameter | Range |
| --- | --- |
| `k` | 3 to 5, continuous |
| `window` | 20 to 120 eligible days |
| `persistence` | 3 to 21 days |
| `persistence_min` | 2 to `persistence` − 1 days |
| `fast_volume_l` | 500 to 5,000 L, log scale |

Each trial is an MLflow run with its configuration, data hash, hash of the labels and the
verdicts, and git version. Optuna joins MLflow in the `experiments` group.

**Objective: net value in € a day.** Egeria is valued as a **replacement** of today's process
(Aset calls from Egeria's alarms instead of Smart Metering's log), so water is counted against the
letter:

- a labelled leak seen before its letter saves its rate (*Metrics*) × days from `seen_day` to
  `sent_on`; seen after it, the same product is negative: calling later than today wastes water;
- a labelled leak Egeria misses loses its rate × days from `sent_on` to `leak_end`, a lower bound
  (without a call it could have lasted longer);
- a leak nobody wrote about saves severity × days from `seen_day` to the end of its episode (the end
  of history while open), weighted by its group's estimated precision;
- a leak with several alarms counts its water once, at the first; every alarm costs a check.

The water times `tariff_eur_m3`, minus the alarms seen times `check_eur`, is the net value. Recall alone always prefers the lowest
`k`; the net value prices the load in, so it picks the alarm count itself. The euros are
placeholders until Aset gives the tariff it loses and the real cost of a check (Marco will ask).
The load is reported for every trial against the budget (*Budget*), as a reference line, not a
filter (Marco, 2026-12-15: find the best model first, then look at how many alarms it gives).

**Choice: the plateau, not the peak.** Recall carries about ±3.5 points of noise, so neighbouring
trials that differ by less are the same. The chosen configuration is the centre of the region
whose net value is within the bootstrap interval of the best, read from a sensitivity plot (net
value against each parameter); hidden-leak recall must not fall below the default's by more than
its interval. The choice and the reason are recorded in `detector.md`.

Before the first session there is no precision to estimate, so a search then only maps recall
against load.

### Order of work

1. Stratified sample of the current band (k = 3) in the review app, 90 tune and 60 test alarms;
   `GroupCuts` frozen on the tune period's.
2. First review session on both periods, with the questions for Aset (budget, what is worth a
   call, how leak starts are reconstructed). Its systematic false alarms decide the model changes
   (`detector-ideas.md`), each revising `detector.md` first. Meanwhile: matching and metrics (#18)
   and the backtest harness (#17).
3. The search (#19) on the changed model, with the first session's group precisions; the model is
   frozen.
4. Second review session: a fresh sample of the frozen model's test-period alarms, drawn once,
   reviewed blind.
5. Final run (#20): the test period scored once, recall on the original labels, precision by
   review, the Smart Metering comparison.

### Running it

The detector runs once per configuration over the whole history (about a minute); matching and
metrics run on the alarms (seconds). The detector input (readings to daily series, about two
minutes, independent of every band parameter) is built once per version and cached as Parquet in
`data/cache/`, named by the hash of the readings and of the code that builds it (`core/` and the
extraction adapter); every run, every trial and the review app reload it. A run is tagged with that
version and logs its time and peak memory (the first whole-history run, building the cache: 128 s,
8.0 GB; later runs from the cache: 47 s, 5.3 GB). The
backtest harness (#17) takes the two dataclasses, runs the detector, computes `Metrics` for both
delays and logs everything to the local MLflow. Runs score the tune period only; a run with
`final=True` also scores the test period and is tagged `final` (#20).

## Alternatives considered

| Alternative | Why not |
| --- | --- |
| Replay each day with only the data that had arrived | The history has no arrival times; with no lookahead, one run plus a delay gives the same alarms on complete data, in a minute instead of hours |
| Precision from the letters (alarms near a leak label / all alarms) | 90% of alarms fall where no label says anything: it would count every leak Aset never wrote about as false |
| Point-wise metrics (per day above the band) | An alarm is an episode; Aset counts cases, not days |
| A tolerance of 30 or 60 days before the start | The extra matches are mostly alarms well before the start, likely separate episodes |
| Random or per-meter split | Sees the future (decision log, 2026-10-12) |
| Tuning on both delays, or on the best case | A choice that holds only with timely data would fail on late days |
| F1 or recall to tune on | F1 needs a precision the labels cannot give; recall alone always prefers the lowest `k` |
| Load as a hard limit on tuning | It would choose for Aset before seeing what the extra alarms are worth; the net value prices them, and the load is reported |
| A grid over the parameters | `k` and the fast-raise volume are continuous; a grid fine enough is too slow, a coarse one misses the plateau |
| Smart Metering's log as labels | Its letters come from it, and most of its episodes are one-day blips or have minimum flow at zero |
| Smart Metering's episodes in the review sample (pooled recall) | More review time for a relative recall; the time goes to Egeria's own alarms |

## Testing

- **Hand-built cases, matching:** an alarm on a leak's start, 14 days before it, 15 days before it,
  on its end, after it; two alarms on one leak; a leak still open at the end of history; an alarm
  in a leak window and a no-leak window at once; labels that cannot be matched left out of every
  rate.
- **Hand-built cases, budget:** with 20,000 meters with data, 25 alarms on one day are seen 20 that
  day and 5 the next by severity; the next day's own alarms come after them; with 10,000 meters
  the same day sees 10.
- **Hand-built cases, metrics:** recall, delay quartiles, lead and water on a few labels with known
  answers, a leak seen after its letter giving negative water; the bootstrap resamples meters, not
  labels, and the same seed gives the same intervals.
- **Hand-built cases, review:** group cuts on known severities and durations; every group of each
  period gets at least 5 alarms and each period's sample adds up to its size; the same seed draws the same sample; a group with
  every verdict a leak, one with none, and the ambiguous alarms counted both ways; the stratified
  estimate on two groups of known size and precision.
- **Hand-built cases, net value:** two groups with known precision and alarms with known severity
  and letter dates give a known €; a missed labelled leak costs its water to `leak_end`; a leak
  with two alarms counts its water once and two checks; an alarm overlapping a reviewed one takes
  its verdict.
- **Properties:** metrics of the test period do not change when tune-period alarms or labels change;
  a larger delay never raises recall before the letter.
- **Real data (`real_data`):** the code's exact counts pinned; where they differ from *Facts*
  (measured 2026-11-19 with throwaway code, before interval flow was removed), the cause is found
  and *Facts* is updated with the date.

## Open questions

| Question | Who |
| --- | --- |
| Did the supervisor mean excluding the unreported real leaks from the evaluation? Not adopted (selection bias unless the reviewed alarms are random); ask only if it matters | Maltoni |
| Is about one alarm a day per 1,000 meters the right budget once alarms come with charts, or should the budget be time (30 minutes)? | Aset |
| The water tariff Aset loses (€/m³) and the real cost of a check | Aset |
| How are the technicians' leak starts reconstructed (risk register: possible circularity with Smart Metering's thresholds)? | Aset |
