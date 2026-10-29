# Egeria

Hidden-leak detection on Aset's remotely read water meters: master's thesis and product. Read
`docs/architecture.md` first; module detail is in `docs/design/`.

## Commands

```sh
uv sync                      # install
uv run pytest                # tests (real_data tests excluded)
uv run pytest -m real_data   # tests on the private data, local only
uv run ruff check . && uv run ruff format --check .
uv run pyright               # strict
uv run lint-imports          # layer contract
```

All five checks run in CI on every PR and must pass.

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

- Data never enters the repository or CI. It lives in the gitignored `data/` folder: originals in
  `data/raw/`, monthly readings as Parquet in `data/readings/`.
- Never open, print or log the raw Aset letters spreadsheet: it holds names, addresses and phones. Read
  only its column names, and work on the pseudonymised `data/letters.parquet`.
- Thesis output (figures, tables, text) shows pseudonymised meter ids only.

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
