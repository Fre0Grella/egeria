"""Canonical meter readings: the schema every data source is translated into.

A reading is an index or a flow value that refers to one instant (`measured_at`). The same
midnight index can arrive several times, as different slots of different packets (Smart Metering
L1-L4), so the schema keeps how a value arrived apart from what it refers to.
"""

from enum import StrEnum

import dataframely as dy
import polars as pl

TIME_ZONE = "Europe/Rome"


class ReadingType(StrEnum):
    """Kind of reading. Units: m³ for indices, litres for the night interval, l/h for flow."""

    CURRENT = "current_reading"  # L0: index at transmission time
    MIDNIGHT = "midnight_reading"  # L1-L4: index at a midnight
    NIGHT_INTERVAL = "night_interval"  # Li: litres consumed between 02:00 and 05:00
    MIN_FLOW = "min_flow"  # Lmin: minimum flow over a 24-48 h window


class MidnightSlot(StrEnum):
    """Packet slot that carried a midnight index."""

    L1 = "L1"  # midnight at the start of the transmission day
    L2 = "L2"  # one day earlier
    L3 = "L3"  # two days earlier
    L4 = "L4"  # midnight at the start of the month


class Readings(dy.Schema):
    """One row per reading as received; copies and anomalies are kept, not resolved."""

    meter_id = dy.String(nullable=False, min_length=1)
    device_serial = dy.String(nullable=False, min_length=1)
    reading_type = dy.Enum([t.value for t in ReadingType], nullable=False)
    measured_at = dy.Datetime(nullable=False, time_zone=TIME_ZONE)
    value = dy.Float64(nullable=False)
    # Unknown when the source has already merged the slots (the historical extraction).
    midnight_slot = dy.Enum([s.value for s in MidnightSlot], nullable=True)
    transmitted_at = dy.Datetime(nullable=True, time_zone=TIME_ZONE)

    @dy.rule()
    def slot_only_on_midnight(cls) -> pl.Expr:
        return pl.col("midnight_slot").is_null() | (
            pl.col("reading_type") == ReadingType.MIDNIGHT.value
        )
