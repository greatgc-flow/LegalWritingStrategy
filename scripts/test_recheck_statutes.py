"""Offline, fictional statute-hash tests. No live network requests."""
import contextlib
import csv
import hashlib
import http.server
import io
import json
import tempfile
import threading
import unittest
import unicodedata
from datetime import date
from pathlib import Path
from unittest import mock

import recheck_statutes as recheck
from recheck_statutes import article_hash, run, source_path

TEXT = '##### 제1조 (가상)\n\n가상 첫 규정.\n\n##### 제69조의4 (가상)\n\n가상 두 번째 규정.\n'


class StatuteRecheckTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        self.ledger = directory/'ledger.csv'
        self.rows = [dict(id='ST0'+str(index), source='legalize-kr GitHub upstream kr/가상법/법률.md',
                          article=article, text_sha256=article_hash(TEXT,article),
                          checked_on='2000-01-01', recheck_by='2000-03-31', status='TEXT_MATCH')
                     for index, article in enumerate(('제1조','제69조의4'),1)]
        self.write()

    def write(self):
        output = io.StringIO()
        writer = csv.DictWriter(output,fieldnames=self.rows[0],lineterminator='\n')
        writer.writeheader()
        writer.writerows(self.rows)
        self.ledger.write_bytes(output.getvalue().encode('utf-8'))

    def inspect(self, fetcher=lambda path: TEXT, update=False):
        self.output = io.StringIO()
        with contextlib.redirect_stdout(self.output):
            return run(self.ledger,update,fetcher,today=date(2026,11,9))

    def test_matching_verify_is_read_only_and_caches_each_file(self):
        original = self.ledger.read_bytes()
        calls = []
        self.assertEqual(self.inspect(lambda path: calls.append(path) or TEXT),0)
        self.assertEqual(calls,['kr/가상법/법률.md'])
        self.assertEqual(self.ledger.read_bytes(),original)

    def test_update_renews_dates_only_after_all_match(self):
        self.assertEqual(self.inspect(update=True),0)
        with self.ledger.open(encoding='utf-8',newline='') as handle:
            rows = list(csv.DictReader(handle))
        for before, after in zip(self.rows,rows):
            self.assertEqual(after,{**before,'checked_on':'2026-11-09','recheck_by':'2027-02-07'})

    def test_late_mismatch_never_updates_any_row(self):
        original = self.ledger.read_bytes()
        self.assertEqual(self.inspect(lambda path:TEXT.replace('두 번째','변경된'),update=True),1)
        self.assertIn('FAIL ST02: hash mismatch',self.output.getvalue())
        self.assertEqual(self.ledger.read_bytes(),original)

    def test_fetch_failure_reports_each_row_and_writes_nothing(self):
        original = self.ledger.read_bytes()
        def unavailable(path):
            raise OSError('offline synthetic failure')
        self.assertEqual(self.inspect(unavailable,update=True),1)
        for rid in ('ST01','ST02'):self.assertIn('FAIL '+rid+': fetch failed',self.output.getvalue())
        self.assertEqual(self.ledger.read_bytes(),original)

    def test_missing_article_is_a_failure_without_update(self):
        original = self.ledger.read_bytes()
        self.assertEqual(self.inspect(lambda path:'##### 제1조 (가상)\n가상 첫 규정.\n',True),1)
        self.assertIn('FAIL ST02: missing or ambiguous article',self.output.getvalue())
        self.assertEqual(self.ledger.read_bytes(),original)

    def test_subarticle_is_exact_and_stops_at_next_heading(self):
        block = '##### 제69조의4 (가상)\n\n가상 규정.\n'
        text = '##### 제69조 (별개)\n앞 조문\n'+block+'\n##### 제70조 (다음)\n다음 조문\n'
        self.assertEqual(article_hash(text,'제69조의4'),hashlib.sha256(block.encode('utf-8')).hexdigest())

    def test_nfc_and_lf_are_reproducible(self):
        variant = unicodedata.normalize('NFD',TEXT).replace('\n','\r\n')
        self.assertEqual(article_hash(variant,'제69조의4'),article_hash(TEXT,'제69조의4'))

    def test_supplementary_repeated_article_is_excluded(self):
        self.assertEqual(article_hash(TEXT+'\n## 부칙\n##### 제1조 (부칙)\n별도 규정\n','제1조'),
                         article_hash(TEXT,'제1조'))
        with self.assertRaisesRegex(ValueError,'ambiguous'):
            article_hash(TEXT+'\n##### 제1조 (중복)\n중복 규정\n','제1조')

    def test_invalid_hash_and_nonmatched_status_cannot_be_renewed(self):
        for changes in ({'text_sha256':''},{'status':'UNVERIFIED'}):
            self.rows[0].update(text_sha256=article_hash(TEXT,'제1조'),status='TEXT_MATCH')
            self.rows[0].update(changes)
            self.write()
            original = self.ledger.read_bytes()
            self.assertEqual(self.inspect(update=True),1)
            self.assertEqual(self.ledger.read_bytes(),original)

    def test_source_path_is_fixed_to_upstream_kr_markdown(self):
        self.assertEqual(source_path(self.rows[0]['source']),'kr/가상법/법률.md')
        for value in ('https://example.com/law.md','kr/../law.md','kr/law.txt'):
            with self.assertRaises(ValueError):source_path(value)



