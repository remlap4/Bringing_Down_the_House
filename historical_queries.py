"""Export offline NBA event history from an ingested SQLite archive."""
import argparse
from collections import defaultdict
from contextlib import closing
import csv
import json
from pathlib import Path
import sqlite3
import sys

from history import archive_paths
from matching import NBAEventMatcher, alias_key, read_json, schedule_key
from moneyline_contract import fields, require, signed_spread, timestamp, total_line


EVIDENCE = ('batch_id', 'observation_id', 'run_id', 'observed_at_utc', 'source_event_id',
            'source_url', 'capture_started_at_utc', 'evidence_path', 'html_sha256', 'manifest_path')
IDENTITY = ('canonical_event_id', 'source', 'market_type')


def evidence(record, batch_id):
    manifest = {**record, 'batch_id': batch_id}
    return (batch_id, record['observation_id'], record['run_id'], record['observed_at_utc'],
            record['event']['source_event_id'], record['source_url'],
            record['provenance']['capture_started_at_utc'],
            record['provenance']['evidence_path'], record['provenance']['html_sha256'],
            archive_paths(manifest)[1].as_posix())


def read_observations(database):
    uri = database.resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        return [(batch, json.loads(payload)) for batch, payload in connection.execute("""
            SELECT batch_id, payload FROM observations
            WHERE observation_id NOT IN (SELECT supersedes_observation_id FROM observation_supersessions)
            ORDER BY source, batch_id, observation_id
        """)]


def price_rows(sightings, matcher):
    for batch, record in sightings:
        market = record['market']
        event = record['event']
        for selection in record['selections']:
            index = selection['participant_index']
            name = event['participants'][index]['source_name'] if index is not None else None
            line = market['line'][index] if market['type'] == 'spread' else market['line']
            yield (*evidence(record, batch), record['bookmaker'], event['scheduled_start_utc'],
                   market['period'], market['rule_status'], name,
                   matcher.aliases.get(alias_key(name)) if name else None,
                   selection.get('outcome'), selection['source_selection_id'], line,
                   selection['odds_text'], selection['decimal_odds'], selection['status'])


def coverage_rows(captures):
    for batch, records in captures.items():
        # An uncovered batch references a representative archived observation.
        record, observed = max(records, key=lambda pair: pair[1])
        yield (*evidence(record, batch), len(records), int(observed))


def gap_rows(sightings, start, end):
    # Keep all evidence IDs at a boundary without counting simultaneous captures twice.
    boundaries = {start: [], end: []}
    for _, record in sightings:
        when = timestamp(record['observed_at_utc'], 'observation time')
        boundaries.setdefault(when, []).append(record['observation_id'])
    ordered = sorted(boundaries)
    for left, right in zip(ordered, ordered[1:]):
        yield (left.isoformat(), right.isoformat(), (right - left).total_seconds(),
               ' '.join(sorted(boundaries[left])), ' '.join(sorted(boundaries[right])))


def line_context(record):
    market = record['market']
    return (record['bookmaker'], schedule_key(record['event']['scheduled_start_utc']),
            record['provenance']['region'], market['period'], market['overtime_included'],
            market['settlement_rule_id'], market['rule_status'])


def line_values(record, matcher):
    market = record['market']
    if market['type'] == 'total':
        return {'total': total_line(market['line'])}
    return {matcher.aliases[alias_key(team['source_name'])]: signed_spread(line)
            for team, line in zip(record['event']['participants'], market['line'])}


def movement_rows(sightings, matcher):
    captures = defaultdict(list)
    for batch, record in sightings:
        captures[timestamp(record['observed_at_utc'], 'observation time')].append((batch, record))
    ordered = sorted(captures)
    for left, right in zip(ordered, ordered[1:]):
        # A tied instant has no reliable ordering. Avoid comparisons across it as well.
        if len(captures[left]) != 1 or len(captures[right]) != 1:
            continue
        before_batch, before = captures[left][0]
        after_batch, after = captures[right][0]
        if line_context(before) != line_context(after):
            continue
        old = line_values(before, matcher)
        new = line_values(after, matcher)
        for side in sorted(old):
            if old[side] != new[side]:
                yield (side, old[side], new[side], new[side] - old[side],
                       *evidence(before, before_batch), *evidence(after, after_batch))


