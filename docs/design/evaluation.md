# Design: evaluation protocol

Status: draft
Issue: #15 (to be implemented by #17, #18, #19, #20)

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
- The same functions serve the tuning sweep (#19), the final report (#20) and later the product's
  monitoring.

**Non-goals.** Running the detector (`detector.md`); replaying the arrival of every reading (the
history has no arrival times, *Design*); the alarm lifecycle and reminders (`detector.md`, *After
the raise*); anomalous consumption without continuous flow, which is never an alarm (decision log,
2026-11-17); advanced models (M3), which this protocol will measure the same way.

## Facts this design rests on

Measured on 2026-11-19 with the band as implemented (`detector.md`, *Results*: 8,802 alarms on the
whole history) and the final labels (`data/labels/`, `eval/labels.py`). The split date is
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
| Hidden leaks raised before their letter (of those with a letter) | 90.7% | 88.1% |
| Constant leaks raised | 119 of 142 (83.8%) | 129 of 172 (75.0%) |
| New alarms a day (mean / 95th percentile / max; days over 20) | 4.8 / 11 / 32; 7 | 10.3 / 18 / 37; 11 |
| Meters with data a day (mean) | 9,029 (3,961 on the first day) | 17,826 |
| New alarms a day per 1,000 meters (mean / 95th percentile) | 0.54 / 1.20 | 0.58 / 1.07 |
| … projected to today's 18,000 meters | 9.7 / 21.5 | 10.5 / 19.3 |

With data three days late, the same alarms are seen two days later: hidden leaks seen before their
letter fall to 83.3% (tune) and 82.1% (test), and constant leaks from 48.3% and 60.3% to 32.2% and
39.7% (their letter comes a median 4–5 days after the start).

**What the alarms are.** Of the 8,802 alarms, only those near a label can be judged:

| Alarm raised | Tune | Test |
| --- | --- | --- |
| During a labelled leak (14 days before its start to its end) | 443 | 446 |
| Near a letter labelled no leak / anomalous consumption / uncertain | 24 / 15 / 12 | 53 / 12 / 1 |
| On a labelled meter, away from its labels | 875 | 796 |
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
@dataclass(frozen=True)
class Protocol:
    split: date = date(2025, 7, 1)        # first day of the test period
    history_end: date = date(2026, 9, 30)
    tolerance_days: int = 14              # an alarm this early before a leak's start still counts
    delays: tuple[int, ...] = (1, 3)      # days from a day to when its alarm is seen
    budget: int = 20                      # alarms a technician can check in a day
    negative_window: tuple[int, int] = (60, 14)  # days before / after a letter, for negatives

def match(alarms: dy.DataFrame[Alarms], labels: dy.DataFrame[LabelCoverage],
          protocol: Protocol) -> Matches
def show(alarms: dy.DataFrame[Alarms], delay: int, protocol: Protocol) -> dy.DataFrame[ShownAlarms]
def metrics(matches: Matches, shown: dy.DataFrame[ShownAlarms], meters_active: pl.DataFrame,
            protocol: Protocol) -> dy.DataFrame[Metrics]

class Matches(NamedTuple):
    leaks: dy.DataFrame[LeakMatches]      # one row per label
    alarms: dy.DataFrame[AlarmMatches]    # one row per alarm
```

| Schema | Columns |
| --- | --- |
| `ShownAlarms` | the `Alarms` columns, `seen_day` (Date: `raised_day` + delay, later when the budget is full), `rank` (Int32, by severity within the day it was raised) |
| `LeakMatches` | the `LabelCoverage` columns, `period` (enum `tune`, `test`), `first_raised` (Date, null if missed), `alarms` (Int32, alarms matched to it) |
| `AlarmMatches` | the `Alarms` columns, `period`, `category` (enum `LEAK`, `NO_LEAK`, `ANOMALOUS_CONSUMPTION`, `UNCERTAIN`, `LABELLED_METER`, `UNLABELLED_METER`), `label_kind` (the matched label's kind, null without one) |
| `Metrics` | `period`, `delay` (Int8), `metric` (String), `group` (String: a kind, a source or `all`), `value` (Float64), `n` (Int32: the count it is computed on) |

`Metrics` is long so that a run logs it to MLflow as it is and a report pivots it; every metric
carries the count it rests on.

## Design

### Split

Chronological, as fixed in the decision log (2026-10-12): the test period starts on 2025-07-01,
two thirds of the 1,369 days of history. A label belongs to the period of its leak start (of its
letter when the start is unknown), an alarm to the period of its raise. The detector always runs
over the whole history up to `as_of`, so test-period alarms are raised with bands built from the
tune period, as they would be in production; only the parameters are chosen on the tune period.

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

At most `budget` alarms are seen a day. On a day with more, the alarms raised that day are ranked
by `severity_l_day` and the overflow is seen on the next days, in rank order, before that day's new
ones; the delay this adds counts in the detection delay. On the current band the budget binds on 7
tune days and 11 test days (*Facts*). The budget is about new alarms; reminders of open episodes
are the product's (`detector.md`, *After the raise*).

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
| Water before the letter | Σ `severity_l_day` × days from `seen_day` to `sent_on`, in m³ | What calling at the alarm could save; a lower bound, as severity is |
| Load | Alarms seen a day: mean, 95th percentile, max, days over budget; per 1,000 meters with data that day | The technician's time; per 1,000 meters so periods with different fleets compare |
| Composition | Alarms by category | What the load is made of |
| Labelled negatives | No leak / anomalous consumption letters with an alarm in `negative_window` | The only false alarms the labels show |
| Fragmentation | Leaks with more than one alarm | Extra load on one leak |
| Misses | The list of missed leaks, with their source | Read by hand, not averaged |

Recall and the shares carry a 95% interval from a bootstrap over meters (a meter with several
labels is resampled whole). At about 290 hidden leaks per period the interval on recall is about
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
2. **Groups:** the unlabelled alarms grouped by type (main reason, minimum flow level, duration,
   severity, customer type), by clustering or simple rules.
3. **Random sample per group**, more alarms to the large groups and the minimum flow ones, reviewed
   by Marco with a technician (about 30 alarms an hour). Verdicts: leak (hidden or constant), not a
   leak, ambiguous.
4. **Estimate:** precision per group with a Wilson 95% interval, weighted by group size, reported
   next to the lower bound. Ambiguous alarms are left out of the estimate but counted per group, and
   precision is given twice, with all of them as leaks and all as not leaks. Combined with the
   `LEAK` alarms it gives an estimate of the whole load: how many alarms a day are leaks, and how
   many of those leaks Aset never wrote about.

**Two review sessions.** The first (half a day, tune period) finds systematic false alarms (water
softeners, periodic machinery, night flow without minimum flow, a non-resident coming home) and
decides the model changes. The second (half a day, test period) is the final estimate: a fresh
random sample of the improved model's alarms, drawn once with a fixed seed after the tuning is
closed, reviewed blind (without severity and reason). The first session's samples shaped the model,
so they are not independent and stay out of the final estimate; their verdicts are reused as labels
where the alarm still exists.

**Labels from the reviews.** Verdicts confirmed by the technicians, leak and not a leak, are added
to the labels with a source column. **Recall is computed on the original labels** (what Aset found);
**precision on the extended labels.** Extended labels exist only for alarms the detector raised, so a
recall on them is optimistic by construction. Leaks missed by both Aset and the detector stay
unknown, and the thesis says so.

**Which `k`.** The current one (3), plus at most one higher; never lower, since the model is already
too sensitive to small leaks. Verdicts at the current `k` are reused at the higher one by matching
alarms on meter and overlapping period (checked by hand on a sample: the band is recursive and
dates can move); only the alarms that exist only at the higher `k` are reviewed.

**Smart Metering's log.** Marco has the complete log of the fixed-threshold alarms. Metrics computed
from it (alarms to check, leaks caught) measure the gain over that filter, not the quality of the
alarms: quality is the precision/recall curve and the review above.

### Tuning (#19)

On the tune period only, with d = 3 (the worst case, so the choice holds when data are late):

1. Keep the configurations whose load per 1,000 meters, projected to today's fleet of about
   18,000 meters, stays within the budget on 95% of days. The defaults sit at the edge: 21.5
   alarms on the 95th-percentile tune day, 9.7 on the mean (*Facts*).
2. Among those, take the one with the highest hidden-leak recall; within 2 points of it (the
   bootstrap interval), prefer the fewest labelled negatives, then the shortest detection delay.

The recall/precision curve against `k` on the tune period shows the trade-off; the rule above picks
the point. The sweep covers `k` (2 to 4), `window` (30, 60, 90), `persistence` (5, 7, 14) and the fast-raise
pair (`detector.md`, *Parameters*), each run logged to MLflow with its configuration, data hash,
hash of the labels and review verdicts, and git commit. The chosen configuration and the reason are recorded in `detector.md` (#19).

### Running it

The detector runs once per configuration over the whole history (about a minute); matching and
metrics run on the alarms (seconds). The backtest harness (#17) reads a Pydantic configuration
(detector parameters and `Protocol`), runs the detector, computes `Metrics` for both delays and
both periods, and logs everything to the local MLflow. The test-period rows are logged only by the
final run (#20); the sweep logs the tune period.

## Alternatives considered

| Alternative | Why not |
| --- | --- |
| Replay each day with only the data that had arrived | The history has no arrival times; with no lookahead, one run plus a delay gives the same alarms on complete data, in a minute instead of hours |
| Precision from the letters (alarms near a leak label / all alarms) | 90% of alarms fall where no label says anything: it would count every leak Aset never wrote about as false |
| Point-wise metrics (per day above the band) | An alarm is an episode; Aset counts cases, not days |
| A tolerance of 30 or 60 days before the start | The extra matches are mostly alarms well before the start, likely separate episodes |
| Random or per-meter split | Sees the future (decision log, 2026-10-12) |
| Tuning on both delays, or on the best case | A choice that holds only with timely data would fail on late days |
| A single score (F1, a weighted sum) to tune on | Precision is unknown during tuning; a load limit and recall are what Aset can read |

## Testing

- **Hand-built cases, matching:** an alarm on a leak's start, 14 days before it, 15 days before it,
  on its end, after it; two alarms on one leak; a leak still open at the end of history; an alarm
  in a leak window and a no-leak window at once; labels that cannot be matched left out of every
  rate.
- **Hand-built cases, budget:** 25 alarms on one day are seen 20 that day and 5 the next by
  severity; the next day's own alarms come after them.
- **Hand-built cases, metrics:** recall, delay quartiles, lead and water on a few labels with known
  answers; the bootstrap resamples meters, not labels.
- **Properties:** metrics of the test period do not change when tune-period alarms or labels change;
  a larger delay never raises recall before the letter.
- **Real data (`real_data`):** the facts above reproduced from the code.

## Open questions

| Question | Who |
| --- | --- |
| Did the supervisor mean excluding the unreported real leaks from the evaluation? Not adopted (selection bias unless the reviewed alarms are random); ask only if it matters | Maltoni |
| Load limit for tuning: the budget on 95% of days (the defaults just miss it), or on the mean? | Marco |
| Is 20 alarms a day the right budget once alarms come with charts, or should the budget be time (30 minutes)? | Aset |
| How are the technicians' leak starts reconstructed (risk register: possible circularity with Smart Metering's thresholds)? | Aset |
