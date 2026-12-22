import json
from datetime import date, timedelta
from pathlib import Path

import dataframely as dy
import polars as pl
import pytest
from eval_cases import D0, day, label, labels

from egeria.app.revenue import load_tariff
from egeria.core.detector import DetectorInput
from egeria.eval.matching import Protocol
from egeria.eval.revenue import (
    TODAY,
    Tariff,
    Urgency,
    bill_eur,
    night_rule,
    refundable_m3,
    revenue,
    urgency,
)

P = Protocol()
FLAT = Tariff(bands=((1e9, 2.0),), base=1.0, sewer=1.0)  # 3 €/m³, refunded water 0.40


def series(excess: dict[int, float], usual: float = 100.0) -> dy.DataFrame[DetectorInput]:
    """`usual` l a day from two years before D0, plus `excess` on the given days from D0."""
    days = pl.date_range(day(-800), day(300), eager=True).to_list()
    litres = [usual + excess.get((d - D0).days, 0.0) for d in days]
    frame = pl.DataFrame({"meter_id": "m", "day": days, "consumption_l_day": litres})
    return DetectorInput.validate(
        frame.with_columns(
            spread_days=1, night_l_h=pl.lit(None, pl.Float64), min_flow_l_h=pl.lit(None, pl.Float64)
        ),
        cast=True,
    )


def warning(raised: int) -> pl.LazyFrame:
    return pl.LazyFrame({"meter_id": "m", "start": [day(raised)], "raised_day": [day(raised)]})


def scored(inputs: dy.DataFrame[DetectorInput], raised: int, sent: int, end: int):
    table = revenue(
        labels(label(sent_on=day(sent), leak_end=day(end))),
        {"new": warning(raised)},
        inputs,
        pl.LazyFrame({"meter_id": ["m"]}),
        P,
        "tune",
        FLAT,
    )
    years = (P.split - P.history_start).days / 365.25

    def of(system: str, claim: float = 1.0, prompt_days: int = 90) -> dict[str, float]:
        row = table.row(
            by_predicate=(pl.col("system") == system)
            & (pl.col("claim") == claim)
            & (pl.col("prompt_days") == prompt_days),
            named=True,
        )
        return row | {k: row[k] * years for k in ("billed_m3", "refunded_m3", "eur")}

    return of


@pytest.mark.parametrize(
    ("total", "refunded"),
    [(19.9, 0.0), (20.0, 9.5), (30.0, 19.0)],  # under, exactly at, over twice 10 m³
)
def test_refund_starts_at_twice_the_reference(total: float, refunded: float) -> None:
    bill = pl.DataFrame({"total": [total], "usual": [10.0]})
    assert bill.select(refundable_m3()).item() == pytest.approx(refunded)
    eur = bill.select(bill_eur(refundable_m3(), FLAT)).item()
    assert eur == pytest.approx((total - refunded) * 3 + refunded * 0.4)


def test_water_is_priced_band_by_band() -> None:
    tariff = Tariff(bands=((36.5, 1.0), (1e9, 2.0)), base=1.0, sewer=0.0)  # 9 m³ in a 90-day bill
    bill = pl.DataFrame({"total": [10.0]})
    assert bill.select(bill_eur(pl.lit(0.0), tariff)).item() == pytest.approx(9 * 1 + 1 * 2)


def test_a_tariff_without_its_last_band_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "tariff.json"
    prices = {"base": 1.0, "sewer": 1.0}
    path.write_text(json.dumps(prices | {"bands": [[50, 0.8], [1e9, 2.0]]}))
    assert load_tariff(path) == Tariff(bands=((50, 0.8), (1e9, 2.0)), base=1.0, sewer=1.0)
    for bands in ([], [[50, 0.8], [100, 1.5]], [[100, 1.5], [50, 0.8], [1e9, 2.0]]):
        path.write_text(json.dumps(prices | {"bands": bands}))
        with pytest.raises(ValueError, match="band limits"):
            load_tariff(path)


def test_an_earlier_warning_drops_the_last_days() -> None:
    # 100 l a day more on days 0-20, far from the threshold (9,000 l): full price.
    of = scored(series(dict.fromkeys(range(21), 100.0)), raised=4, sent=10, end=20)
    assert of("new")["billed_m3"] == pytest.approx(-0.5)  # seen on day 5, letter on day 10
    assert of("new")["eur"] == pytest.approx(-1.5)
    assert of("new")["lead_median"] == 5
    assert (of("new")["crossing"], of(TODAY)["eur"]) == (0, 0)


def test_a_warning_after_the_letter_adds_days_at_the_last_rate() -> None:
    of = scored(series(dict.fromkeys(range(21), 100.0)), raised=12, sent=10, end=20)
    assert of("new")["billed_m3"] == pytest.approx(0.3)