HEADERS = {
    'prices': (*EVIDENCE, 'bookmaker', 'scheduled_start_utc', 'period', 'rule_status',
               'participant', 'canonical_team_id', 'outcome', 'source_selection_id', 'line',
               'odds_text', 'decimal_odds', 'selection_status'),
    'coverage': (*EVIDENCE, 'archived_observation_count', 'event_observed'),
    'gaps': ('interval_start_utc', 'interval_end_utc', 'seconds',
             'start_observation_ids', 'end_observation_ids'),
    'movement': ('line_side', 'previous_line', 'current_line', 'line_delta',
                 *(f'previous_{column}' for column in EVIDENCE),
                 *(f'current_{column}' for column in EVIDENCE)),
}


def export_query(database, output, view, anchor_id, market, *, sources=(), start=None,
                 end=None, event_reviews=()):
    require(start is None or end is None or start < end, 'Start must precede end')
    require(view != 'gaps' or (start is not None and end is not None),
            'Gaps require both --start and --end')
    require(view != 'movement' or market != 'moneyline', 'Moneylines have prices but no line')
    rows = read_observations(database)
    anchor = next((record for _, record in rows if record['observation_id'] == anchor_id), None)
    require(anchor is not None, 'Anchor observation is missing or superseded')
    # Resolve against the full active archive before applying any report filters.
    matcher = NBAEventMatcher((record for _, record in rows), event_reviews)
    event, reason = matcher.resolve(anchor)
    require(event is not None, f'Cannot resolve anchor event: {reason}')

    by_source = defaultdict(list)
    selected_sources = set(sources) or {record['source'] for _, record in rows}
    for batch, record in rows:
        source = record['source']
        if source not in selected_sources or record['market']['type'] != market:
            continue
        when = timestamp(record['observed_at_utc'], 'observation time')
        if (start is None or start <= when) and (end is None or when <= end):
            by_source[source].append((when, batch, record))

    writer = csv.writer(output, lineterminator='\n')
    writer.writerow((*IDENTITY, *HEADERS[view]))
    for source in sorted(selected_sources):
        captures = defaultdict(list)
        sightings = []
        for _, batch, record in sorted(by_source[source],
                                       key=lambda row: (row[0], row[1], row[2]['observation_id'])):
            resolved, _ = matcher.resolve(record)
            observed = resolved is not None and resolved.canonical_id == event.canonical_id
            captures[batch].append((record, observed))
            if observed:
                sightings.append((batch, record))
        if view == 'prices':
            results = price_rows(sightings, matcher)
        elif view == 'coverage':
            results = coverage_rows(captures)
        elif view == 'gaps':
            results = gap_rows(sightings, start, end)
        else:
            results = movement_rows(sightings, matcher)
        for result in results:
            writer.writerow((event.canonical_id, source, market, *result))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('view', choices=HEADERS)
    parser.add_argument('observation_id', help='An active observation ID for the event')
    parser.add_argument('--market', required=True, choices=('moneyline', 'spread', 'total'))
    parser.add_argument('--database', type=Path, default=Path('data/local/odds.sqlite'))
    parser.add_argument('--source', action='append', default=[], help='Limit to this source (repeatable)')
    parser.add_argument('--start', help='Inclusive UTC observation time')
    parser.add_argument('--end', help='Inclusive UTC observation time')
    parser.add_argument('--reviews', type=Path, help='Matching reviews JSON with optional event mappings')
    args = parser.parse_args()
    try:
        reviews = read_json(args.reviews) if args.reviews else {'events': [], 'rule_bindings': []}
        fields(reviews, 'events rule_bindings', 'matching reviews')
        require(all(isinstance(value, list) for value in reviews.values()), 'Expected review lists')
        sys.stdout.reconfigure(encoding='utf-8', newline='')
        export_query(args.database, sys.stdout, args.view, args.observation_id, args.market,
                     sources=args.source, start=timestamp(args.start, 'start', nullable=True),
                     end=timestamp(args.end, 'end', nullable=True), event_reviews=reviews['events'])
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.exit(1, f'Historical query error: {exc}\n')


if __name__ == '__main__':
    main()
