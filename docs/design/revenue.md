# Design: revenue study

Status: approved (2026-12-22)
Issue: #20

## Goals and non-goals

**Goal.** Tell Aset's CTO how the billed revenue changes if Egeria replaces today's process, without
counting the technician's time. Revenue is the target; the duty to warn the customer is a
constraint, not something to trade against it.

**Non-goals.** Delaying a warning to bill more: no result may suggest it. Profit (production cost is
unknown). Stopped or under-registering meters (later, if at all). Tuning the detector: this study
only prices alarms that already exist.

## The rules it rests on

| Rule | Content | Source |
| --- | --- | --- |
| Anomalous consumption | At least twice the mean daily consumption of the same period in the two previous years | AATO 1 regulation, art. 3.1; ARERA 218/2016 Annex A, art. 19.2–19.3 |
| Refund | The excess is billed at the base tariff less 60% (domestic) or 50% (other), without sewer and purification, after a franchise of 5% or 10%; once a year, on the customer's request, after a technical check | AATO 1 regulation, art. 3.2 and 4 |
| Duty to warn | An operator that finds anomalous consumption when collecting readings warns the customer promptly | AATO 1 regulation, art. 3.2; ARERA 218/2016 Annex A, art. 19.5 |
| Volume adjustment (`RcVOL`) | Differences in billed volumes are recovered in the tariff two years later | ARERA 639/2023 Annex A (MTI-4) |

The AATO regulation defines anomalous consumption (art. 3.1) and uses the same term for the duty to warn
(art. 3.2), so the duty starts at twice the reference. It does not say how soon "promptly" is.

The [regulation](https://www.asetservizi.it/wp-content/uploads/2026/05/ex-allegato-e-regolamento-sulla-disciplina-delle-perdite-occulte.pdf)
is published by Aset; the ARERA texts are [218/2016](https://www.arera.it/allegati/docs/16/218-16timsi.pdf)
and [639/2023](https://www.arera.it/fileadmin/allegati/docs/23/639-23alla.pdf).

## Design

### Three groups of leaks

At the alarm, with data up to `as_of` only. `reference` is the mean daily consumption of the same days
in the two previous years, or of the 60 days before the leak when that history is missing (the
regulation uses the customer type's mean for new contracts).

| Group | Test | What Egeria does |
| --- | --- | --- |
| `DUE` | The bill's consumption has reached 2 × reference, or will within 3 days at the leak's current rate | Alarm at once, first in the list |
| `HEADING` | It will reach it later in the billing period at the leak's current rate | Alarm, ranked by days left |
| `STABLE` | Neither | Separate list; Aset decides what to do with it |

**Deadline: the customer is informed at least 3 days before the bill reaches twice the reference**
(Marco, 2026-12-22). The 3 days absorb a small delay in the warning. An alarm is never held back
until the deadline. How long the customer then takes to repair is not Aset's responsibility: to get
the refund the customer must look for the leak and repair it promptly (AATO 1 regulation, art. 3.2).

First check, on the tune period's hidden leaks that reach twice the reference (214 of 283, with a
90-day bill assumed to open when the leak starts): Egeria raises at least 3 days before in 82% of all
of them, the letter in 53% of those with a letter. From letter to repair the median is 17 days.

The load limit agreed with the technician applies to the first two: about 10 alarms a day, rarely
more than 20.

### Systems compared

1. **Today:** the letters, at their real dates (the reference: every other system is a difference
   from it).
2. **Smart Metering's rule:** more than 200 L in the 02:00–05:00 window (about 67 l/h).
3. **The same rule, 50% more sensitive:** 133 L (200 / 1.5), and 100 L as the other reading.
4. **Egeria:** the band detector.

### Pricing a leak

1. **Shift.** A warning `d` days before the letter ends the leak `d` days earlier: the customer is
   assumed to react as fast as to the letter. A later warning is the same with the sign reversed.
2. **Volume.** Drop the excess (consumption − reference) of the last `d` days of the leak. For a later
   warning, add `d` days at the leak's last rate.
3. **Rebill.** Price the billing period with and without those days: normal tariff if the period
   stays under twice the reference; otherwise a mix of refunded and normal price, weighted by the
   share of customers who claim. A customer who repairs more than `prompt_days` after the warning gets
   no refund and pays the excess in full.
4. **Difference** in €, per leak, summed per system and scaled to a year.

The rebill matters: an earlier warning can keep a bill under the refund threshold, so its remaining
excess is paid in full.

**Scenarios.** 25%, 50% and 100% of eligible customers claim the refund, until Aset gives the yearly
number and total of its corrections. `prompt_days` is 30 or 90: the regulation does not
define "promptly", but applies the refund for at least 3 months to allow the repair (art. 4.2).

### What is priced

Only resident domestic customers have a known tariff (from a bill). They are 66% of the labelled hidden
leaks (398 of 607) but 40% of their volume, because condominiums and businesses lose more per leak.

- **Resident domestic:** m³ and €.
- **Everyone else:** m³ only, never multiplied by the resident tariff.

`RcVOL` is explained next to the result and not added to it: its size depends on Aset's tariff filing.

### Output

One table per system: alarms a day, leaks found, share informed by the deadline, median days before the letter, m³ no longer billed,
refunds avoided (€), balance (€ a year) per scenario.

## Inputs

| Parameter | Value | From |
| --- | --- | --- |
| Tariff bands and base tariff, water (€/m³) | to fill in | Resident bill |
| Sewer, purification, other per-m³ components (€/m³) | to fill in | Resident bill |
| Billing period (days) | 90, assumed | Resident bill |
| Claim share | 25 / 50 / 100% | Scenario, then Aset |

Amounts are net of VAT, which is not Aset's revenue.

## Limits

- The letters come from a night rule, so the labels favour rules 2 and 3 on leaks found.
- Leaks nobody wrote about have no label: their effect is not in the balance.
- Eligibility is an upper bound: it does not see whether the leak was really hidden (buried, not
  visible) or whether the customer claimed in time.

## Alternatives considered

| Alternative | Why not |
| --- | --- |
| Revenue alone as the detector's objective | Its best detector warns nobody |
| Water saved × tariff as a gain (`evaluation.md`, net value) | For Aset that water is billed: the sign is wrong for revenue. `evaluation.md` changes once this doc is approved |
| Leak rate × days (`evaluation.md`) for the volume | Hidden leaks grow, so the last days weigh more than the median day |
| The resident tariff for every customer | Businesses and non-residents pay differently; the total would look precise and be wrong |

## Testing

Hand-built bills with known answers: under the threshold, exactly at twice the reference, over it for a
domestic customer and for another one, a shift that brings the bill back under the threshold, a
warning after the letter, a leak exactly 3 days from the threshold, a
repair on the last prompt day and one day later. Property: the group at the alarm does not change when later data does.

## Open questions

| Question | Who |
| --- | --- |
| How many corrections for hidden leaks a year, and for how many € in total? | Aset, administration |
| Within how many days is a warning "prompt"? | Aset |
| After how many days from the warning is a repair no longer prompt, so the refund is refused? Does a letter or a call count as the start? | Aset |
| How much of the volume difference does `RcVOL` really recover? | Aset, administration |
| "50% more sensitive": 133 L or 100 L? | CTO |
| Is the 5% franchise taken on the excess or on the whole bill? | Aset |
