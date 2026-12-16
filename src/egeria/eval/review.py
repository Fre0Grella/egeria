"""Precision by review: the groups, the sample, the verdicts, and what they say about any run
(design: evaluation.md, *Precision*)."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

import dataframely as dy
import polars as pl

from egeria.core.labels import LabelSource
from egeria.eval.matching import (
    PERIODS,
    Category,
    Matches,
    Period,
    Protocol,
    ShownAlarms,
)
from egeria.eval.metrics import Metrics, delay_of, leak_rows

REVIEWABLE = [
    Category.UNCERTAIN.value,
    Category.LABELLED_METER.value,
    Category.UNLABELLED_METER.value,
]
MIN_PER_GROUP = 5
Z = 1.96  # 95%


class Verdict(StrEnum):
    """The review app's six buttons."""

    HIDDEN_LEAK = "HIDDEN_LEAK"
    CONSTANT_LEAK = "CONSTANT_LEAK"
    TOO_SMALL = "TOO_SMALL"  # a real leak, not worth a call
    ANOMALOUS_CONSUMPTION = "ANOMALOUS_CONSUMPTION"
    FALSE_ALARM = "FALSE_ALARM"
    UNCERTAIN = "UNCERTAIN"


LEAK_VERDICTS = [Verdict.HIDDEN_LEAK.value, Verdict.CONSTANT_LEAK.value]
NOT_LEAK_VERDICTS = [Verdict.ANOMALOUS_CONSUMPTION.value, Verdict.FALSE_ALARM.value]


@dataclass(frozen=True)
class GroupCuts:
    severity_l_day: tuple[float, float]  # terciles
    duration_days: float  # median


class ReviewSample(dy.Schema):
    draw = dy.UInt32(nullable=False, min=1)  # review order: random across groups and periods
    meter_id = dy.String(nullable=False)
    start = dy.Date(nullable=False)  # the alarm's key, with meter_id
    period = dy.Enum(PERIODS, nullable=False)
    group = dy.String(nullable=False)
    group_size = dy.UInt32(nullable=False)  # reviewable alarms of the group in its period


class Verdicts(dy.Schema):
    meter_id = dy.String(nullable=False, primary_key=True)
    start = dy.Date(nullable=False, primary_key=True)
    end = dy.Date(nullable=True)  # the reviewed alarm's span, to reuse its verdict on overlaps
    session = dy.Int8(nullable=False, min=1, primary_key=True)
    verdict = dy.Enum([v.value for v in Verdict], nullable=False)
    reviewed_on = dy.Date(nullable=False)
    source = dy.Enum([s.value for s in LabelSource], nullable=False)
    note = dy.String(nullable=True)


class GroupPrecision(dy.Schema):
    group = dy.String(nullable=False, primary_key=True)
    group_size = dy.UInt32(nullable=False)
    reviewed = dy.UInt32(nullable=False)
    leaks = dy.UInt32(nullable=False)  # hidden or constant
    too_small = dy.UInt32(nullable=False)
    not_leaks = dy.UInt32(nullable=False)
    uncertain = dy.UInt32(nullable=False)  # left out of the precision
    precision = dy.Float64(nullable=True)  # leaks and too small / judged
    low = dy.Float64(nullable=True)  # Wilson 95%
    high = dy.Float64(nullable=True)


def duration_days(protocol: Protocol) -> pl.Expr:
    return (pl.coalesce("end", pl.lit(protocol.history_end)) - pl.col("start")).dt.total_days()


def group_of(cuts: GroupCuts, protocol: Protocol) -> pl.Expr:
    """Main reason x severity tercile x duration: e.g. minflow-sev2-short."""
    low, high = cuts.severity_l_day
    severity = pl.col("severity_l_day")
    return pl.concat_str(
        pl.when(pl.col("reason") == "MIN_FLOW_ABOVE_BAND")
        .then(pl.lit("minflow"))
        .otherwise(pl.lit("other")),
        pl.when(severity < low)
        .then(pl.lit("sev1"))
        .when(severity < high)
        .then(pl.lit("sev2"))
        .otherwise(pl.lit("sev3")),
        pl.when(duration_days(protocol) <= cuts.duration_days)
        .then(pl.lit("short"))
        .otherwise(pl.lit("long")),
        separator="-",
    )


def reviewable(alarms: pl.LazyFrame, cuts: GroupCuts, protocol: Protocol) -> pl.LazyFrame:
    """The alarms no label speaks for, with their group and its size in their period."""
    return (
        alarms.filter(pl.col("category").is_in(REVIEWABLE))
        .with_columns(group=group_of(cuts, protocol))
        .with_columns(group_size=pl.len().over("period", "group"))
    )


