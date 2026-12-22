"""Band detector mechanics on synthetic series with known answers (design: detector.md, Testing)."""

from collections.abc import Sequence
from datetime import date, timedelta

import dataframely as dy
import numpy as np
import polars as pl
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from polars.testing import assert_frame_equal

from egeria.core.band import BandDetector
from egeria.core.detector import Detection, DetectorInput, MeterProfile

D0 = date(2026, 1, 1)
W = 10  # a short window keeps the series short; the rules do not depend on its length
BASE_L_DAY = 200.0

COLUMNS = ["meter_id", "day", "consumption_l_day", "spread_days", "night_l_h", "min_flow_l_h"]

SHORT = BandDetector(window=W)

# One day: consumption (l/day), night (l/h), min flow (l/h); None for no reading.
Day = tuple[float | None, float | None, float | None]


def normal(days: int) -> list[Day]:
    """A quiet household: about 200 l a day, nothing at night, min flow at zero."""
    return [(BASE_L_DAY + (i % 3) * 5, 0.0, 0.0) for i in range(days)]


def leak(days: int, l_h: float, base: float = BASE_L_DAY) -> list[Day]:
    return [(base + l_h * 24, l_h, l_h) for _ in range(days)]


def frame(
    days: Sequence[Day],
    meter: str = "m",
    start: date = D0,
    spread: dict[int, int] | None = None,
) -> pl.DataFrame:
    spread = spread or {}
    return pl.DataFrame(
        [
            (meter, start + timedelta(i), c, None if c is None else spread.get(i, 1), n, f)
            for i, (c, n, f) in enumerate(days)
        ],
        schema=COLUMNS,
        orient="row",
    )


def detect(
    data: pl.DataFrame | Sequence[Day],
    as_of: date | None = None,
    detector: BandDetector = SHORT,
    types: dict[str, str | None] | None = None,
) -> Detection:
    inputs = data if isinstance(data, pl.DataFrame) else frame(data)
    valid: dy.DataFrame[DetectorInput] = DetectorInput.validate(inputs, cast=True)
    meters = MeterProfile.validate(
        pl.DataFrame(
            {"meter_id": list((types or {}).keys()), "customer_type": list((types or {}).values())},
            schema={"meter_id": pl.String, "customer_type": pl.String},
        ).with_columns(people=pl.lit(None), contract_start=pl.lit(None)),
        cast=True,
    )
    return detector.detect(valid, meters, as_of or date(2100, 1, 1))


def day(i: int) -> date:
    return D0 + timedelta(i)


def column(result: Detection, name: str) -> list[object]:
    return result.scores.sort("meter_id", "day")[name].to_list()


# Raising -----------------------------------------------------------------------------------


def test_a_step_in_min_flow_raises_after_persistence_from_the_step() -> None:
    result = detect(normal(30) + leak(15, 10.0))

    alarm = result.alarms.row(0, named=True)
    assert result.alarms.height == 1
    assert (alarm["start"], alarm["raised_day"], alarm["end"]) == (day(30), day(36), None)
    assert alarm["reason"] == "MIN_FLOW_ABOVE_BAND"
    assert alarm["reasons"] == ["MIN_FLOW_ABOVE_BAND", "NIGHT_ABOVE_BAND"]
    assert (alarm["value"], alarm["band_mean"], alarm["band_upper"]) == (10.0, 0.0, 3.0)
    assert alarm["days_above"] == 7
    # 10 l/h against an upper edge of 3 l/h; the larger consumption excess does not count.
    assert alarm["severity_l_day"] == pytest.approx(7 * 24)
    assert alarm["excess_l"] == pytest.approx(15 * 7 * 24)


def test_a_large_loss_raises_at_persistence_min() -> None:
    result = detect(normal(30) + leak(10, 50.0))  # about 1,000 l a day over the band

    alarm = result.alarms.row(0, named=True)
    assert (alarm["start"], alarm["raised_day"], alarm["days_above"]) == (day(30), day(32), 3)


def test_a_loss_reached_on_the_first_day_still_waits_for_persistence_min() -> None:
    detector = BandDetector(window=W, persistence_min=3)
    result = detect(normal(30) + leak(10, 200.0), detector=detector)

    assert result.alarms["raised_day"].to_list() == [day(32)]


