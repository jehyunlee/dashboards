import json
import sqlite3
from contextlib import closing
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import gjc_usage_reporter as reporter
import native_usage


NOW = int(time.time()) // 300 * 300


def iso(offset):
    return datetime.fromtimestamp(NOW + offset, timezone.utc).isoformat().replace('+00:00', 'Z')


def agy(step=3, **changes):
    row = dict(type='PLANNER_RESPONSE', status='DONE', model='gemini-4-neon-high', step_index=step,
               input_tokens=5, output_tokens=3, cache_read_tokens=40, created_at=iso(-1), thinking='private')
    row.update(changes)
    return json.dumps(row) + '\n'


def claude(identifier, n=10, offset=0, model='claude-opus-4-8'):
    return json.dumps({'type': 'assistant', 'timestamp': iso(offset), 'message': {
        'role': 'assistant', 'id': identifier, 'model': model, 'content': 'private', 'usage': {
            'input_tokens': 12, 'output_tokens': n, 'cache_creation_input_tokens': 8,
            'cache_read_input_tokens': 100, 'cache_creation': {'ephemeral_5m_input_tokens': 8},
        }}}) + '\n'


class NativeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.logs = self.root / 'one/.system_generated/logs'
        self.logs.mkdir(parents=True)
        self.cache = {}

    def collect(self, provider='gemini_sub', now=NOW):
        return native_usage.collect(self.root, provider, self.cache, cutoff=now-30*86400, now=now, step=300)

    def test_antigravity_canonical_only_and_rewrites(self):
        primary = self.logs / 'transcript.jsonl'
        primary.write_text(agy() + agy() + agy(5, status='RUNNING') + agy(6, model='other'))
        (self.logs / 'transcript_full.jsonl').write_text(agy() + agy(99))
        (self.logs / 'chunks').mkdir()
        (self.logs / 'chunks/chunk.jsonl').write_text(agy(99))
        other = self.root / 'another/.system_generated/logs'
        other.mkdir(parents=True)
        (other / 'transcript_full.jsonl').write_text(agy())
        bins, status = self.collect()
        self.assertEqual(status, 'ok')
        self.assertEqual(bins[str(NOW-300)], {'input': 10, 'output': 6, 'cacheRead': 80, 'cacheCreation': 0})
        self.assertNotIn('private', json.dumps(self.cache))
        with patch.object(native_usage, '_scan', side_effect=AssertionError('re-read unchanged files')):
            self.assertEqual(self.collect(), (bins, status))
        primary.write_text(agy(output_tokens=13))
        self.assertEqual(self.collect()[0][str(NOW-300)]['output'], 16)

    def test_claude_cross_file_replays_cache_and_time_boundaries(self):
        file = self.root / 'chat.jsonl'
        file.write_text(claude('msg1', 2) + claude('msg1', 20) + claude('local', model='Qwen')
                        + claude('expired', offset=-30*86400-1) + claude('future', offset=1))
        (self.logs / 'child.jsonl').write_text(claude('msg1', 20) + claude('msg2', 10, -3600))
        bins, status = self.collect('anthropic')
        self.assertEqual(status, 'ok')
        self.assertEqual(len(bins), 2)
        self.assertEqual(bins[str(NOW)], {'input': 12, 'output': 20, 'cacheRead': 100, 'cacheCreation': 8})
        self.assertEqual(bins[str(NOW-3600)]['output'], 10)
        self.assertNotIn('msg1', json.dumps(self.cache))
        self.assertEqual(self.collect('anthropic', NOW+1)[0][str(NOW)]['output'], 30)

    def test_partial_and_empty_are_distinct(self):
        path = self.logs / 'transcript.jsonl'
        path.write_text(agy() + agy(4, input_tokens=-3) + agy(5, created_at='invalid'))
        bins, status = self.collect()
        self.assertEqual(status, 'partial')
        self.assertEqual(bins[str(NOW-300)]['input'], 5)
        path.write_text(agy(4, created_at=iso(-86401)))
        bins, status = self.collect()
        series = reporter.subscription_series({k: {'gemini_sub': v} for k, v in bins.items()},
                                              'gemini_sub', datetime.fromtimestamp(NOW, timezone.utc), 'test', status)
        self.assertEqual(series['window_tokens'], 0)
        self.assertEqual(series['last_active_bin'], iso(-86700))
        self.assertEqual(series['collection_status'], 'ok')
        self.assertEqual(self.collect(now=NOW+31*86400)[0], {})

    def test_cowork_project_and_audit_share_ids_with_desktop(self):
        desktop = self.root / 'cowork'
        session = desktop / 'account/org/local_1'
        projects = session / '.claude/projects/work'
        projects.mkdir(parents=True)
        cli = self.root / 'cli'
        cli.mkdir()
        app = dict(json.loads(claude('app')), entrypoint='claude-desktop')
        (cli / 'one.jsonl').write_text(json.dumps(app) + '\n' + claude('cli'))
        (projects / 'work.jsonl').write_text(claude('copy') + claude('app'))
        another = json.loads(claude('audit-only'))
        another['_audit_timestamp'] = another.pop('timestamp')
        (session / 'audit.jsonl').write_text(claude('copy', 1) + json.dumps(another) + '\n')
        (session / 'unrelated.jsonl').write_text(claude('unrelated'))
        bins, status = native_usage.collect(cli, 'anthropic', self.cache, cutoff=NOW-86400,
                                            now=NOW, step=300, desktop=desktop)
        self.assertEqual(status, 'ok')
        combined = {}
        native_usage.add_to_dashboard(combined, 'anthropic', bins)
        series = reporter.subscription_series(combined, 'anthropic', datetime.fromtimestamp(NOW, timezone.utc),
                                              'Claude Code', status)
        self.assertEqual(series['window_tokens'], 4 * 130)
        self.assertEqual(series['desktop_24h'], 3 * 130)
        self.assertNotIn('private', json.dumps(self.cache))
        self.assertNotIn('audit-only', json.dumps(self.cache))
        self.assertIn('일반 채팅 미집계', series['source'])
        gemini = reporter.subscription_series({}, 'gemini_sub', datetime.fromtimestamp(NOW, timezone.utc),
                                              'Gemini CLI', status)
        self.assertNotIn('desktop_24h', gemini)
        self.assertIn('앱 토큰 미제공', gemini['source'])

    def test_gemini_activity_has_no_token_estimate_or_message_access(self):
        path = self.root / 'local' / 'ChatInfo2.store'
        path.parent.mkdir()
        with closing(sqlite3.connect(path)) as db:
            db.execute('CREATE TABLE ZCHATMESSAGESTOREDMODEL(ZCREATEDTIME REAL, ZISUSERTURN INTEGER)')
            apple = NOW - 978307200
            db.executemany('INSERT INTO ZCHATMESSAGESTOREDMODEL VALUES (?,?)',
                           [(apple,0), (apple-86401,1), (apple+20,1)])
            db.commit()
            self.assertFalse(native_usage.gemini_app_active(self.root, NOW))
            db.execute('INSERT INTO ZCHATMESSAGESTOREDMODEL VALUES (?,1)', (apple-5,))
            db.commit()
            self.assertTrue(native_usage.gemini_app_active(self.root, NOW))

    def test_combined_dashboard_no_relay_or_api_contamination(self):
        (self.logs / 'transcript.jsonl').write_text(agy())
        (self.root / 'chat.jsonl').write_text(claude('one'))
        repo = self.root / 'repo'
        (repo / '.git').mkdir(parents=True)
        (repo / 'data').mkdir()
        tokens = repo / 'data/tokens.json'
        tokens.write_text(json.dumps({'providers': [{'id': 'gemini'}, {'id': 'anthropic'}]}))
        state = self.root / 'state.json'
        key = str(NOW-300)
        state.write_text(json.dumps({'schema_version': reporter.SCHEMA_VERSION, 'bins': {
            key: {'gemini_sub': {'input': 10, 'sent_tokens': 10}, 'gemini': {'input': 2, 'sent_tokens': 2}}}}))
        with (patch.multiple(reporter, STATE=state, OTEL_USAGE=self.root / 'local.json',
                             OTEL_USAGE_API=self.root / 'api.json', GEMINI_CLI_DIR=self.root / 'no-gemini',
                             SESS_DIR=self.root / 'no-gjc', ANTIGRAVITY_BRAIN=self.root,
                             CLAUDE_PROJECTS=self.root, CODEX_HOME=self.root, DASHBOARD_DATA_REPO=repo,
                             KG_LEDGER=self.root / 'no-kg', CLAUDE_COWORK=self.root / 'no-cowork',
                             GEMINI_APP=self.root / 'no-app'),
              patch.object(reporter, 'active_subscription_providers', return_value=reporter.SUB_PROVIDERS),
              patch.object(reporter, 'post_with_circuit_breaker', side_effect=AssertionError('network')),
              patch.object(reporter, 'run_git') as git):
            git.return_value.returncode = 0
            git.return_value.stdout = ''
            reporter.main()
            reporter.main()
        self.assertEqual(json.loads(state.read_text())['bins'][key]['gemini_sub']['input'], 10)
        self.assertNotIn('private', tokens.read_text())
        gemini, claude_code = json.loads(tokens.read_text())['providers']
        self.assertEqual(gemini['subscription_series']['window_tokens'], 58)
        self.assertEqual(gemini['usage_series']['window_tokens'], 2)
        self.assertEqual(gemini['subscription_series']['collection_status'], 'ok')
        self.assertNotIn('window_cost', gemini['subscription_series'])
        self.assertEqual(claude_code['subscription_series']['window_tokens'], 130)
        self.assertEqual(claude_code['subscription_series']['last_active_bin'], iso(0))


if __name__ == '__main__':
    unittest.main()
