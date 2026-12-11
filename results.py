"""Collect NBA box scores and grade archived markets under a full-game research policy."""
import argparse
from datetime import datetime, timezone
from fractions import Fraction
import json
from pathlib import Path
import re
import sqlite3
from urllib.request import urlopen

from history import atomic_publish, encode, sha
from matching import NBAEventMatcher, alias_key, load_history, read_json, schedule_key
from moneyline_contract import require, signed_spread, timestamp, total_line, validate_observation

SOURCE = 'nba'
POLICY = 'nba-full-game-research-v1'
DEFAULT_STORE = Path('data/local/results')
MAX_RESPONSE = 4 * 1024 * 1024


def source_url(game_id):
    require(isinstance(game_id, str) and re.fullmatch(r'[0-9]{10}', game_id),
            'NBA game ID must contain exactly ten digits')
    return f'https://cdn.nba.com/static/json/liveData/boxscore/boxscore_{game_id}.json'


def fetch_box_score(game_id):
    with urlopen(source_url(game_id), timeout=15) as response:
        body = response.read(MAX_RESPONSE + 1)
    require(len(body) <= MAX_RESPONSE, 'NBA response exceeds size limit')
    return body


def parse_box_score(body, game_id, observed_at):
    url = source_url(game_id)
    observed = timestamp(observed_at, 'capture time')
    payload = json.loads(body)
    game = payload.get('game') if isinstance(payload, dict) else None
    require(isinstance(game, dict) and game.get('gameId') == game_id, 'Missing or mismatched NBA game')
    start = schedule_key(game.get('gameTimeUTC'))
    code, label = game.get('gameStatus'), game.get('gameStatusText')
    require(type(code) is int and code in (1, 2, 3) and isinstance(label, str) and label.strip(),
            'Missing or unsupported NBA game status')

    teams = {}
    scores = {}
    for role in ('away', 'home'):
        row = game.get(role + 'Team')
        require(isinstance(row, dict), f'Missing {role} team')
        team = row.get('teamTricode')
        require(isinstance(team, str) and re.fullmatch(r'[A-Z]{3}', team) and team not in scores,
                'Missing or duplicate NBA team tricode')
        score = row.get('score')
        require(score is None or (type(score) is int and score >= 0), 'Invalid NBA score')
        teams[role] = team
        scores[team] = score

    status_text = label.strip().casefold()
    status = 'pending'
    if status_text in ('canceled', 'cancelled'):
        status = 'canceled'
    elif status_text == 'postponed':
        status = 'postponed'
    elif (code == 3 and re.fullmatch(r'final(?:\s*(?:/|-)\s*(?:[0-9]+)?ot)?', status_text)
          and start and observed > timestamp(start, 'game start')
          and all(scores.values()) and len(set(scores.values())) == 2):
        status = 'final'

    return {'schema_version': 1, 'source': SOURCE, 'source_url': url, 'game_id': game_id,
            'observed_at_utc': observed.isoformat(), 'response_sha256': sha(body),
            'parser_version': 1,
            'scheduled_start_utc': start, 'source_status_code': code, 'source_status_text': label,
            'status': status, 'teams': teams, 'scores': scores}


def load_revisions(store, game_id):
    source_url(game_id)
    revisions = []
    for number, path in enumerate(sorted((store / game_id).glob('*.json')), start=1):
        row = read_json(path)
        previous = revisions[-1] if revisions else None
        require(path.name == f'{number:08d}.json' and row['revision'] == number
                and row['game_id'] == game_id
                and row['supersedes_sha256'] == (sha(encode(previous)) if previous else None),
                'Invalid NBA result revision chain')
        revisions.append(row)
    return revisions


def record_result(store, body, game_id, observed_at):
    row = parse_box_score(body, game_id, observed_at)
    revisions = load_revisions(store, game_id)
    previous = revisions[-1] if revisions else None
    if previous:
        if all(previous[key] == value for key, value in row.items()):
            return previous
        require(row['teams'] == previous['teams'], 'NBA game ID changed participants')
        require(timestamp(row['observed_at_utc'], 'capture time')
                > timestamp(previous['observed_at_utc'], 'previous capture time'),
                'Result correction must have a newer capture time')

    # A fixed next-revision path gives concurrent writers an immutable conflict.
    # Revisions always supersede the last capture, including withdrawals of finals.
    number = len(revisions) + 1
    row.update(revision=number, supersedes_sha256=sha(encode(previous)) if previous else None)
    atomic_publish(store / 'raw' / f"{row['response_sha256']}.json", body)
    atomic_publish(store / game_id / f'{number:08d}.json', encode(row))
    return row