def test_a_slow_ramp_raises_once_and_the_band_stays_frozen() -> None:
    # The default window: a band over a few days follows a ramp this slow.
    ramp = [(BASE_L_DAY + i * 12.0, i * 0.5, i * 0.5) for i in range(1, 31)]
    result = detect(normal(60) + ramp, detector=BandDetector())

    assert result.alarms.height == 1
    # Min flow crosses its upper edge of 3 l/h at 3.5 l/h, the ramp's 7th day.
    assert result.alarms["start"].item() == day(66)
    in_episode = result.scores.filter(pl.col("state") == "EPISODE")
    # The ramp's first steps stay within the band and enter it (the slow-ramp blind spot); from the
    # raise on, nothing enters.
    assert in_episode["min_flow_upper"].n_unique() == 1
    assert set(in_episode["min_flow_use"].to_list()) == {"ABOVE"}


# Not raising -------------------------------------------------------------------------------


def test_a_one_day_spike_raises_nothing_and_stays_out_of_the_band() -> None:
    result = detect(normal(30) + leak(1, 20.0) + normal(10))

    assert result.alarms.is_empty()
    spike = result.scores.filter(pl.col("day") == day(30)).row(0, named=True)
    assert (spike["state"], spike["min_flow_use"], spike["consumption_use"]) == (
        "ABOVE", "ABOVE", "ABOVE",
    )  # fmt: skip


def test_a_short_run_is_a_blip_whose_values_within_their_band_enter_it() -> None:
    # Night above its band, min flow above zero but within its band (2 against 3 l/h), and
    # consumption noisy enough to stay within: a run of persistence - 1 days, then quiet days.
    noisy = [(BASE_L_DAY + (100.0 if i % 2 else -100.0), 0.0, 0.0) for i in range(30)]
    run = [(BASE_L_DAY, 6.0, 2.0) for _ in range(6)]
    result = detect(noisy + run + noisy[:5])

    assert result.alarms.is_empty()
    blip = result.scores.filter(pl.col("day").is_between(day(30), day(35)))
    assert set(blip["state"].to_list()) == {"ABOVE"}
    assert set(blip["night_use"].to_list()) == {"ABOVE"}
    assert set(blip["min_flow_use"].to_list()) == {"IN_BAND"}
    assert set(blip["consumption_use"].to_list()) == {"IN_BAND"}


def test_consumption_above_its_band_raises_nothing_even_with_continuous_flow() -> None:
    quiet: list[Day] = [(5.0, 0.0, 0.0)] * 30
    drip = detect(quiet + [(5.0 + 48, 2.0, 2.0)] * 10)  # 2 l/h: within the min flow floor
    larger = detect(quiet + [(5.0 + 120, 5.0, 5.0)] * 10)

    assert drip.alarms.is_empty()
    assert set(drip.scores.filter(pl.col("day") >= day(30))["consumption_above"].to_list()) == {
        True
    }
    assert larger.alarms["reason"].to_list() == ["MIN_FLOW_ABOVE_BAND"]


def test_consumption_above_with_min_flow_at_zero_is_not_a_leak() -> None:
    result = detect(normal(30) + [(BASE_L_DAY + 500, 0.0, 0.0)] * 10)

    assert result.alarms.is_empty()
    after = result.scores.filter(pl.col("day") >= day(30))
    assert set(after["state"].to_list()) == {"WITHIN"}
    assert set(after["consumption_use"].to_list()) == {"ABOVE"}


def test_a_series_within_its_band_never_alarms() -> None:
    result = detect(normal(200))

    assert result.alarms.is_empty()
    assert set(column(result, "state")) == {"WITHIN"}


# Episodes ----------------------------------------------------------------------------------


def test_zero_consumption_days_keep_an_episode_open() -> None:
    pause: list[Day] = [(0.0, 0.0, 0.0)] * 5
    result = detect(normal(30) + leak(10, 10.0) + pause + leak(5, 10.0))

    assert result.alarms.height == 1
    assert result.alarms["end"].item() is None
    paused = result.scores.filter(pl.col("day").is_between(day(40), day(44)))
    assert set(paused["state"].to_list()) == {"NEUTRAL"}
    assert set(paused["consumption_use"].to_list()) == {"PAUSE"}


