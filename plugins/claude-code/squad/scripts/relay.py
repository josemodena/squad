#!/usr/bin/env python3
"""squad relay: the write-ahead relay between the two Project Manager sessions.

Every message between the management and the work session is written here
before it is sent, so a lost delivery is found and sent again. The file is
`<runtime>/pm/relay.jsonl`: one JSON object per line, later lines for an id
overriding earlier ones, written under `<runtime>/pm/relay.lock`.

    relay.py add --to management|work --kind KIND --file F | --text=TEXT | -- TEXT   (prints the id)
    relay.py sent ID --result delivered|failed
    relay.py seen ID     (before acting: prints new, exit 0, or seen, exit 3)
    relay.py ack ID                                          (after acting on it)
    relay.py list [--to ROLE] [--unacked] [--json]
"""
import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import sys
import time

from squad_runtime import root, settings

MARK = '\u00b7'   # the management session's whole reply when nothing more is due
KINDS = {'management': ('decision', 'warning', 'done', 'status', 'answer'),
         'work': ('instruction', 'decision', 'priority', 'question')}


def clock():
    """The clock; fixtures set SQUAD_PM_NOW (epoch seconds)."""
    return float(os.environ.get('SQUAD_PM_NOW') or time.time())


def local_date(when):
    return time.strftime('%Y-%m-%d', time.localtime(when))


def directory_of(config):
    return root(config) / 'pm'


@contextmanager
def locked(directory):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / 'relay.lock').open('a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def items(directory):
    """Every item by id, in the order added, each line folded over the last."""
    out = {}
    try:
        lines = (Path(directory) / 'relay.jsonl').read_text().splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and isinstance(item.get('id'), str):
            out.setdefault(item['id'], {}).update(item)
    return out


def append(directory, record):
    """One line, under the lock. A last line cut off before its newline (a crash, a full disk)
    is ended first, so the record is never glued onto it and lost."""
    with (Path(directory) / 'relay.jsonl').open('a+b') as f:
        size = f.seek(0, os.SEEK_END)
        torn = False
        if size:
            f.seek(size - 1)
            torn = f.read(1) != b'\n'
        f.write((b'\n' if torn else b'') + json.dumps(record, sort_keys=True).encode() + b'\n')
        f.flush()
        os.fsync(f.fileno())


def taken_ids(directory, prefix):
    """Every number used with the prefix, torn lines included, so an id is never handed out twice."""
    try:
        text = (Path(directory) / 'relay.jsonl').read_text(errors='replace')
    except OSError:
        return []
    return [int(n) for n in re.findall(r'(?<!\\)"id": "' + re.escape(prefix) + r'(\d+)"', text)]


def add(directory, to, kind, text, now=None):
    if kind not in KINDS.get(to, ()):
        raise ValueError('a message to %s is one of: %s' % (to, ', '.join(KINDS.get(to, ('management', 'work')))))
    when = clock() if now is None else now
    directory = Path(directory)
    with locked(directory):
        prefix = 'r-' + time.strftime('%Y%m%d', time.gmtime(when)) + '-'
        taken = taken_ids(directory, prefix)
        rid = prefix + '%04d' % (max(taken, default=0) + 1)
        append(directory, {'id': rid, 'to': to, 'kind': kind, 'text': text, 'added_at': when, 'sends': 0,
                           'last_sent_at': None, 'result': None, 'acked_at': None})
        if kind == 'status':
            (directory / ('status-sent-' + local_date(when))).touch()
    return rid


def update(directory, rid, change):
    """Append fields for an existing id; change(item) returns the fields, or None to write nothing."""
    directory = Path(directory)
    with locked(directory):
        item = items(directory).get(rid)
        if item is None:
            raise ValueError('no relay item ' + rid)
        fields = change(item)
        if fields:
            append(directory, dict(fields, id=rid))
        return item, fields


def sent(directory, rid, result, now=None):
    when = clock() if now is None else now
    update(directory, rid, lambda item: {'sends': int(item.get('sends') or 0) + 1, 'last_sent_at': when,
                                         'result': result})


def ack(directory, rid, now=None):
    """'acked', or 'duplicate' for an id acked before (nothing is written)."""
    when = clock() if now is None else now
    _, fields = update(directory, rid, lambda item: None if item.get('acked_at') else {'acked_at': when})
    return 'acked' if fields else 'duplicate'


def seen(directory, rid, now=None):
    """'new' the first time a receiver checks an id it has not acked, recorded under the lock;
    'seen' for every later check and for an acked id."""
    when = clock() if now is None else now
    _, fields = update(directory, rid, lambda item: None if item.get('seen_at') or item.get('acked_at')
                       else {'seen_at': when})
    return 'new' if fields else 'seen'


def note(directory, rid, **fields):
    update(directory, rid, lambda item: fields)


def first_line(item):
    return (str(item.get('text') or '').strip().splitlines() or [''])[0].strip()


def main(args=None):
    parser = argparse.ArgumentParser(prog='squad relay', description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='command', required=True)
    a = sub.add_parser('add')
    a.add_argument('--to', required=True, choices=sorted(KINDS))
    a.add_argument('--kind', required=True)
    source = a.add_mutually_exclusive_group(required=True)
    source.add_argument('--file')
    source.add_argument('--text', help='the message itself, so no file has to be written first; '
                        'write --text=TEXT, or put the text after --, when it starts with -')
    source.add_argument('body', nargs='?', metavar='TEXT', help='the message, after --')
    s = sub.add_parser('sent')
    s.add_argument('id')
    s.add_argument('--result', required=True, choices=('delivered', 'failed'))
    sub.add_parser('seen').add_argument('id')
    sub.add_parser('ack').add_argument('id')
    li = sub.add_parser('list')
    li.add_argument('--to', choices=sorted(KINDS))
    li.add_argument('--unacked', action='store_true')
    li.add_argument('--json', action='store_true')
    opts = parser.parse_args(args)
    directory = directory_of(settings(os.environ.get('SQUAD_SETTINGS') or None))
    if opts.command == 'add':
        text = (opts.file and Path(opts.file).read_text()) or opts.text or opts.body or ''
        if not text.strip():
            raise ValueError('the message is empty: give its text')
        print(add(directory, opts.to, opts.kind, text.rstrip('\n')))
    elif opts.command == 'sent':
        sent(directory, opts.id, opts.result)
        print('recorded %s %s' % (opts.id, opts.result))
    elif opts.command == 'seen':
        answer = seen(directory, opts.id)
        print(answer)
        return 0 if answer == 'new' else 3
    elif opts.command == 'ack':
        if ack(directory, opts.id) != 'acked':
            print('duplicate: %s was acked before; write nothing' % opts.id)
        elif items(directory).get(opts.id, {}).get('to') == 'management':
            # The harness may ask for output after this: the message must not be written twice.
            print('acked %s: your message for it is written; end the turn with %s alone, '
                  'and if asked for output, write %s only.' % (opts.id, MARK, MARK))
        else:
            print('acked ' + opts.id)
    else:
        chosen = [dict(item) for item in items(directory).values()
                  if (not opts.to or item.get('to') == opts.to) and not (opts.unacked and item.get('acked_at'))]
        if opts.json:
            print(json.dumps(chosen, indent=2))
        for item in [] if opts.json else chosen:
            print('%s to %s, %s: %s' % (item['id'], item.get('to'), 'acked' if item.get('acked_at') else
                                        'unacked, sent %d times' % int(item.get('sends') or 0), first_line(item)))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError) as exc:
        print('squad relay: ' + str(exc), file=sys.stderr)
        sys.exit(1)
