"""What replacing today's letters does to billed revenue (design: revenue.md)."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum

import dataframely as dy
import polars as pl

from egeria.core.detector import DetectorInput
from egeria.eval.labels import LabelCoverage
from egeria.eval.matching import PERIODS, Protocol, is_matched_leak, period_of

TODAY = "letters"
BILL_DAYS = 90  # shortcut: assumed, bills open at the leak's start; replace with Aset's period
MARGIN_DAYS = 3  # the customer is informed this long before the bill reaches the threshold
THRESHOLD = 2  # times the reference: anomalous consumption (AATO 1 regulation, art. 3.1)
FRANCHISE = 0.05  # of the excess, paid in full; domestic customers (art. 4.1)
DISCOUNT = 0.6  # on the base tariff; domestic customers (art. 4.1)
MIN_HISTORY = 30  # days of the two previous years a reference needs
TAIL_DAYS = 7  # last days of a leak that give its rate, if it goes on
NIGHT_HOURS = 3
QUIET_DAYS = 3  # days under the night rule that end its episode
CLAIMS = (0.25, 0.5, 1.0)  # share of the entitled customers who ask for the refund
PROMPT_DAYS = (30, 90)  # a repair later than this after the warning gets no refund


@dataclass(frozen=True)
class Tariff:
    """Resident domestic, €/m³ net of VAT."""

    bands: tuple[tuple[float, float], ...]  # (upper limit in m³ a year, price), water, ascending
    base: float  # the water price the refund is discounted from
    sewer: float  # sewer and purification: not due on refunded water
    other: float = 0.0  # other components, always due


class Urgency(StrEnum):
    DUE = "DUE"  # the bill has reached the threshold, or will within MARGIN_DAYS
    HEADING = "HEADING"  # it will later in the billing period
    STABLE = "STABLE"  # it will not


class Warnings(dy.Schema):
    """The episodes a system warns about; the band's `Alarms` have these columns too."""

    meter_id = dy.String(nullable=False)
    start = dy.Date(nullable=False)
    raised_day = dy.Date(nullable=False)


class Revenue(dy.Schema):
    """One row per system, leak kind, customer group and scenario; amounts are a year's difference
    from the letters."""

    system = dy.String(nullable=False, primary_key=True)
    kind = dy.String(nullable=False, primary_key=True)
    resident = dy.Bool(nullable=False, primary_key=True)
    claim = dy.Float64(nullable=False, primary_key=True)
    prompt_days = dy.Int32(nullable=False, primary_key=True)
    leaks = dy.UInt32(nullable=False)
    found = dy.UInt32(nullable=False)
    crossing = dy.UInt32(nullable=False)  # leaks whose bill reaches the threshold
    informed = dy.UInt32(nullable=False)  # of those, warned MARGIN_DAYS before
    lead_median = dy.Float64(nullable=True)  # days before the letter, over the leaks found
    billed_m3 = dy.Float64(nullable=False)
    refunded_m3 = dy.Float64(nullable=False)
    eur = dy.Float64(nullable=True)  # null without a tariff for these customers


def night_rule(inputs: pl.LazyFrame, litres: float) -> dy.DataFrame[Warnings]:
    """Smart Metering's rule: a night above `litres`; a new episode after `QUIET_DAYS` days."""
    gap = pl.col("start").diff().over("meter_id").dt.total_days()
    return Warnings.validate(
        inputs.filter(pl.col("night_l_h") * NIGHT_HOURS > litres)
        .select("meter_id", start="day")
        .sort("meter_id", "start")
        .filter(gap.is_null() | (gap > QUIET_DAYS))
        .with_columns(raised_day="start")
        .collect(),
        cast=True,
    )


