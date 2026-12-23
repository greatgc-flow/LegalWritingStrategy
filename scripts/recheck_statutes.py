#!/usr/bin/env python3
"""Reproduce recorded article hashes; never accept changed law text automatically.

Hashes cover NFC UTF-8 Markdown from the article heading to the next article
heading (or supplementary provisions/end of file), with LF and one final newline.
This detects upstream text changes, not legal applicability or official currency.
--update renews dates only after every recorded hash and TEXT_MATCH status passes.

--as-of D searches the dated upstream history instead: for each row it prints the revision of the latest
day (Korean time) not after D. A date of that history may be the promulgation or the effective date, and
supplementary provisions can differ, so a candidate is never verified: exit 2, nothing written.
"""
import argparse
import csv
import hashlib
import io
import json
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path, PurePosixPath
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM = 'https://raw.githubusercontent.com/legalize-kr/legalize-kr/'
COMMITS = 'https://api.github.com/repos/legalize-kr/legalize-kr/commits'
KOREA = timezone(timedelta(hours=9))
AGENT = {'User-Agent': 'statute-recheck'}
LARGEST = 20_000_000  # bytes of one reply
PAGES = 50  # of 100 revisions each
ARTICLE = re.compile(r'^#{1,6}[ \t]+(제\d+조(?:의\d+)?)(?=[ \t(（]|$)[^\n]*', re.M)


def source_path(source):
    if not isinstance(source, str):
        raise ValueError('invalid upstream source path')
    match = re.search(r'(?:^|\s)(kr/[^\s?#%\\]+\.md)$', source)
    if not match or any(part in ('.', '..') for part in match[1].split('/')):
        raise ValueError('invalid upstream source path')
    path = match[1]
    if '\\' in path or PurePosixPath(path).is_absolute():
        raise ValueError('invalid upstream source path')
    return path


class SameAddress(HTTPRedirectHandler):
    def redirect_request(self, request, reply, code, message, headers, address):
        raise OSError(f'the upstream redirects ({code})')


def urlopen(request, timeout):
    return build_opener(SameAddress).open(request, timeout=timeout)


def download(url):
    try:
        with urlopen(Request(url, headers=AGENT), timeout=30) as response:
            data = response.read(LARGEST + 1)
    except HTTPException as error:
        raise OSError('broken reply: ' + type(error).__name__) from None
    if len(data) > LARGEST:
        raise ValueError('reply too large')
    return data.decode('utf-8-sig')


def fetch(path, ref='main'):
    return download(UPSTREAM + ref + '/' + quote(path, safe='/'))


def fetch_history(path):
    """(commit date, commit) of every revision of the file, as the upstream lists them."""
    found = []
    for page in range(1, PAGES + 1):
        reply = download(f'{COMMITS}?path={quote(path, safe="")}&per_page=100&page={page}')
        try:
            entries = json.loads(reply)
            listed = [(entry['commit']['committer']['date'], entry['sha']) for entry in entries]
            if not isinstance(entries, list) or not all(re.fullmatch(r'[0-9a-f]{40}', sha) for _, sha in listed):
                raise ValueError('unexpected history reply')
        except (KeyError, TypeError, RecursionError):
            raise ValueError('unexpected history reply') from None
        found += listed
        if len(listed) < 100:
            return found
    raise ValueError('history too long')


def article_hash(text, article):
    if not isinstance(article, str) or not article:
        raise ValueError('missing article')
    text = unicodedata.normalize('NFC', text.replace('\r\n', '\n').replace('\r', '\n'))
    # Supplementary provisions can repeat main-law article numbers.
    text = re.split(r'^#{1,6}[ \t]+부칙\b', text, maxsplit=1, flags=re.M)[0]
    headings = list(ARTICLE.finditer(text))
    found = [index for index, heading in enumerate(headings) if heading[1] == unicodedata.normalize('NFC', article)]
    if len(found) != 1:
        raise ValueError('missing or ambiguous article: ' + article)
    index = found[0]
    end = headings[index+1].start() if index+1 < len(headings) else len(text)
    block = text[headings[index].start():end].strip() + '\n'
    return hashlib.sha256(block.encode('utf-8')).hexdigest()


