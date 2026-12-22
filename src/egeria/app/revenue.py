"""The revenue study: Egeria and Smart Metering's rule against today's letters (revenue.md).

    uv run python -m egeria.app.revenue [--final]

Amounts in € need `data/clean/tariff.json`, the `Tariff` fields of a resident customer's bill, e.g.
{"bands": [[50, 0.8], [1e9, 2.0]], "base": 1.1, "sewer": 0.9, "other": 0.03}; without it, m³ only.
"""

import argparse
import json
from pathlib import Path

import polars as pl

from egeria.adapters.leak_labels import load_leak_labels
from egeria.app.evaluation import DATA, detector_inputs, meter_profiles
from egeria.core.band import BandDetector
from egeria.eval.labels import label_coverage
from egeria.eval.matching import Period, Protocol, period_of
from egeria.eval.revenue import Tariff, night_rule, revenue, urgency

RESIDENT = "Domestico residente"
RULE_LITRES = (200, 133, 100)  # Smart Metering's threshold and two readings of "50% more sensitive"


def load_tariff(path: Path) -> Tariff | None:
    if not path.is_file():
        return None
    fields = json.loads(path.read_text(encoding="utf-8"))
    bands = tuple((limit, eur) for limit, eur in fields["bands"])
    limits = [limit for limit, _ in bands]
    # water above the last limit would be priced at zero
    if not limits or limits != sorted(set(limits)) or limits[-1] < 1e9:
        raise ValueError(f"{path}: band limits must ascend and end at 1e9, got {limits}")
    return Tariff(**fields | {"bands": bands})


def main() -> None:
    parser = argparse.ArgumentParser(description="Billed revenue against today's letters.")
    parser.add_argument("--final", action="store_true", help="the test period, once")
    period = Period.TEST if parser.parse_args().final else Period.TUNE
    protocol = Protocol()
    inputs, _ = detector_inputs(DATA, protocol)
    meters = meter_profiles(DATA)
    alarms = BandDetector().detect(inputs, meters, protocol.history_end).alarms
    systems: dict[str, pl.LazyFrame] = {
        f"night > {n} L": night_rule(inputs.lazy(), n).lazy() for n in RULE_LITRES
    }
    systems["egeria"] = alarms.lazy()
    labels = label_coverage(
        load_leak_labels(DATA / "labels"), inputs.lazy().select("meter_id", "day")
    )
    residents = meters.lazy().filter(pl.col("customer_type") == RESIDENT)
    tariff = load_tariff(DATA / "clean" / "tariff.json")
    table = revenue(labels, systems, inputs, residents, protocol, period.value, tariff)

    in_period = period_of(pl.col("raised_day"), protocol) == period.value
    days = inputs.filter(period_of(pl.col("day"), protocol) == period.value)["day"].n_unique()
    with pl.Config(tbl_rows=-1, tbl_cols=-1, tbl_width_chars=200, tbl_formatting="ASCII_MARKDOWN"):
        for name, warnings in systems.items():
            count = warnings.filter(in_period).select(pl.len()).collect().item()
            print(f"{name}: {count / days:.1f} alarms a day")
        groups = urgency(alarms.lazy().filter(in_period), inputs.lazy())
        print(groups.group_by("urgency").agg(a_day=(pl.len() / days).round(2)).sort("urgency"))
        print(table.with_columns(pl.col(pl.Float64).round(2)))
    if tariff is None:
        print("No data/clean/tariff.json: m³ only.")


if __name__ == "__main__":
    main()
