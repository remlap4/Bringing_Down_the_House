# Setup and operating instructions

For the project scope and approach, see [README.md](README.md). This guide covers
installation, collection, output interpretation, validation, and historical storage.

## Setup and run (macOS / Linux)

From a terminal in this repository:

```sh
./setup.sh
.venv/bin/python run.py collect --sport nba
```

Setup creates `.venv`, installs the pinned dependencies, and downloads Playwright's
Chromium into `.browsers`. It uses Python 3.10+ from `python3`, or, if unavailable,
uses an installed `uv` to obtain Python 3.12 in the project-local `.python` folder.
To select another installed interpreter, use `PYTHON=/path/to/python3 ./setup.sh`.
If neither compatible Python nor uv is installed, setup explains what is missing.
An existing Windows `.venv` cannot be reused on Unix; move it aside before setup.
Do not copy virtual environments between devices.

Use the command above for collection through SQLite import. For a standalone
DraftKings snapshot and source-specific outputs, use `./run.sh`. The standalone
launcher opens Chromium and saves a timestamped snapshot under `data/`. No shell
activation is needed. Both scripts resolve paths from their own location, so they
also work when launched by absolute path from another directory. Relative
`--output` paths are relative to the repository. Internet access is needed for
setup downloads and live collection; headed collection requires a desktop session.
Linux may additionally need system browser libraries: use
`.venv/bin/python -m playwright install-deps chromium` on a supported distribution
(this can require administrator access).

Extra capture options are forwarded to the Python collector:

```sh
./run.sh --help
./run.sh --output data/manual
./run.sh --channel chrome    # use an already installed Google Chrome
./run.sh --channel msedge    # use an already installed Microsoft Edge
```

The default uses bundled Chromium, so Edge is not required. Direct equivalent:

```sh
PLAYWRIGHT_BROWSERS_PATH="$PWD/.browsers" .venv/bin/python scraper.py capture --method browser --headed --via-home
```

Local runtime folders (`.venv`, `.browsers`, `.python`, `.cache`) and captured data
are ignored by Git. The existing PowerShell scripts remain available on Windows:
`./setup.ps1`, then `./run.ps1` (requires installed Edge). The Python collector and
pinned dependencies are shared across platforms.

## Collect into history

Run from the repository root. Use `./.venv/Scripts/python.exe run.py collect --sport
nba --channel msedge` on Windows after PowerShell setup. The command opens a visible
browser by default and goes directly to the DraftKings NBA page. Use `--via-home`
to follow the NBA link from the homepage. Use `--headless` to run without a visible
window or `--channel chrome` or `--channel msedge` to use an installed browser.
Direct navigation has been exercised with mocked browser responses.

Select Pinnacle with the same Python environment and command:

```sh
.venv/bin/python run.py collect --sport nba --source pinnacle
.venv/bin/python run.py collect --sport nba --source pinnacle --snapshot data/source_probes/CAPTURE_DIRECTORY
```

The second command replays a saved capture without opening a browser. Use a
directory under the repository root containing `metadata.json`, `page.html`,
and `visible.txt`. Replay retains the original observation time.

The adapter accepts the supported English decimal NBA board layout with Today
or Tomorrow date groups. It compares both prices in display order against
rendered text and checks the displayed clock against the capture timezone
before resolving future starts. If any row in a supported pregame table is
incomplete, unavailable, ambiguous, or mismatched, the source fails validation
and publishes no batch. Two saved captures passed offline validation. Current
page layout and availability can change. The page exposes event IDs, while
selection IDs and bookmaker update times remain unknown. Records identify the
published rule profile and its overtime treatment, with applicability to
individual quotes still unverified.

Choose a stable, non-sensitive `--device` label for each machine sharing an archive.
It defaults to `local`. Raw evidence goes under `data/raw/`. Use `--archive` and
`--database` to override `archive/` and `data/local/odds.sqlite`.

The collector checks the HTML hash, independently verifies the parsed moneylines
against rendered text, and validates the normalized observations before publishing
the batch. The JSON report on stdout includes each source's status, snapshot path,
published manifest when available, observation counts, and parser issues. The
archived observation count includes all accepted statuses. The verified pregame
count covers future events with a resolved start time and two available prices.
Settlement rules remain unverified.

Exit code 0 means every selected source was archived and imported. Review any
parser issues for excluded markets. Exit code 1 means a source failed, with the
stage and reason in its report. Other sources can still finish. A capture that
fails validation leaves its evidence available for inspection. An interruption
before manifest publication can leave an orphan batch, which ingestion ignores.
If SQLite import fails after the completion manifest is written, the verified
archive remains available for retry with `history.py ingest` and the same paths.
Collection imports each newly published batch individually. Use the offline
ingest command below to import the rest of an archive.

## Collect NBA spreads

After setup, run either source from the repository root in the project Python
environment. The default market for `collect` is moneyline.

```sh
.venv/bin/python run.py collect --sport nba --source pinnacle --market spread
.venv/bin/python run.py collect --sport nba --source draftkings --market spread
```

For offline replay, add `--snapshot data/PATH_TO_CAPTURE` and select the source
that produced the directory. The collector checks HTML against saved rendered
text and requires two available opposing lines for an event with a resolved
future start. It reads the main full-game board, with alternate lines and partial
periods outside scope. Missing prices can reduce coverage, and conflicting or
unsupported board evidence can fail the source before publication.