def with_reference(events: pl.LazyFrame, inputs: pl.LazyFrame) -> pl.LazyFrame:
    """`events` (`id`, `meter_id`, `start`) with `reference` in l/day: the mean consumption of the
    first bill's days in the two previous years, else of the 60 days before the start. It reads
    only days before the start."""
    day, start, litres = pl.col("day"), pl.col("start"), pl.col("consumption_l_day")
    years = [
        day.is_between(
            start.dt.offset_by(f"-{y}y"),
            (start + timedelta(BILL_DAYS - 1)).dt.offset_by(f"-{y}y"),
        )
        for y in (1, 2)
    ]
    past = litres.filter(years[0] | years[1])
    recent = litres.filter(day.is_between(start - timedelta(60), start - timedelta(1)))
    references = (
        events.select("id", "meter_id", "start")
        .join(inputs.select("meter_id", "day", "consumption_l_day"), on="meter_id")
        .group_by("id")
        .agg(
            reference=pl.when(past.count() >= MIN_HISTORY)
            .then(past.mean())
            .otherwise(recent.mean())
            .clip(0)
        )
    )
    return events.join(references, on="id", how="left")


def urgency(alarms: pl.LazyFrame, inputs: pl.LazyFrame) -> pl.DataFrame:
    """Each alarm's `Urgency` as known on the day it is raised; null without a reference."""
    # collected: the ids must not change between the two joins below
    events = alarms.select("meter_id", "start", "raised_day").collect().with_row_index("id").lazy()
    excess = pl.col("consumption_l_day") - pl.col("reference")
    room = pl.col("reference") * (THRESHOLD - 1) * BILL_DAYS - pl.col("excess")
    days_left = BILL_DAYS - 1 - (pl.col("raised_day") - pl.col("start")).dt.total_days()
    return (
        with_reference(events, inputs)
        .join(inputs.select("meter_id", "day", "consumption_l_day"), on="meter_id")
        .filter(pl.col("day").is_between("start", "raised_day"))
        .sort("id", "day")
        .group_by("id", "meter_id", "start", "raised_day", "reference")
        .agg(excess=excess.sum(), rate=excess.drop_nulls().tail(3).mean())
        .with_columns(
            urgency=pl.when(pl.col("reference").is_null())
            .then(None)
            .when(room <= pl.max_horizontal(pl.col("rate") * MARGIN_DAYS, 0))
            .then(pl.lit(Urgency.DUE.value))
            .when(room <= pl.col("rate") * days_left)
            .then(pl.lit(Urgency.HEADING.value))
            .otherwise(pl.lit(Urgency.STABLE.value))
        )
        .select("meter_id", "start", "raised_day", "urgency")
        .collect()
    )


def water_eur(m3: pl.Expr, tariff: Tariff) -> pl.Expr:
    """The water part of one bill, band by band."""
    price, low = pl.lit(0.0), 0.0
    for limit, eur in tariff.bands:
        high = limit * BILL_DAYS / 365
        price = price + (m3.clip(low, high) - low) * eur
        low = high
    return price


def bill_eur(refunded: pl.Expr, tariff: Tariff) -> pl.Expr:
    """One bill of `total` m³, of which `refunded` m³ at the refund's price."""
    full = pl.col("total") - refunded
    return (
        water_eur(full, tariff)
        + full * tariff.sewer
        + refunded * tariff.base * (1 - DISCOUNT)
        + pl.col("total") * tariff.other
    )


def refundable_m3() -> pl.Expr:
    """The refunded part of a bill of `total` m³ against `usual` m³, for a customer who claims."""
    over = (pl.col("total") >= THRESHOLD * pl.col("usual")) & (pl.col("total") > pl.col("usual"))
    # shortcut: the franchise on the excess, not on the whole bill; to confirm with Aset
    return pl.when(over).then((pl.col("total") - pl.col("usual")) * (1 - FRANCHISE)).otherwise(0.0)


