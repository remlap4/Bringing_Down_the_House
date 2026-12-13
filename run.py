"""Collect and store independently verified sportsbook observations."""
import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from time import sleep
from typing import Protocol
from urllib.error import HTTPError
from uuid import uuid4

from history import PublishedBatch, archive_draftkings, ingest
from moneyline_report import report_moneylines
from matching import read_json
from moneyline_contract import fields, require
from pinnacle import PinnacleAdapter
from scraper import URL as DRAFTKINGS_URL, capture_snapshot
from source_probe import transient_navigation_error


class Adapter(Protocol):
    source: str

    def capture(self, snapshot: Path) -> None:
        """Save the evidence needed to validate the capture."""

    def archive(self, snapshot: Path, archive: Path, device: str,
                evidence_path: str) -> PublishedBatch:
        """Validate saved evidence and publish a complete normalized batch."""


class DraftKingsAdapter:
    source = 'draftkings'

    def __init__(self, *, headed, channel, via_home, market='moneyline'):
        self.market = market
        self.options = argparse.Namespace(method='browser', headed=headed,
                                          channel=channel, via_home=via_home, market=market)

    def capture(self, snapshot):
        metadata = capture_snapshot(self.options, snapshot)
        status = metadata['http_status']
        if status is not None and status >= 400:
            raise HTTPError(DRAFTKINGS_URL, status, 'DraftKings capture failed', None, None)

    def archive(self, snapshot, archive, device, evidence_path):
        return archive_draftkings(snapshot, archive, device, evidence_path, market=self.market)


def capture_with_retries(adapter, root, result, retries):
    # Each attempt gets its own evidence directory so a retry preserves failures.
    for attempt in range(retries + 1):
        snapshot = root / 'data' / 'raw' / uuid4().hex / adapter.source
        detail = {'snapshot': str(snapshot)}
        result['snapshot'] = str(snapshot)
        result['attempts'].append(detail)
        try:
            adapter.capture(snapshot)
        except Exception as exc:
            transient = (exc.code in (408, 500, 502, 503, 504) if isinstance(exc, HTTPError)
                         else transient_navigation_error(exc))
            detail.update(status='failed', error=str(exc) or type(exc).__name__,
                          transient=transient)
            if not transient or attempt == retries:
                raise
            delay = 5 * 2 ** attempt
            detail['retry_in_seconds'] = delay
            sleep(delay)
        else:
            detail['status'] = 'completed'
            return snapshot


def collect(adapters, root, archive, database, device, *, saved_snapshot=None,
            retries=0, bracket=False):
    results = []
    captures = [(adapter, 'primary') for adapter in adapters]
    if bracket:
        captures[0] = (adapters[0], 'reference_before')
        captures.append((adapters[0], 'reference_after'))
    for adapter, role in captures:
        result = {'source': adapter.source, 'role': role, 'attempts': []}
        results.append(result)
        phase = 'capture'
        try:
            snapshot = saved_snapshot or capture_with_retries(adapter, root, result, retries)
            result['snapshot'] = str(snapshot)
            evidence_path = (snapshot / 'page.html').relative_to(root).as_posix()
            phase = 'validate_or_archive'
            batch = adapter.archive(snapshot, archive, device, evidence_path)
            result.update(manifest=str(batch.manifest), observations=batch.observations,
                          verified_pregame=batch.verified_pregame, issues=batch.issues)
            phase = 'import'
            ingest(archive, database, manifest_path=batch.manifest)
        except KeyboardInterrupt:
            print(f"{adapter.source}: interrupted during {phase}. "
                  f"Evidence: {result.get('snapshot')}. Manifest: {result.get('manifest')}.",
                  file=sys.stderr)
            raise
        except Exception as exc:
            result.update(status='failed', phase=phase, error=str(exc) or type(exc).__name__)
        else:
            result['status'] = 'completed'
        result['health'] = ('failed' if result['status'] == 'failed' else
                            'degraded' if result['issues'] or not result['verified_pregame'] else
                            'recovered' if len(result['attempts']) > 1 else 'healthy')
    return {'database': str(database), 'sources': results, 'bracket': bracket}


