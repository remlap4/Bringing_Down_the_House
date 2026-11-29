# Bringing Down the House

A Python research project exploring how sportsbook prices differ, how they change
over time, and whether those differences reveal potential market inefficiencies.
The focus is NBA basketball, with pregame moneyline and main spread collection.

## Approach

The project follows a data-first workflow:

1. **Collect** publicly displayed odds and retain timestamped source evidence.
2. **Validate** prices against rendered page text, keeping event status, schedules,
   and missing information explicit.
3. **Preserve history** in immutable JSONL batches and a rebuildable SQLite database.
4. **Compare equivalent markets** across sportsbooks, accounting for matching events,
   betting lines, settlement rules, and quote freshness.
5. **Evaluate candidate edges** using historical and forward-collected observations.

The offline moneyline analysis estimates fair probabilities by removing the
reference bookmaker's margin proportionally. It uses those estimates to
calculate expected return per unit staked at the comparison price. Cross-book
arbitrage is a later extension.

## Software

**Python** powers collection, validation, and analysis. **Playwright with Chromium**
captures browser-rendered pages, and **Beautiful Soup** parses their HTML.
**JSONL** preserves portable observations, **SQLite** supports local historical
queries, and Python's **unittest** framework checks data handling and failure cases.

## Current scope

From the repository root, `python run.py collect --sport nba` uses the configured
Python environment to capture DraftKings NBA moneylines, verify prices against
rendered text, archive the observations, and import them into SQLite. The command
reports the outcome and any issues for the selected source. Add
`--source pinnacle` for full-game pregame NBA moneylines from Pinnacle. The
adapter was verified offline against two saved public captures.

Add `--market spread` to collect main full-game pregame NBA spreads from either
source. Each archived spread preserves the signed line and price for each team.
The matcher verifies exact lines by team. Spread settlement rules are unverified,
and spread EV is outside the current analysis scope. See
[spread collection and offline replay](INSTRUCTIONS.md#collect-nba-spreads).

Run `python run.py moneyline --sport nba --csv data/reports/moneyline.csv`
after [setup](INSTRUCTIONS.md) to collect both sources, archive and import each
successful capture, and write a local terminal summary and audit CSV. Use a fresh
CSV path for each run. The report includes source failures, rejected comparisons,
and any eligible outcome estimates from that invocation. See the
[moneyline report instructions](INSTRUCTIONS.md#collect-and-report-nba-moneylines).

Use `python matching.py OBSERVATION_ID_A OBSERVATION_ID_B` to inspect event
identity, team outcomes, and settlement compatibility in local history. The
matcher quarantines ambiguous listings and suppresses comparisons with unknown or
different settlement rules. Pinnacle and DraftKings have different interruption
and void rules, so their quotes cannot pass the settlement check.

The `evaluate_moneyline` Python API in `moneyline_ev.py` evaluates a chosen
candidate listing and reference source from local observations at a specified UTC
decision time. It returns probability and EV estimates for eligible pairs,
along with pricing evidence and reasons for rejected pairs. See the
[offline analysis instructions](INSTRUCTIONS.md#evaluate-moneyline-ev-offline) for
inputs, defaults, and replay limitations.

Use `history.py ingest` or `history.py rebuild` to query a shared archive locally
and `history.py export` to produce CSV. Devices exchange reviewed JSONL batches
and manifests through explicit Git synchronization.

This is a research system using free scraped sources. It does not place bets.
Website changes and access restrictions can interrupt collection, and historical
prices do not guarantee current availability or a profitable strategy.

See [INSTRUCTIONS.md](INSTRUCTIONS.md) for setup, commands, data outputs, and
validation details.
