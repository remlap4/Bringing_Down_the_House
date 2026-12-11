"""Offline paper evaluation coverage for cohorts and aggregate denominators."""
from datetime import datetime
import math
from pathlib import Path
import unittest
from unittest.mock import patch

from paper_evaluation import evaluate, summarize
from paper_ledger import POLICY


class PaperEvaluationTests(unittest.TestCase):
    def test_metrics_and_whole_game_resampling(self):
        rows = []
        for event, grade, profit, probability, close in (
            ('a', 'win', 1.5, 0.6, 0.25),
            ('a', 'loss', -1, 0.4, -0.10),
            ('a', 'push', 0, 0.5, None),
            ('b', 'win', 1, 0.6, None),
            ('c', 'void', 0, 0.5, None),
            ('d', 'pending', None, 0.5, None),
        ):
            rows.append({'event': event, 'grade': grade, 'profit_units': profit,
                         'fair_probability': probability, 'estimated_ev': 0.05,
                         'close_status': 'missing' if close is None else 'observed',
                         'closing_price_ratio_minus_one': close, 'grade_reason': 'missing_result'})
        report = summarize(rows)
        self.assertEqual((report['signal_n'], report['game_n']), (6, 4))
        self.assertEqual(report['closing_price_ratio_minus_one']['n'], 2)
        self.assertAlmostEqual(report['closing_price_ratio_minus_one']['median'], 0.075)
        self.assertEqual((report['binary_n'], report['binary_game_n']), (3, 2))
        self.assertAlmostEqual(report['brier'], 0.16)
        self.assertAlmostEqual(report['log_loss'], -math.log(0.6))
        self.assertEqual(report['calibration'][6]['win_rate'], 1)
        self.assertEqual(report['calibration'][4]['win_rate'], 0)
        returns = report['simulated_returns']
        self.assertEqual((returns['stake_units'], returns['game_n']), (4, 2))
        self.assertEqual(returns['profit_units'], 1.5)
        self.assertEqual(returns['return_per_unit'], 0.375)
        lower, upper = returns['game_bootstrap_95_interval']
        self.assertAlmostEqual(lower, 1 / 6)
        self.assertAlmostEqual(upper, 1)

    def test_chronological_partitions_and_evidence_cutoffs(self):
        def entry(event, recorded, start, *, market='moneyline', close=None):
            return {
                'policy': POLICY, 'market': market, 'recorded_at_utc': recorded,
                'decision': {'canonical_event_id': event, 'scheduled_start_utc': start},
                'candidate_record': {'observation_id': event},
                'entry': {'hypothetical_decimal_odds': 2.1},
                'signal': {'outcome': 'LAC', 'fair_probability': 0.5, 'ev': 0.05},
                'closing_reference': {
                    'status': 'observed' if close else 'missing',
                    'quote': {'observed_at_utc': close},
                    'selection': {'decimal_odds': 2},
                },
            }

        day1 = '2026-11-17T00:00:00Z'
        day2 = '2026-11-18T00:00:00Z'
        day3 = '2026-11-19T00:00:00Z'
        day4 = '2026-11-20T00:00:00Z'
        day5 = '2026-11-21T00:00:00Z'
        signals = [
            entry('old', day1, day2, close=day1),
            entry('boundary', day1, day2),
            entry('boundary', day3, day4, market='spread'),
            entry('new', day3, day5, close=day4),
            entry('future', day4, day5),
        ]
        cutoff, as_of = map(datetime.fromisoformat, (day3, day4))
        revision = {'observed_at_utc': day3, 'revision': 1,
                    'status': 'final', 'response_sha256': 'digest'}
        with (patch('paper_evaluation.load_revisions', return_value=[revision]),
              patch('paper_evaluation.grade_signal', return_value=('pending', 'missing_result')) as grade):
            tuning = evaluate(signals, {'old': '0022600001'}, Path('unused'), cutoff, as_of, 'tuning')
            self.assertIsNone(grade.call_args.args[1])
            holdout = evaluate(signals, {}, Path('unused'), cutoff, as_of, 'holdout')
        self.assertEqual([row['event'] for row in tuning['signals']], ['old'])
        self.assertEqual(tuning['overall']['close_counts'], {'not_after_recording': 1})
        self.assertEqual([row['event'] for row in holdout['signals']], ['new'])
        self.assertEqual(holdout['overall']['close_counts'], {'outside_evaluation_time': 1})
        self.assertEqual(holdout['overall']['pending_reasons'], {'missing_game_mapping': 1})
        self.assertEqual(holdout['excluded_signal_counts'], {
            'crosses_cutoff': 2, 'other_partition': 1, 'outside_evaluation_time': 1,
        })
        empty = evaluate([], {}, Path('unused'), cutoff, as_of, 'holdout')
        self.assertEqual(empty['overall']['signal_n'], 0)
        self.assertIsNone(empty['overall']['log_loss'])
        self.assertIsNone(empty['overall']['simulated_returns']['game_bootstrap_95_interval'])