def watch(adapters, root, archive, database, args):
    health = {adapter.source: Counter() for adapter in adapters}
    for number in range(1, args.runs + 1):
        if number > 1:
            sleep(args.interval_seconds)
        report = collect(adapters, root, archive, database, args.device, retries=args.retries)
        for source in report['sources']:
            health[source['source']][source['health']] += 1
        print(json.dumps({'round': number, **report}), flush=True)
    print(json.dumps({'rounds_completed': args.runs, 'source_health': health}), flush=True)
    return int(any(counts['failed'] for counts in health.values()))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    collect_command = commands.add_parser('collect')
    collect_command.add_argument('--source', choices=['draftkings', 'pinnacle'], default='draftkings')
    collect_command.add_argument('--market', choices=['moneyline', 'spread', 'total'], default='moneyline')
    collect_command.add_argument('--snapshot', type=Path, help='Replay a saved source capture offline')
    moneyline_command = commands.add_parser('moneyline', help='Collect both sources and write an audit CSV')
    report_command = commands.add_parser('report', help='Collect and audit one NBA market')
    report_command.add_argument('--market', choices=['moneyline', 'spread', 'total'], required=True)
    report_command.add_argument('--csv', type=Path, required=True)
    report_command.add_argument('--reviews', type=Path)
    watch_command = commands.add_parser('watch', help='Collect both sources for a bounded number of rounds')
    watch_command.add_argument('--market', choices=['moneyline', 'spread', 'total'], required=True)
    watch_command.add_argument('--runs', type=int, required=True, help='Number of rounds (1–100)')
    watch_command.add_argument('--interval-seconds', type=int, default=60,
                               help='Pause between rounds (30–3600, default 60)')
    moneyline_command.add_argument('--csv', type=Path, required=True, help='Path for a new report CSV')
    moneyline_command.add_argument('--reviews', type=Path, help='JSON with reviewed event mappings and rule bindings')
    for command in (moneyline_command, report_command):
        command.add_argument('--bracket-reference', action='store_true',
                             help='Require matching Pinnacle quotes before and after DraftKings')
        command.add_argument('--recheck-entry', action='store_true',
                             help='Capture DraftKings again after recording new paper signals')
        command.add_argument('--paper-ledger', type=Path, help='Record qualifying forward paper signals')
    for command in (collect_command, moneyline_command, report_command, watch_command):
        command.add_argument('--retries', type=int, default=0,
                             help='Retries per transient capture failure (0–2)')
        command.add_argument('--sport', choices=['nba'], required=True)
        command.add_argument('--device', default='local', help='Non-sensitive capture device label')
        command.add_argument('--archive', type=Path, default=Path('archive'))
        command.add_argument('--database', type=Path, default=Path('data/local/odds.sqlite'))
        command.add_argument('--headless', action='store_true')
        command.add_argument('--channel', choices=['chrome', 'msedge'])
        command.add_argument('--via-home', action='store_true', help='Follow DraftKings’ NBA link from its homepage')
    args = parser.parse_args(argv)
    command = {'moneyline': moneyline_command, 'collect': collect_command,
               'report': report_command, 'watch': watch_command}[args.command]
    if not args.device.strip():
        command.error('--device must contain a non-whitespace character')
    if not 0 <= args.retries <= 2:
        command.error('--retries must be between 0 and 2')
    if args.command == 'watch' and not (1 <= args.runs <= 100 and 30 <= args.interval_seconds <= 3600):
        command.error('--runs must be 1–100 and --interval-seconds must be 30–3600')
    if args.retries and getattr(args, 'snapshot', None):
        command.error('--retries cannot be used with --snapshot')
    root = Path.cwd()
    os.environ.setdefault('PLAYWRIGHT_BROWSERS_PATH', str(Path(__file__).resolve().parent / '.browsers'))
    if args.command in ('moneyline', 'report', 'watch'):
        market = getattr(args, 'market', 'moneyline')
        archive, database = args.archive.resolve(), args.database.resolve()
        adapters = [
            PinnacleAdapter(headed=not args.headless, channel=args.channel, market=market),
            DraftKingsAdapter(headed=not args.headless, channel=args.channel, via_home=args.via_home, market=market),
        ]
        if args.command == 'watch':
            return watch(adapters, root, archive, database, args)
        try:
            reviews = read_json(args.reviews) if args.reviews else {'events': [], 'rule_bindings': []}
            fields(reviews, 'events rule_bindings', 'matching reviews')
            require(all(isinstance(value, list) for value in reviews.values()), 'Expected review lists')
            output = args.csv.resolve()
            require(not output.exists(), f'Report path already exists: {output}')
            require(output != database, 'Report and database paths must differ')
            ledger = args.paper_ledger.resolve() if args.paper_ledger else None
            require(not args.recheck_entry or ledger, '--recheck-entry requires --paper-ledger')
            if ledger:
                require(not args.retries and not args.bracket_reference,
                        'Paper ledger requires the unbracketed zero-retry protocol')
                require(ledger not in (database, output), 'Paper ledger requires a separate database path')
            collection = collect(adapters, root, archive, database, args.device,
                                 retries=args.retries, bracket=args.bracket_reference)
            def recapture():
                return collect([adapters[1]], root, archive, database, args.device)['sources'][0]

            return report_moneylines(collection, archive, output, reviews, market=market,
                                     ledger=ledger, recapture=recapture if args.recheck_entry else None)
        except (ValueError, OSError, sqlite3.Error) as exc:
            print(f'Market report error: {exc}', file=sys.stderr)
            return 1
    snapshot = args.snapshot.resolve() if args.snapshot else None
    if snapshot and not snapshot.is_relative_to(root):
        command.error('--snapshot requires a capture directory under the repository root')
    if args.source == 'pinnacle':
        if args.via_home:
            command.error('--via-home is only supported for DraftKings')
        adapter = PinnacleAdapter(headed=not args.headless, channel=args.channel, market=args.market)
    else:
        adapter = DraftKingsAdapter(headed=not args.headless, channel=args.channel,
                                    via_home=args.via_home, market=args.market)
    report = collect([adapter], root, args.archive.resolve(), args.database.resolve(), args.device,
                     saved_snapshot=snapshot, retries=args.retries)
    print(json.dumps(report, indent=2))
    return int(any(source['status'] == 'failed' for source in report['sources']))


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print('Collection canceled. Complete manifests remain available for ingestion.', file=sys.stderr)
        raise SystemExit(130)
