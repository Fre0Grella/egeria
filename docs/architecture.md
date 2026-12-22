# Egeria architecture

This document follows [arc42](https://arc42.org), trimmed to what the project needs. It stays at the
overview level; each main module has a design doc in [`design/`](design/) with the detail. System-level
decisions live only in the [decision log](#9-decision-log).

## 1. Introduction and goals

Egeria detects hidden water leaks and anomalous consumption from the remotely read water meters of
Aset (Fano and Mondolfo, about 18,000 meters). It is both a master's thesis (University of Bologna,
supervisor prof. Maltoni) and a product meant to run every day for Aset.

Today a technician filters fixed-threshold alarms from Smart Metering by hand, about 2 hours a day, and
Aset sends registered letters to customers. Egeria aims to give the technician a short list of likely
leaks, each explained by a chart, so that a phone call can replace the letter.

**Top goals**

| Priority | Goal |
| --- | --- |
| 1 | A statistical baseline (rolling band) measured against the current manual process, results by 2026-11-30 |
| 2 | Never miss an anomaly that the manual process finds today, then cut false alarms |
| 3 | Every alarm explained by a chart of consumption against the normal band, and a one-line reason |
| 4 | A product that technicians prefer over the Smart Metering portal: fast, chart-centric, pleasant |

**Stakeholders**

| Who | Expects |
| --- | --- |
| Marco Galeri (author, developer) | A thesis with sound, reproducible results; a product worth selling |
| Prof. Maltoni (supervisor) | A simple model measured honestly before anything advanced |
| Aset technicians | Few, well-ranked alarms; charts they can zoom into; Italian UI |
| Aset management | ~20 alarms a day, ~30 minutes of checks instead of 2 hours |
| Smart Metering (data supplier) | No change to their infrastructure |

## 2. Constraints

- **Data in:** one file a day over FTPS from Smart Metering, with current, midnight, night interval
  and minimum flow readings (confirmed 2026-11-02); no API, no database access.
- **Delivery:** a midnight reading is an ordinary reading taken at midnight and resent with later
  packets. Smart Metering reports (2026-11-02) usually 70% or more of midnight readings on the first
  day, with large variance (weather among the causes), and about 95% within 3 days as agreed with
  Aset; the share may change as meters are still being added.
- **Time:** timestamps are Italian local time (Europe/Rome, with daylight saving time), confirmed by
  Smart Metering on 2026-10-29. Days last 23 or 25 hours at the clock changes, and the 02:00–03:00 hour
  repeats in October.
- **Infrastructure:** Egeria runs on Marco's own infrastructure (a VPS), not at Aset or Smart Metering.
- **Privacy:** readings and labels never enter the repository or CI. Personal data (names, addresses,
  phones) is removed before any processing; thesis output shows pseudonymised meter ids only.
- **Thesis:** no continual learning; chronological 2/3 – 1/3 validation; baseline before advanced models.
- **Team:** one developer, with Claude writing much of the code; every change is reviewed in a PR.
- **Language:** code, commits and technical docs in English; everything technicians see in Italian or
  bilingual (it/en).

## 3. Context

```mermaid
flowchart LR
  SM[Smart Metering<br/>telemetry platform] -->|daily file, FTPS| EG[Egeria]
  ASET[Aset<br/>leak list, letters] -->|labels, one-off exports| EG
  EG -->|alarms, charts| TECH[Aset technicians]
  TECH -->|verification outcomes| EG
  EG -->|results, figures| THESIS[Thesis]
```

| Neighbour | Exchanges |
| --- | --- |
| Smart Metering | Historical extraction (Jan 2023 – Sep 2026, Parquet locally); later a daily FTPS file |
| Aset | Leak list (start, letter date, end), letters sent to customers; later verification outcomes |
| Technicians | See ranked alarms and meter charts; record what they found |

## 4. Solution strategy

- **Functional core, imperative shell.** The domain logic (consumption series, detectors, alarms) is a
  set of pure functions on Polars data frames. Reading and writing files, databases and the web live in
  thin adapters at the edge. The same core serves the thesis backtest and the daily product job.
- **Baseline first.** A rolling band per meter and signal, measured against the letters Aset sends
  today. Advanced models only where the baseline is measurably weak.
- **Point-in-time correctness.** Every computation takes an `as_of` date and sees only data known by
  then; a property test guards it. Results are reported as a band from best case (complete data the next
  day) to worst case (3-day data delay).
- **Codes, not sentences.** The core emits reason codes and parameters; the UI translates them.
- **Generic domain names.** "Measurement point", "series", "alarm", "verification", so that a possible
  network-leak module (districts instead of meters) fits without a rewrite. No plugin machinery until
  a second module exists.
- **One instance per client.** The same image for every client; only configuration and data adapters
  change.

## 5. Building blocks

```mermaid
flowchart TB
  subgraph egeria
    APP[app<br/>CLI, daily job, web API]
    EVAL[eval<br/>backtest, metrics]
    ADP[adapters<br/>Parquet, FTPS, database]
    CORE[core<br/>series, detectors, alarms]
  end
  APP --> EVAL
  APP --> ADP
  APP --> CORE
  EVAL --> CORE
  ADP --> CORE
  UI[web UI<br/>SvelteKit] -->|HTTP, OpenAPI| APP
```

| Block | Responsibility | Design doc |
| --- | --- | --- |
| `core` | Consumption series, detectors, alarms, severity, reason codes. Pure, typed, no I/O | `design/consumption.md`, `design/detector.md` |
| `adapters` | Load and validate external data into core types (data contracts at the boundary) | — |
| `eval` | Backtest replay, event matching, metrics | `design/evaluation.md` |
| `app` | Wiring and entry points: backtest runs, daily job, web API | later |
| web UI | Alarm list, meter charts, search; separate SvelteKit project | later |

Layer rule: a block imports only from blocks below it (`app` → `eval | adapters` → `core`), and `eval`
and `adapters` do not import each other. import-linter enforces it in CI.

## 6. Runtime

**Thesis backtest (now).** `app` loads the historical Parquet through `adapters`, replays each day with
`as_of` and a configured data delay, runs a detector from `core`, scores alarms against the labels with
`eval`, and logs parameters and metrics to a local MLflow.

**Daily job (product, later).** Every morning: fetch the FTPS file, archive it untouched, load it with
its arrival time, update the series, run the detector, store the alarms shown with their source and model
version, publish to the alarm page.

## 7. Deployment

- **Now:** Marco's PC. Data in the gitignored `data/` folder (`data/raw/` originals, `data/readings/`
  monthly Parquet); MLflow local in `data/mlflow/` (SQLite and artifacts: metrics come from Aset's
  data), never on the VPS.
