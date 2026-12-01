"""Synthetic compatibility fixtures; never approve the shipped live registry."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import matching
from moneyline_contract import validate_observation, ContractError
from moneyline_ev import evaluate_market, evaluate_moneyline
from test_matching import quote, binding
from test_moneyline_ev import prices, DECISION


class DerivativeEVTests(unittest.TestCase):
    def pair(self, market):
        candidate = quote('offer', 'draftkings', ('LA Clippers', 'LA Lakers'))
        reference = quote('ref', 'pinnacle', ('LA Lakers', 'LA Clippers'))
        for record, lines in ((candidate, ['-3.5', '+3.5']), (reference, ['+3.5', '-3.5'])):
            record['market'].update(type=market, period='full_game',
                                    line=lines if market == 'spread' else '220.5')
            record['observed_at_utc'] = '2026-11-17T20:01:00Z'
            if market == 'total':
                for side, outcome in zip(record['selections'], ('over', 'under')):
                    side.update(participant_index=None, outcome=outcome)
        prices(candidate, 2.1, 1.8)
        prices(reference, 1.91, 1.91)
        return [candidate, reference]

    def evaluate(self, records, *, approved=True, **settings):
        market = records[0]['market']['type']
        reader = matching.read_json
        registry = reader(matching.CONFIG / 'settlement_rules.json')
        if approved:
            for profile in registry['profiles']:
                profile['markets'] = [market]
            registry['comparisons'][0].update(full_settlement_equivalence=True,
                                              analysis_compatibility='approved')
        settings.setdefault('rule_bindings', [binding(r) for r in records])
        settings.setdefault('as_of_utc', DECISION)
        with patch('matching.read_json', side_effect=lambda path:
                   registry if path.name == 'settlement_rules.json' else reader(path)):
            return evaluate_market(records, 'draftkings', 'draftkings', 'pinnacle',
                                   market=market, **settings)

    def test_half_point_estimates_and_outcome_order(self):
        for market in ('spread', 'total'):
            with self.subTest(market=market):
                records = self.pair(market)
                records[1]['selections'].reverse()
                result = self.evaluate(records)
                self.assertEqual(result['reasons'], [])
                self.assertEqual(len(result['signals']), 1)
                self.assertAlmostEqual(result['signals'][0]['ev'], .05)
                self.assertEqual(result['signals'][0]['outcome'], 'over' if market == 'total' else 'LAC')
                self.assertEqual(result['signals'][0]['team_id'], None if market == 'total' else 'LAC')

    def test_real_registry_cannot_authorize_derivatives(self):
        for market in ('spread', 'total'):
            result = self.evaluate(self.pair(market), approved=False)
            self.assertIn('unsupported_market_rule_review', result['reasons'])
            self.assertEqual(result['estimates'], [])

    def test_exact_lines_and_no_integer_ev(self):
        for market, lines in (('spread', ['-3.5', '+3.5']), ('total', '221.5')):
            records = self.pair(market)
            records[1]['market']['line'] = lines
            self.assertIn('different_' + market + '_lines', self.evaluate(records)['reasons'])
        for market in ('spread', 'total'):
            records = self.pair(market)
            for record in records:
                record['market']['line'] = ['+3', '-3'] if market == 'spread' else '220'
            result = self.evaluate(records)
            self.assertIn('unsupported_non_half_point_line', result['reasons'])
            self.assertEqual(result['estimates'], [])
            self.assertEqual(result['signals'], [])

    def test_stale_suspended_and_future_quotes(self):
        for market in ('spread', 'total'):
            records = self.pair(market)
            self.assertIn('stale_reference', self.evaluate(records, max_age_seconds=59)['reasons'])
            future = deepcopy(records[1]); future.update(observation_id='future', observed_at_utc='2026-11-17T20:03:00Z')
            self.assertEqual(self.evaluate(records + [future]), self.evaluate(records))
            suspended = deepcopy(records[1]); suspended.update(observation_id='suspended', observed_at_utc=DECISION)
            suspended['selections'][0].update(status='unavailable', decimal_odds=None, odds_text=None)
            self.assertIn('unavailable_selection', self.evaluate(records + [suspended])['reasons'])

    def test_no_market_or_period_mixing(self):
        records = self.pair('total')
        other = self.pair('spread')[1]; other['observation_id'] = 'spread'
        self.assertEqual(self.evaluate(records + [other]), self.evaluate(records))
        self.assertEqual(evaluate_moneyline(records, 'draftkings', 'draftkings', 'pinnacle',
                                            as_of_utc=DECISION)['reasons'], ['missing_candidate'])
        records[1]['market']['period'] = 'first_half'
        self.assertTrue(self.evaluate(records)['reasons'][0].startswith('invalid_pair:'))

    def test_total_contract_rejects_duplicate_outcomes_and_team_binding(self):
        for change in ('duplicate', 'team', 'line'):
            record = self.pair('total')[0]
            if change == 'duplicate': record['selections'][1]['outcome'] = 'over'
            if change == 'team': record['selections'][0]['participant_index'] = 0
            if change == 'line': record['market']['line'] = 'NaN'
            with self.assertRaises(ContractError): validate_observation(record)
