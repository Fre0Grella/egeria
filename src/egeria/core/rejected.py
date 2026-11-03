"""Readings left out of a series, each with the rule that left it out."""

from enum import StrEnum

import dataframely as dy

from egeria.core.readings import TIME_ZONE, ReadingType


class RejectReason(StrEnum):
    NEGATIVE = "negative"  # negative index or flow: overflow or transmission error
    CONFLICTING_COPY = "conflicting_copy"  # a copy of a midnight that disagrees with the others
    SERIAL_OVERLAP = "serial_overlap"  # same midnight from a transducer that does not continue
    OUTLIER = "outlier"  # single value out of line with both neighbours
    OVERFLOW = "overflow"  # night interval at or above the overflow value
    TOO_CLOSE = "too_close"  # current reading less than the minimum interval after the previous


class Rejected(dy.Schema):
    meter_id = dy.String(nullable=False)
    reading_type = dy.Enum([t.value for t in ReadingType], nullable=False)
    measured_at = dy.Datetime(nullable=False, time_zone=TIME_ZONE)
    value = dy.Float64(nullable=False)
    reason = dy.Enum([r.value for r in RejectReason], nullable=False)
