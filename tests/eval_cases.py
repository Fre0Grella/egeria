"""Builders for hand-built alarms and labels in the evaluation tests."""

from datetime import date, timedelta

import dataframely as dy
import polars as pl

from egeria.core.detector import Alarms
from egeria.eval.labels import LabelCoverage

D0 = date(2025, 3, 1)  # tune period
T0 = date(2025, 9, 1)  # test period


def day(n: int, base: date = D0) -> date:
    return base + timedelta(n)


def alarm(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "meter_id": "m",
        "detector": "band",
        "start": D0,
        "raised_day": D0,
        "end": None,
        "reason": "MIN_FLOW_ABOVE_BAND",
        "reasons": ["MIN_FLOW_ABOVE_BAND"],
        "value": 9.0,
        "band_mean": 0.1,
        "band_upper": 3.0,
        "days_above": 3,
        "severity_l_day": 100.0,
        "excess_l": 300.0,
        "generic_profile": False,
        "customer_type": None,
    }
    row |= overrides
    if "start" in overrides and "raised_day" not in overrides:
        row["raised_day"] = row["start"]
    return row


def alarms(*rows: dict[str, object]) -> dy.DataFrame[Alarms]:
    frame = pl.DataFrame(list(rows), schema_overrides={"end": pl.Date, "customer_type": pl.String})
    return Alarms.validate(frame, cast=True)


def label(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "meter_id": "m",
        "sent_on": None,
        "kind": "hidden_leak",
        "leak_start": D0,
        "leak_end": None,
        "still_leaking": False,
        "source": "technicians",
        "confidence": None,
        "first_day": date(2023, 1, 1),
        "last_day": date(2026, 9, 30),
        "coverage": "matched",
    }
    return row | overrides


def labels(*rows: dict[str, object]) -> dy.DataFrame[LabelCoverage]:
    frame = pl.DataFrame(
        list(rows),
        schema_overrides={
            "sent_on": pl.Date,
            "leak_end": pl.Date,
            "confidence": pl.String,
            "leak_start": pl.Date,
        },
    )
    return LabelCoverage.validate(frame, cast=True)


def min_flow(meter_id: str = "m", l_h: float = 10.0) -> pl.LazyFrame:
    """A constant min flow on every day of the history."""
    days = pl.date_range(date(2023, 1, 1), date(2026, 9, 30), eager=True)
    return pl.LazyFrame({"meter_id": meter_id, "day": days, "min_flow_l_h": l_h})


def meters(count: int) -> pl.DataFrame:
    days = pl.date_range(date(2023, 1, 1), date(2026, 9, 30), eager=True)
    return pl.DataFrame({"day": days, "meters": count})
