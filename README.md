# Bringing Down the House

A Python research project exploring how sportsbook prices differ, how they change
over time, and whether those differences reveal potential market inefficiencies.
The initial focus is NBA pregame moneylines, main spreads, and totals.

## Approach

Publicly displayed odds are captured with timestamped evidence, checked against
rendered page text, and preserved in immutable JSONL batches. A rebuildable SQLite
database supports local history, with CSV exports for inspection and analysis.
Use `historical_queries.py` to trace an NBA event across sources, inspect the
archived prices and coverage, find intervals without observations, and compare
spread or total lines between captures. The exports link back to source
evidence. Coverage is limited to archived observations. See the
[historical query commands](INSTRUCTIONS.md#query-an-archived-nba-event).
Use `historical_replay.py` to rerun the EV evaluator at archived capture times.
The local JSONL audit saves the settings and quote IDs, and flags repeated
signals so they do not inflate evaluation counts. See
[historical EV replay](INSTRUCTIONS.md#replay-historical-ev).
Current reports can also record forward paper signals in a separate local
ledger. Its offline export shows whether a reviewed Pinnacle observation was
available near the scheduled start and labels the entry price as hypothetical.
With `--recheck-entry`, a second DraftKings capture checks the displayed
price after recording. Use `signal_quality.py` to compare proportional and
additive margin removal, threshold counts and failed rechecks on tuning CSVs.
See the [paper ledger workflow](INSTRUCTIONS.md#record-forward-paper-signals).
Use `paper_evaluation.py` to join a saved export to local NBA scores and
measure estimated EV, closing-price differences, calibration, prediction loss,
and simulated returns on separate chronological samples. The report counts
missing evidence and estimates return uncertainty by resampling whole games.
See [offline paper evaluation](INSTRUCTIONS.md#evaluate-forward-paper-signals).

Markets are matched by event, period, outcome, and exact line. For eligible
pairs, the engine removes the reference bookmaker's margin proportionally and
uses the resulting estimated probabilities to calculate expected return at the
comparison price. Pinnacle is the initial reference and DraftKings the initial
comparison source. Cross-book arbitrage is a later extension.

## Software and current scope

The project uses **Python**, **Playwright with Chromium**, **Beautiful Soup**,
**JSONL**, **SQLite**, and Python's **unittest** framework. Collection runs locally
on demand using free scraped sources. Reports retain pricing provenance, source
failures, and reasons comparisons were rejected.

Bounded watch runs collect both sources locally and summarize source health.
Limited capture retries and optional Pinnacle bracketing are available. Bracketed
reports require agreeing reference observations on either side of the comparison
capture. Two agreeing observations cannot establish what happened between them.

Collection, storage, matching, and reporting support moneylines, main spreads,
and totals. Half-point spread/total calculations are tested with synthetic
compatible settlement fixtures. Integer-line EV remains disabled until push
probabilities are modeled.

**Software completion and live signal approval are separate milestones.**
The shipped rules do not approve Pinnacle–DraftKings live comparisons: moneyline
settlement rules differ, and spread/total applicability remains unreviewed.
These pairs produce rejection reports rather than EV signals. Enabling live
signals requires evidence-backed, market-specific rule review and quote binding.

The results command captures official NBA public box scores by game ID or replays
saved JSON. Local score revisions preserve source evidence and allow offline
grading of archived moneylines, spreads, and totals. The full-game research
policy includes overtime, records pushes and cancellations, and leaves
unresolved games pending. See the results workflow in the setup instructions.

This is a research system; it does not place bets. Source layouts and access can
change. Recorded prices do not guarantee current availability, and estimated
probabilities are not established true probabilities or proof of profitability.

See [INSTRUCTIONS.md](INSTRUCTIONS.md) for setup, operation, data formats, and
verification.

## NBA core v1

The forward evaluation baseline is `nba-core-v1`. It uses DraftKings offers
and a Pinnacle reference, full-game pregame markets, exact matching, and
proportional de-vigging (`proportional-v1`). The maximum quote age is 120 seconds,
the maximum capture skew is 60 seconds, and the estimated EV display threshold
is 2%. Use one capture per source with zero retries for the baseline. Optional
reference bracketing changes the capture protocol and is identified in the CSV.
Use the shipped source, team, and settlement configuration and no custom reviews
for default runs. Preserve the source revision, dependency lock, and CLI options
with each evaluation dataset. Keep runs with changed settings separate.

Coverage is limited to NBA full-game moneylines, main spreads, and main totals.
Only exact half-point spread and total lines can enter the EV calculation. Integer
lines can be archived and graded. Live markets, partial games, alternate lines,
props, and other books are outside this baseline. The CSV includes source
failures, validation issues, comparison rejection reasons, and a summary with
the requested market and baseline settings even when no comparison is possible.
The shipped settlement configuration suppresses live cross-book estimates.

On macOS or Linux, run these checks from the repository root. Setup normally
downloads Python packages and Playwright Chromium. The checks after setup use
local fixtures and mocks.

```sh
./setup.sh
.venv/bin/python -m pip check
.venv/bin/python moneyline_contract.py tests/fixtures/moneyline-v1.json
.venv/bin/python run.py report --help
.venv/bin/python -m unittest discover -q
```

With an existing local `archive/` of complete batches, check it and rebuild
into a separate SQLite file. The rebuild replaces the contents of the named
database. The exported CSV contains stored selections. See the operating guide
for current-capture audit reports and their exit statuses.

```sh
mkdir -p data/release-check
.venv/bin/python history.py --archive archive check-archive
.venv/bin/python history.py --archive archive rebuild --database data/release-check/odds.sqlite
.venv/bin/python history.py export --database data/release-check/odds.sqlite > data/release-check/odds.csv
```
