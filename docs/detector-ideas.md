# Detector ideas (parked)

Ideas for improving the band detector, collected while designing the evaluation. Not the current
priority: the baseline is evaluated first, then these are tried one at a time and measured with the
evaluation protocol (`design/evaluation.md`). Each needs a revision of `design/detector.md` before
it is built.

Sources: Marco's review of 40 alarms (`data/review.md`, 2026-11-20) and the comparison with Aset's
anomaly log (`data/raw/smartMeteringLog/`, 2026-11-20).

## Evidence

- **Review of 40 alarms.** Alarms raised on min flow: 14 right, 7 too small, 2 wrong, 1 uncertain.
  Alarms raised on night flow or daily consumption alone: 0 right, 5 too small, 11 wrong (water
  softener, periodic machine, non-resident coming home, short peaks). Median estimated loss: right
  8 m³ and 240 L/day; too small 2 m³ and 95 L/day.
- **What Aset writes letters about.** Hidden leaks with a letter: min flow ≥ 10 L/h and ≥ 21 m³
  lost in 95% of cases. Constant leaks: ≥ 5 m³ in 95%.
- **Aset's rule.** Smart Metering's "Consumo Anomalo" fires when the 02:00–05:00 night volume
  exceeds 90 L (200 L from 2025-12), with no persistence and no min-flow check. 77% of its episodes
  last one day and half of its days have min flow at zero. Operators turn into letters about 2% of
  one-day episodes and 55% of episodes longer than 30 days.

## Ideas

1. **Raise leak alarms on min flow only.** A day above the band on night flow or consumption
   alone, with min flow within its band or at zero, is anomalous consumption, not a leak (decision
   log 2026-11-17, `leak-needs-continuous-flow`). Today such days still make a run and raise
   (`NIGHT_ABOVE_BAND`, `CONSUMPTION_ABOVE_BAND`: 4,108 of the 8,802 alarms). *Consumption dropped on 2026-12-22 (`design/detector.md`); night alone
   still raises.* Either drop them or
   send them to a separate anomalous-consumption list, if Aset wants one.
2. **Estimate the loss from the normal mean, not from the upper limit.** Today the excess of a day
   is `max over signals of (value − upper) × 24` (L/h signals) or `(value − upper)` (consumption).
   Measuring from `upper` makes it a lower bound that shrinks as the band widens: on min-flow
   alarms the median gap to the mean is 9 L/h, to the upper limit 5.9 L/h, so about a third of the
   loss is not counted. A leak runs all day at least at its min flow, so the best single estimate
   is `(min flow − band mean) × 24` L/day. Keep the upper limit for deciding *whether* a day is
   above; use the mean for *how much* is lost. Keep the current figure as `loss_lower_bound` if a
   bound is still wanted.
3. **Do not take the max over signals for the loss.** Consumption above the band on a watering day
   inflates the loss of a min-flow leak. With min flow known, use min flow alone; fall back to night
   flow (× 24) only when min flow is missing, and never to daily consumption.
4. **Count the loss on every episode day, not only on days above the band.** Within days inside
   an episode add nothing today, though a leak dipping under the upper limit is still leaking.
   Count `max(min flow − mean, 0) × 24` on every episode day.
5. **Gate the notification on size.** Raise as today, but notify only when the estimated loss
   passes a size Aset agrees on, either a rate (L/h, so m³ a year) or the loss accumulated
   since the start (3–5 m³ from the review). Big leaks get notified in days, slow ones after weeks,
   drips never. The size may differ by customer type (non-residents: any leak matters, review #37).
6. **Episode boundaries.** From the review: an episode reported as ended while the leak still runs
   (#23), an episode too long that should end after 11 days (#30), a start months before the one
   found (#20). Check `end_after` and how gaps and pauses end episodes; the start of a hidden leak
   is the first day of continuous min flow, which may be before the first day above the band.
7. **Condominiums and large non-domestic meters.** Min flow is never zero on many of them, and it
   moves with occupancy (review #2). A band on min flow alone is weak there; consider a longer
   window or a per-type multiplier.
8. **The min flow the meter reports can be wrong.** A continuous flow of F l/h means a night flow
   of at least F l/h, yet on 7.1% of the days with min flow above zero the meter's own night volume
   is more than 1 l/h lower (whole history, `data/labels_work/scripts/minflow_check.py`,
   2026-12-14). It is not a date shift, and 98% of these days come from 10% of the meters: mostly
   large meters whose serial has digits 3–4 between 31 and 34 (11–22% of their days), while those
   with 72–74 have almost none. Aset does not know what the digits or the meter's min flow
   computation mean; the Smart Metering portal shows the same values (meter 1932009419 on
   2025-02-27: 7 l/h = 0.17 m³/day of min flow, 3 L in the night window). Which of the two signals
   is right on those days is unknown.
   - **7 l/h is a suspect value.** It is a spike in the distribution (71,771 days against about
     25,000 at 6 l/h and 17,000 at 8 l/h), contradicted on 24% of its days against about 5% for
     2–6 l/h, and a third of all contradicted days. 206 min-flow alarms (4.4%) spend more than half
     of their episode at 7 l/h; none of the 436 labelled hidden leaks with a min flow does. Lower
     the confidence of an alarm by its share of episode days at 7 l/h, rather than drop it.
   - **Cap the min flow at the night flow:** use `min(min flow, night flow)` as the continuous flow
     when both exist, since a leak flows at night too. On the whole history it takes the alarms
     from 8,802 to 8,702 and raises 527 labelled hidden leaks of 581 instead of 524 (rough
     matching: an alarm from 14 days before the start to the end). It changes the min flow on
     14.8% of days: 26.7% of the days at 7 l/h, 5–7% at 2–6 l/h, 62% above 200 l/h, and 25% at
     1 l/h, where a night of 0 L brings it to 0. **Preferred (Marco, 2026-12-14): the cap with no
     tolerance**, for fewer alarms, as Aset wants a coarser check. With a 1 l/h tolerance it would
     leave the 1 l/h days alone but remove only 65 alarms (8,737), for the same 527 leaks.
   - Ask Smart Metering or the meter maker how the meter computes its min flow and why so many
     large meters report exactly 7 l/h.
9. **Daily consumption as a confirmation (Marco, 2026-12-22).** In hidden leaks night flow and daily
   consumption often follow the min flow's growth, which looks exponential. Consumption no longer raises
   alarms, but its band is still in the scores: check on the labels whether the three growing together
   tells hidden leaks from the rest, then use it to rank alarms, not to raise them. It may also win
   back the slow ramps lost with the consumption signal.

## Not to forget

- The detector misses 58 labelled leaks outright (about 6.5%), mostly short (median 7 days) and
  within their band most days. Another 76 that a strict match calls missed fall inside an alarm
  already open on the meter: the evaluation's matching must count those.
