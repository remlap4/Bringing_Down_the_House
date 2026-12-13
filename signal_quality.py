"""Compare two-way pricing methods on pre-cutoff NBA report CSVs, without results."""
import argparse
from collections import Counter, defaultdict
import csv
import json
import math
from pathlib import Path

from moneyline_contract import require, timestamp
from moneyline_ev import RESEARCH_BASELINE, MIN_EV

THRESHOLDS = (0.0, MIN_EV, 0.05)


def compare(pair):
    require(len(pair) == 2 and len({r['outcome'] for r in pair}) == 2,
            'Expected two distinct outcomes per comparison')
    implied = []
    for row in pair:
        odds = float(row['reference_decimal_odds'])
        require(math.isfinite(odds) and odds > 1, 'Invalid reference price')
        implied.append(1 / odds)
    total = sum(implied)
    for row, probability in zip(pair, implied):
        offer = float(row['candidate_decimal_odds'])
        require(math.isfinite(offer) and offer > 1, 'Invalid offer')
        yield {'proportional': offer * (probability / total) - 1,
               'additive': offer * (probability - (total - 1) / 2) - 1}


def audit(paths, cutoff):
    failures, rejected, checks = Counter(), Counter(), Counter()
    groups = defaultdict(list)
    excluded = set()
    reasons = defaultdict(Counter)
    reports = set()
    for path in paths:
        with path.open(encoding='utf-8', newline='') as stream:
            rows = list(csv.DictReader(stream))
        summary, = (r for r in rows if r['row_type'] == 'summary')
        require(summary['research_baseline'] == RESEARCH_BASELINE and
                summary['bracket_reference'] == 'False', 'Expected unbracketed NBA core report')
        stamp = timestamp(summary['as_of_utc'], 'report')
        report = (stamp, summary['market'])
        require(report not in reports, 'Duplicate report')
        reports.add(report)
        for row in rows:
            when = timestamp(row['as_of_utc'], 'row')
            if row['row_type'] == 'source':
                if when < cutoff and row['status'] == 'failed':
                    failures[row['source'] + '/' + row['role']] += 1
                continue
            if row['row_type'] != 'comparison':
                continue
            require(when == stamp and row['market'] == summary['market'], 'Inconsistent report')
            event = row['canonical_event_id']
            start = timestamp(row['scheduled_start_utc'] or None, 'start', nullable=True)
            if not start or not stamp < start < cutoff:
                excluded.add(event)
                continue
            if row['status'] == 'rejected':
                reasons[event or None].update(row['reason'].split('; '))
                continue
            require(event and row['outcome'] and row['status'] in ('qualifying', 'below_threshold'),
                    'Invalid eligible row')
            groups[event, report, row['candidate_event_id']].append(row)

    counts = {name: {str(t): 0 for t in THRESHOLDS} for name in ('proportional', 'additive')}
    for event, counts_for_event in reasons.items():
        if event not in excluded:
            rejected.update(counts_for_event)
    events = set()
    outcomes = 0
    for (event, _, _), pair in groups.items():
        if event in excluded:
            continue
        events.add(event)
        for row, estimates in zip(pair, compare(pair), strict=True):
            outcomes += 1
            if row['status'] == 'qualifying':
                checks[row.get('entry_recheck') or 'no_new_check'] += 1
            for name, ev in estimates.items():
                for threshold in THRESHOLDS:
                    if ev > 0 and (ev >= threshold or math.isclose(ev, threshold, rel_tol=1e-12)):
                        counts[name][str(threshold)] += 1
    return {'holdout_start_utc': cutoff.isoformat(), 'eligible_games': len(events),
            'outcome_observations': outcomes, 'counts_by_min_ev': counts,
            'source_failures': failures, 'rejection_reasons': rejected,
            'baseline_entry_rechecks': checks}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--holdout-start', required=True)
    parser.add_argument('reports', type=Path, nargs='+')
    args = parser.parse_args()
    try:
        result = audit(args.reports, timestamp(args.holdout_start, 'holdout start'))
    except (ValueError, KeyError, TypeError, OSError, csv.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
