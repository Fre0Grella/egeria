"""Index series, midnight index and daily consumption (docs/design/consumption.md)."""

from bisect import bisect_right

import dataframely as dy
import polars as pl

from egeria.core.readings import TIME_ZONE, Readings, ReadingType
from egeria.core.rejected import Rejected, RejectReason

# Index decreases up to this many litres are normal (half are the 1-litre resolution).
INDEX_TOLERANCE_L = 10
# Current readings used to settle conflicting midnight copies must be this close to midnight.
BRACKET_WINDOW = "1d"
# A current reading this close to the previous kept one says nothing about flow.
MIN_CURRENT_GAP_US = 3_600 * 10**6
# H: a dip or a spike must be closed by a good reading within this time of the drop.
DROP_WINDOW_US = 7 * 86_400 * 10**6
# D: a persistent drop up to this size is kept as a decrease; a larger one is a reset.
PERSISTENT_DECREASE_L = 50
# A transducer is flagged with at least FLAG_DROPS drop events in the trailing FLAG_WINDOW.
FLAG_DROPS = 3
FLAG_WINDOW_US = 90 * 86_400 * 10**6

METER = "meter_id"
CURRENT, MIDNIGHT = ReadingType.CURRENT.value, ReadingType.MIDNIGHT.value
KIND = pl.Enum([CURRENT, MIDNIGHT])  # same order as the strings, so sorts are unchanged


class IndexSeries(dy.Schema):
    """Clean current and midnight readings of every meter, in one series per transducer."""

    meter_id = dy.String(nullable=False)
    device_serial = dy.String(nullable=False)
    measured_at = dy.Datetime(nullable=False, time_zone=TIME_ZONE)
    reading_type = dy.Enum([CURRENT, MIDNIGHT], nullable=False)
    index_l = dy.Int64(nullable=False)
    copies = dy.Int32(nullable=False, min=1)
    segment = dy.Int32(nullable=False, min=0)
    flagged = dy.Bool(nullable=False)


class MidnightIndex(dy.Schema):
    """One clean index per meter and day; a new segment starts where the index is not continuous."""

    meter_id = dy.String(nullable=False)
    device_serial = dy.String(nullable=False)
    day = dy.Date(nullable=False)
    index_l = dy.Int64(nullable=False)
    copies = dy.Int32(nullable=False, min=1)
    segment = dy.Int32(nullable=False, min=0)
    flagged = dy.Bool(nullable=False)


class DailyConsumption(dy.Schema):
    meter_id = dy.String(nullable=False)
    day = dy.Date(nullable=False)
    consumption_l = dy.Int64(nullable=False)
    spread_days = dy.Int16(nullable=False, min=1)  # 1 = both midnights known
    day_hours = dy.Int8(nullable=False, min=23, max=25)
    decrease = dy.Bool(nullable=False)
    flagged = dy.Bool(nullable=False)


def _litres(value: pl.Expr) -> pl.Expr:
    return (value * 1000).round(0).cast(pl.Int64)


def _rejected(
    frame: pl.LazyFrame, reason: RejectReason, reading_type: str | None = None
) -> pl.LazyFrame:
    kind = pl.col("reading_type").cast(pl.String) if reading_type is None else pl.lit(reading_type)
    return frame.select(
        METER,
        kind.alias("reading_type"),
        "measured_at",
        "value",
        pl.lit(reason.value).alias("reason"),
    )


