"""Canonical meter readings: the schema every data source is translated into.

A reading is an index or a flow value that refers to one instant (`measured_at`). A midnight
reading is an ordinary reading taken at midnight and resent with later packets, so the same
(meter, instant) can appear more than once; copies are merged later, not here.
"""

from enum import StrEnum

import dataframely as dy

TIME_ZONE = "Europe/Rome"


class ReadingType(StrEnum):
    """Kind of reading. Units: m³ for indices, litres for the night interval, l/h for flow."""

    CURRENT = "current_reading"  # L0: index at transmission time
    MIDNIGHT = "midnight_reading"  # L1: index at midnight
    NIGHT_INTERVAL = "night_interval"  # Li: litres consumed between 02:00 and 05:00
    MIN_FLOW = "min_flow"  # Lmin: minimum flow over a 24-48 h window


class Readings(dy.Schema):
    """One row per reading as received; copies and anomalies are kept, not resolved."""

    meter_id = dy.String(nullable=False, min_length=1)
    device_serial = dy.String(nullable=False, min_length=1)
    reading_type = dy.Enum([t.value for t in ReadingType], nullable=False)
    measured_at = dy.Datetime(nullable=False, time_zone=TIME_ZONE)
    value = dy.Float64(nullable=False)
