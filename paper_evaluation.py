"""Evaluate a saved NBA paper closing export against local result revisions."""
import argparse
from collections import Counter, defaultdict
from itertools import groupby
import json
import math
from pathlib import Path
import random
from statistics import mean, quantiles

from history import sha
from matching import SettlementRules
from moneyline_contract import require, timestamp
from paper_ledger import POLICY
from results import DEFAULT_STORE, grade_market, load_revisions, source_url

BOOTSTRAP_SEED = 19
BOOTSTRAP_DRAWS = 2000
BINARY_GRADES = ('win', 'loss')


def distribution(values):
    if not values:
        return {'n': 0, 'mean': None, 'min': None, 'p25': None,
                'median': None, 'p75': None, 'max': None}
    q1, median, q3 = quantiles(values, n=4, method='inclusive') if len(values) > 1 else values * 3
    return {'n': len(values), 'mean': mean(values), 'min': min(values),
            'p25': q1, 'median': median, 'p75': q3, 'max': max(values)}


def grade_signal(entry, result):
    candidate = entry['candidate_record']
    decision = entry['decision']
    settings = entry['configuration']
    grading = grade_market([candidate], candidate['observation_id'], result,
                           event_reviews=settings['event_reviews'],
                           team_aliases=settings['team_aliases'],
                           settlement_rules=SettlementRules(settings['rule_bindings'],
                                                            registry=settings['settlement_registry']))
    if grading['canonical_event_id'] != decision['canonical_event_id']:
        return 'pending', grading['reason'] or 'different_saved_event'
    selection_id = entry['signal']['candidate_selection']['source_selection_id']
    side, = (side for side in grading['selections'] if side['source_selection_id'] == selection_id)
    return side['grade'], grading['reason']


def evaluate_signal(event, entry, game_id, result, result_cutoff, pre_entry_result):
    signal = entry['signal']
    odds = entry['entry']['hypothetical_decimal_odds']
    probability = signal['fair_probability']
    require(math.isfinite(odds) and odds > 1 and 0 < probability < 1
            and math.isfinite(signal['ev']), 'Invalid saved signal estimate')
    if pre_entry_result:
        grade, reason = 'pending', 'result_capture_predates_recording'
    else:
        grade, reason = grade_signal(entry, result) if game_id else ('pending', 'missing_game_mapping')
    profit = {'win': odds - 1, 'loss': -1, 'push': 0, 'void': 0}.get(grade)
    close = entry['closing_reference']
    close_status, price_edge = close['status'], None
    if close_status == 'observed':
        observed = timestamp(close['quote']['observed_at_utc'], 'closing observation')
        if observed <= timestamp(entry['recorded_at_utc'], 'recording time'):
            close_status = 'not_after_recording'
        elif observed >= result_cutoff:
            close_status = 'outside_evaluation_time'
        else:
            close_odds = close['selection']['decimal_odds']
            require(math.isfinite(close_odds) and close_odds > 1, 'Invalid closing odds')
            price_edge = odds / close_odds - 1
    return {'event': event, 'market': entry['market'], 'outcome': signal['outcome'],
            'entry_observation_id': entry['candidate_record']['observation_id'],
            'entry_odds': odds, 'fair_probability': probability, 'estimated_ev': signal['ev'],
            'grade': grade, 'grade_reason': reason, 'profit_units': profit,
            'close_status': close_status, 'closing_price_ratio_minus_one': price_edge,
            'game_id': game_id, 'result_revision': result['revision'] if result else None,
            'result_response_sha256': result['response_sha256'] if result else None}


def return_metrics(rows):
    # Refunds contribute zero profit. Voids and pending signals carry no stake,
    # while pushes were active and count in the turnover denominator.
    clusters = defaultdict(list)
    for row in rows:
        if row['grade'] in (*BINARY_GRADES, 'push'):
            clusters[row['event']].append(row['profit_units'])
    games = [(sum(profits), len(profits)) for profits in clusters.values()]
    profit = sum(net for net, _ in games)
    stake = sum(units for _, units in games)
    interval = None
    if len(games) >= 2:
        rng = random.Random(BOOTSTRAP_SEED)
        estimates = []
        # Draw whole games with replacement and recompute the turnover-weighted return.
        for _ in range(BOOTSTRAP_DRAWS):
            sample = rng.choices(games, k=len(games))
            estimates.append(sum(net for net, _ in sample) / sum(units for _, units in sample))
        percentiles = quantiles(estimates, n=40, method='inclusive')
        interval = [percentiles[0], percentiles[-1]]
    return {'stake_units': stake, 'game_n': len(games), 'profit_units': profit,
            'return_per_unit': profit / stake if stake else None,
            'game_bootstrap_95_interval': interval}


def summarize(rows):
    calibration = []
    binary = [(row['fair_probability'], int(row['grade'] == 'win'), row['event'])
              for row in rows if row['grade'] in BINARY_GRADES]
    bins = [[] for _ in range(10)]
    for p, y, event in binary:
        bins[int(10 * p)].append((p, y, event))
    for index, bucket in enumerate(bins):
        calibration.append({'lower_inclusive': index / 10, 'upper_exclusive': (index + 1) / 10,
                            'n': len(bucket), 'game_n': len({event for _, _, event in bucket}),
                            'mean_prediction': mean(p for p, _, _ in bucket) if bucket else None,
                            'win_rate': mean(y for _, y, _ in bucket) if bucket else None})

    return {
        'signal_n': len(rows), 'game_n': len({row['event'] for row in rows}),
        'grade_counts': dict(Counter(row['grade'] for row in rows)),
        'pending_reasons': dict(Counter(row['grade_reason'] for row in rows if row['grade'] == 'pending')),
        'close_counts': dict(Counter(row['close_status'] for row in rows)),
        'estimated_ev': distribution([row['estimated_ev'] for row in rows]),
        'closing_price_ratio_minus_one': distribution([
            row['closing_price_ratio_minus_one'] for row in rows
            if row['closing_price_ratio_minus_one'] is not None]),
        'binary_n': len(binary), 'binary_game_n': len({event for _, _, event in binary}),
        'brier': mean((p - y) ** 2 for p, y, _ in binary) if binary else None,
        'log_loss': mean(-math.log(p) if y else -math.log1p(-p)
                         for p, y, _ in binary) if binary else None,
        'calibration': calibration, 'simulated_returns': return_metrics(rows),
    }