- **Product (2027):** a VPS with Docker Compose (database, app serving the built UI, daily job on a
  timer), Caddy for HTTPS, images from GitHub Container Registry, nightly backups of the database and the
  raw files to separate storage.

## 8. Cross-cutting concepts

- **Typing.** pyright strict; data contracts on every data frame that crosses a boundary; Pydantic for
  configuration and API payloads; TypeScript types generated from the OpenAPI schema.
- **Testing.** Light TDD: test first for bugs and ambiguous data rules, otherwise tests in the same PR.
  Synthetic series with known answers for detector mechanics; property tests (no lookahead, meter
  independence, idempotent ingest, conservation of consumption); `real_data` tests run only locally.
- **Privacy.** See section 2. The letters file is stripped of personal columns by a script that never
  prints its content.
- **Internationalisation.** Reason codes in the core; Italian and English texts in the UI only.
- **Reproducibility.** Every backtest run records its configuration, data hash and git commit.

## 9. Decision log

| Date | Decision | Why | Alternatives rejected |
| --- | --- | --- | --- |
| 2026-10-12 | Statistical rolling band (μ ± kσ, 60 days) as the baseline; no continual learning | Supervisor: moderate data, risk of overfitting; measure simple first | Advanced models from the start |
| 2026-10-12 | Chronological 2/3 tune – 1/3 test split | Prevent seeing the future | Random split |
| 2026-10-19 | Historical data as monthly Parquet (zstd) queried with DuckDB | 181 MB CSV → 10.5 MB, queries from ~1.5 s to ≤ 0.03 s | Native DuckDB file, CSV |
| 2026-10-28 | Product from the start, but the model and its metrics first; product as a thin skeleton | The thesis deadline drives; the product has none | Research-only code; product in parallel |
| 2026-10-28 | One Python package with enforced layers (import-linter) | Real boundaries with little configuration; moving to a uv workspace later is cheap | uv workspace (still needs import-linter, more config); unconstrained modules |
| 2026-10-28 | Polars in the core, DuckDB for exploration | Typed, testable functions; the band with alarm-day exclusion is recursive per meter, not a plain SQL window | DuckDB SQL everywhere; pandas |
| 2026-10-28 | uv, src layout, ruff, pyright strict, pytest | Common modern toolchain; strong typing wanted | mypy, ty |
| 2026-10-28 | marimo notebooks in the repository | Plain `.py` files, readable diffs, reproducible execution | Jupyter; scripts only |
| 2026-10-28 | Thesis LaTeX in `thesis/` in the same repository | Generated figures and tables flow straight into the text | Separate repository; Overleaf |
| 2026-10-28 | MLflow for experiment tracking, local only | Run comparison UI, artifacts per run, model registry later; Marco is the only user | Run folders; MLflow on the VPS |
| 2026-10-28 | Issue → branch → PR → squash-merge; GitHub milestones | Every change reviewed and traceable | Direct commits to main |
| 2026-10-28 | Light TDD, synthetic and property tests, data contracts | Catch silent numeric errors without strict TDD's accumulation effect | Strict TDD; minimal tests |
| 2026-10-28 | Database choice postponed, leaning PostgreSQL; raw FTPS files archived untouched | Main purpose is keeping readings and technician labels for future training; DuckLake 1.0 judged too young | DuckLake; DuckDB + Parquet in production |
| 2026-10-28 | Log alarms shown with source (Smart Metering, Egeria) and model version; full scores are recomputed, not stored | Labels from technicians are biased by what they see; the baseline is deterministic | Storing every daily score |
| 2026-10-28 | Backtest results reported as a band from 1-day to 3-day data delay | The history has no arrival times | A single optimistic figure |
| 2026-10-28 | New meters active from day zero with a population profile, shrinking to their own band; flagged in the UI | Immediate coverage of new meters | No alarms for the first 60 days |
| 2026-10-28 | Web stack: FastAPI + SvelteKit (TypeScript, shadcn-svelte, TanStack Query, ECharts); filters in the URL | Fast, chart-centric, pleasant UI; Marco chose Svelte to learn it, as the UI has no deadline | FastAPI + HTMX; React; Vue |
| 2026-10-28 | One instance per client; only configuration and adapters differ | Data isolation, simple operation | Multi-tenant |
| 2026-10-28 | Pseudonymisation in thesis output only; personal columns dropped before any processing | Meter ids alone are needed to work; names, addresses, phones are not | Pseudonymise at ingestion |
| 2026-10-28 | English for code and technical docs; Italian or bilingual for anything technicians use | Standard for code; technicians work in Italian | Single language |
| 2026-10-28 | Documentation: this arc42 file plus per-module design docs | One overview plus detail where it matters, without one file per decision | ADRs |
| 2026-10-29 | dataframely for data-frame schemas | Polars-native, clean under pyright strict with typed frames, `filter` reports violations per rule; schemas convert to Pydantic and SQLAlchemy for the product | Pandera (needed `type: ignore` under strict) |
| 2026-10-29 | Loaders are faithful: they validate structure and count value anomalies, never correct them | Correction rules belong to the consumption series and must be visible in one place | Cleaning at load time |
| 2026-11-02 | Canonical readings: one row per reading as received (`meter_id`, `device_serial`, `reading_type`, `measured_at`, `value`); copies of the same midnight are merged in the consumption series into one value per day, with a conflict flag and the time it first became available | A midnight reading is an ordinary reading resent with later packets; the daily file is expected to carry only the measurement time, no slot (L2–L4) or send time | Slot and send-time columns (`midnight_slot`, `transmitted_at`), dropped as the daily file will not provide them |
| 2026-11-14 | Polars pipeline rules (project `CLAUDE.md`): lazy scans, streaming engine, one collect per phase, static plan analysis before one measured whole-data run | The whole-history index series took 7.5 minutes and 19 GB committed memory on a 15.3 GB machine; plans showed recomputed branches and fan-outs buffering whole scans | Exploring by rerunning on the whole data; the in-memory engine (measured: 65 s and 17.8 GB, against 35 s and 10.6 GB streaming) |
| 2026-11-14 | Polars runtime settings, set before Polars loads (`tests/conftest.py`; `app` entry points when they exist): `POLARS_MAX_CONCURRENT_SCANS=4`, `POLARS_ROW_GROUP_PREFETCH_SIZE=32`, `MIMALLOC_PURGE_DELAY=0`, `MIMALLOC_PURGE_DECOMMITS=1` | Measured on the extraction: the reader defaults (16 files, 512 row groups ahead) decoded most of it ahead of the pipeline (4.4 GB for one scan, 1.4 GB bounded, same time); mimalloc kept freed memory committed, so every stage started from the last peak | Defaults; a smaller thread pool. These are internal settings, not documented API: recheck them on every Polars upgrade |
| 2026-11-14 | Runs process meters in batches (contiguous meter ranges), as many as the machine needs: readings × 80 bytes (measured) against a share of the memory available at the start (psutil): half by default, more on a machine dedicated to these runs (`EGERIA_MEMORY_SHARE`) | Meters are independent (property-tested), so the output never depends on the batches: a weak machine does not page, a strong one runs in one pass; the daily job is one small batch | One pass over all meters; a fixed batch count (wrong on any other machine or data size); batches from data size alone; categorical ids in every contract (a contract change for a batch-only problem) |
| 2026-11-17 | The detector targets hidden leaks: a leak alarm needs continuous flow (minimum flow above zero; night flow where it is missing) and several days above the band; an alarm is an episode, raised once | Aset's domain rule (a leak never lets the minimum flow reach zero), confirmed on the labels: min flow above zero on 98% of the days of the median hidden leak; one-day episodes are not wanted ([`design/detector.md`](design/detector.md)) | A band on daily consumption alone; an alarm per day above the band |
| 2026-11-17 | The band runs as a walk over days, vectorised over all meters in NumPy (a second exception to the Polars rule against Python loops) | The band is recursive (episode days stay out of it) and the cold-start profile needs every meter's band on the previous day; 1,369 vectorised steps | A Python walk per meter (16 M iterations); a non-recursive robust band in pure Polars (kept for M3) |
| 2026-11-17 | The regulation's double rule is not a reference detector; the baseline is measured against the letters | It is the relief rule for billing after a repaired leak (ARERA 218/2016/R/idr, Annex A, art. 19), applied over the bill's period, not a way to find leaks | The double rule as the reference to beat |
| 2026-11-17 | Anomalous consumption without continuous flow is never an alarm: it goes to a separate background list, out of the alarm list, the alarm counts and the leak metrics | Too many alerts make Smart Metering's current list useless; these events still help explain complaints ([`design/detector.md`](design/detector.md)) | A second, lower-priority alarm kind in the same list |
| 2026-12-09 | Precision is measured by blind review of random samples of the unlabelled alarms per group (rules on reason, severity and duration, bands from the data), verdicts leak / not a leak / ambiguous (ambiguous reported as bounds); the label-only precision is the lower bound | Labels are reliable but incomplete and not a random sample of the real leaks: most alarms outside them are real leaks nobody wrote about | Precision from the labels alone; reviewing or excluding only the suspected false positives (selection bias); positive-unlabeled learning (random-labelling assumption false, nothing to train) |
| 2026-12-09 | Recall on the original labels, precision on labels extended with the verdicts of the reviews (source column) | Verdicts exist only for alarms the detector raised, so recall on extended labels is optimistic by construction | One extended label set for both |
| 2026-12-09 | Two half-day reviews with technicians: tune period to find systematic false alarms and improve the model, then test period on a fresh random sample of the frozen model; `k` reviewed at the current value and at most one higher | The model is already too sensitive to small leaks; the first session's samples shaped the model, so they cannot give the final estimate | One session; reviewing a lower `k`; reviewing the whole `k` sweep |
| 2026-12-09 | MLflow is a development dependency in its own group (e.g. `experiments`), imported only by the backtest module in `app`; an import-linter rule forbids production code from importing it; production writes only the model version with each alarm | Like marimo, it supports experiments and documentation, not execution; a stray import would break the production install | MLflow as a main dependency; a model registry before there is more than one real model |
| 2026-12-15 | Tune by an Optuna search over continuous parameter ranges, maximising the net value in € (water saved minus the cost of the checks), with precision transferred from the reviewed groups; the load is reported, not a filter | Recall alone prefers the lowest `k`; a load limit would choose for Aset before the alarms are priced; the parameters are continuous | A grid; recall with a hard load limit; F1 |
| 2026-12-15 | Smart Metering's fixed-threshold rule is the reference system of the thesis and of the report to Aset, scored on the same metrics; not labels, not in the review sample | It is what Aset uses today; its letters come from its log and most of its episodes are blips | Its log as labels; a pooled review with its episodes |
| 2026-12-16 | The first review session samples both periods (90 tune, 60 test alarms); the parameters are still searched on the tune period only, and the thesis states that the rule changes saw test-period alarms | The test period is the most recent and closest to today: its labels matter most for a good model; the parameters are what overfits most easily | Tune period only in the first session (cleaner test, fewer recent labels); a new extraction after 2026-09-30 as a clean holdout |
| 2026-12-16 | Egeria is valued as a replacement of today's process: a leak seen after its letter, or missed, costs water in the net value; the daily budget is one alarm per 1,000 meters with data | Calling from Egeria instead of the letters is the claim made to Aset; a flat budget would hardly bind on the smaller tune-period fleet | An extra list next to the letters (late and missed alarms cost nothing); a flat 20 alarms a day |
| 2026-12-14 | The band takes a meter's continuous flow as the lower of its reported min flow and its night flow when both exist, with no tolerance (to be built with a revision of [`design/detector.md`](design/detector.md)) | The meter's min flow contradicts its own night volume on 7.1% of days, mostly on large meters and at 7 l/h, and neither Aset nor the portal explains it; a leak flows at night too. On the whole history: 8,802 alarms become 8,702, labelled hidden leaks raised 524 become 527 of 581 ([`detector-ideas.md`](detector-ideas.md), idea 8). Aset wants a coarser check, so fewer alarms win | A 1 l/h tolerance, which leaves the 1 l/h days alone but removes 65 alarms instead of 100 for the same leaks |
| 2026-12-22 | Tune for billed revenue, within the duty to warn (the customer is told at least 3 days before the bill reaches twice the usual consumption) and a load of about 10 alarms a day, rarely over 20; replaces the net value of 2026-12-15 and the water count of 2026-12-16 ([`design/revenue.md`](design/revenue.md), [`design/evaluation.md`](design/evaluation.md)) | Aset's CTO asks for revenue, and saved water is water Aset does not bill; the regulation requires a prompt warning; the load was agreed with the technician | Water saved as a gain; revenue alone, whose best detector warns nobody; pricing the technician's time |
| 2026-12-22 | Daily consumption no longer raises alarms: night and min flow only | On the whole history 8,802 alarms become 7,447 for the same 521 labelled hidden leaks. Slow ramps are raised later or not at all ([`design/detector.md`](design/detector.md), *Results*) | Dropping the night signal too: it is the only one on meters without min flow; removing the consumption band altogether, still wanted as a possible confirmation |

