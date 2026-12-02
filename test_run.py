from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
import csv
import io
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

import history
import run
import test_scraper


class CollectionTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.archive = self.root / 'archive'
        self.database = self.root / 'data/local/odds.sqlite'
        event = test_scraper.EventTests()
        self.page = MagicMock()
        self.page.goto.return_value.status = 200
        self.page.url = test_scraper.URL
        self.page.evaluate.return_value = {
            'html': event.fixture(event.start()),
            'text': ('OKC Thunder\nAT\nCLE Cavaliers\n+100\n+100\n+150\n'
                     '+100\n+100\n−179\nToday 7:40 PM\nMore Bets'),
            'captured_at': event.meta['captured_at_utc'],
            'timezone': event.meta['browser_timezone'],
        }
        self.page.screenshot.return_value = b'mocked screenshot'
        browser = MagicMock()
        browser.new_page.return_value = self.page
        playwright = MagicMock()
        playwright.__enter__.return_value.chromium.launch.return_value = browser
        self.patch_for_test('playwright.sync_api.sync_playwright', return_value=playwright)
        self.patch_for_test('scraper.utc_now', return_value='2026-11-07T22:59:00Z')

    def patch_for_test(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def run_cli(self, *options):
        stdout = io.StringIO()
        with (patch('run.Path.cwd', return_value=self.root),
              patch.dict(run.os.environ), redirect_stdout(stdout)):
            code = run.main(['collect', '--sport', 'nba', '--archive', str(self.archive),
                             '--database', str(self.database), '--headless', *options])
        return code, json.loads(stdout.getvalue())['sources'][0]

    def test_collect_validates_publishes_and_imports_own_batch(self):
        broken = self.archive / 'runs/2026/11/06/unrelated.json'
        broken.parent.mkdir(parents=True)
        broken.write_text('{}', encoding='utf-8')
        code, result = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['observations'], 1)
        self.assertEqual(result['verified_pregame'], 1)
        manifest, _, records = history.load_batch(self.archive, Path(result['manifest']))
        self.assertEqual(manifest['row_count'], 1)
        evidence = records[0]['provenance']['evidence_path']
        self.assertEqual(self.root / evidence, Path(result['snapshot']) / 'page.html')
        self.assertTrue((self.root / evidence).is_file())
        with sqlite3.connect(self.database) as connection:
            self.assertEqual(connection.execute('SELECT batch_id FROM imports').fetchall(),
                             [(manifest['batch_id'],)])

    def spread_evidence(self):
        captured = self.page.evaluate.return_value
        captured['html'] = captured['html'].replace(
            '<span data-testid="button-odds-market-board">−103</span>',
            '<span data-testid="button-points-market-board">+3.5</span>'
            '<span data-testid="button-odds-market-board">−103</span></button>'
            '<button data-testid="component-builder-market-button-34936963-0HC87027629N350_1">'
            '<span data-testid="button-points-market-board">-3.5</span>'
            '<span data-testid="button-odds-market-board">−115</span>')
        captured['text'] = ('OKC Thunder\nAT\nCLE Cavaliers\nSpread\nTotal\nMoneyline\n'
                            '+3.5\n−103\nO\n221.5\n−110\n+150\n'
                            '-3.5\n−115\nU\n221.5\n−110\n−179\nToday 7:40 PM\nMore Bets')
        return captured

    def total_evidence(self):
        captured = self.spread_evidence()
        # Synthetic totals use the observed O/U labels and dedicated market code.
        buttons = ''.join(
            f'<button data-testid="component-builder-market-button-34936963-0OUfixture{side}">'
            f'<span data-testid="button-title-market-board">{side}</span>'
            '<span data-testid="button-points-market-board">221.5</span>'
            '<span data-testid="button-odds-market-board">−110</span></button>'
            for side in ('O', 'U'))
        # Insert within the event card, alongside the existing price buttons.
        captured['html'] = captured['html'].replace(
            '<button data-testid="component-builder-market-button-34936963-0HC',
            buttons + '<button data-testid="component-builder-market-button-34936963-0HC', 1)
        return captured

    def test_collect_total_archives_and_exports_outcomes_without_team_mapping(self):
        self.total_evidence()
        code, report = self.run_cli('--market', 'total')
        self.assertEqual(code, 0, report)
        _, _, (record,) = history.load_batch(self.archive, Path(report['manifest']))
        self.assertEqual(record['market']['line'], '221.5')
        self.assertEqual([s['outcome'] for s in record['selections']], ['over', 'under'])
        self.assertTrue(all(s['participant_index'] is None for s in record['selections']))
        output = io.StringIO()
        history.export_csv(self.database, output)
        rows = list(csv.DictReader(io.StringIO(output.getvalue())))
        self.assertEqual({r['outcome'] for r in rows}, {'over', 'under'})
        self.assertTrue(all(r['total_line'] == '221.5' and r['participant'] == '' for r in rows))

    def test_total_rejects_reversed_labels_and_changed_visible_lines(self):
        for change in ('label', 'line', 'unavailable'):
            with self.subTest(change=change):
                event = test_scraper.EventTests()
                self.page.evaluate.return_value['html'] = event.fixture(event.start())
                captured = self.total_evidence()
                if change == 'label':
                    captured['html'] = captured['html'].replace('>O</span>', '>U</span>')
                elif change == 'line':
                    captured['text'] = captured['text'].replace('221.5', '222.5')
                else:
                    captured['html'] = captured['html'].replace('button data-testid="component-builder-market-button-34936963-0OU', 'button disabled data-testid="component-builder-market-button-34936963-0OU')
                code, report = self.run_cli('--market', 'total')
                self.assertEqual(code, 1, report)
                self.assertFalse(self.archive.exists())

    def test_collect_spread_preserves_paired_lines_in_history(self):
        self.spread_evidence()
        code, result = self.run_cli('--market', 'spread')
        self.assertEqual((code, result['verified_pregame']), (0, 1))
        snapshot = result['snapshot']
        self.assertEqual(self.run_cli('--snapshot', snapshot)[0], 0)
        with sqlite3.connect(self.database) as connection:
            rows = [json.loads(payload) for (payload,) in connection.execute('SELECT payload FROM observations')]
        spread = next(record for record in rows if record['market']['type'] == 'spread')
        self.assertEqual(len(rows), 2)
        self.assertEqual(spread['market']['line'], ['+3.5', '-3.5'])
        self.assertEqual([(side['participant_index'], side['odds_text']) for side in spread['selections']],
                         [(0, '−103'), (1, '−115')])
        self.assertEqual(history.check_archive(self.archive)['batches'], 2)
        output = io.StringIO()
        history.export_csv(self.database, output)
        exported = {row['participant']: row['spread_line'] for row in csv.DictReader(io.StringIO(output.getvalue()))
                    if row['market_type'] == 'spread'}
        self.assertEqual(exported, {'OKC Thunder': '+3.5', 'CLE Cavaliers': '-3.5'})

    def test_collect_accepts_integer_spreads(self):
        captured = self.spread_evidence()
        for key in ('html', 'text'):
            captured[key] = captured[key].replace('+3.5', '+3').replace('-3.5', '-3')
        code, result = self.run_cli('--market', 'spread')
        self.assertEqual(code, 0, result)
        _, _, (record,) = history.load_batch(self.archive, Path(result['manifest']))
        self.assertEqual(record['market']['line'], ['+3', '-3'])

    def test_collect_spread_rejects_reversed_and_noncomplementary_lines(self):
        for value, message in [('-3.5', 'visible spread'), ('+4.5', 'exact opposites')]:
            with self.subTest(value=value):
                captured = self.spread_evidence()
                if value == '-3.5':
                    captured['text'] = captured['text'].replace('+3.5', 'FIRST').replace(
                        '-3.5', '+3.5').replace('FIRST', '-3.5')
                else:
                    captured['html'] = captured['html'].replace('+3.5', value)
                    captured['text'] = captured['text'].replace('+3.5', value)
                code, result = self.run_cli('--market', 'spread')
                self.assertEqual(code, 1)
                self.assertIn(message, result['error'])
                self.assertFalse(self.archive.exists())
                # Restore the base HTML before building another variant.
                event = test_scraper.EventTests()
                captured['html'] = event.fixture(event.start())

    def test_capture_failure_is_isolated(self):
        failed = MagicMock(source='broken')
        failed.capture.side_effect = TimeoutError('navigation timed out')
        draftkings = run.DraftKingsAdapter(headed=False, channel=None, via_home=False)
        results = run.collect([failed, draftkings], self.root, self.archive, self.database,
                              'test')['sources']
        self.assertEqual([result['status'] for result in results], ['failed', 'completed'])
        self.assertEqual(results[0]['phase'], 'capture')
        self.assertIn('navigation timed out', results[0]['error'])
        failed.archive.assert_not_called()
        self.assertEqual(len(list((self.archive / 'runs').rglob('*.json'))), 1)

    def test_failed_validation_leaves_evidence_but_no_batch(self):
        self.page.evaluate.return_value['text'] = self.page.evaluate.return_value['text'].replace(
            '+150', '+160')
        code, result = self.run_cli()
        self.assertEqual(code, 1)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['phase'], 'validate_or_archive')
        self.assertIn('differ from parsed', result['error'])
        self.assertTrue((Path(result['snapshot']) / 'visible.txt').is_file())
        self.assertFalse(self.archive.exists())
        self.assertFalse(self.database.exists())

    def test_http_failure_with_parseable_evidence_does_not_publish(self):
        self.page.goto.return_value.status = 503
        code, result = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn('503', result['error'])
        self.assertFalse(self.archive.exists())

    def test_transient_http_recovery_preserves_failed_evidence(self):
        self.page.goto.side_effect = [MagicMock(status=503), MagicMock(status=200)]
        with patch('run.sleep') as pause:
            code, result = self.run_cli('--retries', '2')
        self.assertEqual((code, result['health']), (0, 'recovered'))
        failed, successful = result['attempts']
        self.assertNotEqual(failed['snapshot'], successful['snapshot'])
        self.assertTrue((Path(failed['snapshot']) / 'page.html').is_file())
        self.assertIn('503', failed['error'])
        pause.assert_called_once_with(5)
        self.assertEqual(history.check_archive(self.archive)['batches'], 1)

    def test_retry_budget_and_nonretryable_layout_or_http_failure(self):
        with patch('run.sleep') as pause:
            self.page.goto.side_effect = TimeoutError('navigation timed out')
            code, result = self.run_cli('--retries', '2')
            self.assertEqual((code, result['health'], len(result['attempts'])), (1, 'failed', 3))
            self.assertEqual([call.args[0] for call in pause.call_args_list], [5, 10])
            pause.reset_mock()
            self.page.goto.side_effect = None
            self.page.goto.return_value.status = 429
            code, result = self.run_cli('--retries', '2')
            self.assertEqual((code, len(result['attempts'])), (1, 1))
            self.page.goto.return_value.status = 200
            html = self.page.evaluate.return_value['html']
            self.page.evaluate.return_value['html'] = '<html>Changed layout</html>'
            code, result = self.run_cli('--retries', '2')
            self.assertEqual((code, result['phase'], len(result['attempts'])),
                             (1, 'validate_or_archive', 1))
            self.assertIn('NBA heading missing', result['error'])
            pause.assert_not_called()
        self.assertFalse(self.archive.exists())
        self.page.evaluate.return_value['html'] = html
        self.assertEqual(self.run_cli()[0], 0)

    def test_watch_emits_bounded_rounds_and_continues_after_failed_source(self):
        pinnacle = MagicMock(source='pinnacle')
        pinnacle.capture.side_effect = TimeoutError('navigation timed out')
        draftkings = run.DraftKingsAdapter(headed=False, channel=None, via_home=False)
        original = draftkings.capture

        def capture(snapshot):
            # A later capture of identical prices must create a new observation.
            seconds = self.page.goto.call_count
            self.page.evaluate.return_value['captured_at'] = f'2026-11-07T23:00:0{seconds}Z'
            original(snapshot)

        stdout = io.StringIO()
        with (patch('run.Path.cwd', return_value=self.root),
              patch('run.PinnacleAdapter', return_value=pinnacle),
              patch('run.DraftKingsAdapter', return_value=draftkings),
              patch.object(draftkings, 'capture', side_effect=capture),
              patch('run.sleep') as pause, redirect_stdout(stdout)):
            code = run.main(['watch', '--sport', 'nba', '--market', 'moneyline', '--runs', '2',
                             '--archive', str(self.archive), '--database', str(self.database)])
        first, second, summary = map(json.loads, stdout.getvalue().splitlines())
        self.assertEqual(code, 1)
        self.assertEqual([first['round'], second['round']], [1, 2])
        self.assertEqual(summary, {'rounds_completed': 2,
                                  'source_health': {'pinnacle': {'failed': 2},
                                                    'draftkings': {'healthy': 2}}})
        pause.assert_called_once_with(60)
        self.assertEqual(pinnacle.capture.call_count, 2)
        self.assertEqual(history.check_archive(self.archive)['batches'], 2)

    def test_concurrent_snapshot_replays_share_archive_and_database(self):
        adapter = run.DraftKingsAdapter(headed=False, channel=None, via_home=False)
        snapshots = [self.root / 'capture-1', self.root / 'capture-2']
        for index, snapshot in enumerate(snapshots):
            self.page.evaluate.return_value['captured_at'] = f'2026-11-07T23:00:0{index}Z'
            adapter.capture(snapshot)

        def replay(snapshot):
            return run.collect([adapter], self.root, self.archive, self.database,
                               'test', saved_snapshot=snapshot)['sources'][0]

        with ThreadPoolExecutor(max_workers=3) as workers:
            reports = list(workers.map(replay, [*snapshots, snapshots[0]]))
        self.assertEqual([report['status'] for report in reports], ['completed'] * 3, reports)
        self.assertEqual(reports[0]['manifest'], reports[2]['manifest'])
        self.assertEqual(history.check_archive(self.archive)['batches'], 2)
        with sqlite3.connect(self.database) as connection:
            self.assertEqual(history.database_summary(connection)['observations']['count'], 2)

    def test_via_home_checks_target_response(self):
        navigation = self.page.expect_navigation.return_value.__enter__.return_value
        navigation.value.status = 503
        code, result = self.run_cli('--via-home')
        self.assertEqual(code, 1)
        self.assertIn('503', result['error'])
        self.assertFalse(self.archive.exists())

    def test_interrupt_before_manifest_leaves_only_an_ignored_orphan(self):
        publish = history.atomic_publish

        def interrupt_manifest(path, data):
            if path.suffix == '.json':
                raise KeyboardInterrupt
            publish(path, data)

        diagnostic = io.StringIO()
        with (patch.object(history, 'atomic_publish', side_effect=interrupt_manifest),
              redirect_stderr(diagnostic)):
            with self.assertRaises(KeyboardInterrupt):
                self.run_cli()
        self.assertEqual(len(list(self.archive.rglob('*.jsonl'))), 1)
        self.assertFalse(list(self.archive.rglob('*.json')))
        self.assertFalse(self.database.exists())
        self.assertEqual(history.ingest(self.archive, self.database)['imports']['count'], 0)
        self.assertIn('interrupted during validate_or_archive', diagnostic.getvalue())
        snapshot, = (self.root / 'data/raw').glob('*/draftkings')
        self.assertEqual(self.run_cli('--snapshot', str(snapshot))[0], 0)
        self.assertEqual(history.check_archive(self.archive)['batches'], 1)

    def test_import_failure_reports_the_recoverable_manifest(self):
        with patch('run.ingest', side_effect=sqlite3.OperationalError('database unavailable')):
            code, result = self.run_cli()
        self.assertEqual(code, 1)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['phase'], 'import')
        self.assertTrue(Path(result['manifest']).is_file())
        self.assertEqual(history.ingest(self.archive, self.database)['imports']['count'], 1)

    def test_same_document_navigation_still_waits_for_prices(self):
        self.page.expect_navigation.return_value.__enter__.return_value.value = None
        code, report = self.run_cli('--via-home')
        self.assertEqual(code, 0)
        self.assertEqual(report['verified_pregame'], 1)
        self.page.locator.return_value.first.wait_for.assert_called_once_with(
            state='attached', timeout=30000)


if __name__ == '__main__':
    unittest.main()
