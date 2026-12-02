# Bringing Down the House

A Python research project exploring how sportsbook prices differ, how they change
over time, and whether those differences reveal potential market inefficiencies.
The initial focus is NBA pregame moneylines, main spreads, and totals.

## Approach

Publicly displayed odds are captured with timestamped evidence, checked against
rendered page text, and preserved in immutable JSONL batches. A rebuildable SQLite
database supports local history, with CSV exports for inspection and analysis.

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
