import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import gjc_usage_reporter as reporter
import kg_usage


class KGTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / 'usage.sqlite3'
        self.path.touch(mode=0o600)
        self.now = int(time.time()) // 300 * 300
        self.key = str(self.now)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE coverage(started INTEGER NOT NULL)')
            db.execute('INSERT INTO coverage VALUES (?)', (self.now - 86400,))
            db.execute('CREATE TABLE bins(t INTEGER,kind TEXT,input INTEGER,output INTEGER,cache_read INTEGER,'
                       'cache_creation INTEGER,missed INTEGER, PRIMARY KEY(t,kind))')

    def read(self, now=None, required=False):
        bins = {}
        status = dict.fromkeys(reporter.SUB_PROVIDERS, 'ok')
        t = now or self.now
        connected = kg_usage.add_to_dashboard(self.path, bins, status, now=t, cutoff=t-30*86400, required=required)
        return connected, bins, status

    def test_missing_unreadable_and_malformed_coverage(self):
        self.path.chmod(0o644)
        self.assertEqual(self.read()[2]['anthropic'], 'partial')
        self.path.chmod(0o600)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('INSERT INTO coverage VALUES (42)')
        self.assertEqual(self.read()[2]['openai'], 'partial')
        self.path.unlink()
        self.assertFalse(self.read()[0])
        self.assertEqual(self.read(required=True)[2]['anthropic'], 'partial')
        self.assertFalse(self.path.exists())

    def test_measured_windows_and_gap_expiry(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE coverage SET started=?', (self.now - 1,))
            db.executemany('INSERT INTO bins VALUES (?, ?, 1, 3, 0, 0, ?)', [
                (self.now, 'anthropic', 1), (self.now+300, 'openai', 0),
                (self.now-31*86400, 'anthropic', 0)])
        _, bins, status = self.read()
        self.assertEqual(list(bins), [self.key])
        self.assertEqual(status['anthropic'], 'partial')
        self.assertIn('부터', status['kg']['openai'])
        self.assertEqual(self.read(self.now+287*300)[2]['anthropic'], 'partial')
        _, _, status = self.read(self.now+288*300)
        self.assertEqual(status['anthropic'], 'ok')
        self.assertNotIn('부터', status['kg']['openai'])
        self.assertNotIn('4 포함', status['kg']['anthropic'])
        self.assertIn('4 포함', status['kg']['openai'])

    def test_full_publisher_twice_and_later_increase(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executemany('INSERT INTO bins VALUES (?, ?, ?, ?, ?, ?, 0)', [
                (self.now, 'anthropic', 3, 5, 80, 12), (self.now, 'openai', 4, 3, 2, 0),
                (self.now, 'anthropic_overage', 91, 1, 0, 0), (self.now, 'gemini_api', 10, 7, 3, 0),
                (self.now, 'anthropic_api', 8, 12, 10, 0), (self.now-300, 'anthropic_api', 5, 4, 0, 0)])
        state = self.root / 'state.json'
        original = {self.key: {'anthropic': {'input': 7, 'sent_tokens': 7, 'cost': 1},
                               'gemini': {'output': 2, 'sent_tokens': 2, 'cost': .04}}}
        state.write_text(json.dumps({'schema_version': reporter.SCHEMA_VERSION, 'bins': original}))
        repo = self.root / 'repo'
        (repo / '.git').mkdir(parents=True)
        (repo / 'data').mkdir()
        tokens = repo / 'data' / 'tokens.json'
        mb = repo / 'data' / 'gjc_macbook.json'
        dt = datetime.fromtimestamp(self.now, timezone.utc)
        admin = reporter.build_series_from_bins({self.key: {'anthropic': {'input': 40}}}, 'anthropic', dt, 'organization')
        tokens.write_text(json.dumps({'providers': [{'id': 'openai'}, {'id': 'gemini'},
            {'id': 'anthropic', 'usage_series': admin, 'billing': {'month_to_date_cost': 55}}]}))
        (self.root / 'chat.jsonl').write_text(json.dumps({'type': 'assistant', 'timestamp': dt.isoformat(),
            'message': {'id': 'private-id', 'role': 'assistant', 'model': 'claude-sonnet', 'content': 'private',
                        'usage': {'input_tokens': 19, 'output_tokens': 1}}}) + '\n')
        with (patch.multiple(reporter, STATE=state, OTEL_USAGE=self.root / 'sub.json',
                             OTEL_USAGE_API=self.root / 'api.json', KG_LEDGER=self.path,
                             SESS_DIR=self.root / 'no-gjc', GEMINI_CLI_DIR=self.root / 'no-legacy', GEMINI_APP=self.root,
                             ANTIGRAVITY_BRAIN=self.root, CLAUDE_PROJECTS=self.root, CLAUDE_COWORK=self.root/'cowork',
                             CODEX_HOME=self.root, DASHBOARD_DATA_REPO=repo),
              patch.object(reporter, 'active_subscription_providers', return_value=reporter.SUB_PROVIDERS),
              patch.object(reporter, 'post_with_circuit_breaker', side_effect=AssertionError('relay')),
              patch.object(reporter, 'run_git') as git,
              patch.object(reporter.time, 'time', return_value=self.now),
              patch.object(reporter, 'datetime', wraps=datetime) as clock):
            git.return_value.returncode = 0
            git.return_value.stdout = ''
            clock.now.return_value = dt
            for expected in (127, 127, 135):
                if expected == 135:
                    with closing(sqlite3.connect(self.path)) as db, db:
                        db.execute("UPDATE bins SET output=output+8 WHERE kind='anthropic'")
                reporter.main()
                for doc in (tokens, mb):
                    data = json.loads(doc.read_text())['providers']
                    if isinstance(data, list):
                        data = {p['id']: p for p in data}
                        self.assertEqual(data['anthropic']['billing']['month_to_date_cost'], 55)
                    sub = data['anthropic']['subscription_series']
                    self.assertEqual(sub['window_tokens'], expected)
                    self.assertNotIn('window_cost', sub)
                    self.assertIn('92 별도', sub['source'])
                    self.assertEqual(data['anthropic']['usage_series']['window_tokens'], 49)
                    self.assertEqual(data['openai']['subscription_series']['window_tokens'], 9)
                    self.assertEqual(data['gemini']['usage_series']['window_tokens'], 22)
                    self.assertEqual(data['gemini']['subscription_series']['window_tokens'], 0)
                    self.assertEqual(data['gemini']['billing']['usage']['total_tokens'], 22)
                    self.assertNotIn('month_to_date_cost', data['gemini']['billing'])
                    self.assertFalse(data['gemini']['billing']['cost_available'])
                    for secret in ('private', str(self.root), 'kg_tokens'):
                        self.assertNotIn(secret, doc.read_text())
                self.assertEqual(json.loads(state.read_text())['bins'], original)
                self.assertEqual(json.loads((self.root/'api.json').read_text())['bins'][self.key]['anthropic']['tokens'], 30)


if __name__ == '__main__':
    unittest.main()
