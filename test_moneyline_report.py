from contextlib import redirect_stdout
from copy import deepcopy
import csv
from datetime import datetime, timedelta
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import history
import matching
import paper_ledger
import run
import signal_quality
from results import record_result
from test_matching import binding, quote
from test_moneyline_ev import DECISION, prices
from test_results import CAPTURE, FIXTURE, GAME, box_score


class MoneylineReportTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.archive = self.root / 'archive'
        self.database = self.root / 'odds.sqlite'
        self.reviews = self.root / 'reviews.json'
        self.records = {}
        for source, teams in (
            ('draftkings', ('LA Clippers', 'LA Lakers')),
            ('pinnacle', ('LA Lakers', 'LA Clippers')),
        ):
            record = quote(source, source, teams)
            record['observed_at_utc'] = '2026-11-17T20:01:00+00:00'
            record['run_id'] = history.identifier(source, record['provenance']['html_sha256'],
                                                  record['observed_at_utc'])
            record['observation_id'] = history.observation_id(record)
            self.records[source] = record
        prices(self.records['draftkings'], 2.10, 1.80)
        prices(self.records['pinnacle'], 1.91, 1.91)

    def execute(self, *, failed=(), compatible=False, filename='report.csv', market='moneyline',
                opening=None, closing_failed=False, ledger=None, recorded_at=DECISION, recheck=None):
        adapters = {}
        for source, record in self.records.items():
            adapter = Mock(source=source)
            if source in failed:
                adapter.capture.side_effect = TimeoutError('navigation timed out')
            adapter.archive.side_effect = (
                lambda snapshot, archive, device, evidence, record=record:
                history.publish_verified_batch(archive, device, [record], 1, [])
            )
            adapters[source] = adapter
        if recheck is not None:
            candidate = adapters['draftkings']
            candidate.capture.side_effect = [None, TimeoutError('recheck failed') if recheck == 'fail' else None]
            offered = iter((self.records['draftkings'], recheck))
            candidate.archive.side_effect = lambda snapshot, archive, device, evidence: (
                history.publish_verified_batch(archive, device, [next(offered)], 1, []))
        if opening is not None:
            reference = adapters['pinnacle']
            captures = iter((opening, self.records['pinnacle']))
            reference.capture.side_effect = [None, TimeoutError('closing capture failed')
                                             if closing_failed else None]
            reference.archive.side_effect = lambda snapshot, archive, device, evidence: (
                history.publish_verified_batch(archive, device, [next(captures)], 1, []))
        self.reviews.write_text(json.dumps({
            'events': [], 'rule_bindings': [binding(record) for record in self.records.values()],
        }), encoding='utf-8')
        read_json = matching.read_json
        registry = read_json(matching.CONFIG / 'settlement_rules.json')
        if compatible:
            registry['comparisons'][0].update(full_settlement_equivalence=True,
                                              analysis_compatibility='approved')

        if compatible:
            for profile in registry['profiles']:
                profile['markets'] = [market]

        output = self.root / filename
        stdout = io.StringIO()
        with (patch('run.Path.cwd', return_value=self.root),
              patch.dict(run.os.environ),
              patch('run.PinnacleAdapter', return_value=adapters['pinnacle']),
              patch('run.DraftKingsAdapter', return_value=adapters['draftkings']),
              patch('moneyline_report.datetime', wraps=datetime) as clock,
              patch('paper_ledger.datetime', wraps=datetime) as ledger_clock,
              patch('matching.read_json', side_effect=lambda path:
                    registry if path.name == 'settlement_rules.json' else read_json(path)),
              redirect_stdout(stdout)):
            clock.now.return_value = datetime.fromisoformat(DECISION)
            ledger_clock.now.return_value = datetime.fromisoformat(recorded_at)
            if recheck is not None:
                ledger_clock.now.side_effect = [datetime.fromisoformat(recorded_at),
                                                datetime.fromisoformat('2026-11-17T20:02:15Z')]
            command = ['moneyline'] if market == 'moneyline' else ['report', '--market', market]
            status = run.main([*command, '--sport', 'nba', '--headless',
                               '--database', str(self.database), '--archive', str(self.archive),
                               '--csv', str(output), '--reviews', str(self.reviews),
                               *(['--recheck-entry'] if recheck is not None else []),
                               *(['--paper-ledger', str(ledger)] if ledger else []),
                               *(['--bracket-reference'] if opening is not None else [])])
        with output.open(encoding='utf-8', newline='') as handle:
            rows = list(csv.DictReader(handle))
        return status, stdout.getvalue(), rows

    def recapture(self, price):
        row = deepcopy(self.records['draftkings'])
        prices(row, price, 1.80)
        row['provenance']['html_sha256'] = history.identifier('recheck', price)
        row['provenance']['capture_started_at_utc'] = '2026-11-17T20:02:05Z'
        row['observed_at_utc'] = '2026-11-17T20:02:10+00:00'
        row['run_id'] = history.identifier(row['source'], row['provenance']['html_sha256'],
                                           row['observed_at_utc'])
        row['observation_id'] = history.observation_id(row)
        return row

    def test_entry_recheck_and_tuning_report(self):
        cutoff = datetime.fromisoformat('2026-11-19T00:00:00Z')
        for price, expected in [(2.1, 'passed'), (2.2, 'passed'), (1.9, 'worse_price'),
                                ('fail', 'capture_failed')]:
            with self.subTest(price=price):
                ledger = self.root / f'{price}.sqlite'
                filename = f'{price}.csv'
                check = price if price == 'fail' else self.recapture(price)
                status, _, rows = self.execute(compatible=True, ledger=ledger, filename=filename,
                                               recheck=check)
                self.assertEqual(status, int(price == 'fail'))
                with sqlite3.connect(ledger) as db:
                    payload, = db.execute('SELECT payload FROM paper_signals_v1').fetchone()
                entry = json.loads(payload)['entry']
                self.assertEqual(entry['hypothetical_decimal_odds'], 2.1)
                self.assertEqual(entry['independent_recheck'], expected)
                paths = [self.root / filename]
                report = signal_quality.audit(paths, cutoff)
                self.assertEqual(report['baseline_entry_rechecks'], {expected: 1})
                self.assertEqual(report['outcome_observations'], 2)
                self.assertEqual(report['counts_by_min_ev']['proportional']['0.05'], 1)
                self.assertEqual(sum(report['source_failures'].values()), int(price == 'fail'))
                self.assertEqual(signal_quality.audit(paths, datetime.fromisoformat(DECISION))
                                 ['outcome_observations'], 0)
                with self.assertRaisesRegex(ValueError, 'Duplicate report'):
                    signal_quality.audit(paths * 2, cutoff)
                status, _, again = self.execute(compatible=True, ledger=ledger,
                                                 filename='repeat' + filename, recheck='fail')
                self.assertEqual(status, 0)
                self.assertFalse(any(r['role'] == 'entry_recheck' for r in again))

    def test_recheck_rejects_ambiguous_stale_changed_or_unverified_quotes(self):
        ledger = self.root / 'paper.sqlite'
        self.execute(compatible=True, ledger=ledger)
        with sqlite3.connect(ledger) as db:
            entry = json.loads(db.execute('SELECT payload FROM paper_signals_v1').fetchone()[0])
        now = datetime.fromisoformat('2026-11-17T20:02:15Z')
        row = self.recapture(2.2)
        check = paper_ledger.check_price
        self.assertEqual(check(entry, [], now)[0], 'missing')
        self.assertEqual(check(entry, [row, row], now)[0], 'ambiguous')
        self.assertEqual(check(entry, [entry['candidate_record']], now)[0], 'invalid_time_or_capture')
        self.assertEqual(check(entry, [row], now + timedelta(minutes=3))[0], 'invalid_time_or_capture')
        row['verification']['price_check'] = 'failed'
        self.assertEqual(check(entry, [row], now)[0], 'unverified')
        row['selections'][0]['status'] = 'unavailable'
        self.assertEqual(check(entry, [row], now)[0], 'unavailable')
        row['market']['line'] = 'changed'
        self.assertEqual(check(entry, [row], now)[0], 'changed_event_or_market')

    def test_quality_reports_stale_prices_and_preserves_settlement_gate(self):
        cutoff = datetime.fromisoformat('2026-11-19T00:00:00Z')
        self.execute(ledger=self.root / 'paper.sqlite', recheck='fail')
        report = signal_quality.audit([self.root / 'report.csv'], cutoff)
        self.assertEqual(report['outcome_observations'], 0)
        self.assertTrue(report['rejection_reasons'])
        self.assertFalse(report['source_failures'])
        row = self.records['draftkings']
        row['provenance']['capture_started_at_utc'] = '2026-11-17T19:58:55Z'
        row['observed_at_utc'] = '2026-11-17T19:59:00+00:00'
        row['run_id'] = history.identifier(row['source'], row['provenance']['html_sha256'],
                                           row['observed_at_utc'])
        row['observation_id'] = history.observation_id(row)
        self.execute(compatible=True, filename='stale.csv')
        report = signal_quality.audit([self.root / 'stale.csv'], cutoff)
        self.assertEqual(report['rejection_reasons']['stale_candidate'], 1)
        self.assertEqual(report['outcome_observations'], 0)

    def test_asymmetric_reference_distinguishes_methods(self):
        pair = [{'outcome': name, 'candidate_decimal_odds': 2, 'reference_decimal_odds': odds}
                for name, odds in [('home', 1.5), ('away', 2.5)]]
        first, second = signal_quality.compare(pair)
        self.assertAlmostEqual(first['proportional'], 0.25)
        self.assertAlmostEqual(first['additive'], 4 / 15)
        self.assertAlmostEqual(second['additive'], -4 / 15)

    def test_forward_ledger_keeps_first_signal_and_exports_eligible_close(self):
        ledger = self.root / 'paper.sqlite'

        def export(name, when, bindings=()):
            reviews = self.root / 'close-reviews.json'
            reviews.write_bytes(history.encode({'rule_bindings': list(bindings)}))
            output = self.root / f'{name}.jsonl'
            with patch('paper_ledger.datetime', wraps=datetime) as clock:
                clock.now.return_value = datetime.fromisoformat(when)
                self.assertEqual(paper_ledger.main([
                    '--ledger', str(ledger), '--database', str(self.database),
                    '--output', str(output), '--close-reviews', str(reviews),
                ]), 0)
            return [json.loads(line) for line in output.read_bytes().splitlines()]

        self.assertEqual(self.execute(ledger=ledger)[0], 0)
        late = '2026-11-17T20:04:00+00:00'
        self.assertEqual(self.execute(ledger=ledger, compatible=True, recorded_at=late,
                                      filename='stale.csv')[0], 0)
        self.assertEqual(export('empty', DECISION), [])
        self.assertEqual(self.execute(ledger=ledger, compatible=True, filename='first.csv')[0], 0)
        prices(self.records['draftkings'], 2.20, 1.75)
        self.set_observed(self.records['draftkings'], '20:01:30')
        self.assertEqual(self.execute(ledger=ledger, compatible=True, filename='repeat.csv')[0], 0)

        start = datetime.fromisoformat(self.records['pinnacle']['event']['scheduled_start_utc'])
        pending, = export('pending', DECISION)
        self.assertEqual(pending['closing_reference']['status'], 'pending_start')
        self.assertEqual(pending['entry']['hypothetical_decimal_odds'], 2.10)
        self.assertEqual(pending['entry']['independent_recheck'], 'not_performed')
        missing, = export('missing', start.isoformat())
        self.assertEqual(missing['closing_reference']['status'], 'missing')
        self.assertIsNone(missing['closing_reference']['quote'])

        def capture_at_gap(gap):
            record = deepcopy(self.records['pinnacle'])
            record['observed_at_utc'] = (start - timedelta(seconds=gap)).isoformat()
            if not gap:
                record['event']['status'] = 'live'
            record['run_id'] = history.identifier('pinnacle', record['provenance']['html_sha256'],
                                                  record['observed_at_utc'])
            record['observation_id'] = history.observation_id(record)
            history.publish_verified_batch(self.archive, 'offline', [record], 1, [])
            return record

        outside, close, unreviewed, at_start = map(capture_at_gap, (301, 300, 30, 0))
        history.ingest(self.archive, self.database, rebuild=True)
        reviews = [binding(row) for row in (outside, at_start)]
        still_missing, = export('outside', start.isoformat(), reviews)
        self.assertEqual(still_missing['closing_reference']['status'], 'missing')
        observed, = export('observed', start.isoformat(), [*reviews, binding(close)])
        self.assertEqual(observed['decision'], pending['decision'])
        proxy = observed['closing_reference']
        self.assertEqual(proxy['quote']['observation_id'], close['observation_id'])
        self.assertEqual(proxy['gap_seconds'], 300)
        self.assertEqual(proxy['quality'], 'scheduled_start_proxy')
        self.assertEqual(proxy['selection']['participant_index'], 1)
        latest, = export('latest', start.isoformat(), [*reviews, binding(close), binding(unreviewed)])
        self.assertEqual(latest['closing_reference']['gap_seconds'], 30)

        store = self.root / 'results'
        record_result(store, FIXTURE.read_bytes(), GAME, CAPTURE)
        record_result(store, box_score(gameStatusText='Suspended'), GAME, '2026-11-19T04:00:00Z')
        game_map = self.root / 'games.json'
        game_map.write_bytes(history.encode({observed['decision']['canonical_event_id']: GAME}))
        command = [sys.executable, 'paper_evaluation.py', '--closes', str(self.root / 'latest.jsonl'),
                   '--game-map', str(game_map), '--store', str(store), '--partition', 'holdout',
                   '--holdout-start', '2026-11-17T00:00:00Z']
        output = subprocess.check_output(command + ['--as-of', '2026-11-19T04:00:00Z'])
        self.assertEqual(output, subprocess.check_output(
            command + ['--as-of', '2026-11-19T04:00:00Z']))
        evaluation = json.loads(output)
        signal, = evaluation['signals']
        self.assertEqual(signal['result_revision'], 1)
        self.assertEqual(signal['grade'], 'win', signal)
        self.assertAlmostEqual(signal['profit_units'], 1.10)
        self.assertAlmostEqual(signal['closing_price_ratio_minus_one'], 2.10 / 1.91 - 1)
        self.assertAlmostEqual(evaluation['overall']['estimated_ev']['mean'], 0.05)
        self.assertAlmostEqual(evaluation['overall']['brier'], 0.25)
        revised = json.loads(subprocess.check_output(command + ['--as-of', '2026-11-19T04:01:00Z']))
        self.assertEqual(revised['signals'][0]['grade'], 'pending')
        self.assertIsNone(revised['overall']['simulated_returns']['return_per_unit'])

    def set_observed(self, record, observed):
        record['observed_at_utc'] = f'2026-11-17T{observed}+00:00'
        record['run_id'] = history.identifier(record['source'], record['provenance']['html_sha256'],
                                              record['observed_at_utc'])
        record['observation_id'] = history.observation_id(record)

    def test_bracket_accepts_stable_prices_and_rejects_changed_and_missing_close(self):
        closing = self.records['pinnacle']
        self.set_observed(closing, '20:01:20')
        opening = deepcopy(closing)
        self.set_observed(opening, '20:00:50')
        status, _, rows = self.execute(compatible=True, opening=opening)
        self.assertEqual(status, 0)
        self.assertEqual([row['role'] for row in rows[:3]],
                         ['reference_before', 'primary', 'reference_after'])
        self.assertEqual(rows[3]['status'], 'qualifying')
        self.assertEqual(rows[-1]['bracket_reference'], 'True')
        self.assertEqual(json.loads(rows[3]['reference_before_quote'])['observation_id'],
                         opening['observation_id'])
        self.assertEqual(json.loads(rows[3]['reference_quote'])['observation_id'],
                         closing['observation_id'])

        self.set_observed(opening, '20:00:45')
        prices(opening, 1.85, 1.95)
        status, _, rows = self.execute(compatible=True, opening=opening, filename='changed.csv')
        self.assertEqual(status, 0)
        self.assertEqual(rows[3]['reason'], 'reference_changed_during_bracket')
        self.assertEqual(rows[3]['ev'], '')

        status, _, rows = self.execute(compatible=True, opening=opening, closing_failed=True,
                                       filename='missing-close.csv')
        self.assertEqual(status, 1)
        self.assertEqual(rows[2]['health'], 'failed')
        self.assertEqual(rows[3]['reason'], 'missing_reference')

    def test_stale_reference_is_visible_even_with_incompatible_settlement(self):
        self.set_observed(self.records['pinnacle'], '19:59:59')
        status, _, rows = self.execute()
        self.assertEqual(status, 0)
        self.assertIn('stale_reference', rows[2]['reason'])
        self.assertIn('settlement_incompatible', rows[2]['reason'])
        self.assertEqual(rows[2]['ev'], '')

    def test_bracket_rejects_stale_open_and_out_of_order_captures(self):
        closing = self.records['pinnacle']
        self.set_observed(closing, '20:01:20')
        opening = deepcopy(closing)
        for observed, expected in [('19:59:59', 'stale_reference_before'),
                                   ('20:01:05', 'invalid_reference_bracket_order')]:
            with self.subTest(observed=observed):
                self.set_observed(opening, observed)
                status, _, rows = self.execute(compatible=True, opening=opening,
                                               filename=f'{expected}.csv')
                self.assertEqual(status, 0)
                self.assertIn(expected, rows[3]['reason'])
                self.assertEqual(rows[3]['ev'], '')

    def test_incompatible_pair_stores_history_and_reports_provenance(self):
        status, terminal, rows = self.execute()
        self.assertEqual(status, 0)
        self.assertIn('settlement_incompatible', terminal)
        self.assertEqual(rows[-1]['status'], 'no_eligible_comparisons')
        self.assertEqual(rows[2]['status'], 'rejected')
        self.assertEqual(rows[2]['ev'], '')
        reference = json.loads(rows[2]['reference_quote'])
        self.assertEqual(reference['observation_sha256'],
                         history.sha(history.encode(self.records['pinnacle'])))
        self.assertTrue(reference['source_url'])
        self.assertEqual(reference['verification']['price_check'], 'passed')
        with sqlite3.connect(self.database) as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM imports').fetchone(), (2,))
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM observations').fetchone(), (2,))

    def test_reference_failure_does_not_use_existing_history(self):
        self.execute(compatible=True)
        status, terminal, rows = self.execute(failed=('pinnacle',), compatible=True,
                                              filename='partial.csv')
        self.assertEqual(status, 1)
        self.assertIn('navigation timed out', terminal)
        self.assertEqual(rows[0]['phase'], 'capture')
        self.assertEqual(rows[2]['reason'], 'missing_reference')
        self.assertEqual(rows[2]['reference_quote'], 'null')
        self.assertEqual(json.loads(rows[2]['candidate_quotes'])[0]['source'], 'draftkings')
        self.assertEqual(rows[-1]['status'], 'partial_collection_failure')

    def test_total_failure_still_writes_audit_csv(self):
        status, _, rows = self.execute(failed=('pinnacle', 'draftkings'))
        self.assertEqual(status, 1)
        self.assertEqual([row['status'] for row in rows], ['failed', 'failed', 'collection_failed'])
        self.assertFalse(self.database.exists())
        self.assertFalse(self.archive.exists())

    def test_report_retains_baseline_settings_when_collection_fails(self):
        for market in ('moneyline', 'spread', 'total'):
            with self.subTest(market=market):
                status, _, rows = self.execute(market=market, filename=f'{market}.csv',
                                               failed=('pinnacle', 'draftkings'))
                self.assertEqual(status, 1)
                summary = rows[-1]
                self.assertEqual(
                    {key: summary[key] for key in (
                        'research_baseline', 'market', 'method', 'max_age_seconds',
                        'max_skew_seconds', 'min_ev', 'bracket_reference',
                    )},
                    {'research_baseline': 'nba-core-v1', 'market': market,
                     'method': 'proportional-v1', 'max_age_seconds': '120',
                     'max_skew_seconds': '60', 'min_ev': '0.02', 'bracket_reference': 'False'},
                )

    def test_report_cannot_replace_csv_claimed_after_preflight(self):
        output = self.root / 'report.csv'
        publish = history.atomic_publish

        def concurrent_write(path, data, **options):
            path.write_bytes(b'other report\n')
            publish(path, data, **options)

        with (patch('moneyline_report.atomic_publish', side_effect=concurrent_write),
              patch('sys.stderr', new_callable=io.StringIO) as stderr):
            status, _, _ = self.execute()
        self.assertEqual(status, 1)
        self.assertIn('File exists', stderr.getvalue())
        self.assertEqual(output.read_bytes(), b'other report\n')
        self.assertEqual(history.check_archive(self.archive)['batches'], 2)

    def test_compatible_estimates_and_below_threshold_summary(self):
        status, terminal, rows = self.execute(compatible=True)
        self.assertEqual(status, 0)
        self.assertIn('1 qualifying outcomes', terminal)
        self.assertEqual(rows[2]['status'], 'qualifying')
        self.assertEqual(rows[2]['team_id'], 'LAC')
        self.assertEqual(float(rows[2]['fair_probability']), 0.5)
        self.assertAlmostEqual(float(rows[2]['ev']), 0.05)
        self.assertEqual(rows[3]['status'], 'below_threshold')

        candidate = self.records['draftkings']
        candidate['provenance']['html_sha256'] = history.sha(b'changed synthetic capture')
        candidate['run_id'] = history.identifier(
            'draftkings', candidate['provenance']['html_sha256'], candidate['observed_at_utc'])
        candidate['observation_id'] = history.observation_id(candidate)
        prices(candidate, 2.01, 1.80)
        status, _, rows = self.execute(compatible=True, filename='below-threshold.csv')
        self.assertEqual(status, 0)
        self.assertEqual(rows[-1]['status'], 'no_qualifying_outcomes')

    def test_derivative_reports_keep_live_rules_closed_and_fixture_math_auditable(self):
        for market in ('spread', 'total'):
            for record in self.records.values():
                record['market'].update(type=market, period='full_game',
                    line=('220.5' if market == 'total' else
                          (['-3.5', '+3.5'] if record['source'] == 'draftkings' else ['+3.5', '-3.5'])))
                if market == 'total':
                    for side, outcome in zip(record['selections'], ('over', 'under')):
                        side.update(participant_index=None, outcome=outcome)
                record['provenance']['parser_version'] = 'synthetic-fixture-' + market
                record['observation_id'] = history.observation_id(record)
            code, _, rows = self.execute(market=market, filename=market+'-blocked.csv')
            self.assertEqual(code, 0)
            self.assertIn('unsupported_market_rule_review', rows[2]['reason'])
            self.assertEqual(rows[2]['ev'], '')
            code, _, rows = self.execute(market=market, compatible=True, filename=market+'-fixture.csv')
            self.assertEqual(code, 0)
            estimates = [r for r in rows if r['row_type'] == 'comparison']
            self.assertEqual(len(estimates), 2)
            self.assertTrue(all(r['market'] == market for r in estimates))
            self.assertAlmostEqual(float(estimates[0]['ev']), .05)
            if market == 'total':
                self.assertEqual({r['outcome'] for r in estimates}, {'over', 'under'})
                self.assertTrue(all(r['team_id'] == '' for r in estimates))
