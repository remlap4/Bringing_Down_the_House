"""Exercise replay against rebuilt local archives and synthetic rule approvals."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import historical_replay
import history
import matching
import results
import test_derivative_ev
from test_matching import binding, quote
from test_moneyline_ev import prices
from test_results import CAPTURE, FIXTURE, GAME


class HistoricalReplayTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.archive = self.root / 'archive'
        self.database = self.root / 'data/local/odds.sqlite'
        self.reviews = {'events': [], 'rule_bindings': []}
        self.reviews_path = self.root / 'reviews.json'

    def publish(self, template, when, *, supersedes=None, review=True):
        record = deepcopy(template)
        record['observed_at_utc'] = f'2026-11-17T{when}+00:00'
        provenance = record['provenance']
        if supersedes:
            provenance['parser_version'] = 'replacement'
        record['run_id'] = history.identifier(record['source'], provenance['html_sha256'],
                                              record['observed_at_utc'])
        record['observation_id'] = history.observation_id(record)
        batch = history.publish_verified_batch(self.archive, 'offline', [record], 1, [],
                                               supersedes=supersedes)
        if review:
            self.reviews['rule_bindings'].append(binding(record))
        return record, batch.manifest

    def export(self, market, name, *, compatible=True, **bounds):
        history.ingest(self.archive, self.database, rebuild=True)
        self.reviews_path.write_bytes(history.encode(self.reviews))
        output = self.root / f'{name}.jsonl'
        read_json = matching.read_json
        registry = read_json(matching.CONFIG / 'settlement_rules.json')
        if compatible:
            for profile in registry['profiles']:
                profile['markets'] = [market]
            registry['comparisons'][0].update(full_settlement_equivalence=True,
                                              analysis_compatibility='approved')
        command = ['--database', str(self.database), '--output', str(output), '--market', market,
                   '--reviews', str(self.reviews_path)]
        for key, value in bounds.items():
            command.extend([f'--{key}', value])
        with patch('matching.read_json', side_effect=lambda path:
                   registry if path.name == 'settlement_rules.json' else read_json(path)):
            self.assertEqual(historical_replay.main(command), 0)
        return [json.loads(row) for row in output.read_bytes().splitlines()]

    def test_future_odds_and_final_result_leave_past_decisions_identical(self):
        candidate = quote('offer', 'draftkings', ('LA Clippers', 'LA Lakers'))
        reference = quote('reference', 'pinnacle', ('LA Lakers', 'LA Clippers'))
        prices(candidate, 2.10, 1.80)
        prices(reference, 1.91, 1.91)
        offer, manifest = self.publish(candidate, '20:01:00')
        ref, _ = self.publish(reference, '20:01:00')
        repeat, _ = self.publish(reference, '20:01:20')
        baseline = self.export('moneyline', 'before')
        config, first, second = baseline
        self.assertEqual(config['method'], 'proportional-v1')
        self.assertEqual(config['max_age_seconds'], 120)
        self.assertEqual(config['rule_bindings'], self.reviews['rule_bindings'])
        self.assertEqual(first['candidate']['observation_id'], offer['observation_id'])
        self.assertEqual(first['reference']['observation_id'], ref['observation_id'])
        self.assertEqual(second['reference']['observation_id'], repeat['observation_id'])
        self.assertEqual(first['signals'][0]['evaluation_status'], 'first')
        self.assertEqual(second['signals'][0]['evaluation_status'], 'duplicate')
        self.assertAlmostEqual(first['signals'][0]['ev'], .05)

        future = deepcopy(reference)
        future['event']['scheduled_start_utc'] = '2026-11-19T00:00:00Z'
        self.publish(future, '20:01:30', review=False)
        replacement = deepcopy(candidate)
        replacement['verification']['price_check'] = 'unverified'
        self.publish(replacement, '20:01:00', supersedes=manifest, review=False)
        final = results.record_result(self.database.parent / 'results', FIXTURE.read_bytes(),
                                      GAME, CAPTURE)
        self.assertEqual(final['status'], 'final')

        after = self.export('moneyline', 'after')
        self.assertEqual(after[:3], baseline)
        self.assertEqual(self.export('moneyline', 'bounded', end='2026-11-17T20:01:20Z')[1:],
                         baseline[1:])
        self.assertEqual(after[3]['reasons'], ['missing_reference'])
        self.assertEqual(after[3]['signals'], [])
        self.assertEqual(len(after), 4)

    def test_derivatives_use_same_gates_and_window_keeps_prior_quotes(self):
        for market in ('spread', 'total'):
            with self.subTest(market=market):
                candidate, reference = test_derivative_ev.DerivativeEVTests().pair(market)
                offer, _ = self.publish(candidate, '20:01:00' if market == 'spread' else '20:02:00')
                tick = '20:01:20' if market == 'spread' else '20:02:20'
                self.publish(reference, tick)
                cutoff = f'2026-11-17T{tick}Z'
                config, row = self.export(market, market, start=cutoff, end=cutoff)
                self.assertEqual(row['candidate']['observation_id'], offer['observation_id'])
                self.assertEqual(row['signals'][0]['evaluation_status'], 'first')
                self.assertEqual(row['signals'][0]['outcome'], 'LAC' if market == 'spread' else 'over')
                self.assertEqual(config['start_utc'], row['as_of_utc'])

        _, *rows = self.export('total', 'shipped', compatible=False)
        self.assertEqual(rows[0]['reasons'], ['missing_reference'])
        self.assertIn('unsupported_market_rule_review', rows[1]['reasons'])
        self.assertTrue(all(not row['signals'] for row in rows))
