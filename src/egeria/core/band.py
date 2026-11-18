"""Rolling band detector: a band per meter and signal, runs above it, one alarm per episode.

Design: docs/design/detector.md. The band is recursive (which values enter it depends on the alarms,
which depend on it), so it runs as a walk over days, vectorised over all meters in NumPy: the second
exception to the pipeline rule against Python loops (CLAUDE.md, rule 3). Preparing the rows and
turning the walk's output back into frames stay in Polars.
"""

from dataclasses import dataclass, field
from datetime import date
from enum import IntEnum

import dataframely as dy
import numpy as np
import numpy.typing as npt
import polars as pl

from egeria.core.detector import (
    Alarms,
    Detection,
    DetectorInput,
    DetectorName,
    MeterProfile,
    ReasonCode,
)

METER = "meter_id"
SIGNALS = ("consumption", "night", "min_flow")
CONSUMPTION, NIGHT, MIN_FLOW = range(3)
# Excess over the band as litres per day: consumption is l/day, night and min flow l/h.
TO_L_DAY = np.array([1.0, 24.0, 24.0])

Floats = npt.NDArray[np.float64]
Ints = npt.NDArray[np.int64]
Bools = npt.NDArray[np.bool_]


class Use(IntEnum):
    """What became of a value: whether it entered its band, and why not."""

    IN_BAND = 0
    ABOVE = 1  # above its band: never enters it
    HELD = 2  # in an episode, or in a run still open at as_of
    GAP = 3  # consumption spread over a gap: judged on the gap's mean, never in the band
    MISSING = 4  # null in the input
    PAUSE = 5  # a neutral day: no information about normal use


class State(IntEnum):
    NEUTRAL = 0
    WITHIN = 1
    ABOVE = 2
    EPISODE = 3


USES = [u.name for u in Use]
STATES = [s.name for s in State]


class BandScores(dy.Schema):
    """One row per meter and day of the input, as the walk saw it."""

    meter_id = dy.String(nullable=False)
    day = dy.Date(nullable=False)
    consumption_mean = dy.Float64(nullable=True)  # null before the band exists
    consumption_upper = dy.Float64(nullable=True)
    consumption_above = dy.Bool(nullable=False)
    consumption_use = dy.Enum(USES, nullable=False)
    night_mean = dy.Float64(nullable=True)
    night_upper = dy.Float64(nullable=True)
    night_above = dy.Bool(nullable=False)
    night_use = dy.Enum(USES, nullable=False)
    min_flow_mean = dy.Float64(nullable=True)
    min_flow_upper = dy.Float64(nullable=True)
    min_flow_above = dy.Bool(nullable=False)
    min_flow_use = dy.Enum(USES, nullable=False)
    continuous = dy.Bool(nullable=False)
    state = dy.Enum(STATES, nullable=False)
    generic_profile = dy.Bool(nullable=False)


@dataclass(frozen=True)
class BandDetector:
    """Parameters of the band (design: detector.md, Parameters); `detect` runs it."""

    window: int = 60  # eligible values in a band
    k: float = 3.0
    persistence: int = 7  # days above the band before an alarm, whatever the loss
    persistence_min: int = 3  # earliest raise, for a large loss
    fast_volume_l: float = 2000.0  # estimated litres lost over the run that raise it early
    end_after: int = 3  # days back within the band that end an episode
    floor_consumption_l_day: float = 10.0
    floor_night_l_h: float = 1.0
    floor_min_flow_l_h: float = 1.0
    prior_days: int = 7  # cold start: own values at which own band and profile weigh the same
    profile_min_meters: int = 30  # full bands a population profile needs, per type or overall
    name: DetectorName = field(default=DetectorName.BAND, init=False)

    def __post_init__(self) -> None:
        if not self.window >= 2 or not 1 <= self.persistence_min <= self.persistence:
            raise ValueError("need window >= 2 and 1 <= persistence_min <= persistence")
        if self.end_after < 1 or self.prior_days < 0 or self.profile_min_meters < 1:
            raise ValueError("need end_after >= 1, prior_days >= 0, profile_min_meters >= 1")

    def detect(
        self,
        inputs: dy.DataFrame[DetectorInput],
        meters: dy.DataFrame[MeterProfile],
        as_of: date,
    ) -> Detection:
        rows = _prepare(inputs, as_of)
        walk = _Walk(self, rows, _customer_types(rows, meters))
        walk.run()
        return Detection(walk.scores(rows), walk.alarms(rows, meters))


