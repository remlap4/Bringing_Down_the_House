import csv
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import historical_queries
import history
from test_matching import quote


class HistoricalQueryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.archive = self.root / 'archive'
        self.database = self.root / 'odds.sqlite'

    def capture(self, minute, source='draftkings', names=('LA Clippers', 'LA Lakers'),
                *, line=None, event_id=None, previous=None, parser='fixture-v1',
                evidence='tests/fixtures/synthetic-only'):
        record = quote('placeholder', source, names, source_event_id=event_id)
        observed = f'2026-11-17T20:{minute:02}:00+00:00'
        digest = history.identifier(evidence)
        record.update(observed_at_utc=observed, run_id=history.identifier(source, digest, observed))
        record['market'].update(rule_status='unverified', settlement_rule_id=None)
        record['provenance'].update(html_sha256=digest, evidence_path=evidence, parser_version=parser)
        if isinstance(line, list):
            record['market'].update(type='spread', period='full_game', line=line)
        elif line is not None:
            record['market'].update(type='total', period='full_game', line=line)
            for side, outcome in zip(record['selections'], ('over', 'under')):
                side.update(participant_index=None, outcome=outcome)
        record['observation_id'] = history.observation_id(record)
        batch = history.publish_verified_batch(self.archive, 'fixture', [record], 1, [],
                                               supersedes=previous)
        return record['observation_id'], batch.manifest

    def query(self, view, anchor, market='moneyline', *options, succeeds=True):
        result = subprocess.run(
            [sys.executable, historical_queries.__file__, view, anchor, '--market', market,
             '--database', str(self.database), *options], capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0 if succeeds else 1, result.stderr)
        return list(csv.DictReader(io.StringIO(result.stdout))) if succeeds else result.stderr

    def test_prices_coverage_and_gaps_after_offline_rebuild(self):
        outdated, previous = self.capture(1)
        anchor, manifest = self.capture(1, previous=previous, parser='fixture-v2')
        repeated, _ = self.capture(5)
        unrelated, _ = self.capture(3, names=('Boston Celtics', 'Toronto Raptors'), event_id='other')
        other_source, _ = self.capture(2, 'pinnacle', ('Los Angeles Lakers', 'Los Angeles Clippers'))
        history.ingest(self.archive, self.database, rebuild=True)

        prices = self.query('prices', anchor)
        self.assertEqual([row['observation_id'] for row in prices],
                         [anchor, anchor, repeated, repeated, other_source, other_source])
        self.assertEqual(len({row['canonical_event_id'] for row in prices}), 1)
        self.assertEqual(prices[0]['manifest_path'], manifest.relative_to(self.archive).as_posix())
        self.assertEqual(prices[0]['evidence_path'], 'tests/fixtures/synthetic-only')
        self.assertEqual(prices[0]['html_sha256'], history.identifier(prices[0]['evidence_path']))
        self.assertEqual(prices[0]['odds_text'], '+150')
        self.assertIn('missing or superseded', self.query('prices', outdated, succeeds=False))

        coverage = self.query('coverage', other_source)
        self.assertEqual([(row['observation_id'], row['event_observed']) for row in coverage],
                         [(anchor, '1'), (unrelated, '0'), (repeated, '1'), (other_source, '1')])
        gaps = self.query('gaps', anchor, 'moneyline', '--start', '2026-11-17T20:00:00Z',
                          '--end', '2026-11-17T20:05:00Z', '--source', 'draftkings',
                          '--source', 'missing-source')
        self.assertEqual([(row['source'], row['seconds'], row['start_observation_ids'],
                           row['end_observation_ids']) for row in gaps],
                         [('draftkings', '60.0', '', anchor),
                          ('draftkings', '240.0', anchor, repeated),
                          ('missing-source', '300.0', '', '')])
        self.assertIn('require both', self.query('gaps', anchor, succeeds=False))

    def test_movement_resolves_spread_side_and_keeps_sources_separate(self):
        first, _ = self.capture(1, line=['-4.5', '+4.5'])
        self.capture(2, 'pinnacle', line=['-1.5', '+1.5'])
        unchanged, _ = self.capture(3, names=('LA Lakers', 'LA Clippers'), line=['+4.50', '-4.50'])
        changed, _ = self.capture(5, line=['-5', '+5'])
        self.capture(5, line=['-6', '+6'], evidence='tests/fixtures/second-device')
        self.capture(6, line=['-7', '+7'])
        last, _ = self.capture(7, names=('LA Lakers', 'LA Clippers'), line=['+8', '-8'])
        history.ingest(self.archive, self.database)
        rows = self.query('movement', first, 'spread')
        self.assertEqual([(row['line_side'], row['line_delta'], row['current_observation_id'])
                          for row in rows], [('LAC', '-1', last), ('LAL', '1', last)])
        self.assertNotIn(rows[0]['previous_observation_id'], (unchanged, changed))
        self.assertEqual(rows[0]['source'], 'draftkings')

    def test_identity_check_precedes_time_filter(self):
        anchor, _ = self.capture(1)
        self.capture(5, event_id='duplicate-listing')
        history.ingest(self.archive, self.database)
        error = self.query('prices', anchor, 'moneyline', '--end', '2026-11-17T20:02:00Z',
                           succeeds=False)
        self.assertIn('duplicate_source_listing', error)

    def test_total_movement_and_observation_window(self):
        first, _ = self.capture(1, line='219.5')
        second, _ = self.capture(2, line='220')
        third, _ = self.capture(3, line='218.5')
        history.ingest(self.archive, self.database)
        rows = self.query('movement', first, 'total', '--start', '2026-11-17T20:02:00Z')
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]['line_side'], rows[0]['line_delta']), ('total', '-1.5'))
        self.assertEqual((rows[0]['previous_observation_id'], rows[0]['current_observation_id']),
                         (second, third))
        prices = self.query('prices', first, 'total', '--end', '2026-11-17T20:01:00Z')
        self.assertEqual([(row['outcome'], row['participant']) for row in prices],
                         [('over', ''), ('under', '')])


if __name__ == '__main__':
    unittest.main()