## 10. Quality requirements

| Quality | Scenario |
| --- | --- |
| Correctness | Changing data after day D never changes alarms up to D (property test) |
| Reproducibility | Re-running a logged backtest configuration on the same data gives the same metrics |
| Explainability | Every alarm has a reason code and a chart with the band |
| Performance (product) | A meter chart and a filtered alarm list load in well under a second |
| Timeliness (product) | The day's alarms are ready by 07:30, before the technicians' shift starts |

## 11. Risks and technical debt

| Risk | Mitigation |
| --- | --- |
| The Aset leak list arrives late or with weak start dates | Start evaluation with the letters; ask how leak starts are reconstructed (possible circularity with threshold rules) |
| Historical data has no arrival times | Best case plus a delay inferred from transmission times, checked against the reported 70% / 95% delivery; record arrival times in production |
| Survivorship bias: only meters active on 2026-09-30 | Declare it as a limitation |
| Daily file format not specified by Smart Metering (L1–L4 copies or filled L1 unknown) | Canonical schema supports both; treat the first real daily file as the specification and write its adapter from it |
| 5,818 conflicting duplicate midnights in the extraction, caused by occasional errors in Smart Metering's handheld/concentrator software (confirmed 2026-11-03); a regenerated extraction is on its way | Resolve copies against current readings (`design/consumption.md`); rerun the data checks on the new files |
| Single data supplier with one IT person; format may change without notice | Data contracts fail loudly at ingestion |
| Near-zero consumers (second homes) make σ ≈ 0 | A floor on the band width at the resolution of each signal ([`design/detector.md`](design/detector.md)) |