def group_cuts(alarms: pl.DataFrame, protocol: Protocol) -> GroupCuts:
    """Severity terciles and duration median of the tune period's reviewable alarms
    (`AlarmMatches`): computed once, then frozen."""
    tune = alarms.filter(
        pl.col("category").is_in(REVIEWABLE), pl.col("period") == Period.TUNE.value
    )
    cuts = tune.select(
        low=pl.col("severity_l_day").quantile(1 / 3),
        high=pl.col("severity_l_day").quantile(2 / 3),
        duration=duration_days(protocol).median(),
    ).row(0)
    return GroupCuts((float(cuts[0]), float(cuts[1])), float(cuts[2]))


def allocate(sizes: Mapping[str, int], n: int) -> dict[str, int]:
    """At least MIN_PER_GROUP a group, the rest by size with min-flow groups counted double."""
    take = {g: min(MIN_PER_GROUP, size) for g, size in sizes.items()}
    weight = {g: size * (2 if g.startswith("minflow") else 1) for g, size in sizes.items()}
    rest, total = max(0, n - sum(take.values())), sum(weight.values())
    share = {g: rest * w / total for g, w in weight.items()}
    for g in take:
        take[g] = min(sizes[g], take[g] + int(share[g]))
    for g in sorted(
        share, key=lambda g: share[g] - int(share[g]), reverse=True
    ):  # largest remainders
        if sum(take.values()) >= n:
            break
        if take[g] < sizes[g]:
            take[g] += 1
    return take


def review_sample(
    alarms: pl.DataFrame,
    cuts: GroupCuts,
    sizes: Mapping[str, int],
    seed: int,
    protocol: Protocol,
) -> dy.DataFrame[ReviewSample]:
    """`sizes[period]` reviewable alarms of each period (`AlarmMatches`), stratified by group,
    in one random order: a session that ends early is still a random sample of each group."""
    pool = reviewable(alarms.lazy(), cuts, protocol).sort("meter_id", "start").collect()
    parts: list[pl.DataFrame] = []
    for period, n in sizes.items():
        part = pool.filter(period=period)
        counts = dict(sorted(part.group_by("group").len().rows()))
        for group, k in allocate(counts, min(n, part.height)).items():
            parts.append(part.filter(group=group).sample(k, seed=seed))
    sample = (
        pl.concat(parts)
        .sample(fraction=1.0, shuffle=True, seed=seed)
        .with_row_index("draw", offset=1)
        .select(ReviewSample.column_names())
    )
    return ReviewSample.validate(sample, cast=True)


def wilson(successes: pl.Expr, n: pl.Expr) -> tuple[pl.Expr, pl.Expr]:
    p = successes / n
    centre = (p + Z**2 / (2 * n)) / (1 + Z**2 / n)
    half = Z * (p * (1 - p) / n + Z**2 / (4 * n**2)).sqrt() / (1 + Z**2 / n)
    return centre - half, centre + half


def review_precision(
    alarms: pl.DataFrame,
    verdicts: dy.DataFrame[Verdicts],
    cuts: GroupCuts,
    protocol: Protocol,
) -> dy.DataFrame[GroupPrecision]:
    """Precision of each group from the verdicts on the alarms (`AlarmMatches`) they reviewed."""
    verdict = pl.col("verdict")
    judged = pl.col("leaks") + pl.col("too_small") + pl.col("not_leaks")
    hits = pl.col("leaks") + pl.col("too_small")
    low, high = wilson(hits, judged)
    groups = (
        reviewable(alarms.lazy(), cuts, protocol)
        .join(
            verdicts.lazy().select("meter_id", "start", "verdict"),
            on=["meter_id", "start"],
            how="left",
        )
        .group_by("group")
        .agg(
            group_size=pl.len(),
            reviewed=verdict.count(),
            leaks=verdict.is_in(LEAK_VERDICTS).sum(),
            too_small=(verdict == Verdict.TOO_SMALL.value).sum(),
            not_leaks=verdict.is_in(NOT_LEAK_VERDICTS).sum(),
            uncertain=(verdict == Verdict.UNCERTAIN.value).sum(),
        )
        .with_columns(
            precision=pl.when(judged > 0).then(hits / judged),
            low=pl.when(judged > 0).then(low),
            high=pl.when(judged > 0).then(high),
        )
    )
    return GroupPrecision.validate(groups.collect(), cast=True)