def grade_market(records, observation_id, result, *, event_reviews=(), team_aliases=None,
                 settlement_rules=None):
    quote = next((row for row in records if row['observation_id'] == observation_id), None)
    require(quote is not None, 'Observation missing or superseded')
    validate_observation(quote)
    market = quote['market']
    selections = []
    for selection in quote['selections']:
        selections.append({
            'source_selection_id': selection['source_selection_id'],
            'participant_index': selection['participant_index'],
            'outcome': selection.get('outcome'),
            'grade': 'pending',
        })
    output = {'observation_id': observation_id, 'observation_sha256': sha(encode(quote)),
              'market': market['type'], 'line': market['line'], 'policy': POLICY, 'result': result,
              'canonical_event_id': None, 'reason': None, 'selections': selections}

    def pending(reason):
        output['reason'] = reason
        return output

    period, overtime = market['period'], market['overtime_included']
    if settlement_rules is not None:
        # The paper entry may have unresolved raw labels and an exact reviewed
        # binding. Resolve those labels without changing the archived payload.
        rule_id, issue = settlement_rules.bind(quote)
        if issue:
            return pending(issue)
        profile = settlement_rules.profiles[rule_id]
        period, overtime = profile['period'], profile['overtime_included']
        if overtime is not True:
            return pending('unsupported_settlement_profile')
    if (period != 'full_game' or overtime is False
            or quote['event']['status'] != 'pregame' or quote['verification']['price_check'] != 'passed'
            or any(side['status'] != 'available' for side in quote['selections'])):
        return pending('unsupported_or_unverified_quote')
    if result is None:
        return pending('missing_result')

    if timestamp(result['observed_at_utc'], 'result capture time') <= timestamp(
            quote['observed_at_utc'], 'quote observation time'):
        return pending('result_capture_predates_quote')

    # Put the box score through the same exact-start and reviewed-reschedule
    # identity checks as the odds. Participant order never sets the handicap.
    matcher = NBAEventMatcher(records, event_reviews, team_aliases=team_aliases)
    aliases_by_team = {team: name for name, team in matcher.aliases.items()}
    if any(team not in aliases_by_team for team in result['teams'].values()):
        return pending('unknown_result_team')
    listing = {'source': SOURCE, 'event': {
        'source_event_id': result['game_id'],
        'scheduled_start_utc': result['scheduled_start_utc'],
        'participants': [{'source_name': aliases_by_team[team]} for team in result['teams'].values()],
    }}
    quote_event, quote_issue = matcher.resolve(quote)
    result_event, result_issue = matcher.resolve(listing)
    if quote_issue or result_issue:
        return pending(quote_issue or result_issue)
    if quote_event.canonical_id != result_event.canonical_id:
        return pending('different_events')

    participants = quote['event']['participants']
    teams = [matcher.aliases[alias_key(team['source_name'])] for team in participants]
    if any(team['role'] != 'unknown' and result['teams'][team['role']] != team_id
           for team, team_id in zip(participants, teams)):
        return pending('conflicting_participant_roles')
    output['canonical_event_id'] = quote_event.canonical_id

    if result['status'] == 'canceled':
        for side in selections:
            side['grade'] = 'void'
        return output
    if result['status'] != 'final':
        return pending('postponed' if result['status'] == 'postponed' else 'incomplete_score')

    first, second = (result['scores'][team] for team in teams)
    for side in selections:
        index = side['participant_index']
        if market['type'] == 'total':
            margin = first + second - Fraction(total_line(market['line']))
            if side['outcome'] == 'under':
                margin = -margin
        else:
            margin = first - second if index == 0 else second - first
            if market['type'] == 'spread':
                margin += Fraction(signed_spread(market['line'][index]))
        side['grade'] = 'win' if margin > 0 else 'loss' if margin < 0 else 'push'
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--store', type=Path, default=DEFAULT_STORE)
    commands = parser.add_subparsers(dest='command', required=True)
    capture = commands.add_parser('capture', help='Capture one NBA game or replay saved JSON')
    capture.add_argument('game_id')
    capture.add_argument('--input', type=Path, help='Saved NBA box-score JSON')
    capture.add_argument('--observed-at', help='Original UTC capture time for saved JSON')
    grade = commands.add_parser('grade', help='Grade both selections of one archived quote')
    grade.add_argument('game_id')
    grade.add_argument('observation_id')
    grade.add_argument('--database', type=Path, default=Path('data/local/odds.sqlite'))
    grade.add_argument('--reviews', type=Path, help='Matching reviews with event mappings')
    grade.add_argument('--revision', type=int, help='Use a specific NBA capture revision')
    args = parser.parse_args(argv)
    try:
        if args.command == 'capture':
            require(bool(args.input) == bool(args.observed_at),
                    'Supply --input and --observed-at together for offline replay')
            body = args.input.read_bytes() if args.input else fetch_box_score(args.game_id)
            observed = args.observed_at or datetime.now(timezone.utc).isoformat()
            output = record_result(args.store, body, args.game_id, observed)
        else:
            revisions = load_revisions(args.store, args.game_id)
            if args.revision is not None:
                require(1 <= args.revision <= len(revisions), 'Result revision does not exist')
                result = revisions[args.revision - 1]
            else:
                result = revisions[-1] if revisions else None
            reviews = read_json(args.reviews)['events'] if args.reviews else []
            output = grade_market(load_history(args.database), args.observation_id, result,
                                  event_reviews=reviews)
    except (ValueError, OSError, KeyError, sqlite3.Error) as exc:
        parser.exit(1, f'Results error: {exc}\n')
    print(json.dumps(output, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
