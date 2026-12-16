import polars as pl
import pytest
from eval_cases import T0, alarm, alarms, day, label, labels, meters, min_flow

from egeria.eval.matching import Protocol, match, show
from egeria.eval.metrics import bootstrap, metrics

P = Protocol()
FLOW = pl.concat([min_flow(m, 10.0) for m in "abcde"])  # 240 l a day on every meter


def value(result: pl.DataFrame, metric: str, group: str = "all", period: str = "tune") -> float:
    row = result.filter(metric=metric, group=group, period=period)
    assert row.height == 1, (metric, group, period)
    return row["value"][0]


def scored(
    alarm_rows: list[dict[str, object]], label_rows: list[dict[str, object]], delay: int = 1
):
    matches = match(alarms(*alarm_rows), labels(*label_rows), FLOW, P)
    return matches, show(alarms(*alarm_rows), delay, meters(20_000), P)


CASE_ALARMS = [
    alarm(meter_id="a", start=day(5)),  # seen day 6, 24 days before its letter
    alarm(meter_id="b", start=day(19)),  # seen day 20, 10 days after its letter
    alarm(meter_id="d", start=day(90)),  # near a no-leak letter
]
CASE_LABELS = [
    label(meter_id="a", sent_on=day(30), leak_end=day(40)),
    label(meter_id="b", sent_on=day(10), leak_end=day(40), source="claude"),
    label(meter_id="c", sent_on=day(10), leak_end=day(40)),  # missed
    label(meter_id="d", kind="no_leak", leak_start=None, sent_on=day(100)),
    label(meter_id="e", kind="no_leak", leak_start=None, sent_on=day(100)),
]


def test_known_answers() -> None:
    result = metrics(*scored(CASE_ALARMS, CASE_LABELS), meters(20_000), P)
    assert value(result, "recall") == pytest.approx(2 / 3)
    assert value(result, "delay_median") == 13  # days 6 and 20 from the start
    assert value(result, "before_letter") == 0.5
    assert value(result, "lead_median") == 7  # +24 and -10
    # +24 days, -10 days (seen after the letter), -30 days (missed), at 240 l a day
    assert value(result, "water_vs_letter_m3") == pytest.approx((24 - 10 - 30) * 0.24)
    assert value(result, "recall", "source=claude") == 1.0
    assert value(result, "labelled_negatives", "kind=no_leak") == 0.5
    assert value(result, "alarms") == 3
    assert value(result, "precision_lower_bound") == pytest.approx(2 / 3)
    assert value(result, "alarms", "category=NO_LEAK") == 1
    assert set(result["delay"]) == {1}


def test_a_leak_with_two_alarms_counts_once() -> None:
    two = [alarm(meter_id="a", start=day(5)), alarm(meter_id="a", start=day(25))]
    result = metrics(*scored(two, CASE_LABELS[:1]), meters(20_000), P)
    assert value(result, "fragmentation") == 1.0
    assert value(result, "water_vs_letter_m3") == pytest.approx(24 * 0.24)
    assert value(result, "alarms") == 2


def test_load_per_day_and_per_1000_meters() -> None:
    rows = [alarm(meter_id=f"x{i}", start=day(3)) for i in range(25)]
    result = metrics(*scored(rows, CASE_LABELS[:1]), meters(20_000), P)
    assert value(result, "alarms_day_max") == 25
    assert value(result, "days_over_budget") == 1
    assert value(result, "alarms_1000_p95") == 0  # one busy day in 912


def test_test_period_ignores_tune_period_changes() -> None:
    test_rows = [alarm(meter_id="a", start=day(3, T0))]
    test_labels = [label(meter_id="a", leak_start=T0, sent_on=day(20, T0))]
    base = metrics(*scored(test_rows, test_labels), meters(20_000), P)
    more = metrics(
        *scored([*test_rows, *CASE_ALARMS], [*test_labels, *CASE_LABELS]), meters(20_000), P
    )

    def test_part(frame: pl.DataFrame) -> pl.DataFrame:
        return frame.filter(period="test", group="all").sort("metric")

    assert test_part(base).equals(test_part(more))


@pytest.mark.parametrize("delay", [1, 3, 10, 30])
def test_a_larger_delay_never_raises_before_letter(delay: int) -> None:
    before = metrics(*scored(CASE_ALARMS, CASE_LABELS, delay=1), meters(20_000), P)
    later = metrics(*scored(CASE_ALARMS, CASE_LABELS, delay=delay), meters(20_000), P)
    assert value(later, "before_letter") <= value(before, "before_letter")


def test_bootstrap_resamples_meters_and_repeats_with_its_seed() -> None:
    one_meter = [
        label(meter_id="a", sent_on=day(30)),
        label(meter_id="a", leak_start=day(100), sent_on=day(110)),
    ]
    matches, shown = scored([alarm(meter_id="a", start=day(5))], one_meter)
    intervals = bootstrap(matches, shown, P, resamples=200, seed=1)
    recall = intervals.filter(metric="recall", group="all").row(0, named=True)
    # resampling labels would vary between 0 and 1; one meter resampled is always the same
    assert recall["low"] == recall["high"] == 0.5

    matches, shown = scored(CASE_ALARMS, CASE_LABELS)
    first = bootstrap(matches, shown, P, resamples=200, seed=7).sort("metric", "group")
    again = bootstrap(matches, shown, P, resamples=200, seed=7).sort("metric", "group")
    assert first.equals(again)
    spread = first.filter(metric="recall", group="all").row(0, named=True)
    assert spread["low"] < spread["high"]