def _warned(
    leaks: pl.LazyFrame, systems: Mapping[str, pl.LazyFrame], protocol: Protocol, delay: int
) -> pl.LazyFrame:
    """One row per leak and system: the day it is seen (null if missed) and the day it then ends."""
    letter = leaks.select("id", system=pl.lit(TODAY), seen=pl.col("sent_on"))
    window = pl.col("raised_day").is_between(
        pl.col("start") - timedelta(protocol.tolerance_days), pl.col("end")
    )
    found = [
        leaks.select("id", "meter_id", "start", "end")
        .join(warnings.select("meter_id", "raised_day"), on="meter_id")
        .filter(window)
        .group_by("id")
        .agg(seen=pl.col("raised_day").min() + timedelta(delay))
        .join(leaks.select("id"), on="id", how="right")
        .select("id", system=pl.lit(name), seen="seen")
        for name, warnings in systems.items()
    ]
    seen = pl.max_horizontal("seen", "start")
    sent = pl.max_horizontal("sent_on", "start")
    earlier = pl.min_horizontal(sent, "end") - pl.min_horizontal(seen, "end")
    return (
        pl.concat([letter, *found])
        .join(leaks, on="id")
        .with_columns(
            seen=pl.when(pl.col("seen").is_not_null()).then(seen),
            # A missed leak ends as today: not warning is never credited as revenue.
            new_end=pl.when(pl.col("seen").is_null())
            .then("end")
            .otherwise(pl.col("end") - earlier),
        )
    )


def _daily_excess(leaks: pl.LazyFrame, warned: pl.LazyFrame, series: pl.LazyFrame) -> pl.LazyFrame:
    """Each leak's excess and bill per day; after its real end, at its last rate, for a later
    warning."""
    last = warned.group_by("id").agg(last=pl.max_horizontal("end", "new_end").max())
    return (
        leaks.join(last, on="id")
        .with_columns(day=pl.date_ranges("start", "last"))
        .explode("day")
        .join(series, on=["meter_id", "day"], how="left")
        .sort("id", "day")
        .with_columns(excess=pl.col("consumption_l_day") - pl.col("reference"))
        .with_columns(real=pl.when(pl.col("day") <= pl.col("end")).then("excess"))
        .with_columns(
            excess=pl.when(pl.col("day") <= pl.col("end"))
            .then(pl.col("real").forward_fill().over("id"))
            .otherwise(pl.col("real").drop_nulls().tail(TAIL_DAYS).mean().over("id"))
            .fill_null(0.0),
            bill=(pl.col("day") - pl.col("start")).dt.total_days() // BILL_DAYS,
        )
        .select("id", "day", "bill", "excess")
    )


def _crossing_day(leaks: pl.LazyFrame, days: pl.LazyFrame) -> pl.LazyFrame:
    """The day a bill first reaches the threshold (`crossed`), for the leaks that get there."""
    room = pl.col("reference") * (THRESHOLD - 1) * BILL_DAYS
    return (
        days.join(leaks.select("id", "end", "reference"), on="id")
        .filter(pl.col("day") <= pl.col("end"))
        .sort("id", "day")
        .with_columns(sum=pl.col("excess").cum_sum().over("id", "bill"))
        .filter(pl.col("sum") >= room, pl.col("sum") > 0)
        .group_by("id")
        .agg(crossed=pl.col("day").min())
    )