def _settle_copies(
    midnights: pl.LazyFrame, currents: pl.LazyFrame
) -> tuple[pl.LazyFrame, pl.DataFrame]:
    """One value per (meter, serial, midnight): equal copies merge; disagreeing copies are settled
    by the current readings around midnight, or the midnight is dropped.

    Returns the settled midnights (lazy over one materialised grouping) and the rejected copies.
    """
    key = [METER, "device_serial", "measured_at"]
    # One pass over the copies; read twice below, so materialised once.
    grouped = (
        midnights.group_by(key)
        .agg(
            copies=pl.len().cast(pl.Int32),
            value=pl.col("value").first(),
            # Every copy of a disagreeing midnight; empty when all copies agree.
            disputed=pl.col("value").filter(pl.col("value").n_unique() > 1),
        )
        .collect()
    )
    agreed = (
        grouped.lazy()
        .filter(pl.col("disputed").list.len() == 0)
        .select(*key, "value", index_l=_litres(pl.col("value")), copies="copies")
    )
    disputed = (
        grouped.filter(pl.col("disputed").list.len() > 0)
        .select(*key, "copies", value="disputed")
        .explode("value")
        .with_columns(index_l=_litres(pl.col("value")))
        .sort("measured_at")
    )
    # Only the current readings of transducers with a disputed midnight can bracket one: select
    # them before sorting (a few thousand rows instead of all current readings).
    around = (
        currents.join(
            disputed.lazy().select(METER, "device_serial").unique(),
            on=[METER, "device_serial"],
            how="semi",
        )
        .select(
            METER,
            "device_serial",
            pl.col("measured_at").alias("at"),
            current_l=_litres(pl.col("value")),
        )
        .sort("at")
        .collect()
    )
    bracketed = (
        disputed.join_asof(
            around.rename({"current_l": "before_l"}),
            left_on="measured_at",
            right_on="at",
            by=[METER, "device_serial"],
            strategy="backward",
            tolerance=BRACKET_WINDOW,
            # Both sides are sorted by time, hence within every meter and serial too.
            check_sortedness=False,
        )
        .drop("at")
        .join_asof(
            around.rename({"current_l": "after_l"}),
            left_on="measured_at",
            right_on="at",
            by=[METER, "device_serial"],
            strategy="forward",
            tolerance=BRACKET_WINDOW,
            check_sortedness=False,
        )
        .drop("at")
        .with_columns(
            fits=pl.col("index_l")
            .is_between(
                pl.col("before_l") - INDEX_TOLERANCE_L, pl.col("after_l") + INDEX_TOLERANCE_L
            )
            .fill_null(False)
        )
        # Several copies may carry the same right value: count distinct fitting values.
        .with_columns(fitting=pl.col("index_l").filter(pl.col("fits")).n_unique().over(key))
    )
    chosen = pl.col("fits") & (pl.col("fitting") == 1)
    settled = bracketed.filter(chosen).unique(key, keep="first")
    columns = [*key, "value", "index_l", "copies"]
    return pl.concat([agreed.select(columns), settled.lazy().select(columns)]), bracketed.filter(
        ~chosen
    )


def _keep_continuing_serial(index: pl.DataFrame) -> tuple[pl.LazyFrame, pl.DataFrame]:
    """Where two transducers report the same midnight, keep the one seen last for the meter.

    Only the few midnights reported by more than one transducer are ranked.
    """
    shared = index.select(pl.struct(METER, "measured_at").is_duplicated()).to_series()
    seen = index.group_by(METER, "device_serial").agg(
        last_seen=pl.col("measured_at").max(), seen=pl.len()
    )
    ranked = (
        index.filter(shared)
        .join(seen, on=[METER, "device_serial"])
        .with_columns(
            rank=pl.struct(pl.col("last_seen"), pl.col("seen"), pl.col("device_serial"))
            .rank("ordinal", descending=True)
            .over(METER, "measured_at")
        )
    )
    continuing = pl.concat(
        [
            index.lazy().filter(~shared),
            ranked.lazy().filter(pl.col("rank") == 1).select(index.columns),
        ]
    )
    return continuing, ranked.filter(pl.col("rank") > 1)


def _too_close(series: pl.DataFrame) -> list[int]:
    """Rows of current readings less than MIN_CURRENT_GAP after the previous kept current reading
    of the same transducer. Only runs of close readings need the sequential pass."""
    currents = series.filter(~pl.col("midnight")).with_columns(
        close=(
            (pl.col("t") - pl.col("t").shift(1) < MIN_CURRENT_GAP_US)
            & (pl.col("transducer") == pl.col("transducer").shift(1))
        ).fill_null(False)
    )
    runs = currents.filter(pl.col("close") | pl.col("close").shift(-1).fill_null(False))
    skipped: list[int] = []
    last_kept = 0
    for row, t, close in runs.select("row", "t", "close").iter_rows():
        if not close:  # first reading of a run of close readings: kept
            last_kept = t
        elif t - last_kept < MIN_CURRENT_GAP_US:
            skipped.append(row)
        else:
            last_kept = t
    return skipped