# Preparing the rows (Polars) ------------------------------------------------------------------


def _prepare(inputs: dy.DataFrame[DetectorInput], as_of: date) -> pl.DataFrame:
    """Rows up to as_of in walk order (day, then meter), with what the walk reads per row.

    A spread gap is one measurement: its mean is compared with the consumption band on the gap's
    last day only. Continuity is known from min flow, or from night flow without it.
    """
    k = pl.col("spread_days")
    spread = k.fill_null(1) > 1
    prev_day = pl.col("day").shift(1).over(METER)
    new_gap = ~(
        spread
        & spread.shift(1).over(METER).fill_null(False)
        & (prev_day == pl.col("day") - pl.duration(days=1))
        & (k.shift(1).over(METER) == k)
    )
    position = pl.int_range(pl.len()).over(METER, "gap")
    flow, night = pl.col("min_flow_l_h"), pl.col("night_l_h")
    rows = (
        inputs.lazy()
        .filter(pl.col("day") <= as_of)
        .sort(METER, "day")
        .with_columns(spread=spread, gap=new_gap.cum_sum().over(METER))
        .with_columns(part=position // k.fill_null(1))
        .with_columns(
            gap_last=pl.col("spread") & (position % k.fill_null(1) == k.fill_null(1) - 1),
            gap_mean=pl.col("consumption_l_day").mean().over(METER, "gap", "part"),
        )
        .with_columns(
            consumption=pl.when(pl.col("spread"))
            .then(pl.when(pl.col("gap_last")).then(pl.col("gap_mean")))
            .otherwise(pl.col("consumption_l_day")),
            continuous=pl.when(flow.is_not_null()).then(flow > 0).otherwise(night > 0),
        )
        .with_columns(
            neutral=(pl.col("consumption_l_day") == 0).fill_null(False)
            | (
                pl.col("consumption").is_null()
                & pl.col("night_l_h").is_null()
                & pl.col("min_flow_l_h").is_null()
            ),
            meter=pl.col(METER).rank("dense").cast(pl.Int64) - 1,
        )
        .sort("day", METER)
        .select(
            METER,
            "day",
            "meter",
            pl.col("day").cast(pl.Int64).alias("day_number"),
            "consumption",
            pl.col("night_l_h").alias("night"),
            pl.col("min_flow_l_h").alias("min_flow"),
            "spread",
            pl.col("continuous").is_not_null().alias("known"),
            pl.col("continuous").fill_null(False),
            "neutral",
        )
    )
    return rows.collect()


def _customer_types(rows: pl.DataFrame, meters: dy.DataFrame[MeterProfile]) -> Ints:
    """Each walk meter's customer type as a number from 0, or -1 when unknown."""
    ids = rows.select("meter", METER).unique("meter")
    types = ids.join(meters.select(METER, "customer_type"), on=METER, how="left").sort("meter")
    codes = pl.col("customer_type").rank("dense").cast(pl.Int64) - 1
    return types.select(codes.fill_null(-1))["customer_type"].to_numpy()


# The walk (NumPy) -----------------------------------------------------------------------------


class _Bands:
    """For each signal and meter, a ring buffer of the last `window` values that entered the band,
    with running sums, so the band of every meter updates in constant time."""

    def __init__(self, meters: int, window: int, k: float, floors: Floats) -> None:
        self.window, self.k, self.floors = window, k, floors
        self.values = np.zeros((3, meters, window))
        self.sum = np.zeros((3, meters))
        self.sum_sq = np.zeros((3, meters))
        self.count = np.zeros((3, meters), dtype=np.int64)
        self.next = np.zeros((3, meters), dtype=np.int64)

    def own(self, signal: int, meters: Ints) -> tuple[Ints, Floats, Floats]:
        """Count, mean and variance of the values each meter has in its band (0 when empty)."""
        n = self.count[signal, meters]
        mean = self.sum[signal, meters] / np.maximum(n, 1)
        spread = self.sum_sq[signal, meters] - n * mean**2
        variance = np.where(n >= 2, spread / np.maximum(n - 1, 1), 0.0)
        return n, mean, np.maximum(variance, 0.0)

    def full(self, signal: int) -> tuple[Ints, Floats, Floats]:
        """The meters whose band is full, with their mean and standard deviation."""
        meters = np.flatnonzero(self.count[signal] == self.window)
        _, mean, variance = self.own(signal, meters)
        return meters, mean, np.sqrt(variance)

    def upper(self, signal: int, mean: Floats, variance: Floats) -> Floats:
        return mean + self.k * np.maximum(np.sqrt(variance), self.floors[signal])

    def add(self, signal: int, meters: Ints, values: Floats) -> None:
        """Push one value per meter; `meters` holds each meter at most once."""
        slot = self.next[signal, meters]
        full = self.count[signal, meters] == self.window
        old = np.where(full, self.values[signal, meters, slot], 0.0)
        self.sum[signal, meters] += values - old
        self.sum_sq[signal, meters] += values**2 - old**2
        self.values[signal, meters, slot] = values
        self.next[signal, meters] = (slot + 1) % self.window
        self.count[signal, meters] = np.minimum(self.count[signal, meters] + 1, self.window)


class _Walk:
    """The day-by-day walk over all meters (design: detector.md, Days, runs and episodes)."""

    def __init__(self, params: BandDetector, rows: pl.DataFrame, types: Ints) -> None:
        self.p = params
        self.type = types
        self.n_types = int(types.max()) + 1 if types.size else 0
        self.meter = rows["meter"].to_numpy()
        self.day = rows["day_number"].to_numpy()
        self.x = np.stack([rows[s].cast(pl.Float64).fill_null(np.nan).to_numpy() for s in SIGNALS])
        self.spread = rows["spread"].to_numpy()
        self.continuous = rows["continuous"].to_numpy()
        self.known = rows["known"].to_numpy()
        self.neutral = rows["neutral"].to_numpy()
        n_rows, n_meters = rows.height, int(self.meter.max()) + 1 if rows.height else 0
        floors = np.array(
            [params.floor_consumption_l_day, params.floor_night_l_h, params.floor_min_flow_l_h]
        )
        self.bands = _Bands(n_meters, params.window, params.k, floors)

        # Per row, as the walk saw it.
        self.mean = np.full((3, n_rows), np.nan)
        self.upper = np.full((3, n_rows), np.nan)
        self.above = np.zeros((3, n_rows), dtype=np.bool_)
        self.excess = np.zeros(n_rows)  # estimated litres lost on an above day
        self.state = np.zeros(n_rows, dtype=np.uint8)
        self.entered = np.zeros((3, n_rows), dtype=np.bool_)
        self.mixed = np.zeros((3, n_rows), dtype=np.bool_)  # scored against a mixed band
        self.generic = np.zeros(n_rows, dtype=np.bool_)  # some value scored against a mixed band

        # Per meter.
        cap = max(params.persistence, params.end_after)
        self.in_episode = np.zeros(n_meters, dtype=np.bool_)
        self.run_days = np.zeros(n_meters, dtype=np.int64)
        self.run_loss = np.zeros(n_meters)
        self.within_days = np.zeros(n_meters, dtype=np.int64)
        self.pending = np.zeros((n_meters, cap), dtype=np.int64)  # rows held back, in order
        self.pending_n = np.zeros(n_meters, dtype=np.int64)
        self.alarm_of = np.full(n_meters, -1, dtype=np.int64)

        # Per alarm, appended as episodes open.
        self.alarm_meter: list[Ints] = []
        self.alarm_start: list[Ints] = []
        self.alarm_raised: list[Ints] = []
        self.alarm_reasons: list[npt.NDArray[np.bool_]] = []
        self.alarm_value: list[Floats] = []
        self.alarm_mean: list[Floats] = []
        self.alarm_upper: list[Floats] = []
        self.alarm_days: list[Ints] = []
        self.alarm_severity: list[Floats] = []
        self.alarm_generic: list[Bools] = []
        self.n_alarms = 0
        self.alarm_end: list[int] = []  # by alarm index, -1 while open
        self.alarm_excess: list[float] = []

    # Pending rows -----------------------------------------------------------------------------

    def _push(self, meters: Ints, rows: Ints) -> None:
        self.pending[meters, self.pending_n[meters]] = rows
        self.pending_n[meters] += 1

    def _pending_rows(self, meters: Ints) -> tuple[Ints, Bools]:
        """The pending rows of each meter (meters by slots) and which slots are filled."""
        cap = self.pending.shape[1]
        filled = np.arange(cap)[None, :] < self.pending_n[meters, None]
        return self.pending[meters], filled

    def _admit(self, meters: Ints, rows: Ints) -> None:
        """Values of these rows (one per meter) that are within their band enter it; while the
        band is mixed with the profile, values above it enter too, so that a meter whose normal
        is far from its type's still learns it."""
        for s in range(3):
            v = self.x[s, rows]
            ok = ~np.isnan(v) & (~self.above[s, rows] | self.mixed[s, rows])
            if s == CONSUMPTION:
                ok &= ~self.spread[rows]
            self.bands.add(s, meters[ok], v[ok])
            self.entered[s, rows[ok]] = True

    def _admit_pending(self, meters: Ints) -> None:
        pending, filled = self._pending_rows(meters)
        for j in range(pending.shape[1]):
            take = filled[:, j]
            self._admit(meters[take], pending[take, j])
        self.pending_n[meters] = 0

    # One day ----------------------------------------------------------------------------------

    def run(self) -> None:
        if not self.day.size:
            return
        bounds: list[int] = (np.flatnonzero(np.diff(self.day)) + 1).tolist()
        for start, stop in zip([0, *bounds], [*bounds, self.day.size], strict=True):
            self._day(np.arange(start, stop, dtype=np.int64))

    def _profile(self) -> Floats:
        """Median mean and median standard deviation of the full bands, per signal and customer
        type, the last row for all meters (signal, type + 1, 2); NaN with too few full bands.

        Read at the start of a day, so it holds the bands as they were at the end of the day
        before: point-in-time, the same for every meter of a type.
        """
        profile = np.full((3, self.n_types + 1, 2), np.nan)
        enough = self.p.profile_min_meters
        for s in range(3):
            meters, mean, sigma = self.bands.full(s)
            if meters.size >= enough:
                profile[s, -1] = np.median(mean), np.median(sigma)
            types = self.type[meters]
            for t in np.unique(types[types >= 0]).tolist():
                of_type = types == t
                if of_type.sum() >= enough:
                    profile[s, t] = np.median(mean[of_type]), np.median(sigma[of_type])
        return profile

    def _band(self, signal: int, meters: Ints, profile: Floats) -> tuple[Floats, Floats, Bools]:
        """Mean, upper edge and whether the band is mixed with the population profile.

        Below `window` values the meter's own band is mixed with the profile of its type (or of
        all meters), its own values weighing n / (n + prior_days); NaN without a profile.
        """
        n, own_mean, own_variance = self.bands.own(signal, meters)
        full = n == self.p.window
        types = self.type[meters]
        typed = (types >= 0) & ~np.isnan(profile[signal, np.maximum(types, 0), 0])
        row = np.where(typed, types, self.n_types)  # the last row: all meters
        pop_mean: Floats = profile[signal, row, 0]
        pop_sigma: Floats = profile[signal, row, 1]
        w = n / (n + self.p.prior_days) if self.p.prior_days else np.ones(n.size)
        mean = np.where(full, own_mean, w * own_mean + (1 - w) * pop_mean)
        variance = np.where(full, own_variance, w * own_variance + (1 - w) * pop_sigma**2)
        mixed = ~full & ~np.isnan(pop_mean)
        mean = np.where(full | mixed, mean, np.nan)
        return mean, self.bands.upper(signal, mean, variance), mixed

    def _day(self, rows: Ints) -> None:
        meters = self.meter[rows]
        excess = np.zeros(rows.size)
        profile = self._profile()
        generic = np.zeros(rows.size, dtype=np.bool_)
        for s in range(3):
            mean, upper, mixed = self._band(s, meters, profile)
            v = self.x[s, rows]
            self.mixed[s, rows] = mixed
            generic |= mixed & ~np.isnan(v)
            above = v > upper  # False on NaN: no value or no band
            self.mean[s, rows], self.upper[s, rows], self.above[s, rows] = mean, upper, above
            excess = np.maximum(excess, np.where(above, (v - upper) * TO_L_DAY[s], 0.0))
        any_above = self.above[:, rows].any(axis=0)
        # Above the band without a min flow or night reading: a leak cannot be told from use, so
        # the day neither extends nor breaks a run (no lookahead to the day that closes a gap).
        unknown = any_above & ~self.known[rows]
        neutral = self.neutral[rows] | unknown
        self.neutral[rows] = neutral
        is_above = ~neutral & self.continuous[rows] & any_above
        is_within = ~neutral & ~is_above
        excess = np.where(is_above, excess, 0.0)
        self.excess[rows] = excess
        self.generic[rows] = generic
        episode = self.in_episode[meters]
        self.state[rows] = np.select(
            [neutral, episode, is_above], [State.NEUTRAL, State.EPISODE, State.ABOVE], State.WITHIN
        )

        # In an episode: an above day adds to the loss and holds the within days back for good;
        # `end_after` within days in a row end it, and they enter the bands.
        hit = episode & is_above
        m = meters[hit]
        self.within_days[m] = 0
        self.pending_n[m] = 0
        self._add_excess(self.alarm_of[m], excess[hit])
        calm = episode & is_within
        m, r = meters[calm], rows[calm]
        self._push(m, r)
        self.within_days[m] += 1
        ends = self.within_days[m] >= self.p.end_after
        if ends.any():
            m_end = m[ends]
            first = self.pending[m_end, 0]
            for alarm, row in zip(self.alarm_of[m_end].tolist(), first.tolist(), strict=True):
                self.alarm_end[alarm] = int(self.day[row])
            self._admit_pending(m_end)
            self.in_episode[m_end] = False
            self.within_days[m_end] = 0
            self.alarm_of[m_end] = -1

        # Outside an episode: above days make a run, held back until it raises or breaks.
        grow = ~episode & is_above
        m, r = meters[grow], rows[grow]
        self._push(m, r)
        self.run_days[m] += 1
        self.run_loss[m] += excess[grow]
        days, loss = self.run_days[m], self.run_loss[m]
        raise_ = (days >= self.p.persistence) | (
            (days >= self.p.persistence_min) & (loss >= self.p.fast_volume_l)
        )
        if raise_.any():
            self._raise(m[raise_], r[raise_])
        # A within day breaks a run (a blip): its values within their band enter, then the day's.
        quiet = ~episode & is_within
        m, r = meters[quiet], rows[quiet]
        blip = self.run_days[m] > 0
        if blip.any():
            self._admit_pending(m[blip])
            self.run_days[m[blip]] = 0
            self.run_loss[m[blip]] = 0.0
        self._admit(m, r)

    def _add_excess(self, alarms: Ints, excess: Floats) -> None:
        for alarm, litres in zip(alarms.tolist(), excess.tolist(), strict=True):
            self.alarm_excess[alarm] += litres

    def _raise(self, meters: Ints, rows: Ints) -> None:
        """Open an episode for each meter, from its run's pending rows; `rows` is the raise day."""
        pending, filled = self._pending_rows(meters)
        reasons = np.stack(
            [
                self.above[MIN_FLOW, rows],
                self.above[NIGHT, rows],
                self.above[CONSUMPTION, rows] & ~self.spread[rows],
                self.above[CONSUMPTION, rows] & self.spread[rows],
            ],
            axis=1,
        )
        main = reasons.argmax(axis=1)  # first reason in code order
        signal = np.array([MIN_FLOW, NIGHT, CONSUMPTION, CONSUMPTION])[main]

        def run_median(values: Floats) -> Floats:
            masked = np.where(filled & ~np.isnan(values), values, np.nan)
            return np.nanmedian(masked, axis=1)

        def of_main(matrix: Floats) -> Floats:
            return run_median(matrix[signal[:, None], pending])

        n = meters.size
        first = self.n_alarms
        self.alarm_meter.append(meters)
        self.alarm_start.append(self.day[pending[:, 0]])
        self.alarm_raised.append(self.day[rows])
        self.alarm_reasons.append(reasons)
        self.alarm_value.append(of_main(self.x))
        self.alarm_mean.append(of_main(self.mean))
        self.alarm_upper.append(of_main(self.upper))
        self.alarm_days.append(self.run_days[meters].copy())
        self.alarm_severity.append(run_median(np.where(filled, self.excess[pending], np.nan)))
        self.alarm_generic.append((filled & self.generic[pending]).any(axis=1))
        self.alarm_end.extend([-1] * n)
        self.alarm_excess.extend(self.run_loss[meters].tolist())
        self.n_alarms += n

        self.alarm_of[meters] = np.arange(first, first + n)
        self.in_episode[meters] = True
        self.pending_n[meters] = 0
        self.run_days[meters] = 0
        self.run_loss[meters] = 0.0
        self.within_days[meters] = 0

    # Output -----------------------------------------------------------------------------------

    def _use(self, signal: int) -> npt.NDArray[np.uint32]:
        """The fate of each value, as of the end of the walk (first matching condition)."""
        gap = self.spread if signal == CONSUMPTION else np.zeros_like(self.spread)
        above = self.above[signal]
        conditions = [
            gap & ~above,  # gap days have no value of their own but the last
            np.isnan(self.x[signal]),
            self.entered[signal],  # above a mixed band, a value can still enter
            above,
            self.neutral,
        ]
        uses = [Use.GAP, Use.MISSING, Use.IN_BAND, Use.ABOVE, Use.PAUSE]
        return np.select(conditions, uses, Use.HELD).astype(np.uint32)

    def scores(self, rows: pl.DataFrame) -> pl.DataFrame:
        columns: dict[str, pl.Series] = {}
        for s, name in enumerate(SIGNALS):
            columns[f"{name}_mean"] = pl.Series(self.mean[s]).fill_nan(None)
            columns[f"{name}_upper"] = pl.Series(self.upper[s]).fill_nan(None)
            columns[f"{name}_above"] = pl.Series(self.above[s])
            columns[f"{name}_use"] = pl.Series(self._use(s)).cat.to(pl.Enum(USES))
        scores = rows.select(METER, "day", "continuous").with_columns(
            **columns,
            state=pl.Series(self.state.astype(np.uint32)).cat.to(pl.Enum(STATES)),
            generic_profile=pl.Series(self.generic),
        )
        return BandScores.validate(scores.select(BandScores.column_names()), cast=True)

    def alarms(
        self, rows: pl.DataFrame, meters: dy.DataFrame[MeterProfile]
    ) -> dy.DataFrame[Alarms]:
        if not self.n_alarms:
            return Alarms.create_empty()
        ids = rows.select("meter", METER).unique("meter").sort("meter")[METER]
        reasons = np.concatenate(self.alarm_reasons)
        codes = [ReasonCode.MIN_FLOW_ABOVE_BAND, ReasonCode.NIGHT_ABOVE_BAND,
                 ReasonCode.CONSUMPTION_ABOVE_BAND, ReasonCode.GAP_ABOVE_BAND]  # fmt: skip

        def day(values: Ints) -> pl.Expr:
            number = pl.lit(pl.Series(values))
            return pl.when(number >= 0).then(number.cast(pl.Int32).cast(pl.Date))

        frame = pl.DataFrame(
            {
                METER: ids.gather(np.concatenate(self.alarm_meter)),
                **{code.value: reasons[:, i] for i, code in enumerate(codes)},
                "value": np.concatenate(self.alarm_value),
                "band_mean": np.concatenate(self.alarm_mean),
                "band_upper": np.concatenate(self.alarm_upper),
                "days_above": np.concatenate(self.alarm_days),
                "severity_l_day": np.concatenate(self.alarm_severity),
                "excess_l": np.array(self.alarm_excess),
                "generic_profile": np.concatenate(self.alarm_generic),
            }
        ).with_columns(
            detector=pl.lit(self.p.name.value),
            start=day(np.concatenate(self.alarm_start)),
            raised_day=day(np.concatenate(self.alarm_raised)),
            end=day(np.array(self.alarm_end, dtype=np.int64)),
            # Listed in code order, so the first is the main reason.
            reasons=pl.concat_list(
                [pl.when(pl.col(c.value)).then(pl.lit(c.value)) for c in codes]
            ).list.drop_nulls(),
        )
        frame = frame.with_columns(reason=pl.col("reasons").list.first()).join(
            meters.select(METER, "customer_type"), on=METER, how="left"
        )
        return Alarms.validate(frame.select(Alarms.column_names()), cast=True)
