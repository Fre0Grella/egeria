"""Index series, midnight index, daily consumption and interval flow (design: consumption.md)."""

import math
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
# D: a persistent drop up to this size is kept as a decrease; a larger one is a register step.
PERSISTENT_DECREASE_L = 50
# A rise is a register step when its flow is above Q4 of a DN15 meter and this many times the flow
# of both neighbouring intervals; intervals shorter than STEP_MIN_HOURS count as that long.
STEP_FLOW_L_H = 3_125
STEP_RATIO = 50
STEP_MIN_HOURS = 1.0
# A transducer is flagged with at least FLAG_DROPS drop events in the trailing FLAG_WINDOW.
FLAG_DROPS = 3
FLAG_WINDOW_US = 90 * 86_400 * 10**6
# Working memory of the index series per reading, measured on the whole extraction (2026-11-14):
# one pass over 78.9 M readings used about 6 GB above the Python process.
BYTES_PER_READING = 80
# Default share of the memory available at the start that one batch may use; the rest is left to
# the caller's own frames. A machine dedicated to these runs can use more (`share`).
MEMORY_SHARE = 0.5

METER = "meter_id"
CURRENT, MIDNIGHT = ReadingType.CURRENT.value, ReadingType.MIDNIGHT.value
KIND = pl.Enum([CURRENT, MIDNIGHT])  # same order as the strings, so sorts are unchanged


class IndexSeries(dy.Schema):
    """Clean current and midnight readings of every meter, in one series per transducer.

    Rows are in time order per meter, as `index_series` returns them; the functions reading the
    series rely on it.
    """

    meter_id = dy.String(nullable=False)
    device_serial = dy.String(nullable=False)
    measured_at = dy.Datetime(nullable=False, time_zone=TIME_ZONE)
    reading_type = dy.Enum([CURRENT, MIDNIGHT], nullable=False)
    index_l = dy.Int64(nullable=False)
    copies = dy.Int32(nullable=False, min=1)
    segment = dy.Int32(nullable=False, min=0)
    flagged = dy.Bool(nullable=False)
    step = dy.Bool(nullable=False)  # a register step: a jump of the index that is not water


class MidnightIndex(dy.Schema):
    """One clean index per meter and day; `step`: a register step since the previous midnight."""

    meter_id = dy.String(nullable=False)
    device_serial = dy.String(nullable=False)
    day = dy.Date(nullable=False)
    index_l = dy.Int64(nullable=False)
    copies = dy.Int32(nullable=False, min=1)
    segment = dy.Int32(nullable=False, min=0)
    flagged = dy.Bool(nullable=False)
    step = dy.Bool(nullable=False)


class DailyConsumption(dy.Schema):
    meter_id = dy.String(nullable=False)
    day = dy.Date(nullable=False)
    consumption_l = dy.Int64(nullable=False)
    spread_days = dy.Int16(nullable=False, min=1)  # 1 = both midnights known
    day_hours = dy.Int8(nullable=False, min=23, max=25)
    decrease = dy.Bool(nullable=False)
    flagged = dy.Bool(nullable=False)
    step = dy.Bool(nullable=False)