def test_end_after_within_days_end_an_episode_and_enter_the_band() -> None:
    # One quiet day inside the episode does not end it, and stays out of the band.
    result = detect(normal(30) + leak(10, 10.0) + normal(1) + leak(3, 10.0) + normal(10))

    alarm = result.alarms.row(0, named=True)
    assert result.alarms.height == 1
    assert alarm["end"] == day(44)
    uses = result.scores.sort("day")["min_flow_use"].to_list()
    assert uses[40] == "HELD"
    assert uses[44:47] == ["IN_BAND"] * 3
    states = result.scores.sort("day")["state"].to_list()
    assert states[44:47] == ["EPISODE"] * 3
    assert states[47] == "WITHIN"


def test_a_gap_without_continuity_is_neutral_and_judged_on_its_mean() -> None:
    # Five days spread evenly over a gap during a leak: no night or min flow reading in it.
    days = normal(30) + leak(2, 10.0) + [(440.0, None, None)] * 5 + leak(10, 10.0)
    data = frame(days, spread={i: 5 for i in range(32, 37)})
    result = detect(data)

    gap = result.scores.filter(pl.col("day").is_between(day(32), day(36))).sort("day")
    assert gap["consumption_use"].to_list() == ["GAP"] * 4 + ["ABOVE"]
    assert gap["consumption_above"].to_list() == [False] * 4 + [True]
    assert set(gap["state"].to_list()) == {"NEUTRAL"}
    # The gap neither extends nor breaks the run: 2 days before it, 5 after it.
    alarm = result.alarms.row(0, named=True)
    assert (alarm["start"], alarm["raised_day"], alarm["days_above"]) == (day(30), day(41), 7)


def test_missing_values_are_marked() -> None:
    result = detect([(None, 0.0, None), *normal(5)])

    first = result.scores.sort("day").row(0, named=True)
    assert (first["consumption_use"], first["min_flow_use"], first["night_use"]) == (
        "MISSING", "MISSING", "IN_BAND",
    )  # fmt: skip


def entry_order(states: list[str]) -> list[float]:
    """When each day's values enter the band, as an order key (inf: never by these rules).

    A within day's values enter after it is scored. A run's values enter after the within day that
    breaks it is scored, before that day's own; an episode's last within days enter on the day that
    ends it, which comes before the next within day.
    """
    keys: list[float] = []
    for j, state in enumerate(states):
        later = [t for t in range(j + 1, len(states)) if states[t] == "WITHIN"]
        if state == "WITHIN":
            keys.append(j + 0.5)
        elif state == "ABOVE" and later:
            keys.append(later[0] + 0.25)
        elif state == "EPISODE" and later:
            keys.append(later[0] - 0.25)
        else:
            keys.append(float("inf"))
    return keys


def test_the_band_is_the_values_marked_in_band() -> None:
    rng = np.random.default_rng(7)
    signals: list[list[float]] = [[], [], []]
    for i in range(300):
        flow = 6.0 if 100 <= i < 120 or i % 37 == 0 else 0.0  # an episode and some spikes
        day_values = (float(rng.normal(250, 40)) + flow * 24, float(rng.exponential(0.5)), flow)
        for values, value in zip(signals, day_values, strict=True):
            values.append(value)
    days: list[Day] = list(zip(*signals, strict=True))
    scores = detect(days).scores.sort("day")
    keys = entry_order(scores["state"].to_list())

    for s, signal in enumerate(("consumption", "night", "min_flow")):
        in_band = (scores[f"{signal}_use"] == "IN_BAND").to_list()
        means = scores[f"{signal}_mean"].to_numpy()
        for i in range(len(days)):
            entered = sorted((keys[j], j) for j in range(len(days)) if in_band[j] and keys[j] < i)
            values = [signals[s][j] for _, j in entered][-W:]
            if len(values) == W:
                assert means[i] == pytest.approx(np.mean(values), abs=1e-9), (signal, i)
            else:
                assert np.isnan(means[i])


