"""What a run catches, how soon, at what load: point estimates and their intervals (design:
evaluation.md, *Metrics*)."""

from datetime import timedelta

import dataframely as dy
import numpy as np
import polars as pl

from egeria.core.labels import LeakKind
from egeria.eval.labels import Coverage
from egeria.eval.matching import (
    PERIODS,
    Category,
    Matches,
    Protocol,
    ShownAlarms,
    capacity,
    is_matched_leak,
    period_of,
)


class Metrics(dy.Schema):
    period = dy.Enum(PERIODS, nullable=False)
    delay = dy.Int8(nullable=False, min=0)
    metric = dy.String(nullable=False)
    group = dy.String(nullable=False)  # all, kind=..., source=..., category=...
    value = dy.Float64(nullable=True)  # null when there is nothing to compute it on
    n = dy.Int32(nullable=False, min=0)  # the count it rests on


class Intervals(dy.Schema):
    period = dy.Enum(PERIODS, nullable=False)
    delay = dy.Int8(nullable=False, min=0)
    metric = dy.String(nullable=False)
    group = dy.String(nullable=False)
    low = dy.Float64(nullable=True)  # 2.5th and 97.5th percentiles of the resamples
    high = dy.Float64(nullable=True)


def stat(name: str, value: pl.Expr, n: pl.Expr) -> pl.Expr:
    return pl.struct(value=value.cast(pl.Float64), n=n.cast(pl.Int32)).alias(name)


def long(wide: pl.LazyFrame, by: list[str]) -> pl.LazyFrame:
    """One `stat` column per metric into rows of `metric`, `value`, `n`."""
    return wide.unpivot(index=by, variable_name="metric").unnest("value")


def delay_of(shown: dy.DataFrame[ShownAlarms]) -> int:
    return int(shown.select(pl.col("delay").max().fill_null(0)).item())


def leak_water_days(protocol: Protocol) -> pl.Expr:
    """Days of a leak's water its detection saves (negative: loses) against today's letter.

    Raised with a letter: from the alarm to the letter, both capped at the leak's end, so a leak
    seen after its letter loses the days in between. Raised without a letter: the rest of the leak.
    Missed with a letter: the leak from the letter to its end, which nobody would call about.
    """
    end = pl.coalesce("leak_end", pl.lit(protocol.history_end))
    raised, letter = pl.col("first_start").is_not_null(), pl.col("sent_on").is_not_null()

    def days(a: pl.Expr, b: pl.Expr) -> pl.Expr:
        return (a - b).dt.total_days()

    return (
        pl.when(raised & letter)
        .then(days(pl.min_horizontal("sent_on", end), pl.min_horizontal("seen_day", end)))
        .when(raised)
        .then(days(end, pl.col("seen_day")).clip(lower_bound=0))
        .when(letter)
        .then(-days(end, pl.col("sent_on")).clip(lower_bound=0))
        .otherwise(0)
    )


def leak_rows(
    matches: Matches, shown: dy.DataFrame[ShownAlarms], protocol: Protocol
) -> pl.LazyFrame:
    """One row per matchable leak and group it counts in (all, its kind, its source)."""
    seen = shown.lazy().select("meter_id", pl.col("start").alias("first_start"), "seen_day")
    raised = pl.col("first_start").is_not_null()
    return (
        matches.leaks.lazy()
        .filter(is_matched_leak(), pl.col("period").is_not_null())
        .join(seen, on=["meter_id", "first_start"], how="left")
        .with_columns(
            raised=raised,
            letter=pl.col("sent_on").is_not_null(),
            delay_days=(pl.col("seen_day") - pl.col("leak_start")).dt.total_days(),
            lead_days=(pl.col("sent_on") - pl.col("seen_day")).dt.total_days(),
            water_m3=pl.col("rate_l_day") * leak_water_days(protocol) / 1000,
            group=pl.concat_list(
                pl.lit("all"),
                pl.lit("kind=") + pl.col("kind").cast(pl.String),
                pl.lit("source=") + pl.col("source").cast(pl.String),
            ),
        )
        .explode("group")
        .select(
            "meter_id",
            "period",
            "group",
            "raised",
            "letter",
            "delay_days",
            "lead_days",
            "water_m3",
            "alarms",
        )
    )


def negative_rows(matches: Matches) -> pl.LazyFrame:
    """Letters labelled no leak or anomalous consumption, with the alarms near them."""
    negatives = [LeakKind.NO_LEAK.value, LeakKind.ANOMALOUS_CONSUMPTION.value]
    return (
        matches.leaks.lazy()
        .filter(
            pl.col("kind").is_in(negatives),
            pl.col("sent_on").is_not_null(),
            pl.col("coverage") != Coverage.METER_NOT_READ.value,
        )
        .select(
            "meter_id",
            "period",
            group=pl.lit("kind=") + pl.col("kind").cast(pl.String),
            alarmed=pl.col("alarms") > 0,
        )
    )


def leak_stats(rows: pl.LazyFrame, by: list[str]) -> pl.LazyFrame:
    raised, letter = pl.col("raised"), pl.col("letter")
    seen_letter = raised & letter
    wide = rows.group_by(by).agg(
        stat("leaks", pl.len(), pl.len()),
        stat("recall", raised.mean(), pl.len()),
        stat("delay_p25", pl.col("delay_days").filter(raised).quantile(0.25), raised.sum()),
        stat("delay_median", pl.col("delay_days").filter(raised).median(), raised.sum()),
        stat("delay_p75", pl.col("delay_days").filter(raised).quantile(0.75), raised.sum()),
        stat(
            "before_letter", (pl.col("lead_days") > 0).filter(seen_letter).mean(), seen_letter.sum()
        ),
        stat("lead_median", pl.col("lead_days").filter(seen_letter).median(), seen_letter.sum()),
        stat("water_vs_letter_m3", pl.col("water_m3").sum(), pl.col("water_m3").count()),
        stat("fragmentation", (pl.col("alarms") > 1).filter(raised).mean(), raised.sum()),
    )
    return long(wide, by)