def _walk(t: list[int], v: list[int], midnight: list[bool]) -> tuple[dict[int, str], list[int]]:
    """Resolve the drops of one transducer's series (design: Drops).

    Returns the reason of every rejected position and the positions that start a new segment.
    """
    tol, window = INDEX_TOLERANCE_L, DROP_WINDOW_US
    n = len(v)
    rejected: dict[int, str] = {}
    resets: list[int] = []
    kept: list[int] = []
    segment_start = 0  # position in `kept` where the current segment starts
    i = 0
    while i < n:
        if not kept or v[i] >= v[kept[-1]] - tol:
            kept.append(i)
            i += 1
            continue
        ref = kept[-1]

        # Spike fix: reject kept readings back to the last one close enough to this reading.
        spike_from: int | None = None
        for k in range(len(kept) - 1, segment_start - 1, -1):
            if t[kept[k]] < t[i] - window:
                break
            if v[kept[k]] <= v[i] + tol:
                spike_from = k + 1
                break
        spike = kept[spike_from:] if spike_from is not None else None

        # Dip fix: reject this reading and the next ones until one is back near the reference.
        dip: list[int] | None = None
        past_window = False
        for m in range(i + 1, n):
            if t[m] > t[i] + window:
                past_window = True
                break
            if v[m] >= v[ref] - tol:
                dip = list(range(i, m))
                break

        if dip is None and not past_window and (spike is None or n - i <= len(spike)):
            # Later readings may still close a dip that rejects no more than the spike fix.
            for m in range(i, n):
                rejected[m] = RejectReason.PENDING.value
            break

        if dip is not None and spike is not None and len(dip) == len(spike):
            dip_midnights = sum(midnight[m] for m in dip)
            spike_midnights = sum(midnight[m] for m in spike)
            if dip_midnights < spike_midnights:
                spike = None
            elif spike_midnights < dip_midnights:
                dip = None
            else:
                for m in dip + spike:
                    rejected[m] = RejectReason.AMBIGUOUS.value
                del kept[spike_from:]
                i = dip[-1] + 1
                continue

        if dip is not None and (spike is None or len(dip) < len(spike)):
            for m in dip:
                rejected[m] = RejectReason.OUTLIER.value
            i = dip[-1] + 1
        elif spike is not None:
            for m in spike:
                rejected[m] = RejectReason.OUTLIER.value
            del kept[spike_from:]  # this reading is now in line with the new reference
        else:  # persistent
            if v[ref] - v[i] > PERSISTENT_DECREASE_L:
                resets.append(i)
                segment_start = len(kept)
            kept.append(i)
            i += 1
    return rejected, resets


def _flags(t: list[int], events: list[int]) -> list[bool]:
    """Whether each time has at least FLAG_DROPS drop events in the window ending at it."""
    return [
        bisect_right(events, x) - bisect_right(events, x - FLAG_WINDOW_US) >= FLAG_DROPS for x in t
    ]