Each accepted spread is archived in JSONL and imported to SQLite. The signed
strings in `market.line` follow the participant indices, and `history.py export`
includes the corresponding `spread_line` for each selection. Use `matching.py`
with two observation IDs to inspect exact signed lines by canonical team.
This allows differing team display order and detects either a changed handicap or
a sign assigned to the wrong team. Half-point spread EV uses the gated analysis
path below; live spread settlement review remains outstanding.

## Totals and market reports

Main full-game totals use the same collection and offline replay path:

```sh
.venv/bin/python run.py collect --sport nba --source pinnacle --market total
.venv/bin/python run.py collect --sport nba --source draftkings --market total --snapshot data/PATH_TO_CAPTURE
.venv/bin/python run.py report --sport nba --market spread --csv data/reports/spread.csv
.venv/bin/python run.py report --sport nba --market total --csv data/reports/total.csv
```

`report` captures both sources and writes one selected market's audit CSV. It also
accepts `--market moneyline`; the existing `moneyline` command is retained.
Use a new CSV path for each report. These commands make live requests unless
`collect --snapshot` is supplied. Verification tests use mocks and saved evidence.

Totals preserve one positive decimal-string `market.line`. Each selection has an
explicit `outcome` of `over` or `under` and a null `participant_index`: neither
outcome belongs to an individual team. Both displayed thresholds must agree.
HTML outcomes, lines, and prices must match the independently parsed rendered
board before archiving. Integer totals are retained in history. CSV history
exports add `total_line` and `outcome`, leaving participant fields blank for totals.

For offline analysis, use `moneyline_ev.evaluate_market` with the same arguments
as `evaluate_moneyline` plus `market="spread"` or `market="total"`. The evaluator
selects only that market, aligns canonical teams or over/under outcomes, requires
exact matching lines, and preserves freshness and settlement checks. It only
calculates derivative EV on half-point lines. Integer and other fractional lines
return `unsupported_non_half_point_line`; the two-outcome formula does not model
push probability. Total estimates have a null `team_id` and an explicit `outcome`.
Reports include these identifiers and quote provenance.

Software implementation can be verified without approving live comparisons.
The successful EV tests use isolated synthetic compatible profiles; they do not
modify the shipped registry or provide a runtime override. Its profiles explicitly
cover moneylines only, and that source pairing remains settlement-incompatible.
Unreviewed live spreads/totals return `unsupported_market_rule_review` and no
estimates. Live approval remains a separate evidence task covering market-specific
rules, applicable jurisdiction, quote bindings, and compatible settlement behavior.
There is no conditional research mode or assumption that every game completes normally.

Offline replay of six saved source captures verified 72 totals / 144 selections,
with identical CSV exports after direct ingestion and archive rebuild. This
checks parsing and storage against the saved layouts, not present-day site access.

## Collect and report NBA moneylines

After setup, run from the repository root with the project Python environment.

```sh
.venv/bin/python run.py moneyline --sport nba --csv data/reports/moneyline.csv
```

The command captures Pinnacle followed by DraftKings and archives and imports
each successful source independently. Use `--archive` and `--database` to override
the default archive and SQLite paths. Use `--headless` for bundled Chromium
without a visible window, or `--channel chrome` or `--channel msedge` for an
installed browser. Supply a fresh CSV path for each run. The report is published
atomically, and a report write failure leaves successfully imported history
available.

The terminal summarizes source health, rejection counts, eligible comparisons,
and outcomes meeting the EV threshold. The CSV includes a row for each source,
one row per rejected candidate listing or per eligible outcome, and a summary
row. Source rows identify the saved capture and batch manifest and include any
collection failure phase and message. Comparison rows record the scheduled start,
market, outcome, available estimates and capture skew. The JSON in
`candidate_quotes` and `reference_quote` carries the original odds, source URLs,
observation and run IDs, hashes, timestamps, verification details and evidence
paths for drill-down. Probabilities and EV are decimal fractions.

Only batches successfully imported by this invocation enter the comparison.
The decision time is taken after collection. The evaluator applies its default
120-second maximum quote age, 60-second maximum capture skew and 2% EV display
threshold. Use `--reviews` with the evidence-backed JSON described in the
matching section to supply reviewed mappings and quote bindings. The published
Pinnacle and DraftKings settlement profiles differ, so the pair is ineligible
under the shipped rules, including with verified quote bindings. A source can
also be inaccessible or lack usable coverage.

Exit status 0 means both sources completed and the report was written. The
summary distinguishes zero eligible comparisons from eligible comparisons
with zero qualifying outcomes. A source failure returns status 1 with an
audit CSV that records the failure and any successful collection. Report
validation or write errors also return status 1 and print a diagnostic.

## Bounded collection and recovery

From the repository root after setup:

```bash
.venv/bin/python run.py watch --sport nba --market moneyline --runs 3 --interval-seconds 60 --retries 1
.venv/bin/python run.py report --sport nba --market moneyline --bracket-reference --csv data/reports/bracket.csv
```

