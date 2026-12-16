"""Alarms against labels, and when a technician sees each alarm (design: evaluation.md)."""

from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from typing import NamedTuple

import dataframely as dy
import polars as pl

from egeria.core.detector import Alarms
from egeria.core.labels import LEAKS, LeakKind
from egeria.eval.labels import Coverage, LabelCoverage


class Period(StrEnum):
    TUNE = "tune"
    TEST = "test"


class Category(StrEnum):
    """What the labels say about an alarm (first that applies)."""

    LEAK = "LEAK"  # raised during a labelled leak
    NO_LEAK = "NO_LEAK"  # near a letter labelled with that kind
    ANOMALOUS_CONSUMPTION = "ANOMALOUS_CONSUMPTION"
    UNCERTAIN = "UNCERTAIN"
    LABELLED_METER = "LABELLED_METER"  # on a meter with labels, away from them
    UNLABELLED_METER = "UNLABELLED_METER"


@dataclass(frozen=True)
class Protocol:
    history_start: date = date(2023, 1, 1)
    split: date = date(2025, 7, 1)  # first day of the test period
    history_end: date = date(2026, 9, 30)
    tolerance_days: int = 14  # an alarm this early before a leak's start still counts
    delays: tuple[int, ...] = (1, 3)  # days from a day to when its alarm is seen
    budget_per_1000: float = 1.0  # alarms checked a day per 1,000 meters with data
    tariff_eur_m3: float = 3.0  # placeholder until Aset gives the real values
    check_eur: float = 1.0  # placeholder: from an estimated hourly wage
    negative_window: tuple[int, int] = (60, 14)  # days before / after a letter, for negatives


PERIODS = [p.value for p in Period]
CATEGORIES = [c.value for c in Category]
NEGATIVES = {  # label kind -> alarm category, in order of precedence after LEAK
    LeakKind.NO_LEAK: Category.NO_LEAK,
    LeakKind.ANOMALOUS_CONSUMPTION: Category.ANOMALOUS_CONSUMPTION,
    LeakKind.UNCERTAIN: Category.UNCERTAIN,
}


class ShownAlarms(Alarms):
    delay = dy.Int8(nullable=False, min=0)
    seen_day = dy.Date(nullable=False)  # raised_day + delay, later when the budget is full
    rank = dy.Int32(nullable=False, min=1)  # by severity within the day it was due


class LeakMatches(LabelCoverage):
    period = dy.Enum(PERIODS, nullable=True)  # of the leak start, else the letter
    alarms = dy.Int32(nullable=False, min=0)  # in the leak window, or a negative's window
    first_raised = dy.Date(nullable=True)  # null if missed
    first_start = dy.Date(nullable=True)  # the first alarm's key, with meter_id
    rate_l_day = dy.Float64(nullable=True, min=0)  # median min flow over the leak, x 24


class AlarmMatches(Alarms):
    period = dy.Enum(PERIODS, nullable=False)  # of the raise
    category = dy.Enum(CATEGORIES, nullable=False)
    label_kind = dy.Enum([k.value for k in LeakKind], nullable=True)


class Matches(NamedTuple):
    leaks: dy.DataFrame[LeakMatches]  # one row per label
    alarms: dy.DataFrame[AlarmMatches]  # one row per alarm


def period_of(day: pl.Expr, protocol: Protocol) -> pl.Expr:
    """The period a day falls in; null for a null day."""
    return (
        pl.when(day < protocol.split)
        .then(pl.lit(Period.TUNE.value))
        .when(day.is_not_null())
        .then(pl.lit(Period.TEST.value))
    )


def is_matched_leak() -> pl.Expr:
    return pl.col("kind").is_in([k.value for k in LEAKS]) & (
        pl.col("coverage") == Coverage.MATCHED.value
    )