def negative_stats(rows: pl.LazyFrame, by: list[str]) -> pl.LazyFrame:
    wide = rows.group_by(by).agg(stat("labelled_negatives", pl.col("alarmed").mean(), pl.len()))
    return long(wide, by)


def alarm_stats(
    matches: Matches,
    shown: dy.DataFrame[ShownAlarms],
    meters_active: pl.DataFrame,
    protocol: Protocol,
) -> pl.LazyFrame:
    """Composition and load: every alarm counted, no sample, so no interval."""
    delay = delay_of(shown)
    categories = matches.alarms.lazy().select("meter_id", "start", "period", "category")
    shown_alarms = shown.lazy().join(categories, on=["meter_id", "start"])
    composition = long(
        shown_alarms.group_by("period").agg(
            stat("alarms", pl.len(), pl.len()),
            stat(
                "precision_lower_bound",
                (pl.col("category") == Category.LEAK.value).mean(),
                pl.len(),
            ),
        ),
        ["period"],
    ).with_columns(group=pl.lit("all"))
    by_category = shown_alarms.group_by("period", "category").agg(
        value=pl.len().cast(pl.Float64), n=pl.len().cast(pl.Int32)
    )
    by_category = by_category.select(
        "period",
        "value",
        "n",
        metric=pl.lit("alarms"),
        group=pl.lit("category=") + pl.col("category").cast(pl.String),
    )
    due = shown.lazy().group_by(day=pl.col("raised_day") + timedelta(delay)).agg(due=pl.len())
    days = (
        meters_active.lazy()
        .filter(
            pl.col("day").is_between(protocol.history_start, protocol.history_end),
            pl.col("meters") > 0,
        )
        .join(due, on="day", how="left")
        .with_columns(
            pl.col("due").fill_null(0),
            period=period_of(pl.col("day"), protocol),
            cap=capacity(protocol),
        )
        .with_columns(per_1000=pl.col("due") / pl.col("meters") * 1000)
    )
    load = long(
        days.group_by("period").agg(
            stat("alarms_day_mean", pl.col("due").mean(), pl.len()),
            stat("alarms_day_p95", pl.col("due").quantile(0.95), pl.len()),
            stat("alarms_day_max", pl.col("due").max(), pl.len()),
            stat("alarms_1000_mean", pl.col("per_1000").mean(), pl.len()),
            stat("alarms_1000_p95", pl.col("per_1000").quantile(0.95), pl.len()),
            stat("days_over_budget", (pl.col("due") > pl.col("cap")).sum(), pl.len()),
        ),
        ["period"],
    ).with_columns(group=pl.lit("all"))
    columns = ["period", "metric", "group", "value", "n"]
    return pl.concat(
        [composition.select(columns), by_category.select(columns), load.select(columns)],
        how="vertical_relaxed",
    )


def metrics(
    matches: Matches,
    shown: dy.DataFrame[ShownAlarms],
    meters_active: pl.DataFrame,
    protocol: Protocol,
) -> dy.DataFrame[Metrics]:
    """Point estimates for one delay (the one `shown` was built with), per period.

    `meters_active`: `day`, `meters` (meters with data that day).
    """
    columns = ["period", "metric", "group", "value", "n"]
    by = ["period", "group"]
    frames = [
        leak_stats(leak_rows(matches, shown, protocol), by).select(columns),
        negative_stats(negative_rows(matches), by).select(columns),
        alarm_stats(matches, shown, meters_active, protocol).select(columns),
    ]
    result = (
        pl.concat(frames, how="vertical_relaxed")
        .filter(pl.col("period").is_not_null())
        .with_columns(delay=pl.lit(delay_of(shown)))
    )
    return Metrics.validate(result.collect(), cast=True)


def bootstrap(
    matches: Matches,
    shown: dy.DataFrame[ShownAlarms],
    protocol: Protocol,
    resamples: int = 1000,
    seed: int = 0,
) -> dy.DataFrame[Intervals]:
    """95% intervals of the label metrics, resampling meters (a meter's labels stay together:
    they share plumbing and data quality). Load and composition count every alarm: no interval."""
    rows = leak_rows(matches, shown, protocol).collect()
    negatives = negative_rows(matches).collect()
    meters = pl.concat([rows["meter_id"], negatives["meter_id"]]).unique().sort()
    rng = np.random.default_rng(seed)
    picks = pl.DataFrame(
        {
            "b": np.repeat(np.arange(resamples), meters.len()),
            "meter_id": meters.gather(rng.integers(0, meters.len(), size=resamples * meters.len())),
        }
    ).lazy()
    by = ["b", "period", "group"]
    resampled = pl.concat(
        [
            leak_stats(picks.join(rows.lazy(), on="meter_id"), by).select(*by, "metric", "value"),
            negative_stats(picks.join(negatives.lazy(), on="meter_id"), by).select(
                *by, "metric", "value"
            ),
        ]
    )
    intervals = (
        resampled.group_by("period", "metric", "group")
        .agg(
            low=pl.col("value").quantile(0.025, interpolation="linear"),
            high=pl.col("value").quantile(0.975, interpolation="linear"),
        )
        .filter(pl.col("period").is_not_null())
        .with_columns(delay=pl.lit(delay_of(shown)))
    )
    return Intervals.validate(intervals.collect(), cast=True)