Watch collects Pinnacle and DraftKings in each round and archives and imports
each verified capture. Choose 1–100 rounds and a 30–3600 second pause between
rounds (default 60 seconds). Capture and retry time is additional to the pause.
There is no sleep after the final round. Watch emits one JSON line per round
and a final JSON line tallying each source's health. It returns 1 if any round
has a source failure after retries. Later rounds continue after earlier failures.
Ctrl+C ends collection with exit status 130. Watch generates collection history
and health output. Use `report` or `moneyline` to produce a comparison CSV.

The `collect`, `watch`, `report`, and `moneyline` commands accept zero to two
retries per capture (default zero), with waits of 5 and 10 seconds. Retries
cover timeouts, connection failures, and HTTP 408, 500, 502, 503, and 504.
Layout or price verification failures, rate limits, access denials, offline
replay, and archive or import failures do not trigger capture retries. Each
attempt has its own evidence path. Health is `healthy` on successful collection,
`recovered` on success after a retry, `degraded` if an imported batch has issues
or no verified pregame observations, and `failed` on capture, validation,
publication, or import failure. Check the attempt details and any validation
issues before relying on coverage.

With `--bracket-reference`, reports capture Pinnacle, DraftKings, then
Pinnacle again. A comparison requires matching reference listing, market,
outcome order, availability, and prices at the two endpoints. The candidate
capture time must fall strictly between the reference times. Each reference
must pass the age limit and be within the skew limit of the candidate. CSV
rows identify each capture's role and include selected opening and closing
quote provenance where available. Missing, stale, or changed references
suppress the comparison. The closing quote supplies the reference for the
usual eligibility checks. Capture times are observation times. Matching
endpoints cannot establish source update times or rule out intervening movement.

Concurrent runs use separate raw evidence directories, immutable archive files,
and SQLite transactions. Use a distinct CSV path per report. Publication
rejects a path another writer has already claimed. If SQLite stays busy and
import fails, the manifest remains available for `history.py ingest` with the
same archive and database paths. If collection stops before the completion
manifest appears, the importer skips the orphan batch. Replay complete saved
evidence with `collect --snapshot` using the original source, market, archive,
and device label to finish publication. Incomplete raw evidence requires a fresh
capture. Finish active writers before checking the archive for handoff. Keep
unresolved orphan files out of a handoff and retain the associated raw evidence
for diagnosis.

## Capture NBA box scores and grade archived quotes

After setup, use the official NBA game ID (ten digits including leading zeros).
The collector reads the NBA's free public box-score JSON at
`https://cdn.nba.com/static/json/liveData/boxscore/boxscore_<GAME_ID>.json`.
Each invocation requests one game. Find the ID on the NBA game page. The
collector does not discover the slate or poll for changes.

```sh
.venv/bin/python results.py capture GAME_ID
.venv/bin/python results.py grade GAME_ID OBSERVATION_ID
```

Replace `OBSERVATION_ID` with the ID of a current quote in the history export.
The grade command reads the local history database offline. Use `--database`
on the grade command to select another database. For offline capture, supply the
saved response and its original UTC capture time. This example uses a synthetic
box score and a separate store.

```sh
.venv/bin/python results.py --store data/example-results capture 0022600001 \
  --input tests/fixtures/nba-boxscore.json --observed-at 2026-11-18T04:00:00Z
```

The default store is `data/local/results/`. Use the same `--store` before
either subcommand when overriding it. Raw JSON is saved by SHA-256. Game
revisions record the source URL and game ID, UTC observation time, source status,
parser version, scores, raw response digest, and the prior revision's digest.
Capture again with a newer observation time to preserve any correction.
Grading defaults to the latest revision, including withdrawals of a previous
final. Pass `grade ... --revision N` to reproduce a grade for a specific
capture. Keep generated results under the ignored `data/` directory.

Results match quotes by NBA team pair and exact UTC scheduled start, including
explicit home/away roles when available. When a start changes, supply
`grade ... --reviews data/matching-reviews.json` with the reviewed event
mapping described above. Include the NBA game ID with source `nba` as well
as the sportsbook event ID. Missing or conflicting identity leaves both
selections pending.

The versioned research policy grades verified, available pregame full-game
quotes using the final score including overtime. Quotes with an unknown period
(including legacy DraftKings moneyline observations) or an explicit
regulation-only flag remain pending. The higher score wins a moneyline,
spreads apply the selected team's signed handicap to its score, and totals
compare the combined score with the line. Equality on a spread or total is a
push. An explicit NBA cancellation voids the matched market under this policy.
A postponement, suspension, missing score, or unrecognized final status stays
pending. The policy uses the eventual final for a reviewed reschedule and does
not model bookmaker-specific time windows, refunds, or interrupted-game rules.

Grading integer lines records observed pushes. It does not estimate their
probability. Two-way de-vigging supplies probabilities conditional on no push
for pushable lines and cannot identify unconditional win or loss probabilities
on its own. Unconditional expected return per unit is
`P(win) × (decimal odds − 1) − P(loss)`. Integer-line EV remains disabled
until a push probability treatment is implemented and verified. Score capture
and grading leave live comparison eligibility unchanged. The box-score parser
is checked with synthetic fixtures and mocked HTTP. Live feed availability and
status coverage can vary.

