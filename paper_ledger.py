"""Record forward paper signals and export their observed closing references."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
from itertools import groupby
import json
from pathlib import Path
import sqlite3

from historical_replay import original_observations, observation_time
from history import atomic_publish, encode
from matching import inspect_pair, read_json
from moneyline_contract import fields, require, string, timestamp
from moneyline_ev import RESEARCH_BASELINE, quote_provenance


POLICY = 'nba-core-paper-v1'
MAX_CLOSE_GAP_SECONDS = 300


def record_signals(path, decisions, settings):
    inserted = []
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS paper_signals_v1 (
                policy TEXT NOT NULL,
                event TEXT NOT NULL,
                market TEXT NOT NULL,
                outcome TEXT NOT NULL,
                payload TEXT NOT NULL,
                PRIMARY KEY (policy, event, market, outcome)
            )
        """)
        # Take the writer lock before stamping entries so lock contention cannot
        # turn a pre-start decision into a retroactively recorded signal.
        connection.execute('BEGIN IMMEDIATE')
        for decision, candidate in decisions:
            recorded = datetime.now(timezone.utc)
            start = timestamp(decision['scheduled_start_utc'], 'scheduled start')
            age = (recorded - observation_time(candidate)).total_seconds()
            reference_age = (recorded - observation_time(decision['reference'])).total_seconds()
            as_of = timestamp(decision['as_of_utc'], 'decision time')
            if (not as_of <= recorded < start or not 0 <= age <= decision['max_age_seconds']
                    or not 0 <= reference_age <= decision['max_age_seconds']):
                continue
            for estimate in decision['signals']:
                payload = {
                    'policy': POLICY, 'baseline': RESEARCH_BASELINE,
                    'recorded_at_utc': recorded.isoformat(),
                    'market': candidate['market']['type'],
                    'configuration': settings,
                    'decision': {key: value for key, value in decision.items()
                                 if key not in ('signals', 'estimates')},
                    'candidate_record': candidate,
                    'signal': estimate,
                    'entry': {
                        'hypothetical_decimal_odds': estimate['candidate_selection']['decimal_odds'],
                        'availability': 'observed_only',
                        'independent_recheck': 'not_performed',
                        'recheck_rule': 'same_available_selection_at_same_or_better_odds_before_start',
                    },
                }
                cursor = connection.execute("""
                    INSERT INTO paper_signals_v1 VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT (policy, event, market, outcome) DO NOTHING
                """, (POLICY, decision['canonical_event_id'], payload['market'],
                      estimate['outcome'], encode(payload).decode('utf-8')))
                if cursor.rowcount:
                    inserted.append(payload)
    return inserted


def check_price(entry, records, now):
    original = entry['candidate_record']
    event = original['event']
    matches = [row for row in records if row['source'] == original['source']
               and row['bookmaker'] == original['bookmaker']
               and row['event']['source_event_id'] == event['source_event_id']
               and row['market']['type'] == entry['market']]
    if len(matches) != 1:
        return ('ambiguous' if matches else 'missing'), None
    row, = matches
    observed = observation_time(row)
    start = timestamp(entry['decision']['scheduled_start_utc'], 'start')
    recorded = timestamp(entry['recorded_at_utc'], 'recorded')
    began = timestamp(row['provenance']['capture_started_at_utc'], 'recheck start')
    if (row['run_id'] == original['run_id'] or row['observation_id'] == original['observation_id']
            or not recorded < began <= observed <= now < start
            or (now - recorded).total_seconds() > entry['decision']['max_age_seconds']):
        return 'invalid_time_or_capture', row
    if (any(row['event'][key] != event[key] for key in
            ('league', 'participants', 'scheduled_start_utc', 'status'))
            or row['market'] != original['market']):
        return 'changed_event_or_market', row
    offer = entry['signal']['candidate_selection']
    for side in row['selections']:
        if all(side.get(k) == offer.get(k) for k in ('participant_index', 'outcome', 'source_selection_id')):
            if side['status'] != 'available':
                return 'unavailable', row
            if row['verification']['price_check'] != 'passed' or event['status'] != 'pregame':
                return 'unverified', row
            return ('passed' if side['decimal_odds'] >= offer['decimal_odds'] else 'worse_price'), row
    return 'changed_selection', row


