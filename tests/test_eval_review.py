from datetime import date

import dataframely as dy
import polars as pl
import pytest
from eval_cases import D0, T0, alarm, alarms, day, label, labels, meters, min_flow

from egeria.eval.matching import Protocol, match, show
from egeria.eval.review import (
    GroupCuts,
    Verdicts,
    estimate,
    group_cuts,
    review_precision,
    review_sample,
)

P = Protocol()
CUTS = GroupCuts((100.0, 1000.0), 10.0)
NO_LABELS = [label(meter_id="z", kind="no_leak", leak_start=None, sent_on=D0)]  # elsewhere


def matched(*rows: dict[str, object]) -> pl.DataFrame:
    return match(alarms(*rows), labels(*NO_LABELS), min_flow(), P).alarms


def verdicts(*rows: tuple[str, date, date | None, str]) -> dy.DataFrame[Verdicts]:
    frame = pl.DataFrame(
        [
            {
                "meter_id": m,
                "start": s,
                "end": e,
                "verdict": v,
                "session": 1,
                "reviewed_on": T0,
                "source": "technicians",
                "note": None,
            }
            for m, s, e, v in rows
        ],
        schema_overrides={"end": pl.Date, "note": pl.String},
    )
    return Verdicts.validate(frame, cast=True)


def test_group_cuts_are_terciles_and_median_of_the_tune_period() -> None:
    rows = [alarm(meter_id=f"t{i}", severity_l_day=float(i), end=day(i)) for i in range(1, 10)]
    rows.append(alarm(meter_id="later", start=T0, severity_l_day=1e6))  # test period: ignored
    cuts = group_cuts(matched(*rows), P)
    assert cuts == GroupCuts((4.0, 6.0), 5.0)


def pool() -> pl.DataFrame:
    rows = [
        alarm(
            meter_id=f"{reason[:1]}{period}{i}",
            start=base,
            reason=reason,
            reasons=[reason],
            end=base,
            severity_l_day=50.0,
        )
        for reason in ("MIN_FLOW_ABOVE_BAND", "NIGHT_ABOVE_BAND")
        for period, base, n in (("u", D0, 20), ("e", T0, 10))
        for i in range(n)
    ]
    return matched(*rows)


def test_sample_takes_five_a_group_and_shares_the_rest_by_size() -> None:
    sample = review_sample(pool(), CUTS, {"tune": 14, "test": 10}, seed=3, protocol=P)
    counts = dict(
        sample.group_by("period", "group")
        .len()
        .select(pl.concat_str("period", "group", separator="/"), "len")
        .rows()
    )
    # tune: 5 + 5, the other 4 by size, min flow counted double (2.67 / 1.33, remainder to it)
    assert counts == {
        "tune/minflow-sev1-short": 8,
        "tune/other-sev1-short": 6,
        "test/minflow-sev1-short": 5,
        "test/other-sev1-short": 5,
    }
    assert sorted(sample["draw"]) == list(range(1, 25))
    assert sample.equals(review_sample(pool(), CUTS, {"tune": 14, "test": 10}, seed=3, protocol=P))
    assert set(sample["group_size"]) == {20, 10}


def test_precision_per_group() -> None:
    rows = [alarm(meter_id=f"m{i}", severity_l_day=50.0) for i in range(4)] + [
        alarm(
            meter_id=f"o{i}",
            severity_l_day=50.0,
            reason="NIGHT_ABOVE_BAND",
            reasons=["NIGHT_ABOVE_BAND"],
        )
        for i in range(4)
    ]
    found = verdicts(
        *[(f"m{i}", D0, None, "HIDDEN_LEAK") for i in range(3)],
        ("m3", D0, None, "TOO_SMALL"),
        *[(f"o{i}", D0, None, "FALSE_ALARM") for i in range(3)],
        ("o3", D0, None, "UNCERTAIN"),
    )
    result = {
        r["group"]: r
        for r in review_precision(matched(*rows), found, CUTS, P).iter_rows(named=True)
    }
    minflow, other = result["minflow-sev1-long"], result["other-sev1-long"]
    assert (minflow["leaks"], minflow["too_small"], minflow["precision"]) == (3, 1, 1.0)
    assert minflow["low"] == pytest.approx(0.51, abs=0.01)  # Wilson on 4 of 4
    assert (other["not_leaks"], other["uncertain"], other["precision"]) == (3, 1, 0.0)


def test_estimate_from_known_groups() -> None:
    # 4 min-flow alarms (reviewed: leaks), 2 others (reviewed: false), seen 4 days before the end
    rows = [alarm(meter_id=f"m{i}", severity_l_day=50.0, end=day(5)) for i in range(4)] + [
        alarm(
            meter_id=f"o{i}",
            severity_l_day=50.0,
            end=day(5),
            reason="NIGHT_ABOVE_BAND",
            reasons=["NIGHT_ABOVE_BAND"],
        )
        for i in range(2)
    ]
    found = verdicts(
        ("m0", D0, day(5), "HIDDEN_LEAK"),
        ("m1", D0, day(5), "HIDDEN_LEAK"),
        ("o0", D0, day(5), "FALSE_ALARM"),
    )
    matches = match(alarms(*rows), labels(*NO_LABELS), min_flow(), P)
    shown = show(alarms(*rows), 1, meters(20_000), P)
    precision = review_precision(matches.alarms, found, CUTS, P)
    result = estimate(matches, shown, precision, found, CUTS, P)
    got = dict(result.filter(period="tune").select("metric", "value").rows())
    tune_days = (P.split - P.history_start).days
    assert got["precision_by_review"] == pytest.approx(4 / 6)
    assert got["unreported_water_m3"] == pytest.approx(4 * 50 * 4 / 1000)
    assert got["net_value_eur_day"] == pytest.approx(
        (0.8 * P.tariff_eur_m3 - 6 * P.check_eur) / tune_days
    )
    assert got["unreported_leaks_day"] == pytest.approx(4 / tune_days)

    # a reviewed alarm of another run (shifted dates) lends its verdict to the alarm it overlaps
    found = verdicts(
        ("m0", D0, day(5), "HIDDEN_LEAK"),
        ("m1", D0, day(5), "HIDDEN_LEAK"),
        ("o0", D0, day(5), "FALSE_ALARM"),
        ("o1", day(-3), day(2), "HIDDEN_LEAK"),
    )
    result = estimate(matches, shown, precision, found, CUTS, P)
    got = dict(result.filter(period="tune").select("metric", "value").rows())
    assert got["precision_by_review"] == pytest.approx(5 / 6)


def test_estimate_needs_a_judged_verdict() -> None:
    rows = [alarm(meter_id="m0")]
    matches = match(alarms(*rows), labels(*NO_LABELS), min_flow(), P)
    shown = show(alarms(*rows), 1, meters(20_000), P)
    found = verdicts(("m0", D0, None, "UNCERTAIN"))
    precision = review_precision(matches.alarms, found, CUTS, P)
    with pytest.raises(ValueError, match="no judged verdicts"):
        estimate(matches, shown, precision, found, CUTS, P)