## Standalone snapshot results

- `quotes.jsonl`: validated two-selection moneyline cards, including live and unknown-status events. Team names exclude scoreboard text; scores are in `scores_in_display_order`.
- `pregame_quotes.jsonl`: only future, pregame events with a resolved UTC start and two available prices, emitted after all parsed quotes pass rendered-text verification. An empty file means no eligible events; an absent file means verification was unavailable or failed.
- `report.json`: parsing issues, counts by status, missing start times, verification status, and verified pregame count. Counts describe emitted records; malformed or incomplete markets are excluded and reported as issues.
- `verification.json`: price checks against separately represented browser-visible text.
- `page.html`, `visible.txt`, `page.png`: source evidence. HTML and visible text are read together; the screenshot is taken afterward and may show subsequent changes.
- `metadata.json`: capture timestamp, browser timezone, source details, and HTML hash.

`event_status` is `pregame`, `live`, `final`, or `unknown`, based on event-bound page evidence. Scoreboard numbers alone do not establish live status. `status_evidence` and `scheduled_start_text` preserve the observed labels.

UTC conversion uses the recorded browser timezone and capture date. Supported labels are Today, Tomorrow, and weekday/month/day labels within the next 183 days. Ambiguous daylight-saving times, invalid labels, and captures without a recorded timezone retain a null UTC start. Older snapshots therefore remain useful for verifying prices and status, but do not enter the verified pregame dataset. UTC times reflect the displayed schedule, not an independently confirmed league schedule.

Exit code 0 means parsing and verification completed without issues; 2 means review `report.json` (valid pregame output may still exist when a different market was excluded); 1 means capture or parsing failed. Partial live markets can legitimately produce warnings. Unknown layouts and failed verification never populate pregame output. Failed reparsing removes stale derived quote and verification files.

## Offline validation

```sh
.venv/bin/python scraper.py parse data/YOUR_SNAPSHOT
.venv/bin/python verify_snapshot.py data/YOUR_SNAPSHOT
.venv/bin/python -m unittest -v
```

Rendered-text verification expects the observed six-price Spread/Total/Moneyline board. A changed layout or unavailable prices can cause verification to fail and withhold the pregame file. Collection remains on demand; access restrictions can interrupt it. Visible Chromium on macOS was verified on 2026-11-17: 5 pregame events / 10 prices matched rendered text, with no reported issues. The 18 existing unit tests also passed. Visible Edge on Windows was the original tested path. Linux scripts are provided but have not been exercised on a Linux host. Source access and layouts can change; inspect each capture report.

Capture time is not the sportsbook's last update time. Records are historical snapshots, not a guarantee that prices remain available. Game settlement rules are still unverified; these outputs are not yet suitable for cross-book arbitrage calculations.


## Source feasibility and observation contract

The existing `./run.sh` remains the working DraftKings collector. Source probing
saves public-page evidence for review; it does **not** parse or validate new books:

```sh
.venv/bin/python source_probe.py pinnacle
.venv/bin/python source_probe.py pinnacle_rules draftkings_rules
.venv/bin/python source_probe.py fanduel betway
```

Probes use headed Chromium by default (`--headless` is optional), bounded timeouts,
and unique folders under `data/source_probes/` containing HTML, rendered text,
screenshot, and metadata. HTTP 200 means `captured_unreviewed`, not verified odds;
failed navigation or HTTP errors retain available evidence and return exit 1.
Probe output stays out of Git. Source IDs/URLs are in `config/sources.json`.

The 2026-11-17 local review selected Pinnacle for the reference adapter and retained
DraftKings as the initial comparison book. Pinnacle rendered five NBA matchups in
two separate captures. FanDuel is the preferred additional comparison candidate;
Betway displayed prices but also a location prompt and differing start times.
See `config/source_review.json` for exact provenance and unresolved limitations.

`config/settlement_rules.json` records separate reviewed rule-page profiles. Both
books include overtime for standard full-game NBA moneylines, but interruption
and void conditions differ. These profiles do not automatically assign rules to
existing quotes or approve cross-book comparisons.

Historical storage uses the v1 observation contract described in
`config/moneyline-v1.md` and enforced by `moneyline_contract.py`:

```sh
.venv/bin/python moneyline_contract.py tests/fixtures/moneyline-v1.json
.venv/bin/python -m unittest -v
```

The JSON fixture is synthetic. The small Pinnacle HTML fixture is a reduced
observed row for future parser work, not a live offer. Contract validation checks
structure, timestamps, outcome identity, and price consistency; it does not
certify EV eligibility. The collector continues to emit its source-specific JSONL.

## Offline history storage

Use the project Python environment from setup and run these commands from the
repository root. Substitute the folder of an existing DraftKings capture.
All history commands work offline.

```sh
.venv/bin/python history.py archive-snapshot data/YOUR_SNAPSHOT --device local
.venv/bin/python history.py ingest
.venv/bin/python history.py rebuild --database data/local/rebuilt.sqlite
.venv/bin/python history.py export > data/local/odds.csv
```