## 12. Glossary

| Italian (Aset, technicians) | English (code) | Meaning |
| --- | --- | --- |
| matricola | `meter_id` | Meter identifier; text, some are alphanumeric |
| seriale | `device_serial` | Serial of the remote-reading transmitter |
| tipologia | `reading_type` | One of the four reading kinds below |
| lettura attuale (L0) | `current_reading` | Index at transmission time, ~1.5–2 a day |
| lettura storica L1 | `midnight_reading` | Index at midnight, one a day |
| lettura intervallo (Li) | `night_interval` | Litres consumed between 02:00 and 05:00 |
| portata minima (Lmin) | `min_flow` | Minimum flow (l/h) over a 24–48 h window |
| consumo | `consumption` | Difference between two indices |
| punto di misura | `measurement_point` | Generic monitored point: a meter now, possibly a district later |
| fascia | `band` | Normal range μ ± kσ |
| allarme | `alarm` | An episode of days above the band, raised once, with severity and reason |
| episodio | `episode` | Days from the start of a likely leak until the series is back within the band |
| flusso continuo | `continuous_flow` | Minimum flow above zero on a day: water never stopped, a necessary sign of a leak |
| gravità | `severity` | Estimated water lost per day above the band |
| motivo | `reason_code` | Structured cause of an alarm |
| verifica | `verification` | A technician's check of an alarm and its outcome |
| perdita occulta | `hidden_leak` | Leak in a buried or non-visible part of the customer's plant; label *Rottura tipica occulta* |
| rottura costante | `constant_leak` | Leak that steps to a flat flow (label *Rottura costante*) |
| consumo anomalo | `anomalous_consumption` | High use without continuous flow: not a leak (label *CONSUMO*) |
| nessuna rottura | `no_leak` | A letter after which no leak was found (label *NO ROTTURA*) |
| etichetta | `label` | What was found on a meter after a letter, or without one: kind, start, end, source |
| lettera | `letter` | Notice sent by Aset for anomalous consumption |
| profilo generico | `generic_profile` | Population profile used while a meter has little history |
| perdita di rete | `network_leak` | Leak in the distribution network (possible future module) |
