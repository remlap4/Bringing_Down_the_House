"""Independently check event-bound board quotes against browser-visible text."""
import json
from pathlib import Path
import re
import sys


def verify(folder):
    folder = Path(folder)
    (folder / 'verification.json').unlink(missing_ok=True)
    records = [json.loads(line) for line in (folder / 'quotes.jsonl').read_text(encoding='utf-8').splitlines()]
    result = verify_records(records, (folder / 'visible.txt').read_text(encoding='utf-8'))
    (folder / 'verification.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(f"PASS: {result['validated_events']} events / {result['validated_selections']} prices match rendered text.")
    return result


def verify_records(records, text):
    if not records:
        raise ValueError('No quotes to verify')
    text = '\n'.join(line.strip() for line in text.splitlines() if line.strip())
    checks = []
    for record in records:
        a, b = record['teams_in_display_order']
        scores = record.get('scores_in_display_order', [None, None])
        def team_pattern(team, score):
            return re.escape(team) + (r'\n' + str(score) if score is not None else '')
        pattern = (r'(?:^|\n)' + team_pattern(a, scores[0]) + r'\nAT\n'
                   + team_pattern(b, scores[1]) + r'\n(.*?)\nMore Bets(?:\n|$)')
        matches = re.findall(pattern, text, flags=re.S)
        if len(matches) != 1:
            raise ValueError(f"{record['event_id']}: expected one visible matchup, found {len(matches)}")
        lines = matches[0].splitlines()
        price = r'[+\-−]\d+|EVEN|EVS'
        actual = [s['odds_text'] for s in record['selections']]
        if record['market'] == 'total':
            # Parse both complete displayed rows; bind labels, lines and prices.
            handicap = rf'[+\-−][0-9]+(?:\.[0-9]+)?\n(?:{price})\n'
            total = rf'([OU])\n([0-9]+(?:\.[0-9]+)?)\n({price})\n(?:{price})'
            board = re.fullmatch(handicap + total + r'\n' + handicap + total + r'(?:\n.*)?',
                '\n'.join(line for line in lines if line not in ('Spread', 'Total', 'Moneyline')), re.S)
            expected = [(s.get('outcome'), s.get('line'), s['odds_text']) for s in record['selections']]
            if not board or [(dict(O='over', U='under')[board[i]], board[i+1], board[i+2])
                             for i in (1, 4)] != expected:
                raise ValueError(f"{record['event_id']}: visible total outcomes, lines or prices differ from HTML")
        elif record['market'] == 'spread':
            # Read the two rendered team rows by column position. A signed
            # integer handicap can look like an American price on its own.
            side = r'([+\-−][0-9]+(?:\.[0-9]+)?)\n(' + price + r')\n'
            total_and_moneyline = rf'\n[0-9]+(?:\.[0-9]+)?\n(?:{price})\n(?:{price})'
            board = re.fullmatch(
                side + 'O' + total_and_moneyline + r'\n' + side + 'U' + total_and_moneyline + r'(?:\n.*)?',
                '\n'.join(line for line in lines if line not in ('Spread', 'Total', 'Moneyline')), re.S)
            actual_lines = [selection['line'] for selection in record['selections']]
            if not board or ([board[1], board[3]], [board[2], board[4]]) != (actual_lines, actual):
                raise ValueError(f"{record['event_id']}: visible spread lines or prices differ from HTML")
        else:
            prices = [line for line in lines if re.fullmatch(price, line)]
            if len(prices) != 6:
                raise ValueError(f"{record['event_id']}: expected six visible prices, found {len(prices)}")
            expected = [prices[2], prices[5]]
            if expected != actual:
                raise ValueError(f"{record['event_id']}: visible moneylines {expected} differ from parsed {actual}")
        label = record.get('scheduled_start_text')
        if label and label not in lines:
            raise ValueError(f"{record['event_id']}: schedule label not in rendered text")
        check = {'event_id': record['event_id'], 'teams': [a, b], 'matched': True}
        if record['market'] == 'spread':
            check['spread_lines'] = actual_lines
            check['spread_prices'] = actual
        elif record['market'] == 'total':
            check['totals'] = expected
        else:
            check['moneylines'] = actual
        checks.append(check)
    return {'validated_events': len(checks), 'validated_selections': len(checks) * 2,
              'method': 'Event-bound rendered text; six-price board order; separate score lines', 'checks': checks}


if __name__ == '__main__':
    verify(sys.argv[1])