def _resolve_drops(frame: pl.DataFrame) -> pl.DataFrame:
    """Add `reason` (null when kept), `reset` and `flagged` to the merged series, which must be
    sorted by meter, serial, time and reading type (sorted by the caller: no second copy here)."""
    # The rule needs only these columns: work on them, not on copies of the whole series.
    narrow = frame.select(
        transducer=(
            (pl.col(METER) != pl.col(METER).shift(1))
            | (pl.col("device_serial") != pl.col("device_serial").shift(1))
        )
        .fill_null(True)
        .cum_sum(),
        t=pl.col("measured_at").dt.epoch("us"),
        index_l=pl.col("index_l"),
        midnight=pl.col("reading_type") == MIDNIGHT,
    ).with_row_index("row")
    too_close = _too_close(narrow)
    live = narrow.filter(~pl.col("row").is_in(too_close)).with_columns(
        event=(
            (pl.col("index_l").shift(1) - pl.col("index_l") > INDEX_TOLERANCE_L)
            & (pl.col("transducer") == pl.col("transducer").shift(1))
        ).fill_null(False)
    )
    del narrow
    troubled = live.filter(pl.col("event"))["transducer"].unique()

    reasons: dict[int, str] = dict.fromkeys(too_close, RejectReason.TOO_CLOSE.value)
    resets: list[int] = []
    flagged: list[int] = []
    for group in live.filter(pl.col("transducer").is_in(troubled.implode())).partition_by(
        "transducer", maintain_order=True
    ):
        rows: list[int] = group["row"].to_list()
        t: list[int] = group["t"].to_list()
        rejected, starts = _walk(t, group["index_l"].to_list(), group["midnight"].to_list())
        reasons.update((rows[m], reason) for m, reason in rejected.items())
        resets += [rows[m] for m in starts]
        events = [x for x, on in zip(t, group["event"].to_list(), strict=True) if on]
        flagged += [row for row, on in zip(rows, _flags(t, events), strict=True) if on]

    # Rows are positions in `frame`: scatter the outcome there instead of joining on them.
    n = frame.height
    return frame.with_columns(
        reason=pl.repeat(None, n, dtype=pl.String, eager=True).scatter(
            list(reasons), list(reasons.values())
        ),
        reset=pl.repeat(False, n, eager=True).scatter(resets, True),
        flagged=pl.repeat(False, n, eager=True).scatter(flagged, True),
    )


def index_series(
    readings: dy.LazyFrame[Readings],
) -> tuple[dy.LazyFrame[IndexSeries], dy.LazyFrame[Rejected]]:
    """Clean current and midnight readings together, and the readings left out with the reason.

    Memory (design: Results): each stage is materialised once and released when the next one
    exists; both outputs are computed here, so collecting them recomputes nothing.
    """
    indices = readings.filter(pl.col("reading_type").is_in([CURRENT, MIDNIGHT]))
    valid = indices.filter(pl.col("value") >= 0)
    currents = valid.filter(pl.col("reading_type") == CURRENT).with_columns(
        day=pl.col("measured_at").dt.date()
    )
    negative = _rejected(indices.filter(pl.col("value") < 0), RejectReason.NEGATIVE).collect()

    settled, conflicting = _settle_copies(
        valid.filter(pl.col("reading_type") == MIDNIGHT), currents
    )
    continuing, overlapping = _keep_continuing_serial(settled.collect())
    del settled
    # A transducer that loses a midnight to another loses its current readings of that day too.
    lost_days = (
        overlapping.lazy()
        .select(METER, "device_serial", day=pl.col("measured_at").dt.date())
        .unique()
    )
    by_day = [METER, "device_serial", "day"]

    columns = [METER, "device_serial", "measured_at", "reading_type", "value", "index_l", "copies"]
    merged = (
        pl.concat(
            [
                continuing.with_columns(reading_type=pl.lit(MIDNIGHT, KIND)).select(columns),
                currents.join(lost_days, on=by_day, how="anti")
                .with_columns(
                    reading_type=pl.col("reading_type").cast(KIND),
                    index_l=_litres(pl.col("value")),
                    copies=pl.lit(1, pl.Int32),
                )
                .select(columns),
            ]
        )
        # The order the drop rule walks in, sorted here so that only one copy ever exists.
        .sort(METER, "device_serial", "measured_at", "reading_type")
        .collect()
    )
    del continuing  # holds the settled midnights
    resolved = _resolve_drops(merged)
    del merged  # shares its columns with `resolved`

    rejected = pl.concat(
        [
            negative,
            _rejected(conflicting.lazy(), RejectReason.CONFLICTING_COPY, MIDNIGHT).collect(),
            _rejected(overlapping.lazy(), RejectReason.SERIAL_OVERLAP, MIDNIGHT).collect(),
            _rejected(
                currents.join(lost_days, on=by_day, how="semi"), RejectReason.SERIAL_OVERLAP
            ).collect(),
            resolved.filter(pl.col("reason").is_not_null()).select(
                METER,
                pl.col("reading_type").cast(pl.String),
                "measured_at",
                "value",
                "reason",
            ),
        ]
    )
    # Kept readings in time order per meter, gathered once through a sort permutation (a filter
    # then a sort would copy the whole series twice).
    kept = resolved.select(
        pl.arg_sort_by(
            pl.col("reason").is_not_null(), METER, "measured_at", "device_serial", "reading_type"
        ).head(resolved["reason"].null_count())
    ).to_series()
    series = (
        resolved.select(
            METER,
            "device_serial",
            "measured_at",
            "reading_type",
            "index_l",
            "copies",
            "reset",
            "flagged",
        )[kept]
        .with_columns(
            segment=(
                (pl.col("device_serial") != pl.col("device_serial").shift(1).over(METER)).fill_null(
                    True
                )
                | pl.col("reset")
            )
            .cum_sum()
            .over(METER)
            .cast(pl.Int32)
            - 1
        )
        .drop("reset")
        .select(
            METER,
            "device_serial",
            "measured_at",
            "reading_type",
            "index_l",
            "copies",
            "segment",
            "flagged",
        )
    )
    del resolved
    return (
        IndexSeries.validate(series.lazy(), cast=True),
        Rejected.validate(rejected.lazy(), cast=True),
    )