def revenue(
    labels: dy.DataFrame[LabelCoverage],
    systems: Mapping[str, pl.LazyFrame],
    inputs: dy.DataFrame[DetectorInput],
    residents: pl.LazyFrame,
    protocol: Protocol,
    period: str,
    tariff: Tariff | None = None,
    delay: int = 1,
) -> dy.DataFrame[Revenue]:
    """Every system against the letters, on the leaks of `period` with a letter, an end and a
    reference. `systems` maps a name to its warnings (`Warnings`), `residents` has the `meter_id`
    of the customers `tariff` applies to."""
    if period not in PERIODS:
        raise ValueError(f"unknown period: {period}")
    series = inputs.lazy().select("meter_id", "day", "consumption_l_day")
    events = (
        labels.lazy()
        .filter(
            is_matched_leak(),
            pl.col("sent_on").is_not_null(),
            pl.col("leak_end") >= pl.col("leak_start"),
            period_of(pl.col("leak_start"), protocol) == period,
        )
        .join(residents.select("meter_id", resident=pl.lit(True)), on="meter_id", how="left")
        .select(
            "meter_id",
            "sent_on",
            pl.col("kind").cast(pl.String),
            pl.col("resident").fill_null(False),
            start="leak_start",
            end="leak_end",
        )
        .collect()  # the ids must not change between the queries below
        .with_row_index("id")
        .lazy()
    )
    leaks = with_reference(events, series).filter(pl.col("reference").is_not_null())
    warned = _warned(leaks, systems, protocol, delay).collect().lazy()

    days = _daily_excess(leaks, warned, series).collect().lazy()
    crossed = _crossing_day(leaks, days)

    bills = (
        warned.join(days, on="id")
        .group_by("id", "system", "bill")
        .agg(
            pl.col("reference").first(),
            excess=pl.col("excess").filter(pl.col("day") <= pl.col("new_end")).sum(),
        )
        .with_columns(usual=pl.col("reference") * BILL_DAYS / 1000)
        .with_columns(total=(pl.col("usual") + pl.col("excess") / 1000).clip(0))
        .with_columns(refundable=refundable_m3())
    )
    none, all_ = pl.lit(0.0), pl.col("refundable")
    priced = bills.group_by("id", "system").agg(
        total=pl.col("total").sum(),
        refundable=pl.col("refundable").sum(),
        full_eur=pl.lit(None, pl.Float64) if tariff is None else bill_eur(none, tariff).sum(),
        refund_eur=pl.lit(None, pl.Float64)
        if tariff is None
        else (bill_eur(none, tariff) - bill_eur(all_, tariff)).sum(),
    )
    scenarios = pl.LazyFrame({"claim": CLAIMS}).join(
        pl.LazyFrame({"prompt_days": PROMPT_DAYS}, schema={"prompt_days": pl.Int32}), how="cross"
    )
    prompt = (pl.col("new_end") - pl.col("seen")).dt.total_days() <= pl.col("prompt_days")
    rows = (
        warned.join(priced, on=["id", "system"])
        .join(crossed, on="id", how="left")
        .join(scenarios, how="cross")
        .with_columns(claiming=pl.col("claim") * prompt.fill_null(True))
        .with_columns(
            refunded=pl.col("claiming") * pl.col("refundable"),
            eur=pl.when("resident").then(
                pl.col("full_eur") - pl.col("claiming") * pl.col("refund_eur")
            ),
        )
    )
    key = ["id", "claim", "prompt_days"]
    today = rows.filter(pl.col("system") == TODAY).select(
        *key, today_total="total", today_refunded="refunded", today_eur="eur"
    )
    first = protocol.history_start if period == PERIODS[0] else protocol.split
    until = protocol.split if period == PERIODS[0] else protocol.history_end + timedelta(1)
    yearly = 365.25 / (until - first).days
    on_time = pl.col("seen") <= pl.col("crossed") - timedelta(MARGIN_DAYS)
    result = (
        rows.join(today, on=key)
        .group_by("system", "kind", "resident", "claim", "prompt_days")
        .agg(
            leaks=pl.len(),
            found=pl.col("seen").count(),
            crossing=pl.col("crossed").count(),
            informed=on_time.fill_null(False).sum(),
            lead_median=(pl.col("sent_on") - pl.col("seen")).dt.total_days().median(),
            billed_m3=(pl.col("total") - pl.col("today_total")).sum() * yearly,
            refunded_m3=(pl.col("refunded") - pl.col("today_refunded")).sum() * yearly,
            # a sum over nulls is 0: keep it null where nothing has a price
            eur=pl.when(pl.col("eur").is_not_null().any()).then(
                (pl.col("eur") - pl.col("today_eur")).sum() * yearly
            ),
        )
        .sort("kind", "resident", "claim", "prompt_days", "system")
    )
    return Revenue.validate(result.collect(), cast=True)
