"""Write a local audit report for the current selected NBA market collection."""
from collections import Counter, defaultdict
import csv
from datetime import datetime, timezone
import io
import json
from pathlib import Path

from history import atomic_publish, load_batch
import matching
from moneyline_contract import timestamp
from moneyline_ev import (
    MAX_AGE_SECONDS, MAX_SKEW_SECONDS, METHOD, MIN_EV, RESEARCH_BASELINE,
    evaluate_moneyline, evaluate_market, quote_provenance,
)
from paper_ledger import record_signals, save_rechecks


COLUMNS = (
    'row_type', 'status', 'reason', 'source', 'phase', 'snapshot', 'manifest',
    'observations', 'verified_pregame', 'issues', 'as_of_utc', 'candidate_event_id',
    'canonical_event_id', 'scheduled_start_utc', 'market', 'period', 'line', 'team_id',
    'candidate_decimal_odds', 'reference_decimal_odds', 'fair_probability', 'ev',
    'reference_overround', 'skew_seconds', 'method', 'max_age_seconds',
    'max_skew_seconds', 'min_ev', 'candidate_quotes', 'reference_quote',
    'candidate_listings', 'eligible_comparisons', 'qualifying_outcomes', 'outcome',
    'role', 'health', 'attempts', 'reference_before_quote',
    'research_baseline', 'bracket_reference', 'entry_recheck',
)