def midnight_index(series: dy.LazyFrame[IndexSeries]) -> dy.LazyFrame[MidnightIndex]:
    """The midnight readings of the index series, one per meter and day."""
    index = series.filter(pl.col("reading_type") == MIDNIGHT).select(
        METER,
        "device_serial",
        pl.col("measured_at").dt.date().alias("day"),
        "index_l",
        "copies",
        "segment",
        "flagged",
    )
    return MidnightIndex.validate(index, cast=True)


def _local_midnight(day: pl.Expr) -> pl.Expr:
    return day.cast(pl.Datetime("us")).dt.replace_time_zone(TIME_ZONE)


def daily_consumption(index: dy.LazyFrame[MidnightIndex]) -> dy.LazyFrame[DailyConsumption]:
    """Consumption per local day; a gap's total is spread evenly over its days."""
    segment_key = [METER, "segment"]
    steps = (
        index.sort(METER, "day")
        .with_columns(
            next_day=pl.col("day").shift(-1).over(segment_key),
            total=(pl.col("index_l").shift(-1) - pl.col("index_l")).over(segment_key),
            # A day carries the flag of the midnight that closes it (or closes its gap).
            closing_flag=pl.col("flagged").shift(-1).over(segment_key),
        )
        .filter(pl.col("next_day").is_not_null())
        .with_columns(spread_days=(pl.col("next_day") - pl.col("day")).dt.total_days())
    )
    # Truncate towards zero so negative totals split like positive ones; the remainder goes on
    # the last day, keeping the sum exact.
    share = pl.col("total").abs() // pl.col("spread_days") * pl.col("total").sign()
    days = (
        steps.with_columns(
            share=share,
            dates=pl.date_ranges(pl.col("day"), pl.col("next_day"), closed="left"),
        )
        .explode("dates")
        .with_columns(
            consumption_l=pl.when(pl.col("dates") == pl.col("next_day") - pl.duration(days=1))
            .then(pl.col("total") - pl.col("share") * (pl.col("spread_days") - 1))
            .otherwise(pl.col("share"))
        )
    )
    day = pl.col("dates")
    result = days.select(
        METER,
        day.alias("day"),
        "consumption_l",
        "spread_days",
        (
            (_local_midnight(day + pl.duration(days=1)) - _local_midnight(day)).dt.total_hours()
        ).alias("day_hours"),
        (pl.col("consumption_l") < 0).alias("decrease"),
        pl.col("closing_flag").alias("flagged"),
    )
    return DailyConsumption.validate(result, cast=True)
