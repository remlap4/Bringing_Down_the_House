"""Offline NBA result ingestion and settlement regression tests."""
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from history import encode, migrate, sha
from results import grade_market, load_revisions, parse_box_score, record_result
from test_matching import POSTPONED, START, quote

FIXTURE = Path(__file__).parent / 'tests/fixtures/nba-boxscore.json'
GAME = '0022600001'
CAPTURE = '2026-11-18T04:00:00Z'


def box_score(**changes):
    body = json.loads(FIXTURE.read_bytes())
    body['game'].update(changes)
    return encode(body)


def market_quote(market='moneyline', line=None, start=START):
    record = quote('pin', 'pinnacle', ('LA Clippers', 'LA Lakers'), start)
    record['market'].update(type=market, line=line)
    if market == 'total':
        record['market'].update(settlement_rule_id=None, overtime_included=None)
        for side, outcome in zip(record['selections'], ('over', 'under')):
            side.update(participant_index=None, outcome=outcome)
    return record


class ResultsTests(unittest.TestCase):
    def grade(self, market='moneyline', line=None, body=None, **changes):
        record = market_quote(market, line)
        result = parse_box_score(body or FIXTURE.read_bytes(), GAME, CAPTURE)
        record['market'].update(changes)
        return grade_market([record], 'pin', result)

    def assert_grades(self, report, *expected):
        self.assertEqual(tuple(side['grade'] for side in report['selections']), expected)

    def test_moneyline_spread_total_using_final_overtime_score(self):
        for market, line, expected in (
            ('moneyline', None, ('win', 'loss')),
            ('spread', ['-3', '+3'], ('push', 'push')),
            ('spread', ['-3.5', '+3.5'], ('loss', 'win')),
            ('total', '223', ('push', 'push')),
            ('total', '222.5', ('win', 'loss')),
            ('total', '223.5', ('loss', 'win')),
        ):
            with self.subTest(market=market, line=line):
                self.assert_grades(self.grade(market, line), *expected)

    def test_incomplete_and_canceled_states(self):
        for changes in (
            {'gameStatus': 2, 'gameStatusText': 'Q4'},
            {'awayTeam': {'teamTricode': 'LAL'}},
            {'awayTeam': {'teamTricode': 'LAL', 'score': 113}},
            {'awayTeam': {'teamTricode': 'LAL', 'score': 0}},
            {'gameStatusText': 'Suspended'},
            {'gameStatusText': 'Postponed'},
        ):
            with self.subTest(changes=changes):
                self.assert_grades(self.grade(body=box_score(**changes)), 'pending', 'pending')
        for market, line in (('moneyline', None), ('spread', ['-3', '+3']), ('total', '223')):
            self.assert_grades(self.grade(market, line, box_score(gameStatusText='Canceled')),
                               'void', 'void')

    def test_missing_result_and_unverified_or_conflicting_quote(self):
        record = market_quote()
        missing = grade_market([record], 'pin', None)
        self.assertEqual(missing['reason'], 'missing_result')
        self.assert_grades(missing, 'pending', 'pending')
        self.assert_grades(self.grade(overtime_included=False), 'pending', 'pending')
        self.assert_grades(self.grade(period='unknown'), 'pending', 'pending')
        record['event']['participants'][0]['role'] = 'away'
        result = parse_box_score(FIXTURE.read_bytes(), GAME, CAPTURE)
        self.assertEqual(grade_market([record], 'pin', result)['reason'], 'conflicting_participant_roles')

    def test_changed_start_needs_reviewed_source_mappings(self):
        record = market_quote()
        result = parse_box_score(box_score(gameTimeUTC=POSTPONED), GAME, '2026-11-21T04:00:00Z')
        self.assertEqual(grade_market([record], 'pin', result)['reason'], 'different_events')
        review = {'teams': ['LAL', 'LAC'], 'scheduled_starts': [START, POSTPONED],
                  'source_events': [{'source': 'pinnacle', 'source_event_id': 'pinnacle'},
                                    {'source': 'nba', 'source_event_id': GAME}],
                  'evidence': 'Synthetic schedule revision'}
        report = grade_market([record], 'pin', result, event_reviews=[review])
        self.assert_grades(report, 'win', 'loss')

    def test_corrections_are_immutable_and_can_withdraw_a_final(self):
        record = market_quote()
        with tempfile.TemporaryDirectory() as folder:
            store = Path(folder)
            first = record_result(store, FIXTURE.read_bytes(), GAME, CAPTURE)
            self.assertEqual(record_result(store, FIXTURE.read_bytes(), GAME, CAPTURE), first)
            body = box_score(awayTeam={'teamTricode': 'LAL', 'score': 115})
            second = record_result(store, body, GAME, '2026-11-18T04:15:00Z')
            third = record_result(store, box_score(gameStatusText='Suspended'),
                                  GAME, '2026-11-18T04:30:00Z')
            self.assertEqual(second['supersedes_sha256'], sha(encode(first)))
            self.assertEqual((store / 'raw' / (second['response_sha256'] + '.json')).read_bytes(), body)
            self.assertEqual(load_revisions(store, GAME), [first, second, third])
            self.assert_grades(grade_market([record], 'pin', first), 'win', 'loss')
            self.assert_grades(grade_market([record], 'pin', second), 'loss', 'win')
            self.assert_grades(grade_market([record], 'pin', third), 'pending', 'pending')
            with self.assertRaisesRegex(ValueError, 'newer'):
                record_result(store, body, GAME, CAPTURE)
            with self.assertRaisesRegex(ValueError, 'mismatched'):
                record_result(store, body, '0022600002', CAPTURE)
            self.assertEqual(load_revisions(store, GAME), [first, second, third])

    def test_mocked_http_and_offline_cli_grade_from_sqlite(self):
        from contextlib import redirect_stdout
        from io import StringIO

        from results import main

        with tempfile.TemporaryDirectory() as folder:
            store = Path(folder) / 'results'
            database = Path(folder) / 'odds.sqlite'
            with patch('results.urlopen', return_value=BytesIO(FIXTURE.read_bytes())) as request:
                with redirect_stdout(StringIO()):
                    main(['--store', str(store), 'capture', GAME])
                request.assert_called_once_with(
                    f'https://cdn.nba.com/static/json/liveData/boxscore/boxscore_{GAME}.json', timeout=15)
            offline = Path(folder) / 'replayed'
            cmd = [sys.executable, 'results.py', '--store', str(offline)]
            subprocess.run(cmd + ['capture', GAME, '--input', str(FIXTURE), '--observed-at', CAPTURE],
                           check=True, capture_output=True)
            with sqlite3.connect(database) as connection:
                migrate(connection)
                connection.execute('INSERT INTO observations VALUES (?, ?, ?, ?, ?, ?, ?)',
                                   ('pin', 'batch', CAPTURE, 'pinnacle', 'pinnacle', 'unverified',
                                    encode(market_quote()).decode()))
            response = subprocess.run(cmd + ['grade', GAME, 'pin', '--database', str(database),
                                             '--revision', '1'], check=True, capture_output=True)
            self.assert_grades(json.loads(response.stdout), 'win', 'loss')


if __name__ == '__main__':
    unittest.main()