Archiving requires `metadata.json` with a matching HTML SHA-256 and UTC capture
times, `page.html`, and `visible.txt`. The converter reparses the saved HTML and
checks the price pairs against the saved rendered text. It leaves the original
snapshot files intact. Captures missing required evidence or failing verification
are rejected. Use a stable, non-sensitive device label. For snapshots outside
the repository, supply a portable repository-relative evidence reference with
`--evidence-path`. Review archive metadata before sharing it.

The converter writes one immutable JSONL batch under
`archive/odds/YYYY/MM/DD/draftkings/` and publishes its completion manifest under
`archive/runs/YYYY/MM/DD/` after the batch is ready. The archive filesystem must
support hard links for atomic publication. Repeating conversion with the same
metadata gives the same files. A later capture is retained even if its prices
are unchanged. A parser revision can point to the previous manifest for the
same capture with `--supersedes`, preserving both versions.

Ingestion checks manifests, SHA-256 hashes, row counts, IDs, and observation
schema before committing the imports and their ledger to SQLite. It ignores
batches without completion manifests and errors on corrupt or missing files
referenced by a manifest. Repeating ingestion skips already imported batches.
`rebuild` recreates the history rows in one transaction using only the contents
of an existing archive directory. With the default database path, this replaces
local history, including removing rows whose batches are absent from the
archive. If import fails, existing history is preserved. For recovery from a
damaged SQLite file or to compare databases, choose a new `--database` path.
Compare the printed counts and logical SHA-256 values for the imports and
observations tables across devices. An existing empty archive rebuilds to zero
rows. Use the global `--archive PATH` option before the subcommand to select an
alternate archive.

`export` writes UTF-8 CSV to standard output. It reads the selected SQLite database and emits one row per
selection, including unavailable sides and superseded or unreviewed records.
Treat source text and odds as text when importing into a spreadsheet. Save
exports, databases, and raw evidence under the Git-ignored `data/` directory.
Rechecking the original prices requires the original evidence.

### Query an archived NBA event

After ingesting or rebuilding the local database, use `history.py export` to
find an observation ID for the game. Use an active observation as the anchor.
The anchor can come from another market or fall outside the requested time
window. Each query writes a UTF-8 CSV to standard output.

```sh
.venv/bin/python historical_queries.py prices OBSERVATION_ID --market moneyline > data/local/prices.csv
.venv/bin/python historical_queries.py coverage OBSERVATION_ID --market spread > data/local/coverage.csv
.venv/bin/python historical_queries.py gaps OBSERVATION_ID --market spread --start 2026-11-17T20:00:00Z --end 2026-11-17T21:00:00Z --source draftkings --source pinnacle > data/local/gaps.csv
.venv/bin/python historical_queries.py movement OBSERVATION_ID --market total > data/local/movement.csv
```

Set `--database PATH` for a different SQLite file. By default the queries
consider all sources with active records in the database. Repeat `--source`
to choose sources explicitly, including sources with no archived rows. Use
`--start` and `--end` to filter by inclusive UTC observation timestamps.
The queries use the NBA matcher described below. An ambiguous anchor exits with
an error. Use `--reviews PATH` to apply reviewed event mappings where available.
These are retrospective queries based on the current, non-superseded records.

- **Prices** exports each archived selection with its original odds, line,
  status, and evidence references. A later capture with the same price gets
  its own rows.
- **Coverage** lists the imported batches with active observations for the
  requested market. `event_observed=1` means the batch has an observation
  matched to the selected event. A zero means the archive has no match for
  that event in that batch. Its evidence columns refer to a representative
  observation from the batch. Failed captures and captures without archived
  observations are outside this report. A zero can reflect verification
  exclusions or unresolved identity as well as a listing absent from the page.
- **Gaps** requires both UTC bounds. It reports elapsed intervals without an
  archived sighting in their interior, including the time from either window
  edge to the nearest sighting. A source with no sightings gets one row for
  the full window. Boundary observation IDs can be joined to the prices CSV.
  A blank ID denotes a window boundary without a sighting. These intervals
  describe the limits of the archive. They cannot establish when a price
  changed, whether a quote stayed available, or why a capture is missing.
- **Movement** reports changed spread lines by canonical team and changed
  total lines once per pair of observations. It compares consecutive sightings
  within each source and window. It skips transitions touching a tied capture
  time or a change in bookmaker, scheduled start, region, period, or recorded
  settlement terms. Each row cites both captures. The elapsed time between
  sightings may contain other moves.

Manifest paths are relative to the archive root. Evidence paths and HTML
hashes are recorded references. To inspect the original page, use the saved
evidence from the collecting device.

### Replay historical EV

After setup and local archive ingestion or rebuild, run from the repository root:

```sh
.venv/bin/python historical_replay.py --market moneyline \
  --start 2026-11-17T20:00:00Z --end 2026-11-17T21:00:00Z \
  --output data/local/moneyline-replay.jsonl
```

Use `--market spread` or `--market total` for the other core markets.
`--database` defaults to `data/local/odds.sqlite`. The output path must be new.
Both UTC bounds are optional and inclusive. At each archived DraftKings or
Pinnacle observation time for the selected market, replay reveals simultaneous
captures together and evaluates DraftKings listings seen within the last
120 seconds. Earlier quotes can supply context at the start of a window. The
evaluator applies the regular event, exact-line, settlement, age, and skew
checks at the simulated time. This replay uses the unbracketed protocol.

