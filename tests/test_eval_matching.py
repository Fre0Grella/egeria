from datetime import date

import polars as pl
import pytest
from eval_cases import D0, T0, alarm, alarms, day, label, labels, meters, min_flow

from egeria.eval.matching import Protocol, match, show

P = Protocol()


@pytest.mark.parametrize(
    ("raised", "matched"),
    [
        (0, True),  # on the leak's start
        (-14, True),  # the tolerance
        (-15, False),
        (30, True),  # on its end
        (31, False),  # after it
    ],
)
def test_leak_window(raised: int, matched: bool) -> None:
    result = match(
        alarms(alarm(start=day(raised))),
        labels(label(leak_end=day(30))),
        min_flow(),
        P,
    )
    leak = result.leaks.row(0, named=True)
    assert (leak["first_raised"] is not None) == matched
    assert result.alarms["category"][0] == ("LEAK" if matched else "LABELLED_METER")


def test_two_alarms_on_one_leak_and_a_leak_open_at_the_end() -> None:
    result = match(
        alarms(alarm(start=day(2)), alarm(start=day(400), raised_day=day(401))),
        labels(label()),  # no end: leaking until the end of history
        min_flow(l_h=10.0),
        P,
    )
    leak = result.leaks.row(0, named=True)
    assert leak["alarms"] == 2
    assert leak["first_raised"] == day(2)
    assert leak["first_start"] == day(2)
    assert leak["rate_l_day"] == 240.0
    assert leak["period"] == "tune"


def test_leak_wins_over_a_negative_window() -> None:
    result = match(
        alarms(alarm(start=day(5))),
        labels(label(), label(kind="no_leak", leak_start=None, sent_on=day(20))),
        min_flow(),
        P,
    )
    assert result.alarms.row(0, named=True)["category"] == "LEAK"
    assert result.alarms.row(0, named=True)["label_kind"] == "hidden_leak"
    no_leak = result.leaks.filter(pl.col("kind") == "no_leak").row(0, named=True)
    assert no_leak["alarms"] == 1  # still counted as a labelled negative


def test_negative_categories_and_meters_without_labels() -> None:
    result = match(
        alarms(
            alarm(start=day(-60, T0)),
            alarm(meter_id="n", start=day(15, T0)),
            alarm(meter_id="x"),
        ),
        labels(
            label(kind="anomalous_consumption", leak_start=None, sent_on=T0),
            label(meter_id="n", kind="uncertain", leak_start=None, sent_on=T0),
        ),
        min_flow(),
        P,
    )
    categories = dict(result.alarms.select("meter_id", "category").rows())
    assert categories == {
        "m": "ANOMALOUS_CONSUMPTION",
        "n": "LABELLED_METER",
        "x": "UNLABELLED_METER",
    }
    assert result.alarms.filter(pl.col("meter_id") == "m")["period"][0] == "test"  # 2025-07-03


def test_unmatchable_leaks_have_no_window() -> None:
    result = match(
        alarms(alarm()),
        labels(label(leak_start=None, sent_on=D0, coverage="no_start")),
        min_flow(),
        P,
    )
    assert result.leaks["alarms"][0] == 0
    assert result.alarms["category"][0] == "LABELLED_METER"


def burst(n: int, raised: date, severity0: float = 1000.0) -> list[dict[str, object]]:
    return [
        alarm(meter_id=f"{raised}-{i}", start=raised, severity_l_day=severity0 - i)
        for i in range(n)
    ]


def test_budget_queue_carries_overflow_by_severity() -> None:
    rows = burst(25, D0) + burst(3, day(1), severity0=5000.0)
    shown = show(alarms(*rows), 1, meters(20_000), P)
    seen = dict(shown.select("meter_id", "seen_day").rows())
    first_day = [seen[f"{D0}-{i}"] for i in range(25)]
    assert first_day == [day(1)] * 20 + [day(2)] * 5  # the 20 most severe first
    # the next day's own alarms come after the overflow, even the more severe ones
    assert [seen[f"{day(1)}-{i}"] for i in range(3)] == [day(2)] * 3
    assert shown.filter(pl.col("meter_id") == f"{D0}-0")["rank"][0] == 1


def test_budget_follows_the_fleet() -> None:
    shown = show(alarms(*burst(25, D0)), 1, meters(10_000), P)
    assert shown.group_by("seen_day").len().sort("seen_day")["len"].to_list() == [10, 10, 5]


def test_idle_days_are_not_saved_up() -> None:
    rows = burst(30, day(10))
    shown = show(alarms(alarm(meter_id="early"), *rows), 0, meters(20_000), P)
    assert shown.filter(pl.col("seen_day") == day(10)).height == 20


def test_days_without_a_count_take_the_previous_known_one() -> None:
    # counts known on days 4 (20,000 meters) and 6 (10,000); day 5 and days after 6 unknown
    fleet = pl.DataFrame({"day": [day(4), day(6)], "meters": [20_000, 10_000]})
    shown = show(alarms(*burst(60, day(4))), 0, fleet, P)
    assert shown.group_by("seen_day").len().sort("seen_day")["len"].to_list() == [20, 20, 10, 10]