def match(
    alarms: dy.DataFrame[Alarms],
    labels: dy.DataFrame[LabelCoverage],
    min_flow: pl.LazyFrame,
    protocol: Protocol,
) -> Matches:
    """Each label with the alarms in its window, each alarm with the label it falls in.

    `min_flow` (`meter_id`, `day`, `min_flow_l_h`, e.g. the detector input) gives each leak its
    loss rate, so a missed leak can be priced too.
    """
    end = pl.coalesce("leak_end", pl.lit(protocol.history_end))
    before, after = protocol.negative_window
    negative = pl.col("kind").is_in([k.value for k in NEGATIVES]) & pl.col("sent_on").is_not_null()
    lab = (
        labels.lazy()
        .with_row_index("label_id")
        .with_columns(
            lo=pl.when(is_matched_leak())
            .then(pl.col("leak_start") - timedelta(protocol.tolerance_days))
            .when(negative)
            .then(pl.col("sent_on") - timedelta(before)),
            hi=pl.when(is_matched_leak())
            .then(end)
            .when(negative)
            .then(pl.col("sent_on") + timedelta(after)),
        )
    )
    pairs = (
        alarms.lazy()
        .select("meter_id", "start", "raised_day")
        .join(lab.select("label_id", "meter_id", "kind", "lo", "hi"), on="meter_id")
        .filter(pl.col("raised_day").is_between(pl.col("lo"), pl.col("hi")))
    )

    per_label = (
        pairs.sort("raised_day", "start")
        .group_by("label_id", maintain_order=True)
        .agg(
            alarms=pl.len(),
            first_raised=pl.col("raised_day").first(),
            first_start=pl.col("start").first(),
        )
    )
    leak_days = lab.filter(is_matched_leak()).select("label_id", "meter_id", "leak_start", hi=end)
    rates = (
        min_flow.select("meter_id", "day", "min_flow_l_h")
        .join(leak_days, on="meter_id")
        .filter(pl.col("day").is_between(pl.col("leak_start"), pl.col("hi")))
        .group_by("label_id")
        .agg(rate_l_day=pl.col("min_flow_l_h").median() * 24)
    )
    leaks = (
        lab.join(per_label, on="label_id", how="left")
        .join(rates, on="label_id", how="left")
        .with_columns(
            period=period_of(pl.coalesce("leak_start", "sent_on"), protocol),
            alarms=pl.col("alarms").fill_null(0),
        )
        .drop("label_id", "lo", "hi")
    )

    order = [Category.LEAK.value, *(c.value for c in NEGATIVES.values())]
    category = (
        pl.when(pl.col("kind").is_in([k.value for k in LEAKS]))
        .then(pl.lit(Category.LEAK.value))
        .otherwise(
            pl.col("kind")
            .cast(pl.String)
            .replace_strict({k.value: c.value for k, c in NEGATIVES.items()}, default=None)
        )
    )
    kind_order = [k.value for k in LeakKind]
    per_alarm = (
        pairs.with_columns(category=category, kind=pl.col("kind").cast(pl.String))
        .with_columns(
            precedence=pl.col("category").replace_strict(
                order, list(range(len(order))), return_dtype=pl.Int8
            ),
            kind_rank=pl.col("kind").replace_strict(
                kind_order, list(range(len(kind_order))), return_dtype=pl.Int8
            ),
        )
        .sort("precedence", "kind_rank")
        .group_by("meter_id", "start", maintain_order=True)
        .agg(pl.col("category").first(), label_kind=pl.col("kind").first())
    )
    labelled = labels.lazy().select("meter_id").unique()
    matched_alarms = (
        alarms.lazy()
        .join(per_alarm, on=["meter_id", "start"], how="left")
        .join(labelled.with_columns(labelled=pl.lit(True)), on="meter_id", how="left")
        .with_columns(
            period=period_of(pl.col("raised_day"), protocol),
            category=pl.coalesce(
                "category",
                pl.when(pl.col("labelled"))
                .then(pl.lit(Category.LABELLED_METER.value))
                .otherwise(pl.lit(Category.UNLABELLED_METER.value)),
            ),
        )
        .drop("labelled")
    )
    return Matches(
        LeakMatches.validate(leaks.collect(), cast=True),
        AlarmMatches.validate(matched_alarms.collect(), cast=True),
    )


def capacity(protocol: Protocol) -> pl.Expr:
    """Alarms a technician checks on a day, from `meters` with data that day (at least one)."""
    return (
        (pl.col("meters") * protocol.budget_per_1000 / 1000)
        .round()
        .cast(pl.Int64)
        .clip(lower_bound=1)
    )


def show(
    alarms: dy.DataFrame[Alarms],
    delay: int,
    meters_active: pl.DataFrame,
    protocol: Protocol,
) -> dy.DataFrame[ShownAlarms]:
    """When each alarm is seen: `delay` days after its raise, later when the day's budget is full.

    Alarms are served first come, first served: by the day they are due, then by severity. With A
    and C the cumulative arrivals and capacity, the alarms served by day d are
    C(d) + min(0, min over s <= d of A(s) - C(s)), so the queue needs no loop over days.
    `meters_active`: `day`, `meters` (meters with data that day); days outside it take the
    nearest known count.
    """
    due = alarms.lazy().with_columns(due=pl.col("raised_day") + timedelta(delay))
    queued = (
        due.sort(
            "due",
            pl.col("severity_l_day"),
            "meter_id",
            "start",
            descending=[False, True, False, False],
        )
        .with_row_index("position", offset=1)
        .with_columns(
            pl.col("position").cast(pl.Int64),
            rank=pl.int_range(1, pl.len() + 1, dtype=pl.Int32).over("due"),
        )
    )
    bounds = queued.select(lo=pl.col("due").min(), hi=pl.col("due").max(), n=pl.len()).collect()
    lo, hi, n = bounds.row(0)
    if n == 0:
        return ShownAlarms.validate(
            alarms.with_columns(delay=pl.lit(delay), seen_day=pl.col("raised_day"), rank=pl.lit(1)),
            cast=True,
        )
    days = (
        pl.LazyFrame({"day": pl.date_range(lo, hi + timedelta(n), eager=True)})
        .join(meters_active.lazy().select("day", "meters"), on="day", how="left")
        .sort("day")  # joins do not keep row order: sort before filling and summing
        .with_columns(pl.col("meters").forward_fill().backward_fill())
        .join(
            queued.group_by("due").agg(arrivals=pl.len()), left_on="day", right_on="due", how="left"
        )
        .with_columns(pl.col("arrivals").fill_null(0).cast(pl.Int64), cap=capacity(protocol))
        .sort("day")
        .with_columns(a=pl.col("arrivals").cum_sum(), c=pl.col("cap").cum_sum())
        .with_columns(
            served=pl.col("c") + (pl.col("a") - pl.col("c")).cum_min().clip(upper_bound=0)
        )
        # the first day each served count is reached
        .filter(pl.col("served") > pl.col("served").shift(1).fill_null(0))
        .select("day", "served")
    )
    shown = (
        queued.join_asof(days, left_on="position", right_on="served", strategy="forward")
        .with_columns(delay=pl.lit(delay), seen_day=pl.col("day"))
        .drop("due", "position", "day", "served")
    )
    return ShownAlarms.validate(shown.collect(), cast=True)