The first JSONL row records the configuration, including the method, thresholds,
team aliases, settlement registry, and any event or quote-rule reviews supplied
with `--reviews PATH`. The shipped settlement registry suppresses live
cross-book estimates. Decision rows retain rejection reasons or estimates,
qualifying signals, and the candidate and selected reference observation IDs
with selection details where available. Keep exports under `data/`, especially
when they contain local review evidence.

For evaluation, count the earliest qualifying signal per canonical event,
market type, and outcome inside the requested window. Its `evaluation_status`
is `first`. Later qualifying signals for the same key remain in the audit as
`duplicate`, including after a spread or total line change. Do not sum counts
across overlapping windows. The rule addresses repeated signals and leaves
dependence between different outcomes and markets intact.

Replay uses original captured parses. Replacement parse publication times are
unavailable, so replacements are excluded. The saved reviews and configuration
are fixed retrospective inputs and may include knowledge unavailable at capture
time. Replay reads odds only and produces no grades. The archive cannot verify
price availability between observations or reconstruct listings missing from
an archived capture. Use a bounded window for larger databases. The replay
loads the selected market's observations and assembles the audit in memory.

### Record forward paper signals

After setup, opt in during a current NBA market report. Keep the same local
ledger across runs and markets. The command uses the unbracketed zero-retry
capture protocol. The shipped settlement rules still suppress live signals.

```sh
.venv/bin/python run.py report --sport nba --market moneyline --csv data/paper-report.csv \
  --paper-ledger data/local/paper.sqlite --recheck-entry
```

Use a new CSV path for each report. The SQLite ledger keeps the first
qualifying signal per canonical event, market type, and outcome under
`nba-core-paper-v1`. A later change in a spread or total line cannot create
a second signal for that outcome. Keep event mappings consistent across
runs and use one ledger per evaluation dataset. The ledger saves the exact
line, decision and recording times, quote provenance, and evaluation settings.
Reports use current captures and check that both quotes are still fresh
and the scheduled start is still in the future when recording. Historical
replay does not write to this ledger. Preserve the ledger separately from the
rebuildable odds database.

The hypothetical entry price is the qualifying displayed DraftKings price.
The entry rule requires a fresh check of the same available selection and
exact line at the same or better odds before scheduled start. A worse price,
changed line, or unavailable selection fails that rule. With
`--recheck-entry`, each report that inserts new ledger rows makes one more
DraftKings capture for those rows. It must begin after recording and finish
within 120 seconds of recording and before tipoff. The same event, participants,
market, line and selection must remain verified and available. The CSV
`entry_recheck` column and ledger distinguish a pass, worse price, unavailable
selection, changed identity, missing or ambiguous listing, invalid timing,
unverified price or failed capture. A capture failure returns a nonzero status.
The ledger retains the original price and follow-up evidence separately.
A skipped or interrupted check leaves `not_performed` in the ledger. Repeated
signals never replace the first entry. Even a pass is a displayed observation.
All simulated returns still use the initial hypothetical price and assume
no confirmed fills. The ledger commits independently of CSV publication.

#### Audit signal quality before evaluation

Before starting a dataset, record its UTC split, sources, markets, sampling
schedule, review evidence and protocol. Keep all reports, including failed
runs, in a dedicated directory. For the prospective NBA core study the split
is **2027-02-01T00:00:00Z**. Use the same split for paper evaluation.
Use only reviewed compatible pairs and the unbracketed zero-retry protocol
with entry rechecks. Retain the proportional 2% baseline during collection.
Do not inspect holdout outcomes before freezing settings. If evidence is
insufficient, leave validation pending and predeclare a new study before
collecting more tuning data. Never move the split in response to results.

```sh
.venv/bin/python signal_quality.py --holdout-start 2027-02-01T00:00:00Z data/tuning/*.csv
```

Supply distinct report CSVs for one market. The audit reads no game results.
Only eligible pairs with report time and scheduled start before the split
contribute estimates. Games with a known crossing schedule are excluded.
Proportional removal divides each implied probability by their sum.
Additive removal subtracts half the excess over one from each probability.
Counts use positive EV, at least 2% and at least 5%. Repeated observations
count separately, so compare the distinct game count too. Source failures
are counted by source and role before the split. Rejection reasons include
stale quotes and excessive skew. Rechecks cover new baseline signals only.
A missing check gives no availability evidence. A worse price can indicate
a short-lived offer but does not establish the cause or profitability.

After collecting and importing more odds, export the ledger and closing
references offline. Supply `--close-reviews PATH` if additional close quotes
have reviewed rule bindings. The file uses a JSON object with a
`rule_bindings` array in the same format as report reviews. The entry's
rule registry, event mappings, and original evidence stay fixed.

```sh
.venv/bin/python paper_ledger.py --ledger data/local/paper.sqlite \
  --database data/local/odds.sqlite --output data/paper-closes.jsonl
```

The closing reference is the latest original observation from the same
Pinnacle listing, strictly before the saved scheduled start and at most
300 seconds earlier. It must show a verified, available pregame market
matching the saved event, exact line, outcome, and settlement rules.
The export leaves the quote and gap null when no eligible observation exists,
when equally recent eligible quotes are ambiguous, or while the scheduled
start is pending. An observed close includes its quote evidence and gap in
seconds and is labeled a scheduled-start proxy. Sparse collection, schedule
changes, and missing quote reviews can reduce coverage. The proxy does not
establish the actual tipoff time or the bookmaker's last offered price.