OLD, NEW = TEXT, TEXT.replace('첫 규정', '바뀐 규정')
PATH = 'kr/가상법/법률.md'
HISTORY = [('2031-01-01T00:00:00+09:00', 'b'*40), ('2030-01-01T00:00:00+09:00', 'a'*40)]
REVISIONS = {'a'*40: OLD, 'b'*40: NEW}


class AsOfTests(StatuteRecheckTests.__base__):
    setUp = StatuteRecheckTests.setUp
    write = StatuteRecheckTests.write

    def as_of(self, day, history=HISTORY, revisions=REVISIONS, update=False):
        self.calls = []
        def fetcher(path, ref):
            self.calls.append((path, ref))
            return revisions[ref]
        def listed(path):
            self.calls.append(path)
            if isinstance(history, Exception):
                raise history
            return history
        self.output = io.StringIO()
        original = self.ledger.read_bytes()
        with contextlib.redirect_stdout(self.output):
            code = run(self.ledger, update, fetcher, as_of=day, history=listed)
        self.assertEqual(self.ledger.read_bytes(), original)
        return code, self.output.getvalue().splitlines()

    def lines(self, when, text):
        return ['CANDIDATE '+row['id']+' '+when+' '+article_hash(text, row['article'])+' UNVERIFIED'
                for row in self.rows]

    def test_asof_statute(self):
        self.assertEqual(self.as_of('2030-12-31'), (2, self.lines('2030-01-01', OLD)))
        self.assertEqual(self.calls, [PATH, (PATH, 'a'*40)])
        self.assertEqual(self.as_of('2031-01-01'), (2, self.lines('2031-01-01', NEW)))
        self.assertEqual(self.as_of('2040-01-01'), (2, self.lines('2031-01-01', NEW)))

    def test_update_is_refused_before_anything_is_asked(self):
        self.assertEqual(self.as_of('2030-12-31', update=True),
                         (1, ['FAIL ledger: --as-of cannot be used with --update']))
        self.assertEqual(self.calls, [])

    def test_the_day_is_the_korean_one(self):
        history = [('2029-12-31T15:00:00Z', 'a'*40), ('2030-12-31T15:00:00Z', 'b'*40)]
        self.assertEqual(self.as_of('2030-01-01', history), (2, self.lines('2030-01-01', OLD)))
        self.assertEqual(self.as_of('2030-12-31', history), (2, self.lines('2030-01-01', OLD)))
        self.assertEqual(self.as_of('2031-01-01', history), (2, self.lines('2031-01-01', NEW)))

    def test_every_revision_of_the_latest_day_is_a_candidate(self):
        history = [('2030-01-01T09:00:00+09:00', 'b'*40), ('2030-01-01T00:00:00+09:00', 'a'*40),
                   ('2029-01-01T00:00:00+09:00', 'c'*40)]
        code, lines = self.as_of('2030-06-01', history)
        self.assertEqual((code, sorted(lines)), (2, sorted(self.lines('2030-01-01', NEW) + self.lines('2030-01-01', OLD))))

    def test_what_cannot_be_checked_fails(self):
        for name, day, history, revisions, message in (
                ('before the history', '2029-01-01', HISTORY, REVISIONS, 'no revision at or before 2029-01-01'),
                ('history', '2030-12-31', OSError('offline'), REVISIONS, 'fetch failed: offline'),
                ('empty history', '2030-12-31', [], REVISIONS, 'no revision at or before 2030-12-31'),
                ('bad moment', '2030-12-31', [('soon', 'a'*40)], REVISIONS, 'fetch failed:'),
                ('no zone', '2030-12-31', [('2030-01-01T00:00:00', 'a'*40)], REVISIONS, 'fetch failed:'),
                ('article', '2030-12-31', HISTORY, {'a'*40: '##### 제9조 (가상)\n'}, 'missing or ambiguous article')):
            with self.subTest(name=name):
                code, lines = self.as_of(day, history, revisions)
                self.assertEqual((code, len(lines)), (1, 2), lines)
                for row, line in zip(self.rows, lines):
                    self.assertTrue(line.startswith('FAIL '+row['id']+': '), line)
                    self.assertIn(message, line)

    def test_one_failed_row_fails_the_run(self):
        self.rows[1]['article'] = '제7조'
        self.write()
        code, lines = self.as_of('2030-12-31')
        self.assertEqual((code, lines[0], lines[1].split(':')[0]),
                         (1, 'CANDIDATE ST01 2030-01-01 '
                          + article_hash(OLD, '제1조') + ' UNVERIFIED', 'FAIL ST02'))

    def test_a_date_that_is_no_date(self):
        for day in ('2030-1-1', '20300101', '2030-02-30', ''):
            with self.subTest(day=day):
                self.assertEqual(self.as_of(day), (1, ['FAIL ledger: --as-of takes YYYY-MM-DD']))

    def test_status_and_recorded_hash_do_not_matter_for_a_search(self):
        for row in self.rows:
            row.update(status='UNVERIFIED', text_sha256='')
        self.write()
        self.assertEqual(self.as_of('2030-12-31'), (2, self.lines('2030-01-01', OLD)))


