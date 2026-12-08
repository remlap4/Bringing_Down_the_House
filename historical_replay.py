"""Replay the NBA core EV evaluator offline and save a JSONL decision audit."""
import argparse
from collections import defaultdict
from contextlib import closing
from itertools import groupby
import json
from pathlib import Path
import sqlite3

from history import atomic_publish, encode
import matching
from moneyline_contract import fields, require, timestamp
from moneyline_ev import (
    MAX_AGE_SECONDS, MAX_SKEW_SECONDS, METHOD, MIN_EV, RESEARCH_BASELINE,
    evaluate_market, quote_provenance,
)


CANDIDATE = 'draftkings'
REFERENCE = 'pinnacle'
MARKETS = ('moneyline', 'spread', 'total')
DUPLICATE_POLICY = 'first-qualifying-per-event-market-type-outcome-v1'


def original_observations(database, market):
    # Replacement parses share the original capture time. The archive does not
    # timestamp their publication, so replay cannot safely make them visible.
    uri = database.resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        rows = connection.execute("""
            SELECT odds.payload FROM observations AS odds
            JOIN imports AS batch USING (batch_id)
            WHERE batch.supersedes_batch_id IS NULL AND odds.source IN (?, ?)
              AND json_extract(odds.payload, '$.market.type') = ?
        """, (CANDIDATE, REFERENCE, market))
        observations = [json.loads(payload) for (payload,) in rows]
    return sorted(observations, key=lambda row: (observation_time(row), row['observation_id']))


def observation_time(row):
    return timestamp(row['observed_at_utc'], 'observation time')


def replay(database, market, reviews, *, start=None, end=None):
    require(market in MARKETS, 'Unsupported market')
    start = timestamp(start, 'window start', nullable=True)
    end = timestamp(end, 'window end', nullable=True)
    require(start is None or end is None or start <= end, 'Window start must precede or equal end')
    fields(reviews, 'events rule_bindings', 'matching reviews')
    require(all(isinstance(value, list) for value in reviews.values()), 'Expected review lists')
    team_aliases = matching.read_json(matching.CONFIG / 'nba_teams.json')
    settlement_registry = matching.read_json(matching.CONFIG / 'settlement_rules.json')
    settings = {
        'market': market, 'max_age_seconds': MAX_AGE_SECONDS,
        'max_skew_seconds': MAX_SKEW_SECONDS, 'min_ev': MIN_EV,
        'team_aliases': team_aliases, 'settlement_registry': settlement_registry,
        'event_reviews': reviews['events'], 'rule_bindings': reviews['rule_bindings'],
    }
    # Validate fixed review inputs even for an empty decision window.
    matching.NBAEventMatcher((), reviews['events'], team_aliases=team_aliases)
    matching.SettlementRules(reviews['rule_bindings'], registry=settlement_registry)
    yield {
        'row_type': 'configuration', 'replay_version': 1, 'baseline': RESEARCH_BASELINE,
        'method': METHOD, 'candidate_source': CANDIDATE, 'reference_source': REFERENCE,
        'start_utc': start.isoformat() if start else None, 'end_utc': end.isoformat() if end else None,
        'bracket_reference': False, 'observation_policy': 'original-capture-v1',
        'duplicate_policy': DUPLICATE_POLICY, **settings,
    }

    visible = []
    latest_candidates = {}
    counted = set()
    for decision_time, batch in groupby(original_observations(database, market), observation_time):
        if end is not None and decision_time > end:
            break
        # Reveal simultaneous captures together before evaluating any listing.
        # Keep earlier observations for the matcher's schedule/conflict checks.
        new_candidates = defaultdict(list)
        for record in batch:
            visible.append(record)
            if record['source'] == CANDIDATE:
                new_candidates[record['event']['source_event_id']].append(record)
        latest_candidates.update(new_candidates)
        latest_candidates = {
            event: records for event, records in latest_candidates.items()
            if (decision_time - observation_time(records[0])).total_seconds() <= MAX_AGE_SECONDS
        }
        if start is not None and decision_time < start:
            continue
        for event, candidates in sorted(latest_candidates.items()):
            decision = evaluate_market(visible, CANDIDATE, event, REFERENCE,
                                       as_of_utc=decision_time.isoformat(), **settings)
            for signal in decision['signals']:
                key = (decision['canonical_event_id'], market, signal['outcome'])
                signal['evaluation_status'] = 'duplicate' if key in counted else 'first'
                counted.add(key)
            yield {
                'row_type': 'decision', 'market': market, **decision,
                'candidate_observations': [quote_provenance(record, decision_time)
                                           for record in candidates],
            }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, default=Path('data/local/odds.sqlite'))
    parser.add_argument('--market', choices=MARKETS, required=True)
    parser.add_argument('--output', type=Path, required=True, help='New JSONL audit file')
    parser.add_argument('--start', help='Inclusive decision window start (UTC)')
    parser.add_argument('--end', help='Inclusive decision window end (UTC)')
    parser.add_argument('--reviews', type=Path, help='JSON with reviewed event mappings and rule bindings')
    args = parser.parse_args(argv)
    try:
        reviews = matching.read_json(args.reviews) if args.reviews else {'events': [], 'rule_bindings': []}
        data = b''.join(map(encode, replay(args.database, args.market, reviews,
                                          start=args.start, end=args.end)))
        atomic_publish(args.output, data, exclusive=True)
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f'{exc}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