### Evaluate forward paper signals

After setup, save the paper closing export and the local NBA result revisions.
For importing saved box scores, see
[Capture NBA box scores and grade archived quotes](#capture-nba-box-scores-and-grade-archived-quotes).
Create a local JSON object that maps each saved
`decision.canonical_event_id` to its official ten-digit NBA game ID as a string.
Use one canonical event per NBA game. An empty mapping (`{}`) still lets you
inspect EV and closing prices. Unmapped games and games without usable result
revisions remain pending. Grading checks teams, start, roles, and saved matching
and settlement evidence. Rescheduled games may need an NBA listing mapping in
the event review saved with the signal.

Choose and record the UTC holdout start before inspecting holdout outcomes.
Run the tuning report first and use the holdout only after freezing settings.
Keep datasets produced with different protocols or thresholds separate.

```sh
.venv/bin/python paper_evaluation.py --closes data/paper-closes.jsonl \
  --game-map data/paper-games.json --store data/local/results \
  --holdout-start 2027-02-01T00:00:00Z --as-of 2027-02-01T00:00:00Z \
  --partition tuning > data/paper-tuning.json
```

Use `--partition holdout` and a separate output path for the final evaluation.
Tuning requires every saved scheduled start for the game to precede the split.
Holdout requires every recording time for the game to be at or after the split.
Games crossing the split are excluded as a whole. Holdout recordings must
precede the exclusive `--as-of` time. Grading uses the latest revision captured
strictly before the split for tuning, or strictly before `--as-of` for holdout.
A withdrawn final can return to pending. A close must also precede the
applicable cutoff and follow the entry recording. Reviews in the saved close
export may have been applied retrospectively. Keep the export, map, and
immutable revision files with the command arguments to reproduce the report.

The JSON includes per-signal grades, revision and observation identifiers,
input hashes, sample and game counts, and coverage by closing status and
grading outcome. It summarizes the whole sample and each represented market.
EV and closing-price distributions include quartiles. The closing measure is
hypothetical entry decimal odds divided by observed closing decimal odds
minus one. A positive value means the entry offered a higher payout for the
same selection and line. The comparison uses raw quoted odds, which include
book margin. It gives no estimate of a true probability.

Calibration compares mean saved probabilities with win rates in ten fixed
probability bands. Brier score and natural-log loss use wins and losses.
The simulation credits decimal odds minus one for a win and debits one unit
for a loss. Pushes contribute zero profit and one unit of turnover. Voids
contribute zero profit and zero turnover. Pending signals stay out of return
calculations. Return per unit uses aggregate profit divided by turnover. The
95% percentile interval resamples whole games 2,000 times with a fixed seed
and appears only when at least two games contribute turnover. Outcomes within
games can depend on each other, and games can share teams, dates, and market
conditions. The bootstrap assumes independence across games and may give a
poor estimate with sparse or selective data. Empty metrics appear as null.

These results apply only to saved qualifying paper signals. Missing scores and
closing proxies can change which signals enter each metric. Full-game research
grades cannot account for every sportsbook-specific settlement exception.
Entry availability, fills, and profitability remain unverified.

### Match archived NBA markets

After ingesting, find two observation IDs in the `history.py export` CSV and run:

```sh
.venv/bin/python matching.py OBSERVATION_ID_A OBSERVATION_ID_B
```

Use `--database PATH` for a different SQLite database. The command reads current,
non-superseded observations and prints JSON with canonical event IDs, team IDs in
selection order, schedule history, bound rule IDs, and reasons to suppress the
pair. A successful command can return `comparable: false`. Invalid inputs or a
missing or superseded observation exit with code 1.

The matcher uses the exact aliases in `config/nba_teams.json`, ignoring case and
whitespace differences. Without a reviewed mapping, the same unordered team pair
and exact UTC start yield the same event ID. Nearby names or start times are
never merged. Multiple source IDs for the same source and schedule slot, and
unreviewed changes under a single source event ID, are quarantined. If all
sources replace their IDs and start times, the matcher needs a reviewed mapping
to link the new listings to the earlier game.

Use `--reviews data/matching-reviews.json` with a local evidence-backed JSON file.
The file has two arrays, `events` and `rule_bindings`. Either may be empty.

- An `events` entry contains `teams` (two canonical team IDs),
  `scheduled_starts` (UTC ISO timestamps in revision order, original first),
  `source_events` (objects with `source` and `source_event_id`), and
  `evidence` (a reference documenting the reviewed schedule and source mappings).
  List each applicable source ID, including replacements after a postponement.
  The original start anchors the event ID. Quotes reporting different starts
  stay incomparable even when both belong to the same canonical event.
- A `rule_bindings` entry contains `observation_id`, `observation_sha256`,
  `rule_id` from `config/settlement_rules.json`, and `evidence` documenting
  applicability to that exact quote, including the offering's jurisdiction,
  market, and rule version in force at capture. The digest is SHA-256 of the UTF-8
  `observations.payload` value in SQLite, including its final newline. In Python
  it can be computed with `history.sha(history.encode(record))`. A rendered price
  check or a rule-page reference alone is insufficient evidence.

Archived quotes and their original rule flags stay intact. Reviewed bindings
are additional matching inputs. A missing binding leaves settlement compatibility
unknown. With both bindings verified against their payloads, the distinct
Pinnacle and DraftKings profiles are explicitly incompatible, including on
delays and interruptions. The matcher performs a retrospective identity and
settlement check. It does not assess quote freshness, calculate EV, or assume a
game completes normally.

### Evaluate moneyline EV offline

From the repository root, use the project Python environment described above
and import the evaluator in Python:

```python
from moneyline_ev import evaluate_moneyline

result = evaluate_moneyline(
    records,
    candidate_source="draftkings",
    candidate_event_id=source_event_id,
    reference_source="pinnacle",
    as_of_utc="2026-11-17T22:08:00Z",
    event_reviews=reviews["events"],
    rule_bindings=reviews["rule_bindings"],
)
```

Supply an iterable of decoded version 1 observation payloads as `records`,
including all available listing states for the two sources. Use the candidate's
`event.source_event_id` as `source_event_id`. Reviews use the same structure as
the matcher. The example source pair will be rejected under the existing
settlement rules.

The evaluator ignores observations after `as_of_utc` before selecting current
listings or checking event identity. It uses the newest visible observation for
the candidate listing and finds the reference listing by unordered teams and
exact scheduled start. Tied newest observations and ambiguous listings are
rejected. The latest visible suspended, unverified, or otherwise ineligible
quote blocks use of older prices for that listing. A source that omits a listing
or suspension from the supplied records provides no explicit indication of
that state.

The defaults allow up to 120 seconds of age for either quote and up to 60 seconds
between the two observations, inclusive. Both markets must have two available
prices, compatible reviewed settlement rules, and a verified pregame event with
a start after the decision time. Each reference fair probability is its inverse
decimal price divided by the sum of both inverse prices. Estimated EV per unit
is the resulting probability times the candidate decimal price minus one.
`estimates` contains both sides of an eligible pair. `signals` contains positive
estimates meeting the default 2% threshold. The optional `max_age_seconds`,
`max_skew_seconds`, and `min_ev` arguments override these settings. The result
includes observation and selection identifiers when supplied, source URLs,
verification, payload hashes, rule IDs, times, and rejection reasons.

Replay uses observation times for the cutoff. The archive does not record when a
corrected parse or review first became available. For an as-known-at-the-time
replay, supply a frozen observation set and matching reviews from that time.
Passing today's active observations and reviews instead evaluates past quotes
with today's corrections and review knowledge. Quote age measures time since
capture, and the fair probability remains an estimate.

### Synchronize history across devices

1. Finish or pause local collection and confirm a clean working tree with
   `git status --short`. Pull committed changes with `git pull --ff-only`,
   then run `.venv/bin/python history.py ingest`. Keep any unshared local
   captures if the pull fails.
2. Collect with a stable, non-sensitive device label. Before staging, run
   `.venv/bin/python history.py check-archive`. The check reports batch count,
   total bytes, and largest file size. It rejects missing pairs, invalid files,
   unexpected files or symlinks, source URLs with queries or fragments, and
   common credential patterns. It also stops at 10 MiB per file or 250 MiB for
   the archive so storage can be reviewed before adding more.
3. Review the exact manifest and JSONL contents for secrets and personal data.
   Automated checks are heuristic. Stage only the two reviewed files per batch
   with `git add -- <manifest-path> <batch-path>`, review `git diff --cached`,
   then commit and push those files. Keep local data, raw HTML, reports, and
   SQLite files out of the commit.
4. On the receiving checkout, pull with `git pull --ff-only`, then ingest or
   rebuild. If both devices committed distinct batches and the push is rejected,
   fetch and merge the other device's changes while retaining both archive
   pairs. Run the archive check and ingest again before pushing. If the same
   immutable path has different bytes, investigate the conflict before sharing.

Collection, archive checks, import, rebuild, and export are separate from Git
synchronization. The local handoff test uses independent directories and offline
captures. Physical second-device verification is pending.

SQLite's `observations` table retains legacy quotes with unresolved rules. The
`analysis_observations` view excludes quotes with unverified rules and linked
superseded observations. Further checks for event identity, rule applicability,
cross-book compatibility, and freshness are required for analysis.

### Repeated capture check

A macOS pilot on November 28, 2026 completed three paired NBA captures after
fixing two layout/loading issues. Pinnacle date headings may omit event counts;
the parser still requires complete rows and agreement with rendered text.
DraftKings client-side navigation now waits for price elements even when no
new document response is returned.

Each pair contained 10 Pinnacle and 14 DraftKings pregame markets, with 10 event
matches. The four unmatched DraftKings listings were later games outside the
captured reference slate. Capture durations were 2.9–5.9 seconds and observation
skew was 3.2–4.1 seconds. Offline replay reproduced all 144 selection prices.
This short pilot does not establish multi-day reliability or sportsbook update
latency. Settlement eligibility remains unresolved, so comparisons stay
suppressed. A third source is deferred until core collection and rule review
are stable.
