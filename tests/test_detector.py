from datetime import date

import dataframely as dy
import polars as pl
import pytest

from egeria.core.consumption import DailyConsumption, DailyMinFlow, NightInterval
from egeria.core.detector import (
    Alarms,
    Detection,
    Detector,
    DetectorInput,
    DetectorName,
    MeterProfile,
    detector_input,
)

D1, D2, D3 = date(2026, 3, 28), date(2026, 3, 29), date(2026, 3, 30)  # D2: 23 hours (spring)

# (meter, day, consumption_l, spread_days, day_hours, flagged, step)
DailyRow = tuple[str, date, int, int, int, bool, bool]


def daily(rows: list[DailyRow]) -> dy.LazyFrame[DailyConsumption]:
    frame = pl.LazyFrame(
        rows,
        schema=["meter_id", "day", "consumption_l", "spread_days", "day_hours", "flagged", "step"],
        orient="row",
    ).with_columns(decrease=pl.col("consumption_l") < 0)
    return DailyConsumption.validate(frame, cast=True)


def night(rows: list[tuple[str, date, int, int, bool]]) -> dy.LazyFrame[NightInterval]:
    frame = pl.LazyFrame(
        rows, schema=["meter_id", "day", "litres", "window_hours", "implausible"], orient="row"
    )
    return NightInterval.validate(frame, cast=True)


def min_flow(rows: list[tuple[str, date, float]]) -> dy.LazyFrame[DailyMinFlow]:
    frame = pl.LazyFrame(rows, schema=["meter_id", "day", "min_flow_l_h"], orient="row")
    return DailyMinFlow.validate(frame.with_columns(readings=pl.lit(1)), cast=True)


def inputs(
    days: list[DailyRow],
    nights: list[tuple[str, date, int, int, bool]] | None = None,
    flows: list[tuple[str, date, float]] | None = None,
) -> pl.DataFrame:
    result = detector_input(daily(days), night(nights or []), min_flow(flows or []))
    return result.collect().sort("meter_id", "day")


def test_consumption_is_normalised_to_24_hours() -> None:
    out = inputs([("m", D1, 240, 1, 24, False, False), ("m", D2, 230, 1, 23, False, False)])

    assert out["consumption_l_day"].to_list() == [240.0, 240.0]
    assert out["spread_days"].to_list() == [1, 1]


def test_steps_and_flagged_days_leave_consumption_but_not_the_flows() -> None:
    out = inputs(
        [("m", D1, 5_000, 1, 24, False, True), ("m", D3, 300, 1, 24, True, False)],
        nights=[("m", D1, 6, 3, False)],
        flows=[("m", D1, 2.0), ("m", D3, 0.0)],
    )

    assert out.drop("meter_id").rows() == [(D1, None, None, 2.0, 2.0), (D3, None, None, None, 0.0)]


def test_spread_days_keep_their_share_and_gap_length() -> None:
    out = inputs([("m", D1, 100, 2, 24, False, False), ("m", D2, 115, 2, 23, False, False)])

    assert out["consumption_l_day"].to_list() == [100.0, 120.0]
    assert out["spread_days"].to_list() == [2, 2]


def test_night_is_litres_per_hour_of_its_window_and_implausible_is_dropped() -> None:
    out = inputs(
        [],
        nights=[("m", D1, 9, 3, False), ("m", D2, 4, 2, False), ("m", D3, 99_999, 3, True)],
    )

    assert out["night_l_h"].to_list() == [3.0, 2.0, None]
    assert out["consumption_l_day"].null_count() == 3


def test_every_meter_day_of_any_series_is_kept_once() -> None:
    out = inputs(
        [("a", D1, 100, 1, 24, False, False)],
        nights=[("a", D1, 3, 3, False), ("b", D2, 0, 3, False)],
        flows=[("a", D1, 1.0), ("c", D3, 0.5)],
    )

    assert out.select("meter_id", "day").rows() == [("a", D1), ("b", D2), ("c", D3)]
    assert out.row(0) == ("a", D1, 100.0, 1, 1.0, 1.0)


def test_two_rows_for_one_meter_and_day_fail() -> None:
    # The band updates each meter once a day: a second row would be lost without an error.
    frame = pl.DataFrame(
        {"meter_id": ["a", "a"], "day": [D1, D1], "night_l_h": [1.0, 2.0]}
    ).with_columns(consumption_l_day=None, spread_days=None, min_flow_l_h=None)

    with pytest.raises(Exception, match="primary_key"):
        DetectorInput.validate(frame, cast=True)


def alarm(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "meter_id": "m",
        "detector": "band",
        "start": D1,
        "raised_day": D3,
        "end": None,
        "reason": "MIN_FLOW_ABOVE_BAND",
        "reasons": ["MIN_FLOW_ABOVE_BAND", "NIGHT_ABOVE_BAND"],
        "value": 9.0,
        "band_mean": 0.1,
        "band_upper": 3.0,
        "days_above": 3,
        "severity_l_day": 144.0,
        "excess_l": 432.0,
        "generic_profile": False,
        "customer_type": None,
    }
    return row | overrides


@pytest.mark.parametrize(
    ("overrides", "valid"),
    [
        ({}, True),
        ({"end": D3}, True),
        ({"raised_day": date(2026, 3, 27)}, False),  # raised before it started
        ({"end": D2}, False),  # ended before it was raised
        ({"reasons": ["NIGHT_ABOVE_BAND"]}, False),  # main reason not among the reasons
    ],
)
def test_alarm_rules(overrides: dict[str, object], valid: bool) -> None:
    frame = pl.DataFrame([alarm(**overrides)])

    assert Alarms.is_valid(frame, cast=True) is valid


class Silent:
    """The smallest detector: scores nothing, raises nothing."""

    @property
    def name(self) -> DetectorName:
        return DetectorName.BAND

    def detect(
        self,
        inputs: dy.DataFrame[DetectorInput],
        meters: dy.DataFrame[MeterProfile],
        as_of: date,
    ) -> Detection:
        return Detection(pl.DataFrame(), Alarms.create_empty())


def test_a_detector_returns_scores_and_valid_alarms() -> None:
    detector: Detector = Silent()
    no_inputs = DetectorInput.create_empty()

    result = detector.detect(no_inputs, MeterProfile.create_empty(), D3)

    assert result.alarms.height == 0
    assert Alarms.is_valid(result.alarms)