# Properties --------------------------------------------------------------------------------


@st.composite
def series(draw: st.DrawFn, meter: str = "m") -> pl.DataFrame:
    """A random household: noisy consumption, occasional night use, and leaks or spikes."""
    n = draw(st.integers(20, 70))
    base = draw(st.floats(0, 600))
    days: list[Day] = []
    for _ in range(n):
        kind = draw(st.sampled_from(["normal", "normal", "normal", "leak", "pause", "missing"]))
        noise = draw(st.floats(0, 60))
        flow = draw(st.floats(0.5, 40)) if kind == "leak" else 0.0
        if kind == "pause":
            days.append((0.0, 0.0, 0.0))
        elif kind == "missing":
            days.append((None, draw(st.none() | st.just(0.0)), None))
        else:
            days.append((base + noise + flow * 24, flow + draw(st.floats(0, 2)), flow))
    return frame(days, meter=meter)


def comparable(result: Detection, until: date) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Scores and alarm raises up to `until`; `_use`, `end` and `excess_l` may move later."""
    scores = result.scores.filter(pl.col("day") <= until).drop(pl.selectors.ends_with("_use"))
    alarms = result.alarms.filter(pl.col("raised_day") <= until).drop("end", "excess_l")
    return scores.sort("meter_id", "day"), alarms.sort("meter_id", "start")


@settings(max_examples=30, deadline=None)
@given(series(), st.integers(0, 69), st.data())
def test_no_lookahead(data: pl.DataFrame, cut: int, more: st.DataObject) -> None:
    until = day(cut)
    later = more.draw(series()).with_columns(day=pl.col("day") + pl.duration(days=cut + 1))
    changed = pl.concat([data.filter(pl.col("day") <= until), later])

    for before, after, truncated in zip(
        comparable(detect(data), until),
        comparable(detect(changed), until),
        comparable(detect(data, as_of=until), until),
        strict=True,
    ):
        assert_frame_equal(before, after)
        assert_frame_equal(before, truncated)


@settings(max_examples=25, deadline=None)
@given(series("a"), series("b"))
def test_meters_are_independent(a: pl.DataFrame, b: pl.DataFrame) -> None:
    alone = detect(a)
    together = detect(pl.concat([a, b]))

    def only_a(result: Detection) -> tuple[pl.DataFrame, pl.DataFrame]:
        return (
            result.scores.filter(pl.col("meter_id") == "a").sort("day"),
            result.alarms.filter(pl.col("meter_id") == "a").sort("start"),
        )

    for x, y in zip(only_a(alone), only_a(together), strict=True):
        assert_frame_equal(x, y)


@settings(max_examples=25, deadline=None)
@given(series(), st.lists(st.integers(0, 120), max_size=20))
def test_adding_neutral_days_never_changes_alarms(data: pl.DataFrame, extra: list[int]) -> None:
    taken = set(data["day"].to_list())
    pauses = [day(i) for i in set(extra) if day(i) not in taken]
    paused = pl.concat(
        [data, frame([(0.0, 0.0, 0.0)] * len(pauses)).with_columns(day=pl.Series(pauses))]
    )

    assert detect(data).alarms.equals(detect(paused).alarms)


# Cold start --------------------------------------------------------------------------------

COLD = BandDetector(window=W, profile_min_meters=3)
NEW = 40  # the day the new meter's history starts


Types = dict[str, str | None]


def population(new: Sequence[Day], new_type: str | None) -> tuple[pl.DataFrame, Types]:
    """Three houses of type A (about 200 l a day), three of type B (about 1,000), and a new meter
    whose history starts on day NEW."""
    houses = [frame(normal(70), meter=f"a{i}") for i in range(3)]
    flat_days: list[Day] = [(BASE_L_DAY * 5 + (i % 3) * 25, 0.0, 0.0) for i in range(70)]
    flats = [frame(flat_days, meter=f"b{i}") for i in range(3)]  # 1,000-1,050 l a day
    data = pl.concat([*houses, *flats, frame(new, meter="new", start=day(NEW))])
    types: Types = {f"a{i}": "A" for i in range(3)}
    types.update({f"b{i}": "B" for i in range(3)})
    return data, types | {"new": new_type}


def of(result: Detection, meter: str) -> pl.DataFrame:
    return result.scores.filter(pl.col("meter_id") == meter).sort("day")


def test_a_new_meter_starts_on_its_types_profile_and_moves_to_its_own() -> None:
    steady: list[Day] = [(1010.0, 0.0, 0.0)] * 20  # within the type B band
    data, types = population(steady, "B")
    result = detect(data, detector=COLD, types=types)

    new, flat = of(result, "new"), of(result, "b0")
    for n in range(W + 1):  # n of its own values in the band on its day n
        w = n / (n + COLD.prior_days)
        profile = flat.filter(pl.col("day") == day(NEW + n))["consumption_mean"].item()
        row = new.row(n, named=True)
        expected = 1010.0 if n == W else w * 1010.0 + (1 - w) * profile
        assert row["consumption_mean"] == pytest.approx(expected), n
        assert row["generic_profile"] is (n < W), n
    assert new.row(0, named=True)["min_flow_upper"] == pytest.approx(3.0)  # the floor


def test_a_meter_without_a_type_or_of_a_small_type_uses_all_meters() -> None:
    for new_type in (None, "C"):
        data, types = population(normal(5), new_type)
        result = detect(data, detector=COLD, types=types)

        means = result.scores.filter((pl.col("day") == day(NEW)) & (pl.col("meter_id") != "new"))[
            "consumption_mean"
        ]
        first = of(result, "new").row(0, named=True)
        assert first["consumption_mean"] == pytest.approx(means.median()), new_type
        assert first["generic_profile"]


def test_no_profile_before_enough_full_bands() -> None:
    data, types = population(normal(5), "A")
    result = detect(data, detector=COLD, types=types)

    early = result.scores.filter(pl.col("day") < day(W))
    assert early["consumption_mean"].null_count() == early.height
    assert not early["generic_profile"].any()


def test_a_leak_on_a_new_meter_raises_with_the_generic_profile_flag() -> None:
    data, types = population(leak(10, 10.0), "A")
    result = detect(data, detector=COLD, types=types)

    alarm = result.alarms.filter(pl.col("meter_id") == "new").row(0, named=True)
    assert (alarm["start"], alarm["raised_day"]) == (day(NEW), day(NEW + 6))
    assert alarm["reason"] == "MIN_FLOW_ABOVE_BAND"
    assert alarm["generic_profile"]
    assert alarm["customer_type"] == "A"
    assert result.alarms.filter(pl.col("meter_id") != "new").is_empty()


def test_a_short_history_of_consumption_alone_does_not_set_the_generic_flag() -> None:
    no_consumption: list[Day] = [(None, 0.0, 0.0)] * W
    data, types = population(no_consumption + leak(10, 10.0), "A")
    result = detect(data, detector=COLD, types=types)

    alarm = result.alarms.filter(pl.col("meter_id") == "new").row(0, named=True)
    assert not alarm["generic_profile"]


def test_a_new_meter_far_from_its_profile_still_learns_its_own_band() -> None:
    # A steady 4 l/h, above the profile's edge of 3 l/h, with min flow at zero every fifth day:
    # runs of 4 days that break. While its band is mixed, their values enter it anyway.
    days: list[Day] = [
        (BASE_L_DAY + 96, 4.0, 4.0) if i % 5 else (BASE_L_DAY, 0.0, 0.0) for i in range(60)
    ]
    data, types = population(days, "A")
    result = detect(data, detector=COLD, types=types)

    new = of(result, "new")
    assert result.alarms.is_empty()
    assert not new.tail(30)["generic_profile"].any()
    assert set(new.tail(30)["state"].to_list()) == {"WITHIN"}
    assert new.head(5)["min_flow_use"].to_list()[1:] == ["IN_BAND"] * 4  # above, yet entered


def test_a_new_meter_with_a_constant_flow_raises_once() -> None:
    data, types = population([(BASE_L_DAY + 96, 4.0, 4.0)] * 60, "A")
    result = detect(data, detector=COLD, types=types)

    assert result.alarms["meter_id"].to_list() == ["new"]
    assert result.alarms["end"].item() is None
