"""Summarize explicitly supplied local usage JSONL files without network access."""
import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import re
import sys

COMMANDS = {'read', 'wait', 'send', 'log', 'decision', 'channel', 'unknown'}
METHODS = {'GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS', 'OTHER'}
CLASSES = {'issues', 'issue', 'issue_comments', 'issue_comment', 'repository_contents', 'other'}
# #701 C-R20: the optional read label (`read_mode`) and its read id (`run`).
READ_MODES = {'first', 'window', 'time', 'no-validator', 'seed', 'validator', 'since', 'multipage', 'delivery'}
IDENTITY = re.compile(r'(?=.{1,32}\Z)[a-z][a-z0-9]*(?:-[a-z0-9]+)*-(?:(?:pm|secretary)-(?!pm(?:-|$)|secretary(?:-|$)|arch(?:-|$)|impl(?:-|$)|test(?:-|$)|rev(?:-|$))[a-z][a-z0-9]{0,7}|(?:arch|impl|test|rev)-(?!pm(?:-|$)|secretary(?:-|$)|arch(?:-|$)|impl(?:-|$)|test(?:-|$)|rev(?:-|$))[a-z][a-z0-9]{0,7}-[1-9][0-9]?)')
REQUIRED = {'version', 'at', 'identity', 'command', 'method', 'path_class', 'status', 'conditional'}
OPTIONAL = {'ratelimit_used', 'read_mode', 'run'}


def valid_time(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z", value):
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def valid(r):
    return (isinstance(r, dict) and REQUIRED <= r.keys() and r.keys() <= REQUIRED | OPTIONAL
            and type(r['version']) is int and r['version'] == 1
            and valid_time(r['at'])
            and (r['identity'] is None or isinstance(r['identity'], str) and bool(IDENTITY.fullmatch(r['identity'])))
            and r['command'] in COMMANDS and r['method'] in METHODS and r['path_class'] in CLASSES
            and (r['status'] is None or type(r['status']) is int and 100 <= r['status'] <= 599)
            and type(r['conditional']) is bool
            and ('ratelimit_used' not in r or type(r['ratelimit_used']) is int and 0 <= r['ratelimit_used'] <= 2**63-1)
            and ('read_mode' not in r or isinstance(r['read_mode'], str) and r['read_mode'] in READ_MODES)
            and ('run' not in r or isinstance(r['run'], str) and bool(re.fullmatch(r'[0-9a-f]{8}', r['run']))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('files', nargs='+')
    args = parser.parse_args()
    counts = Counter()
    skipped = 0
    seen = set()
    try:
        for name in args.files:
            path = Path(name).resolve()
            if path in seen:
                continue
            seen.add(path)
            with path.open('rb') as f:
                while True:
                    line = f.readline(1025)
                    if not line:
                        break
                    if len(line) > 1024 or not line.endswith(b'\n'):
                        while line and not line.endswith(b'\n'):
                            line = f.readline(1025)
                        skipped += 1
                        continue
                    try:
                        item = json.loads(line)
                        if not valid(item):
                            raise ValueError()
                        key = (item['identity'] or 'unknown', item['command'], str(item['status']) if item['status'] is not None else 'unknown')
                        counts[key, 'requests'] += 1
                        counts[key, 'conditional_requests'] += item['conditional']
                    except (ValueError, TypeError, UnicodeError):
                        skipped += 1
    except OSError:
        print('Unable to read input file', file=sys.stderr)
        return 1
    print('identity\tcommand\tstatus\trequests\tconditional_requests')
    for key in sorted({key for key, _ in counts}):
        print(*key, counts[key, 'requests'], counts[key, 'conditional_requests'], sep='\t')
    if skipped:
        print(f'Skipped {skipped} invalid lines', file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