def report_moneylines(collection, archive, output, reviews, *, market='moneyline', ledger=None, recapture=None):
    decision_time = datetime.now(timezone.utc)
    as_of = decision_time.isoformat()
    rows = []
    records = []
    reference_before = [] if collection.get('bracket') else None
    failures = 0
    for source in collection['sources']:
        row = {key: source[key] for key in
               ('status', 'source', 'snapshot', 'manifest', 'phase',
                'observations', 'verified_pregame', 'role', 'health') if key in source}
        row.update(row_type='source', as_of_utc=as_of, reason=source.get('error'),
                   issues=json.dumps(source.get('issues', [])),
                   attempts=json.dumps(source.get('attempts', [])))
        rows.append(row)
        if source['status'] == 'completed':
            # Use only imported batches from this invocation. Old history must
            # not fill a gap left by a failed source or a missing current listing.
            _, _, batch = load_batch(archive, Path(source['manifest']))
            target = reference_before if source.get('role') == 'reference_before' else records
            target.extend(batch)
        else:
            failures += 1
        print(f"{row['source']} ({row.get('role', 'primary')}): {row.get('health', row['status'])}"
              + (f" ({row['phase']}: {row['reason']})" if row['reason']
                 else f" ({row['observations']} observations)"))

    candidates = defaultdict(list)
    for record in records:
        if (record['market']['type'] == market and record['source'] == 'draftkings'
                and timestamp(record['observed_at_utc'], 'observation time') <= decision_time):
            candidates[record['event']['source_event_id']].append(record)
    reasons = Counter()
    eligible = qualifying = 0
    decisions = []
    settings = {'event_reviews': reviews['events'], 'rule_bindings': reviews['rule_bindings']}
    if ledger is not None:
        # Use the same configuration for evaluation and durable entry evidence.
        settings.update(team_aliases=matching.read_json(matching.CONFIG / 'nba_teams.json'),
                        settlement_registry=matching.read_json(matching.CONFIG / 'settlement_rules.json'))
    for event_id, listings in sorted(candidates.items()):
        evaluator = evaluate_moneyline if market == 'moneyline' else evaluate_market
        options = {} if market == 'moneyline' else {'market': market}
        result = evaluator(records, 'draftkings', event_id, 'pinnacle', **options,
                                    as_of_utc=as_of, **settings,
                                    reference_before=reference_before)
        row = {key: result[key] for key in
               ('as_of_utc', 'candidate_event_id', 'canonical_event_id', 'scheduled_start_utc',
                'method', 'max_age_seconds', 'max_skew_seconds', 'min_ev',
                'reference_overround', 'skew_seconds')}
        # Retain the originating listings even when matching stops before
        # selecting a pair, such as a missing reference or a candidate tie.
        quotes = ([result['candidate']] if result['candidate'] else
                  [quote_provenance(record, decision_time) for record in listings])
        quote_market = quotes[0]['market']
        row.update(row_type='comparison', market=quote_market['type'], period=quote_market['period'],
                   line=quote_market['line'], candidate_quotes=json.dumps(quotes),
                   reference_quote=json.dumps(result['reference']))
        if reference_before is not None:
            row['reference_before_quote'] = json.dumps(result.get('reference_before'))
        if len(quotes) == 1 and row['scheduled_start_utc'] is None:
            row['scheduled_start_utc'] = quotes[0]['event']['scheduled_start_utc']
        reference = result['reference']
        if reference and row['skew_seconds'] is None:
            offered_at = timestamp(quotes[0]['observed_at_utc'], 'candidate observation time')
            reference_at = timestamp(reference['observed_at_utc'], 'reference observation time')
            row['skew_seconds'] = abs((offered_at - reference_at).total_seconds())
        if result['reasons']:
            reasons.update(result['reasons'])
            rows.append(dict(row, status='rejected', reason='; '.join(result['reasons'])))
            continue
        eligible += 1
        qualifying += len(result['signals'])
        if ledger is not None and result['signals']:
            candidate = next(record for record in listings
                             if record['observation_id'] == result['candidate']['observation_id'])
            decisions.append((result, candidate))
        for estimate in result['estimates']:
            qualifies = estimate in result['signals']
            rows.append(dict(
                row, status='qualifying' if qualifies else 'below_threshold',
                reason='' if qualifies else 'ev_below_display_threshold',
                team_id=estimate['team_id'], outcome=estimate.get('outcome', estimate['team_id']), fair_probability=estimate['fair_probability'],
                ev=estimate['ev'], candidate_decimal_odds=estimate['candidate_selection']['decimal_odds'],
                reference_decimal_odds=estimate['reference_selection']['decimal_odds'],
            ))

    if ledger is not None:
        inserted = record_signals(ledger, decisions, settings)
        if inserted and recapture:
            source = recapture()
            batch = []
            if source['status'] == 'completed':
                _, _, batch = load_batch(archive, Path(source['manifest']))
            else:
                failures += 1
            checks = save_rechecks(ledger, inserted, source, batch)
            rows.append(dict(row_type='source', role='entry_recheck', source=source['source'],
                             status=source['status'], health=source['health'], phase=source.get('phase'),
                             reason=source.get('error'), manifest=source.get('manifest'),
                             attempts=json.dumps(source['attempts']),
                             as_of_utc=datetime.now(timezone.utc).isoformat()))
            for row in rows:
                if row['status'] == 'qualifying':
                    row['entry_recheck'] = checks.get((row['candidate_event_id'], row['outcome']))

    if failures:
        status = ('collection_failed' if failures == len(collection['sources'])
                  else 'partial_collection_failure')
    elif not candidates:
        status = 'no_candidate_listings'
    elif not eligible:
        status = 'no_eligible_comparisons'
    elif not qualifying:
        status = 'no_qualifying_outcomes'
    else:
        status = 'qualifying_outcomes'
    # Record the decision settings even when capture failed before any comparison.
    rows.append(dict(row_type='summary', status=status, as_of_utc=as_of, market=market,
                     research_baseline=RESEARCH_BASELINE, method=METHOD,
                     max_age_seconds=MAX_AGE_SECONDS, max_skew_seconds=MAX_SKEW_SECONDS,
                     min_ev=MIN_EV, bracket_reference=reference_before is not None,
                     candidate_listings=len(candidates), eligible_comparisons=eligible,
                     qualifying_outcomes=qualifying))
    buffer = io.StringIO(newline='')
    writer = csv.DictWriter(buffer, fieldnames=COLUMNS)
    writer.writeheader()
    writer.writerows(rows)
    atomic_publish(output, buffer.getvalue().encode('utf-8'), exclusive=True)
    print(f'{status.replace("_", " ").capitalize()}. {len(candidates)} candidate listings, '
          f'{eligible} eligible comparisons, {qualifying} qualifying outcomes.')
    for reason, count in sorted(reasons.items()):
        print(f'  {reason}: {count}')
    print(f'Database: {collection["database"]}')
    print(f'CSV: {output}')
    return int(bool(failures))