def verify_rows(rows, fetcher=fetch):
    errors, sources = [], {}
    for row in rows:
        rid = row.get('id') or '<missing id>'
        try:
            expected = row.get('text_sha256', '')
            if not re.fullmatch(r'[0-9a-fA-F]{64}', expected or ''):
                raise ValueError('invalid text_sha256')
            if row.get('status') != 'TEXT_MATCH':
                raise ValueError('status must already be TEXT_MATCH')
            path = source_path(row.get('source', ''))
            if path not in sources:
                try:
                    sources[path] = fetcher(path)
                except (OSError, ValueError, UnicodeError) as error:
                    sources[path] = error
            if isinstance(sources[path], Exception):
                raise ValueError('fetch failed: ' + str(sources[path]))
            actual = article_hash(sources[path], row.get('article', ''))
            if actual != expected.lower():
                raise ValueError(f'hash mismatch: expected={expected} actual={actual}')
        except (OSError, ValueError, UnicodeError) as error:
            errors.append(f'FAIL {rid}: {error}')
    return errors


def korean_day(moment):
    when = datetime.fromisoformat(moment)
    if when.tzinfo is None:
        raise ValueError('history date without a time zone: ' + moment)
    return when.astimezone(KOREA).date()


def candidates(rows, day, fetcher, history):
    """Lines to print and whether any row could not be searched. Each history and revision is fetched once."""
    lines, failed, seen = [], False, {}

    def once(key, get):
        if key not in seen:
            try:
                seen[key] = get()
            except (OSError, ValueError, TypeError) as error:
                seen[key] = ValueError('fetch failed: ' + str(error))
        if isinstance(seen[key], ValueError):
            raise seen[key]
        return seen[key]

    for row in rows:
        rid = row.get('id') or '<missing id>'
        try:
            path = source_path(row.get('source', ''))
            dated = once(path, lambda: [(korean_day(when), ref) for when, ref in history(path)])
            latest = max((when for when, _ in dated if when <= day), default=None)
            if latest is None:
                raise ValueError(f'no revision at or before {day}')
            found = []
            for ref in (ref for when, ref in dated if when == latest):
                text = once((path, ref), lambda: fetcher(path, ref))
                found.append(f'CANDIDATE {rid} {latest} {article_hash(text, row.get("article", ""))} UNVERIFIED')
            lines += found
        except ValueError as error:
            failed = True
            lines.append(f'FAIL {rid}: {error}')
    return lines, failed


def run(ledger, update=False, fetcher=fetch, today=None, as_of=None, history=fetch_history):
    if as_of is not None:
        if update:
            print('FAIL ledger: --as-of cannot be used with --update')
            return 1
        try:
            day = date.fromisoformat(as_of)
        except ValueError:
            day = None
        if day is None or day.isoformat() != as_of:
            print('FAIL ledger: --as-of takes YYYY-MM-DD')
            return 1
    with ledger.open(encoding='utf-8-sig', newline='') as handle:
        reader = csv.DictReader(handle)
        fields, rows = reader.fieldnames, list(reader)
    required = {'id', 'source', 'article', 'text_sha256', 'checked_on', 'recheck_by', 'status'}
    if not fields or not required <= set(fields) or not rows:
        print('FAIL ledger: missing columns or rows')
        return 1
    if as_of is not None:
        lines, failed = candidates(rows, day, fetcher, history)
        print('\n'.join(lines))
        return 1 if failed else 2
    errors = verify_rows(rows, fetcher)
    if errors:
        print('\n'.join(errors))
        return 1
    if update:
        checked = today or date.today()
        for row in rows:
            row.update(checked_on=checked.isoformat(), recheck_by=(checked+timedelta(days=90)).isoformat())
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=fields, lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
        temporary = ledger.with_name(ledger.name + '.tmp')
        with temporary.open('xb') as handle:
            handle.write(output.getvalue().encode('utf-8'))
        try:
            temporary.replace(ledger)
        finally:
            temporary.unlink(missing_ok=True)
    for row in rows:
        print('PASS ' + row['id'] + (' dates renewed' if update else ' hash matched'))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--update', action='store_true')
    parser.add_argument('--as-of', metavar='YYYY-MM-DD')
    parser.add_argument('--ledger', type=Path, default=ROOT/'references/statute_ledger.csv')
    args = parser.parse_args(argv)
    try:
        return run(args.ledger, args.update, as_of=args.as_of)
    except (OSError, ValueError, csv.Error) as error:
        print('FAIL ledger: ' + str(error))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