def evaluate(entries, game_ids, store, cutoff, as_of, partition):
    require(cutoff <= as_of, 'Holdout cutoff cannot follow the evaluation time')
    require(isinstance(game_ids, dict), 'Game map must be an event-to-NBA-game-ID object')
    for game_id in game_ids.values():
        source_url(game_id)
    require(len(set(game_ids.values())) == len(game_ids), 'NBA game IDs must map to unique events')
    groups = defaultdict(list)
    seen = set()
    for entry in entries:
        event = entry['decision']['canonical_event_id']
        key = (event, entry['market'], entry['signal']['outcome'])
        require(entry['policy'] == POLICY and key not in seen,
                'Expected unique forward paper signals under ' + POLICY)
        seen.add(key)
        recorded = timestamp(entry['recorded_at_utc'], 'recording time')
        start = timestamp(entry['decision']['scheduled_start_utc'], 'scheduled start')
        require(recorded < start, 'Paper signal must be recorded before scheduled start')
        groups[event].append((recorded, start, entry))

    rows = []
    excluded = Counter()
    result_cutoff = cutoff if partition == 'tuning' else as_of
    for event, signals in sorted(groups.items()):
        # Exclude boundary-crossing events as a whole, including rescheduled
        # listings. Keep all signals for a game on the same side of the cutoff.
        if all(start < cutoff for _, start, _ in signals):
            cohort = 'tuning'
        elif all(recorded >= cutoff for recorded, _, _ in signals):
            cohort = 'holdout'
        else:
            excluded['crosses_cutoff'] += len(signals)
            continue
        if cohort != partition:
            excluded['other_partition'] += len(signals)
            continue
        game_id = game_ids.get(event)
        eligible = []
        for recorded, _, entry in signals:
            if recorded >= result_cutoff:
                excluded['outside_evaluation_time'] += 1
                continue
            eligible.append(entry)
        if not eligible:
            continue
        revisions = load_revisions(store, game_id) if game_id else []
        known = [row for row in revisions
                 if timestamp(row['observed_at_utc'], 'result time') < result_cutoff]
        result = known[-1] if known else None
        for entry in sorted(eligible, key=lambda item: (item['market'], item['signal']['outcome'])):
            # A later correction cannot make a previously known outcome
            # eligible for forward evaluation.
            recorded = timestamp(entry['recorded_at_utc'], 'recording time')
            pre_entry_result = any(
                row['status'] in ('final', 'canceled')
                and timestamp(row['observed_at_utc'], 'result time') <= recorded
                for row in known)
            rows.append(evaluate_signal(event, entry, game_id, result, result_cutoff,
                                        pre_entry_result))
    by_market = sorted(rows, key=lambda row: row['market'])
    return {'schema_version': 1, 'paper_policy': POLICY, 'partition': partition,
            'holdout_start_utc': cutoff.isoformat(), 'evaluation_as_of_utc': as_of.isoformat(),
            'result_cutoff_exclusive_utc': result_cutoff.isoformat(),
            'excluded_signal_counts': dict(excluded), 'overall': summarize(rows),
            'by_market': {market: summarize(list(group))
                          for market, group in groupby(by_market, key=lambda row: row['market'])},
            'bootstrap': {'seed': BOOTSTRAP_SEED, 'draws': BOOTSTRAP_DRAWS, 'cluster': 'game'},
            'limitations': ['Qualifying saved paper signals only. Availability and fills are hypothetical.',
                            'Closing prices are scheduled-start proxies. Coverage may be selective.',
                            'Scores use wins and losses only. Returns use full-game research grading.',
                            'Game bootstrap assumes independence across games and is fragile in small samples.'],
            'signals': rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--closes', type=Path, required=True, help='Saved paper ledger JSONL export')
    parser.add_argument('--game-map', type=Path, required=True, help='JSON mapping saved event IDs to NBA game IDs')
    parser.add_argument('--store', type=Path, default=DEFAULT_STORE)
    parser.add_argument('--holdout-start', required=True, help='Predeclared UTC split')
    parser.add_argument('--as-of', required=True, help='Exclusive UTC evaluation cutoff')
    parser.add_argument('--partition', choices=('tuning', 'holdout'), required=True)
    args = parser.parse_args(argv)
    try:
        closes = args.closes.read_bytes()
        mapping = args.game_map.read_bytes()
        report = evaluate([json.loads(line) for line in closes.splitlines()], json.loads(mapping),
                          args.store, timestamp(args.holdout_start, 'holdout start'),
                          timestamp(args.as_of, 'evaluation cutoff'), args.partition)
        report['inputs'] = {'closing_export_sha256': sha(closes), 'game_map_sha256': sha(mapping)}
        print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f'Paper evaluation error: {exc}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