def save_rechecks(path, entries, source, records):
    """Attach one follow-up to each newly committed signal, preserving the original price."""
    checks = {}
    with closing(sqlite3.connect(path)) as connection, connection:
        now = datetime.now(timezone.utc)
        for entry in entries:
            status, row = (check_price(entry, records, now) if source['status'] == 'completed'
                           else ('capture_failed', None))
            decision = entry['decision']
            outcome = entry['signal']['outcome']
            key = (POLICY, decision['canonical_event_id'], entry['market'], outcome)
            original = encode(entry).decode()
            entry['entry'].update(independent_recheck=status, checked_at_utc=now.isoformat(),
                                  recheck_source=source, recheck_record=row)
            cursor = connection.execute("""
                UPDATE paper_signals_v1 SET payload=?
                WHERE policy=? AND event=? AND market=? AND outcome=? AND payload=?
            """, (encode(entry).decode(), *key, original))
            require(cursor.rowcount == 1, 'Paper entry changed before recheck')
            checks[decision['candidate_event_id'], outcome] = status
    return checks


def closing_reference(entry, records, close_bindings, as_of):
    decision = entry['decision']
    start = timestamp(decision['scheduled_start_utc'], 'scheduled start')
    result = {'status': 'pending_start' if as_of < start else 'missing',
              'quality': None, 'gap_seconds': None, 'quote': None, 'selection': None}
    if as_of < start:
        return result

    candidate = entry['candidate_record']
    settings = entry['configuration']
    # Preserve the entry-side decision evidence. Close-side reviews can arrive
    # later, but must bind the exact close payload under the frozen registry.
    entry_bindings = {row['observation_id']: row for row in settings['rule_bindings']}
    for row in close_bindings:
        entry_bindings.setdefault(row['observation_id'], row)
    pre_start = [row for row in records if row['source'] == decision['reference_source']
                 and observation_time(row) < start]
    matching_records = [candidate, *pre_start]
    recent = [row for row in pre_start
              if (start - observation_time(row)).total_seconds() <= MAX_CLOSE_GAP_SECONDS
              and row['event']['source_event_id'] == decision['reference']['source_event_id']
              and row['bookmaker'] == decision['reference']['bookmaker']]
    for observed, group in groupby(sorted(recent, key=observation_time, reverse=True), observation_time):
        eligible = []
        for row in group:
            match = inspect_pair(
                matching_records, candidate['observation_id'], row['observation_id'],
                event_reviews=settings['event_reviews'], rule_bindings=entry_bindings.values(),
                team_aliases=settings['team_aliases'], settlement_registry=settings['settlement_registry'],
            )
            left, right = match['quotes']
            if (match['comparable'] and left['canonical_event_id'] == decision['canonical_event_id']
                    and right['bound_rule_id'] == decision['reference']['bound_rule_id']):
                side = right['outcome_team_ids'].index(entry['signal']['outcome'])
                eligible.append((row, row['selections'][side]))
        if len(eligible) > 1:
            return dict(result, status='ambiguous')
        if eligible:
            row, selection = eligible[0]
            return dict(result, status='observed', quality='scheduled_start_proxy',
                        gap_seconds=(start - observed).total_seconds(),
                        quote=quote_provenance(row, start), selection=selection)
    return result


def export_closes(ledger, database, close_bindings):
    as_of = datetime.now(timezone.utc)
    uri = ledger.resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        rows = connection.execute("""
            SELECT payload FROM paper_signals_v1 ORDER BY policy, event, market, outcome
        """)
        observations = {}
        for (payload,) in rows:
            entry = json.loads(payload)
            market = entry['market']
            if market not in observations:
                observations[market] = original_observations(database, market)
            yield {**entry, 'close_evaluated_at_utc': as_of.isoformat(),
                   'max_close_gap_seconds': MAX_CLOSE_GAP_SECONDS,
                   'closing_reference': closing_reference(entry, observations[market],
                                                          close_bindings, as_of)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ledger', type=Path, required=True)
    parser.add_argument('--database', type=Path, default=Path('data/local/odds.sqlite'))
    parser.add_argument('--close-reviews', type=Path, help='JSON containing a rule_bindings list')
    parser.add_argument('--output', type=Path, required=True, help='New JSONL export')
    args = parser.parse_args(argv)
    try:
        reviews = read_json(args.close_reviews) if args.close_reviews else {'rule_bindings': []}
        fields(reviews, 'rule_bindings', 'close reviews')
        bindings = reviews['rule_bindings']
        require(isinstance(bindings, list), 'Expected a rule_bindings list')
        for row in bindings:
            fields(row, 'observation_id observation_sha256 rule_id evidence', 'close rule binding')
            for key, value in row.items():
                string(value, key)
        require(len({row['observation_id'] for row in bindings}) == len(bindings),
                'Duplicate close rule binding')
        atomic_publish(args.output, b''.join(map(encode, export_closes(args.ledger, args.database,
                                                                      bindings))), exclusive=True)
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f'{exc}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
