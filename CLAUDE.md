# Egeria

Hidden-leak detection on Aset's remotely read water meters: master's thesis and product. Read
`docs/architecture.md` first; module detail is in `docs/design/`.

## Commands

```sh
uv sync                      # install
uv run pytest                # tests (real_data tests excluded)
uv run pytest -m real_data   # tests on the private data, local only
uv run ruff check . && uv run ruff format --check .
uv run --group experiments pyright   # strict (the backtest module needs MLflow)
uv run lint-imports          # layer contract
uv run --group notebooks marimo run notebooks/data_quality.py    # data quality report (edit: marimo edit)
uv run --group experiments python -m egeria.app.backtest   # one backtest run (--final: test period too)
uv run --group experiments mlflow ui --backend-store-uri sqlite:///data/mlflow/mlflow.db  # backtest runs
```

MLflow is opt-in (`experiments` group): `uv run --group experiments pytest` also runs its tests.
All five checks run in CI (with the `experiments` group) on every PR and must pass.

## Architecture rules

- Layers: `app` → `eval | adapters` → `core`. `core` has no I/O and imports no other egeria layer;
  `eval` and `adapters` do not import each other; wiring happens in `app`.
- The core works on Polars frames and returns reason codes and parameters, never human-readable text.
- Every computation over time takes an `as_of` date and must not read data after it.
- Use generic domain names (`measurement_point`, `series`, `alarm`, `verification`) and the glossary in
  `docs/architecture.md` for Italian terms. Do not build plugin machinery ahead of a second use.
- Every data frame crossing a boundary has a schema; keep pyright strict clean without `# type: ignore`
  unless a comment explains why.

## Data rules

- Data never enters the repository or CI. It lives in the gitignored `data/` folder:
  - `raw/`: Aset's originals, untouched;
  - `readings/`: monthly readings as Parquet;
  - `clean/`: Aset's spreadsheets without personal data (`letters`, `leak_reports`, `meters`);
  - `labels/`: the final labels (`labels_claude`, `labels_tecnici`) and `controlli.csv`, the one file
    with every row Marco checked or has to check;
  - `labels_work/`: labelling scripts, charts and intermediate files;
  - `exports/`: files sent to Aset.
- Never open, print or log the raw Aset letters spreadsheet: it holds names, addresses and phones. Read
  only its column names, and work on the pseudonymised `data/clean/letters.parquet`.
- The same holds for Aset's supply register (`data/raw/17-11-2026.xlsx`, customers' names, addresses
  and coordinates): read it by column name, never print rows, and print only counts of the columns the
  detector uses (meter, customer type, household size, contract start). Work on `data/clean/meters.parquet`,
  which keeps only those.
- Thesis output (figures, tables, text) shows pseudonymised meter ids only.

## Pipeline rules (Polars)

Apply these every time a pipeline is planned or changed. Analyse statically first (code, plans,
memory as rows × bytes per row), then confirm with one whole-data run that measures time and peak
memory; do not explore by rerunning on the whole data.

1. Use `scan_parquet` / `scan_csv` / `scan_ipc`, never `read_*`, to enable predicate, projection and
   slice pushdown.
2. Use the Lazy API. Build the full query as a LazyFrame; defer execution to the final `.collect()`
   or `.sink_parquet()`.
3. Never use `map_elements`, `apply` or Python UDFs. Use native expressions (`pl.col`,
   `pl.when/then`, `pl.struct`, `pl.cumulative_*`, etc.).
   *Exception:* the drop rule in `core/consumption.py` is a sequential walk per transducer in Python.
   It runs on one narrow numeric input (integer transducer ids, time, index, type), only the
   transducers with a drop go through the loop, and its outcome is attached by position.
   *Exception:* the band in `core/band.py` is a walk over days, vectorised over all meters in NumPy:
   the band is recursive (held-back days depend on the alarms). The loop is over days, never over
   meters or rows; preparing the rows and building the output frames stay in Polars.
4. For datasets that do not fit in RAM, rely on the streaming engine (default since Polars 2.0:
   `engine="auto"` resolves to streaming). Use `.sink_parquet()` to stream output to disk without full
   materialisation.
5. Call `.collect()` or `.sink_parquet()` exactly once at the end of the pipeline. Never collect
   mid-pipeline: it breaks the optimizer.
   *Exception, phase boundaries:* when a later join needs a small result derived from the same
   source (keys, a dictionary, the few rows to fix), collect that result first and run the rest as
   a new streaming pass that joins against it. In one query the streaming engine fans the source out
   through a multiplexer and buffers it for the branch that waits: on 2026-11-14 that held the whole
   decoded extraction (16.7 GB committed). Check each phase's physical graph
   (`show_graph(engine="streaming", plan_stage="physical")`) for a multiplexer feeding a blocked
   consumer.
6. Filter and project (select only needed columns) as early as possible, before any `group_by` /
   `join` / `sort`.
7. Specify dtypes explicitly at scan time via the `schema` parameter.
8. Use Parquet as the interchange format.
9. Validate pipeline inputs and outputs with dataframely Schema classes. Call
   `Schema.validate(df, cast=True)` at trust boundaries.
10. Before finalizing any query, run `.explain(optimized=True)` to confirm pushdowns and
    `.show_graph()` to see the plan as a DAG, then verify the actual bottleneck with one timed
    whole-data run that records peak memory.

If unsure whether a pattern is optimal or supported, check the reference docs: Polars at
<https://docs.pola.rs>, dataframely at <https://dataframely.readthedocs.io>.

## Tests

- Light TDD: write the test first for bug fixes and for ambiguous data rules; otherwise tests come in the
  same PR as the code. No PR without tests for new logic.
- Detector mechanics: synthetic series with known answers (step, ramp, spike, near-zero consumer).
- Properties (Hypothesis): no lookahead, meter independence, idempotent ingest, conservation.
- Mark tests that need the private data with `@pytest.mark.real_data`.

## Process

- Work from a GitHub issue; short branch; PR referencing the issue; squash-merge after green CI and
  Marco's review.
- Write the module's design doc in `docs/design/` (from `_template.md`) before building a main module.
- Record system-level decisions in the decision log of `docs/architecture.md`; no ADR files.
- Code, commits and technical docs in English; anything technicians see in Italian or bilingual.
