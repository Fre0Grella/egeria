"""Detector interface: the daily signals in, scores and alarms out (design: detector.md)."""

from datetime import date
from enum import StrEnum
from typing import NamedTuple, Protocol

import dataframely as dy
import polars as pl

from egeria.core.consumption import DailyConsumption, DailyMinFlow, NightInterval

METER = "meter_id"


class ReasonCode(StrEnum):
    """Why an alarm was raised; the UI turns a code and its numbers into a sentence."""

    MIN_FLOW_ABOVE_BAND = "MIN_FLOW_ABOVE_BAND"
    NIGHT_ABOVE_BAND = "NIGHT_ABOVE_BAND"
    CONSUMPTION_ABOVE_BAND = "CONSUMPTION_ABOVE_BAND"
    GAP_ABOVE_BAND = "GAP_ABOVE_BAND"


class DetectorName(StrEnum):
    BAND = "band"


REASONS = [r.value for r in ReasonCode]


class DetectorInput(dy.Schema):
    """One row per meter and day in any of the series, each signal in a unit that does not depend on
    the length of the day."""

    # One row per meter and day: the band updates each meter once a day.
    meter_id = dy.String(nullable=False, primary_key=True)
    day = dy.Date(nullable=False, primary_key=True)
    # l/day, normalised to 24 hours; null when missing, on a register step or a flagged transducer.
    consumption_l_day = dy.Float64(nullable=True)
    # Days of the gap the consumption was spread over (1 = no gap); null with the consumption.
    spread_days = dy.Int16(nullable=True, min=1)
    # Mean flow in the night window, l/h; null when missing or implausible.
    night_l_h = dy.Float64(nullable=True, min=0)
    min_flow_l_h = dy.Float64(nullable=True, min=0)

    @dy.rule()
    def spread_with_consumption(cls) -> pl.Expr:
        return pl.col("consumption_l_day").is_null() == pl.col("spread_days").is_null()


class MeterProfile(dy.Schema):
    """What Aset's supply register says about each meter, as it is today."""

    meter_id = dy.String(nullable=False, min_length=1, primary_key=True)
    customer_type = dy.String(nullable=True)  # tipologia di utenza
    people = dy.Int16(nullable=True, min=0)  # household members; 0 outside domestic use
    contract_start = dy.Date(nullable=True)  # start of the current customer's contract


class Alarms(dy.Schema):
    """One row per episode: a likely leak, raised once."""

    meter_id = dy.String(nullable=False)
    detector = dy.Enum([d.value for d in DetectorName], nullable=False)
    start = dy.Date(nullable=False)  # first day of the episode
    raised_day = dy.Date(nullable=False)  # day whose data completed the rule
    end = dy.Date(nullable=True)  # null while open at as_of
    reason = dy.Enum(REASONS, nullable=False)  # main reason
    reasons = dy.List(dy.Enum(REASONS, nullable=False), nullable=False, min_length=1)
    # Of the main reason's signal, median over the days up to the raise.
    value = dy.Float64(nullable=False)
    band_mean = dy.Float64(nullable=False)
    band_upper = dy.Float64(nullable=False)
    days_above = dy.Int32(nullable=False, min=1)
    severity_l_day = dy.Float64(nullable=False, min=0)  # estimated water lost per day
    excess_l = dy.Float64(nullable=False, min=0)  # up to end or as_of
    generic_profile = dy.Bool(nullable=False)
    customer_type = dy.String(nullable=True)

    @dy.rule()
    def raised_after_start(cls) -> pl.Expr:
        return pl.col("raised_day") >= pl.col("start")

    @dy.rule()
    def ends_after_raise(cls) -> pl.Expr:
        return pl.col("end").is_null() | (pl.col("end") >= pl.col("raised_day"))

    @dy.rule()
    def main_reason_listed(cls) -> pl.Expr:
        return pl.col("reasons").list.contains(pl.col("reason"))


class Detection(NamedTuple):
    scores: pl.DataFrame  # detector-specific, one row per meter and day
    alarms: dy.DataFrame[Alarms]


class Detector(Protocol):
    """A model: the series as known at `as_of` in, day scores and alarms out.

    The thesis backtest and the daily product job call the same `detect`.
    """

    @property
    def name(self) -> DetectorName: ...

    def detect(
        self,
        inputs: dy.DataFrame[DetectorInput],
        meters: dy.DataFrame[MeterProfile],
        as_of: date,
    ) -> Detection: ...


def detector_input(
    daily: dy.LazyFrame[DailyConsumption],
    night: dy.LazyFrame[NightInterval],
    min_flow: dy.LazyFrame[DailyMinFlow],
) -> dy.LazyFrame[DetectorInput]:
    """The three signals of each meter and day, side by side (design: detector.md, Signals)."""
    usable = ~(pl.col("step") | pl.col("flagged"))
    consumption = daily.select(
        METER,
        "day",
        pl.when(usable)
        .then(pl.col("consumption_l") * 24 / pl.col("day_hours"))
        .alias("consumption_l_day"),
        pl.when(usable).then(pl.col("spread_days")).alias("spread_days"),
    )
    nights = night.select(
        METER,
        "day",
        pl.when(~pl.col("implausible"))
        .then(pl.col("litres") / pl.col("window_hours"))
        .alias("night_l_h"),
    )
    flows = min_flow.select(METER, "day", "min_flow_l_h")
    key = [METER, "day"]
    joined = consumption.join(nights, on=key, how="full", coalesce=True).join(
        flows, on=key, how="full", coalesce=True
    )
    return DetectorInput.validate(joined, cast=True)