class IntervalFlow(dy.Schema):
    """Flow between consecutive current readings of the same segment."""

    meter_id = dy.String(nullable=False)
    start = dy.Datetime(nullable=False, time_zone=TIME_ZONE)
    end = dy.Datetime(nullable=False, time_zone=TIME_ZONE)
    litres = dy.Int64(nullable=False)
    hours = dy.Float64(nullable=False, min_exclusive=0)
    flow_l_h = dy.Float64(nullable=False)
    flagged = dy.Bool(nullable=False)
    step = dy.Bool(nullable=False)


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
    stats: pl.DataFrame, midnights: pl.LazyFrame, currents: pl.LazyFrame
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """One value per (meter, serial, midnight): equal copies merge; disagreeing copies are settled
    by the current readings around midnight, or the midnight is dropped (settled, rejected).

    `stats` has one row per midnight with its copy count and lowest and highest value. Only the
    few disputed midnights are read again, with the current readings of their transducers.
    """
    key = [METER, "device_serial", "measured_at"]
    disputed = stats.filter(pl.col("value") != pl.col("highest")).select(*key, "copies")
    pairs = disputed.select(METER, "device_serial").unique()
    # Phase 2 (CLAUDE.md, rule 5): stream the copies and current readings against the small keys.
    copies, around = pl.collect_all(
        [
            midnights.join(disputed.lazy(), on=key)
            .with_columns(index_l=_litres(pl.col("value")))
            .sort("measured_at"),
            currents.join(pairs.lazy(), on=[METER, "device_serial"], how="semi")
            .select(METER, "device_serial", pl.col("measured_at").alias("at"), "index_l")
            .sort("at"),
        ]
    )
    bracketed = (
        copies.join_asof(
            around.rename({"index_l": "before_l"}),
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
            around.rename({"index_l": "after_l"}),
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
    columns = [*key, "value", "index_l", "copies"]
    agreed = stats.filter(pl.col("value") == pl.col("highest")).with_columns(
        index_l=_litres(pl.col("value"))
    )
    settled = pl.concat(
        [agreed.select(columns), bracketed.filter(chosen).unique(key, keep="first").select(columns)]
    )
    return settled, bracketed.filter(~chosen)


def _keep_continuing_serial(index: pl.DataFrame) -> tuple[pl.LazyFrame, pl.DataFrame]:
    """Where two transducers report the same midnight, keep the one seen last for the meter
    (kept, rejected). Only the few midnights reported by more than one transducer are ranked."""
    columns = index.columns
    marked = index.with_columns(shared=pl.struct(METER, "measured_at").is_duplicated())
    seen = index.group_by(METER, "device_serial").agg(
        last_seen=pl.col("measured_at").max(), seen=pl.len()
    )
    ranked = (
        marked.filter("shared")
        .join(seen, on=[METER, "device_serial"])
        .with_columns(
            rank=pl.struct(pl.col("last_seen"), pl.col("seen"), pl.col("device_serial"))
            .rank("ordinal", descending=True)
            .over(METER, "measured_at")
        )
    )
    kept = pl.concat(
        [
            marked.lazy().filter(~pl.col("shared")).select(columns),
            ranked.lazy().filter(pl.col("rank") == 1).select(columns),
        ]
    )
    return kept, ranked.filter(pl.col("rank") > 1).select(columns)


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

    Returns the reason of every rejected position and the positions of persistent drops above D
    (register steps). A spike fix never looks back past such a drop.
    """
    tol, window = INDEX_TOLERANCE_L, DROP_WINDOW_US
    n = len(v)
    rejected: dict[int, str] = {}
    steps: list[int] = []
    kept: list[int] = []
    drop_start = 0  # position in `kept` after the last persistent drop: spike fixes stop there
    i = 0
    while i < n:
        if not kept or v[i] >= v[kept[-1]] - tol:
            kept.append(i)
            i += 1
            continue
        ref = kept[-1]

        # Spike fix: reject kept readings back to the last one close enough to this reading.
        spike_from: int | None = None
        for k in range(len(kept) - 1, drop_start - 1, -1):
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
                steps.append(i)
                drop_start = len(kept)
            kept.append(i)
            i += 1
    return rejected, steps


def _flags(t: list[int], events: list[int]) -> list[bool]:
    """Whether each time has at least FLAG_DROPS drop events in the window ending at it."""
    return [
        bisect_right(events, x) - bisect_right(events, x - FLAG_WINDOW_US) >= FLAG_DROPS for x in t
    ]


def _resolve_drops(walk: pl.DataFrame) -> list[pl.Series]:
    """`reason` (null when kept), `drop_step` and `flagged` for each row of the walk input, which is
    sorted by transducer, time and reading type."""
    narrow = walk.select(
        pl.col("tid").alias("transducer"),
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
    steps: list[int] = []
    flagged: list[int] = []
    for group in live.filter(pl.col("transducer").is_in(troubled.implode())).partition_by(
        "transducer", maintain_order=True
    ):
        rows: list[int] = group["row"].to_list()
        t: list[int] = group["t"].to_list()
        rejected, drops = _walk(t, group["index_l"].to_list(), group["midnight"].to_list())
        reasons.update((rows[m], reason) for m, reason in rejected.items())
        steps += [rows[m] for m in drops]
        events = [x for x, on in zip(t, group["event"].to_list(), strict=True) if on]
        flagged += [row for row, on in zip(rows, _flags(t, events), strict=True) if on]

    n = walk.height
    return [
        pl.repeat(None, n, dtype=pl.String, eager=True)
        .scatter(list(reasons), list(reasons.values()))
        .alias("reason"),
        pl.repeat(False, n, eager=True).scatter(steps, True).alias("drop_step"),
        pl.repeat(False, n, eager=True).scatter(flagged, True).alias("flagged"),
    ]


def _rise_flow(key: list[str]) -> pl.Expr:
    """Flow of the interval each reading closes, from the previous reading of the segment; intervals
    shorter than STEP_MIN_HOURS count as that long (design: Register steps)."""
    hours = (pl.col("measured_at") - pl.col("measured_at").shift(1)).dt.total_microseconds() / 3.6e9
    litres = pl.col("index_l") - pl.col("index_l").shift(1)
    return (litres / hours.clip(lower_bound=STEP_MIN_HOURS)).over(key).alias("rise_flow")


def _rise_step(key: list[str]) -> pl.Expr:
    """A rise above STEP_FLOW_L_H and STEP_RATIO times both neighbouring intervals' flow."""
    flow = pl.col("rise_flow")
    neighbours = pl.max_horizontal(
        flow.shift(1).over(key).fill_null(0), flow.shift(-1).over(key).fill_null(0)
    )
    return ((flow > STEP_FLOW_L_H) & (flow > STEP_RATIO * neighbours)).fill_null(False)


def batches_for(readings: int, available_bytes: int, share: float = MEMORY_SHARE) -> int:
    """Batches of meters for `index_series` so that one batch fits the machine it runs on.

    `readings` is the size of the input (an upper bound is fine), `available_bytes` the memory
    available when the run starts and `share` the part of it one batch may use. The result never
    changes the output, only speed and memory.
    """
    if available_bytes <= 0:
        raise ValueError(f"available memory must be positive, got {available_bytes}")
    if not 0 < share <= 1:
        raise ValueError(f"memory share must be in (0, 1], got {share}")
    return max(1, math.ceil(readings * BYTES_PER_READING / (available_bytes * share)))


def index_series(
    readings: dy.LazyFrame[Readings], batches: int = 1
) -> tuple[dy.LazyFrame[IndexSeries], dy.LazyFrame[Rejected]]:
    """Clean current and midnight readings together, and the readings left out with the reason.

    Meters are independent, so with `batches` > 1 they are processed in that many contiguous
    ranges of meter ids, one after the other: memory is bounded by a range, not by the whole
    extraction (decision log, 2026-11-14). Ranges are concatenated in order, so the result is the
    same whatever the number of batches.
    """
    if batches <= 1:
        parts = [_index_batch(readings)]
    else:
        meters = readings.select(pl.col(METER).unique().sort()).collect().to_series()
        n = meters.len()
        bounds = [(i * n // batches, (i + 1) * n // batches) for i in range(batches)]
        # Literal bounds: a bare string here would be read as a column name.
        in_range = [
            pl.col(METER).is_between(pl.lit(meters[a]), pl.lit(meters[b - 1]))
            for a, b in bounds
            if b > a
        ]
        parts = [_index_batch(readings.filter(meter_range)) for meter_range in in_range]
    series = pl.concat([part[0] for part in parts])
    rejected = pl.concat([part[1] for part in parts])
    return (
        IndexSeries.validate(series.lazy(), cast=True),
        Rejected.validate(rejected.lazy(), cast=True),
    )


def _index_batch(readings: pl.LazyFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Index series and rejected readings of the meters in `readings` (series, rejected).

    Three streaming phases (CLAUDE.md, pipeline rule 5, exception): every join runs against a small
    result already collected, so no branch waits on another fed by the same scan. 1: copy counts,
    transducer ids and negatives; 2: disputed copies and overlaps; 3: the drop rule's input. The
    drop rule is a walk in Python (rule 3, exception) on integer transducer ids, numbered in
    (meter, serial) order so that sorting by id sorts like the strings, joined back at the end.
    """
    indices = readings.select(
        METER, "device_serial", "reading_type", "measured_at", "value"
    ).filter(pl.col("reading_type").is_in([CURRENT, MIDNIGHT]))
    valid = indices.filter(pl.col("value") >= 0)
    midnights = valid.filter(pl.col("reading_type") == MIDNIGHT).drop("reading_type")
    currents = (
        valid.filter(pl.col("reading_type") == CURRENT)
        .drop("reading_type")
        .with_columns(index_l=_litres(pl.col("value")), day=pl.col("measured_at").dt.date())
    )
    key = [METER, "device_serial", "measured_at"]

    # Phase 1: aggregates and small frames, one streaming pass each.
    stats, ids, negative = pl.collect_all(
        [
            midnights.group_by(key).agg(
                copies=pl.len().cast(pl.Int32),
                # Copies disagree when lowest and highest differ: two numbers per midnight,
                # where counting distinct values would keep a set for each of 15 M midnights.
                value=pl.col("value").min(),
                highest=pl.col("value").max(),
            ),
            # Every transducer with a valid reading; ids follow (meter, serial) order.
            valid.select(METER, "device_serial")
            .unique()
            .sort(METER, "device_serial")
            .with_row_index("tid")
            .with_columns(meter_rank=pl.col(METER).rank("dense")),
            _rejected(indices.filter(pl.col("value") < 0), RejectReason.NEGATIVE),
        ]
    )

    # Phase 2: settle the disputed copies, then the overlapping transducers.
    settled, conflicting = _settle_copies(stats, midnights, currents)
    del stats
    continuing, overlapping = _keep_continuing_serial(settled)
    # A transducer that loses a midnight to another loses its current readings of that day too.
    by_day = [METER, "device_serial", "day"]
    lost_days = overlapping.select(
        METER, "device_serial", day=pl.col("measured_at").dt.date()
    ).unique()

    # Phase 3: the drop rule's input, narrow and numeric, sorted in walking order.
    columns = [METER, "device_serial", "measured_at", "reading_type", "index_l", "copies"]
    merged = pl.concat(
        [
            continuing.with_columns(reading_type=pl.lit(MIDNIGHT, KIND)).select(columns),
            currents.join(lost_days.lazy(), on=by_day, how="anti")
            .with_columns(reading_type=pl.lit(CURRENT, KIND), copies=pl.lit(1, pl.Int32))
            .select(columns),
        ]
    )
    walk, lost = pl.collect_all(
        [
            merged.join(ids.lazy(), on=[METER, "device_serial"])
            .select("tid", "meter_rank", "measured_at", "reading_type", "index_l", "copies")
            .sort("tid", "measured_at", "reading_type"),
            _rejected(
                currents.join(lost_days.lazy(), on=by_day, how="semi"),
                RejectReason.SERIAL_OVERLAP,
                CURRENT,
            ),
        ]
    )
    del settled, continuing

    resolved = walk.with_columns(_resolve_drops(walk)).lazy()
    names = ids.lazy().select("tid", METER, "device_serial")
    series = (
        resolved.filter(pl.col("reason").is_null())
        .sort("meter_rank", "measured_at", "tid", "reading_type")
        # A new segment only at a change of transducer (design: Register steps).
        .with_columns(
            segment=(pl.col("tid") != pl.col("tid").shift(1).over("meter_rank"))
            .fill_null(True)
            .cum_sum()
            .over("meter_rank")
            .cast(pl.Int32)
            - 1
        )
        .with_columns(_rise_flow(["meter_rank", "segment"]))
        .with_columns(step=pl.col("drop_step") | _rise_step(["meter_rank", "segment"]))
        .join(names, on="tid", how="left", maintain_order="left")
        .select(
            METER,
            "device_serial",
            "measured_at",
            "reading_type",
            "index_l",
            "copies",
            "segment",
            "flagged",
            "step",
        )
    )
    dropped = (
        resolved.filter(pl.col("reason").is_not_null())
        .join(names, on="tid", how="left", maintain_order="left")
        .select(
            METER,
            pl.col("reading_type").cast(pl.String),
            "measured_at",
            # Values are whole litres; rounding removes the last-digit error of the division.
            (pl.col("index_l") / 1000).round(3).alias("value"),
            "reason",
        )
    )
    rejected = pl.concat(
        [
            negative.lazy(),
            _rejected(conflicting.lazy(), RejectReason.CONFLICTING_COPY, MIDNIGHT),
            _rejected(overlapping.lazy(), RejectReason.SERIAL_OVERLAP, MIDNIGHT),
            lost.lazy(),
            dropped,
        ]
    )
    # Collected here so that the batch's working frames are freed before the next batch.
    series_df, rejected_df = pl.collect_all([series, rejected])
    return series_df, rejected_df


def midnight_index(series: dy.LazyFrame[IndexSeries]) -> dy.LazyFrame[MidnightIndex]:
    """The midnight readings of the index series, one per meter and day, each with `step` when a
    register step happened since the previous midnight of the segment."""
    segment_key = [METER, "segment"]
    index = (
        series.with_columns(steps_so_far=pl.col("step").cum_sum().over(segment_key))
        .filter(pl.col("reading_type") == MIDNIGHT)
        .select(
            METER,
            "device_serial",
            pl.col("measured_at").dt.date().alias("day"),
            "index_l",
            "copies",
            "segment",
            "flagged",
            step=(
                pl.col("steps_so_far")
                - pl.col("steps_so_far").shift(1).over(segment_key).fill_null(0)
            )
            > 0,
        )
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
            # A day carries the flag and the step of the midnight that closes it (or its gap).
            closing_flag=pl.col("flagged").shift(-1).over(segment_key),
            closing_step=pl.col("step").shift(-1).over(segment_key),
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
        pl.col("closing_step").alias("step"),
    )
    return DailyConsumption.validate(result, cast=True)


def interval_flow(series: dy.LazyFrame[IndexSeries]) -> dy.LazyFrame[IntervalFlow]:
    """Litres, real elapsed hours and flow between consecutive current readings of a segment.

    The series is in time order per meter (`IndexSeries`), so no sort is needed here.
    """
    segment_key = [METER, "segment"]
    intervals = (
        # Steps of any reading, midnights included, before keeping the current readings.
        series.with_columns(steps_so_far=pl.col("step").cum_sum().over(segment_key))
        .filter(pl.col("reading_type") == CURRENT)
        .with_columns(
            end=pl.col("measured_at").shift(-1).over(segment_key),
            litres=(pl.col("index_l").shift(-1) - pl.col("index_l")).over(segment_key),
            # An interval carries the flag of the reading that closes it, and `step` when a register
            # step lies inside it.
            closing_flag=pl.col("flagged").shift(-1).over(segment_key),
            step=(pl.col("steps_so_far").shift(-1) - pl.col("steps_so_far")).over(segment_key) > 0,
        )
        .filter(pl.col("end").is_not_null())
        # Differences of zone-aware datetimes are real elapsed time, clock changes included.
        .with_columns(hours=(pl.col("end") - pl.col("measured_at")).dt.total_microseconds() / 3.6e9)
    )
    result = intervals.select(
        METER,
        pl.col("measured_at").alias("start"),
        "end",
        "litres",
        "hours",
        (pl.col("litres") / pl.col("hours")).alias("flow_l_h"),
        pl.col("closing_flag").alias("flagged"),
        "step",
    )
    return IntervalFlow.validate(result, cast=True)


# Night interval and daily minimum flow (#8) ---------------------------------------------------

NIGHT, MIN_FLOW = ReadingType.NIGHT_INTERVAL.value, ReadingType.MIN_FLOW.value
# A night interval at or above this is the transducer's counter overflowing, not water.
NIGHT_OVERFLOW_L = 32_768


class NightInterval(dy.Schema):
    """Litres used in the night window (02:00-05:00 local) of each meter and day."""

    meter_id = dy.String(nullable=False)
    day = dy.Date(nullable=False)
    litres = dy.Int64(nullable=False, min=0)
    window_hours = dy.Int8(nullable=False, min=2, max=4)
    implausible = dy.Bool(nullable=False)


class DailyMinFlow(dy.Schema):
    """The lowest flow each meter reached in a day: a leak keeps it above zero."""

    meter_id = dy.String(nullable=False)
    day = dy.Date(nullable=False)
    min_flow_l_h = dy.Float64(nullable=False, min=0)
    readings = dy.Int32(nullable=False, min=1)


def night_interval(
    readings: dy.LazyFrame[Readings],
) -> tuple[dy.LazyFrame[NightInterval], dy.LazyFrame[Rejected]]:
    """One night interval per meter and day; counter overflows are rejected (`OVERFLOW`)."""
    nights = readings.filter(pl.col("reading_type") == NIGHT)
    day = pl.col("measured_at").dt.date()
    # The 02:00-05:00 window holds the clock change: 2 hours in spring, 4 in autumn.
    day_hours = (_local_midnight(day + pl.duration(days=1)) - _local_midnight(day)).dt.total_hours()
    window_hours = (day_hours - 21).cast(pl.Int8)
    litres = pl.col("value").round(0).cast(pl.Int64)
    kept = nights.filter(pl.col("value") < NIGHT_OVERFLOW_L).select(
        METER,
        day.alias("day"),
        litres.alias("litres"),
        window_hours.alias("window_hours"),
        # More than the window at Q4 of a DN15 meter, the same limit as register steps.
        (litres > window_hours.cast(pl.Int64) * STEP_FLOW_L_H).alias("implausible"),
    )
    overflow = _rejected(
        nights.filter(pl.col("value") >= NIGHT_OVERFLOW_L), RejectReason.OVERFLOW, NIGHT
    )
    return NightInterval.validate(kept, cast=True), Rejected.validate(overflow, cast=True)


def daily_min_flow(readings: dy.LazyFrame[Readings]) -> dy.LazyFrame[DailyMinFlow]:
    """The minimum of each meter's minimum-flow readings in a day, over all its serials."""
    # Copies of a reading collapse first, so `readings` counts reading times; copies that disagree
    # take part in the minimum like any reading.
    per_time = (
        readings.filter(pl.col("reading_type") == MIN_FLOW)
        .group_by(METER, "measured_at")
        .agg(pl.col("value").min())
    )
    days = per_time.group_by(METER, pl.col("measured_at").dt.date().alias("day")).agg(
        min_flow_l_h=pl.col("value").min(), readings=pl.len().cast(pl.Int32)
    )
    return DailyMinFlow.validate(days, cast=True)