def estimate(
    matches: Matches,
    shown: dy.DataFrame[ShownAlarms],
    precision: dy.DataFrame[GroupPrecision],
    verdicts: dy.DataFrame[Verdicts],
    cuts: GroupCuts,
    protocol: Protocol,
) -> dy.DataFrame[Metrics]:
    """Precision, unreported leaks and net value of any run, from the reviewed groups.

    Each alarm counts as a leak with a probability: 1 on a labelled leak, 0 near a negative
    letter; otherwise the verdict of a reviewed alarm it overlaps, or else its group's precision
    (the pooled one for a group nobody judged). Assumes a group's precision does not depend on the
    parameters: the second session checks it.
    """
    end = pl.coalesce("end", pl.lit(protocol.history_end))
    hits, judged = precision.select(
        hits=(pl.col("leaks") + pl.col("too_small")).sum(),
        judged=(pl.col("leaks") + pl.col("too_small") + pl.col("not_leaks")).sum(),
    ).row(0)
    if not judged:
        raise ValueError("no judged verdicts: precision cannot be estimated before a review")
    pooled = hits / judged
    reviewed = (
        verdicts.lazy()
        .filter(pl.col("verdict") != Verdict.UNCERTAIN.value)
        .select(
            "meter_id",
            "session",
            v_start="start",
            v_end=pl.coalesce("end", pl.lit(protocol.history_end)),
            v_p=pl.col("verdict").is_in([*LEAK_VERDICTS, Verdict.TOO_SMALL.value]).cast(pl.Float64),
        )
    )
    categories = matches.alarms.lazy().select("meter_id", "start", "period", "category")
    base = reviewable(
        shown.lazy().join(categories, on=["meter_id", "start"]).with_columns(span_end=end),
        cuts,
        protocol,
    )
    overlap = (
        base.join(reviewed, on="meter_id")
        .filter(pl.col("start") <= pl.col("v_end"), pl.col("v_start") <= pl.col("span_end"))
        .sort("session", descending=True)
        .group_by("meter_id", "start", maintain_order=True)
        .agg(pl.col("v_p").first())
    )
    groups = precision.lazy().select(
        "group",
        g_p=pl.col("precision").fill_null(pooled),
        g_n=pl.col("leaks") + pl.col("too_small") + pl.col("not_leaks"),
    )
    estimated = (
        base.join(overlap, on=["meter_id", "start"], how="left")
        .join(groups, on="group", how="left")
        .with_columns(g_p=pl.col("g_p").fill_null(pooled))
        .with_columns(
            p=pl.coalesce("v_p", "g_p"),
            # binomial variance of a group estimate, for the alarms that rely on it
            var=pl.when(pl.col("v_p").is_null() & (pl.col("g_n") > 0)).then(
                pl.col("g_p") * (1 - pl.col("g_p")) / pl.col("g_n")
            ),
            water_m3=pl.col("severity_l_day")
            * (pl.col("span_end") - pl.col("seen_day")).dt.total_days().clip(lower_bound=0)
            / 1000,
        )
    )
    per_group = estimated.group_by("period", "group").agg(
        leaks=pl.col("p").sum(),
        water_m3=(pl.col("p") * pl.col("water_m3")).sum(),
        # N_g^2 p(1-p)/n_g: the variance of the group's estimated leak count
        var=pl.col("var").sum() * pl.col("var").count(),
    )
    unreported = per_group.group_by("period").agg(
        pl.col("leaks").sum(), pl.col("water_m3").sum(), pl.col("var").sum()
    )
    labelled = (
        shown.lazy()
        .join(categories, on=["meter_id", "start"])
        .group_by("period")
        .agg(alarms=pl.len(), labelled_leaks=(pl.col("category") == Category.LEAK.value).sum())
    )
    letters = (
        leak_rows(matches, shown, protocol)
        .filter(group="all")
        .group_by("period")
        .agg(water_vs_letter_m3=pl.col("water_m3").sum())
    )
    days = (
        pl.when(pl.col("period") == Period.TUNE.value)
        .then((protocol.split - protocol.history_start).days)
        .otherwise((protocol.history_end - protocol.split).days + 1)
    )
    share = (pl.col("labelled_leaks") + pl.col("leaks")) / pl.col("alarms")
    margin = Z * pl.col("var").sqrt() / pl.col("alarms")
    water = pl.col("water_vs_letter_m3").fill_null(0) + pl.col("water_m3")
    wide = (
        labelled.join(unreported, on="period", how="left")
        .join(letters, on="period", how="left")
        .with_columns(pl.col("leaks", "water_m3", "var").fill_null(0))
        .select(
            "period",
            precision_by_review=share,
            precision_by_review_low=share - margin,
            precision_by_review_high=share + margin,
            unreported_leaks_day=pl.col("leaks") / days,
            unreported_water_m3=pl.col("water_m3"),
            net_value_eur_day=(
                water * protocol.tariff_eur_m3 - pl.col("alarms") * protocol.check_eur
            )
            / days,
            n=pl.col("alarms"),
        )
    )
    result = wide.unpivot(index=["period", "n"], variable_name="metric").with_columns(
        group=pl.lit("all"), delay=pl.lit(delay_of(shown))
    )
    return Metrics.validate(result.collect(), cast=True)