class Upstream(unittest.TestCase):
    def answers(self, *bodies):
        requests = []
        replies = list(bodies)
        def opened(request, timeout):
            requests.append(request.full_url)
            return io.BytesIO(replies.pop(0))
        return requests, mock.patch.object(recheck, 'urlopen', opened)

    def commit(self, when, sha):
        return {'sha': sha, 'commit': {'committer': {'date': when}}}

    def test_history_reads_every_page(self):
        first = [self.commit('2030-01-01T00:00:00Z', f'{n:040x}') for n in range(100)]
        requests, patched = self.answers(json.dumps(first).encode(), json.dumps([self.commit('x', 'b'*40)]).encode())
        with patched:
            found = recheck.fetch_history(PATH)
        self.assertEqual((len(found), found[-1]), (101, ('x', 'b'*40)))
        self.assertEqual([url.split('&page=')[1] for url in requests], ['1', '2'])
        self.assertTrue(requests[0].startswith(
            'https://api.github.com/repos/legalize-kr/legalize-kr/commits?path=kr%2F%EA%B0%80'), requests[0])

    def test_a_reply_of_another_shape_is_an_error(self):
        for body in (b'{"message": "rate limit"}', b'{}', b'[{"sha": "a"}]', b'not json', b'[1]',
                     b'[{"sha": "../x", "commit": {"committer": {"date": "d"}}}]'):
            with self.subTest(body=body):
                _, patched = self.answers(body)
                with patched, self.assertRaises(ValueError):
                    recheck.fetch_history(PATH)

    def test_what_a_reply_may_not_do(self):
        full = json.dumps([self.commit('2030-01-01T00:00:00Z', f'{n:040x}') for n in range(100)]).encode()
        requests, patched = self.answers(*[full]*(recheck.PAGES+1))
        with patched, self.assertRaisesRegex(ValueError, 'history too long'):
            recheck.fetch_history(PATH)
        self.assertEqual(len(requests), recheck.PAGES)
        with mock.patch.object(recheck, 'LARGEST', 5):
            for body, fits in ((b'12345', True), (b'123456', False)):
                _, patched = self.answers(body)
                with patched:
                    if fits:
                        self.assertEqual(recheck.fetch('kr/a.md'), '12345')
                    else:
                        with self.assertRaisesRegex(ValueError, 'reply too large'):
                            recheck.fetch('kr/a.md')
        asked = []
        class Reply(io.BytesIO):
            def read(self, size=-1):
                asked.append(size)
                return super().read(size)
        with mock.patch.object(recheck, 'urlopen', lambda request, timeout: Reply(b'x')):
            recheck.fetch('kr/a.md')
        self.assertEqual(asked, [recheck.LARGEST + 1])
        _, patched = self.answers(b'['*200000)
        with patched, self.assertRaises(ValueError):
            recheck.fetch_history(PATH)
        with (mock.patch.object(recheck, 'urlopen', side_effect=recheck.HTTPException('x')),
              self.assertRaisesRegex(OSError, 'broken reply: HTTPException')):
            recheck.fetch('kr/a.md')

    def test_no_redirect_is_followed(self):
        asked = []
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append((self.path, self.headers['User-Agent']))
                self.send_response(302)
                self.send_header('Location', '/elsewhere')
                self.end_headers()
            def log_message(self, *args):
                pass
        with http.server.HTTPServer(('127.0.0.1', 0), Handler) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                with self.assertRaisesRegex(OSError, 'redirects'):
                    recheck.download(f'http://127.0.0.1:{server.server_port}/first')
            finally:
                server.shutdown()
        self.assertEqual(asked, [('/first', 'statute-recheck')])

    def test_a_hostile_reply_fails_the_run(self):
        """T55: each gives FAIL and exit 1, and the ledger stays."""
        def redirected(request, timeout):
            raise OSError('the upstream redirects (302)')
        full = json.dumps([self.commit('2030-01-01T00:00:00Z', f'{n:040x}') for n in range(100)]).encode()
        with tempfile.TemporaryDirectory() as folder:
            ledger = Path(folder)/'ledger.csv'
            data = ('id,source,article,text_sha256,checked_on,recheck_by,status\n'
                    'ST01,kr/note about somebody '+PATH+',제1조,,,,\n').encode('utf-8')
            ledger.write_bytes(data)
            for reply, message in ((redirected, 'redirects'), (lambda r, timeout: io.BytesIO(b'x'*11), 'too large'),
                                   (lambda r, timeout: io.BytesIO(full), 'too long')):
                asked, output = [], io.StringIO()
                def opened(request, timeout):
                    asked.append(request.full_url)
                    return reply(request, timeout)
                largest = 10 if message == 'too large' else 20_000_000
                with (self.subTest(message=message), mock.patch.object(recheck, 'urlopen', opened),
                      mock.patch.object(recheck, 'LARGEST', largest), contextlib.redirect_stdout(output)):
                    self.assertEqual(run(ledger, as_of='2030-12-31'), 1)
                    self.assertIn('FAIL ST01: fetch failed: ', output.getvalue())
                    self.assertIn(message, output.getvalue())
                    self.assertEqual(ledger.read_bytes(), data)
                    self.assertNotIn('note', ''.join(asked))
        self.assertEqual((recheck.LARGEST, recheck.PAGES), (20_000_000, 50))

    def test_only_the_path_leaves_the_ledger(self):
        self.assertEqual(source_path('kr/note about a client '+PATH), PATH)
        for value in ('kr/a b.md', 'kr/%2e%2e/a.md', 'kr/a?b.md', 'kr/a#b.md'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                source_path(value)

    def test_a_revision_is_fetched_by_its_commit(self):
        requests, patched = self.answers('\ufeff본문'.encode(), '본문'.encode())
        with patched:
            self.assertEqual((recheck.fetch('kr/a.md', 'a'*40), recheck.fetch('kr/a.md')), ('본문', '본문'))
        base = 'https://raw.githubusercontent.com/legalize-kr/legalize-kr/'
        self.assertEqual(requests, [base + 'a'*40 + '/kr/a.md', base + 'main/kr/a.md'])

    def test_command_line(self):
        with mock.patch.object(recheck, 'run', return_value=2) as called:
            self.assertEqual(recheck.main(['--as-of', '2030-12-31', '--ledger', 'x.csv']), 2)
            self.assertEqual(recheck.main(['--ledger', 'x.csv']), 2)
        self.assertEqual([c.args[:2] + (c.kwargs['as_of'],) for c in called.call_args_list],
                         [(Path('x.csv'), False, '2030-12-31'), (Path('x.csv'), False, None)])


if __name__ == '__main__':
    unittest.main()
