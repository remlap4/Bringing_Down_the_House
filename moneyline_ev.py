"""Estimate NBA pregame two-outcome EV from a fixed offline observation set."""
from collections import defaultdict
import math
from decimal import Decimal

from history import encode, sha
from matching import NBAEventMatcher, inspect_pair
from moneyline_contract import ContractError, require, string, timestamp


# These defaults define the documented NBA core research baseline.
RESEARCH_BASELINE = 'nba-core-v1'
METHOD = 'proportional-v1'
MAX_AGE_SECONDS = 120
MAX_SKEW_SECONDS = 60
MIN_EV = 0.02


def evaluate_moneyline(records, candidate_source, candidate_event_id, reference_source, **settings):
    return evaluate_market(records, candidate_source, candidate_event_id, reference_source,
                           market='moneyline', **settings)


def evaluate_market(records, candidate_source, candidate_event_id, reference_source, *, market,
                       as_of_utc, event_reviews=(), rule_bindings=(),
                       max_age_seconds=MAX_AGE_SECONDS, max_skew_seconds=MAX_SKEW_SECONDS,
                       min_ev=MIN_EV,
                       reference_before=None, team_aliases=None, settlement_registry=None):
    """Select one source pair and return eligible estimates or rejection reasons."""
    require(market in ('moneyline', 'spread', 'total'), 'Unsupported market')
    for name, value in (('candidate_source', candidate_source),
                        ('candidate_event_id', candidate_event_id),
                        ('reference_source', reference_source)):
        string(value, name)
    require(candidate_source != reference_source, 'Choose distinct sources')
    for name, value in (('max_age_seconds', max_age_seconds),
                        ('max_skew_seconds', max_skew_seconds), ('min_ev', min_ev)):
        require(type(value) in (int, float) and math.isfinite(value) and value >= 0,
                f'{name}: expected a finite nonnegative number')
    as_of = timestamp(as_of_utc, 'decision time')
    event_reviews = tuple(event_reviews)
    result = {
        'method': METHOD, 'as_of_utc': as_of.isoformat(),
        'candidate_source': candidate_source, 'candidate_event_id': candidate_event_id,
        'reference_source': reference_source, 'max_age_seconds': max_age_seconds,
        'max_skew_seconds': max_skew_seconds, 'min_ev': min_ev,
        'reasons': [], 'candidate': None, 'reference': None, 'skew_seconds': None,
        'canonical_event_id': None, 'scheduled_start_utc': None,
        'reference_overround': None, 'estimates': [], 'signals': [],
    }

    # Cut off future rows before indexing identities or selecting the newest quote.
    visible = []
    listings = defaultdict(list)
    for record in records:
        if record['market']['type'] != market:
            continue
        observed = timestamp(record['observed_at_utc'], 'observation time')
        if observed <= as_of:
            visible.append(record)
            listings[(record['source'], record['event']['source_event_id'])].append(
                (observed, record))

    def reject(*reasons):
        result['reasons'] = sorted(set(reasons))
        return result

    def latest(rows):
        newest = max(observed for observed, _ in rows)
        return [record for observed, record in rows if observed == newest]

    candidate_rows = listings.get((candidate_source, candidate_event_id))
    if not candidate_rows:
        return reject('missing_candidate')
    candidates = latest(candidate_rows)
    if len(candidates) != 1:
        return reject('ambiguous_latest_candidate')
    candidate = candidates[0]
    events = NBAEventMatcher(visible, event_reviews, team_aliases=team_aliases)
    _, _, teams, start = events.parts(candidate)
    if not teams or not start:
        return reject('unknown_or_duplicate_team' if not teams else 'unknown_schedule')

    # Select current listing states first. Ineligible newer states must not
    # resurrect an earlier available price or an earlier schedule.
    references = []
    for (source, _), rows in listings.items():
        if source != reference_source:
            continue
        current = latest(rows)
        if any(events.parts(record)[2:] == (teams, start) for record in current):
            references.extend(current)
    if not references:
        return reject('missing_reference')
    if len(references) != 1:
        return reject('ambiguous_reference')
    reference = references[0]

    try:
        match = inspect_pair(visible, candidate['observation_id'], reference['observation_id'],
                             event_reviews=event_reviews, rule_bindings=rule_bindings,
                             team_aliases=team_aliases, settlement_registry=settlement_registry)
    except ContractError as exc:
        return reject(f'invalid_pair: {exc}')
    left, right = match['quotes']
    for role, record, matched in (('candidate', candidate, left),
                                  ('reference', reference, right)):
        result[role] = quote_provenance(record, as_of)
        result[role]['bound_rule_id'] = matched['bound_rule_id']
    result['canonical_event_id'] = left['canonical_event_id']
    reasons = match['reasons']
    if market != 'moneyline':
        # Integer lines need push probability; do not apply a two-outcome formula.
        for record in (candidate, reference):
            line = record['market']['line']
            line = line[0] if market == 'spread' else line
            if abs(Decimal(line.replace('−', '-'))) % 1 != Decimal('0.5'):
                reasons.append('unsupported_non_half_point_line')
    if candidate['bookmaker'] == reference['bookmaker']:
        reasons.append('same_bookmaker')

    result['scheduled_start_utc'] = left['scheduled_start_utc']
    for role in ('candidate', 'reference'):
        if result[role]['age_seconds'] > max_age_seconds:
            reasons.append(f'stale_{role}')
    if left['scheduled_start_utc'] and timestamp(left['scheduled_start_utc'], 'scheduled start') <= as_of:
        reasons.append('event_started')
    candidate_time = timestamp(candidate['observed_at_utc'], 'candidate observation time')
    reference_time = timestamp(reference['observed_at_utc'], 'reference observation time')
    skew = abs((candidate_time - reference_time).total_seconds())
    result['skew_seconds'] = skew
    if skew > max_skew_seconds:
        reasons.append('excessive_capture_skew')
    if reference_before is not None:
        opening = [record for record in reference_before
                   if record['source'] == reference_source and record['market']['type'] == market
                   and (record['event']['source_event_id'] == reference['event']['source_event_id']
                        or events.parts(record)[2:] == (teams, start))]
        if len(opening) != 1:
            reasons.append('missing_reference_before' if not opening else 'ambiguous_reference_before')
        else:
            before, = opening
            result['reference_before'] = quote_provenance(before, as_of)
            before_time = timestamp(before['observed_at_utc'], 'opening reference time')
            if not before_time < candidate_time < reference_time:
                reasons.append('invalid_reference_bracket_order')
            if result['reference_before']['age_seconds'] > max_age_seconds:
                reasons.append('stale_reference_before')
            if abs((candidate_time - before_time).total_seconds()) > max_skew_seconds:
                reasons.append('excessive_reference_before_skew')
            # Compare the same listing and market with prices in displayed outcome
            # order. A changed line, listing, orientation or price breaks the bracket.
            if reference_state(before) != reference_state(reference):
                reasons.append('reference_changed_during_bracket')
    if reasons:
        return reject(*reasons)

    # Use canonical team IDs because the two boards can display opposite orders.
    reference_prices = dict(zip(right['outcome_team_ids'], result['reference']['selections']))
    implied = {team: 1 / quote['decimal_odds'] for team, quote in reference_prices.items()}
    total = sum(implied.values())
    result['reference_overround'] = total - 1
    for team, offer in zip(left['outcome_team_ids'], result['candidate']['selections']):
        probability = implied[team] / total
        ev = probability * offer['decimal_odds'] - 1
        estimate = {'team_id': team if market != 'total' else None,
                    'outcome': team, 'fair_probability': probability, 'ev': ev,
                    'candidate_selection': offer, 'reference_selection': reference_prices[team]}
        result['estimates'].append(estimate)
        if ev > 0 and (ev >= min_ev or math.isclose(ev, min_ev, rel_tol=1e-12)):
            result['signals'].append(estimate)
    return result


def reference_state(record):
    event = record['event']
    return (
        record['bookmaker'], event['source_event_id'], event['scheduled_start_utc'],
        event['status'], event['participants'], record['market'],
        record['verification']['price_check'],
        [(side['participant_index'], side.get('outcome'), side['status'], side['decimal_odds'])
         for side in record['selections']],
    )


def quote_provenance(record, as_of):
    observed = timestamp(record['observed_at_utc'], 'observation time')
    return {
        'observation_id': record['observation_id'], 'observation_sha256': sha(encode(record)),
        'run_id': record['run_id'], 'source': record['source'], 'bookmaker': record['bookmaker'],
        'source_event_id': record['event']['source_event_id'],
        'source_url': record['source_url'], 'observed_at_utc': observed.isoformat(),
        'source_updated_at_utc': record['source_updated_at_utc'],
        'age_seconds': (as_of - observed).total_seconds(),
        'event': dict(record['event']), 'market': dict(record['market']),
        'provenance': dict(record['provenance']), 'verification': dict(record['verification']),
        'selections': [dict(selection) for selection in record['selections']],
    }