def test_many_leaks_are_the_sum_of_each() -> None:
    # Leak n: n l a day more, warned 5 days before its letter; ids mixed up in a join would show.
    names = [f"m{n}" for n in range(1, 200)]
    one = series({})
    inputs = pl.concat(
        one.with_columns(
            meter_id=pl.lit(name),
            consumption_l_day=pl.col("consumption_l_day")
            + pl.when(pl.col("day").is_between(D0, day(20))).then(n).otherwise(0),
        )
        for n, name in enumerate(names, start=1)
    )
    table = revenue(
        labels(*(label(meter_id=m, sent_on=day(10), leak_end=day(20)) for m in names)),
        {"new": pl.concat(warning(4).with_columns(meter_id=pl.lit(m)) for m in names)},
        DetectorInput.validate(inputs, cast=True),
        pl.LazyFrame({"meter_id": names[::2]}),
        P,
        "tune",
    )
    years = (P.split - P.history_start).days / 365.25
    new = table.filter(system="new", claim=1.0, prompt_days=90)
    assert new["leaks"].sum() == len(names)
    assert float(new["billed_m3"].sum()) * years == pytest.approx(-5 * sum(range(1, 200)) / 1000)


def test_a_missed_leak_earns_nothing() -> None:
    of = scored(series(dict.fromkeys(range(21), 100.0)), raised=200, sent=10, end=20)
    assert (of("new")["found"], of("new")["billed_m3"]) == (0, 0)


def test_a_letter_before_the_start_leaves_the_real_end() -> None:
    # 8 m³ of excess: two more days would reach the 9 m³ threshold and refund today's bill.
    of = scored(series(dict.fromkeys(range(8), 1000.0)), raised=200, sent=-2, end=7)
    assert (of("new")["billed_m3"], of("new")["refunded_m3"]) == (0, 0)


def test_back_under_the_threshold_the_rest_is_paid_in_full() -> None:
    # 1,000 l a day: 21 m³ of excess with the letter, 9 m³ is the threshold; warned on day 1, 8 m³.
    of = scored(series(dict.fromkeys(range(21), 1000.0)), raised=0, sent=14, end=20)
    new = of("new")
    assert new["billed_m3"] == pytest.approx(-13)
    assert new["refunded_m3"] == pytest.approx(-21 * 0.95)
    assert new["eur"] == pytest.approx(8 * 3 - (21 * 0.05 * 3 + 21 * 0.95 * 0.4))
    assert of("new", claim=0.5)["eur"] < new["eur"]


@pytest.mark.parametrize(("raised", "informed"), [(4, 1), (5, 0)])
def test_informed_three_days_before_the_threshold(raised: int, informed: int) -> None:
    # The ninth day (day 8) reaches 9 m³; seen on day 5 is in time, on day 6 it is not.
    of = scored(series(dict.fromkeys(range(21), 1000.0)), raised=raised, sent=10, end=20)
    assert (of("new")["crossing"], of("new")["informed"]) == (1, informed)


@pytest.mark.parametrize(("end", "refunded"), [(40, True), (41, False)])
def test_a_late_repair_loses_the_refund(end: int, refunded: bool) -> None:
    # Warned on day 5, the letter's reaction time is end - 10: 30 days or 31.
    of = scored(series(dict.fromkeys(range(end + 1), 1000.0)), raised=4, sent=10, end=end)
    assert (of("new", prompt_days=30)["refunded_m3"] != 0) == refunded


@pytest.mark.parametrize(
    ("extra", "expected"),
    [(3000.0, Urgency.DUE), (1500.0, Urgency.DUE), (1000.0, Urgency.HEADING), (50, Urgency.STABLE)],
)
def test_urgency_reads_nothing_after_the_raise(extra: float, expected: Urgency) -> None:
    # Raised on day 2: 3 days of excess, 9,000 l to the threshold.
    alarm = pl.LazyFrame({"meter_id": "m", "start": [D0], "raised_day": [day(2)]})
    known = dict.fromkeys(range(3), extra)
    for later in ({}, dict.fromkeys(range(3, 200), 9999.0)):
        result = urgency(alarm, series(known | later).lazy())
        assert result["urgency"].to_list() == [expected]


def test_night_rule_opens_an_episode_after_quiet_days() -> None:
    nights = {0: 70.0, 1: 70.0, 4: 70.0, 8: 70.0, 20: 60.0}  # l/h: 210 l and 180 l
    inputs = pl.LazyFrame(
        {
            "meter_id": "m",
            "day": [date(2025, 3, 1) + timedelta(n) for n in nights],
            "night_l_h": list(nights.values()),
        }
    )
    assert night_rule(inputs, 200)["raised_day"].to_list() == [day(0), day(8)]
