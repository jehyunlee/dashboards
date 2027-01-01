import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import codex_usage
import gjc_usage_reporter as reporter


START = int(datetime.now(timezone.utc).timestamp()) // 300 * 300


def event(seconds, total, output, cached, *, last=None, plan='pro'):
    usage = {'total_tokens': total, 'input_tokens': total - output, 'output_tokens': output,
             'cached_input_tokens': cached, 'reasoning_output_tokens': output // 2}
    return json.dumps({
        'type': 'event_msg',
        'timestamp': datetime.fromtimestamp(START + seconds, timezone.utc).isoformat().replace('+00:00', 'Z'),
        'payload': {'type': 'token_count', 'info': {'total_token_usage': usage, 'last_token_usage': last},
                    'rate_limits': {'plan_type': plan}},
    }) + '\n'


class CodexUsageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.file = self.home / 'sessions' / '2027' / '01' / '01' / 'rollout-id.jsonl'
        self.file.parent.mkdir(parents=True)
        self.state = {}

    def collect(self):
        codex_usage.collect(self.home, self.state, cutoff=START - 86400, prune_before=START - 172800, step=300)
        self.state = json.loads(json.dumps(self.state))
        bins = codex_usage.combined_bins({}, self.state)
        return {int(k) - START: v['openai'] for k, v in bins.items()}

    def test_repeated_totals_cached_reasoning_and_partial_write(self):
        first = event(20, 1000, 100, 800)
        second = event(300, 1600, 200, 1000)
        self.file.write_text(first + event(290, 1000, 100, 800) + second[:-1])
        self.assertEqual(self.collect(), {0: {'input': 100, 'output': 100, 'cacheRead': 800, 'codex_tokens': 1000}})
        with self.file.open('a') as stream:
            stream.write('\n' + event(301, 1600, 200, 1000))
        actual = self.collect()
        self.assertEqual(actual[300], {'input': 300, 'output': 100, 'cacheRead': 200, 'codex_tokens': 600})
        self.assertEqual(actual, self.collect())
        self.assertEqual(self.state[self.file.name]['offset'], self.file.stat().st_size)

    def test_baseline_retention_and_reset(self):
        self.file.write_text(event(-86401, 1000, 20, 500) + event(10, 1200, 60, 600) + event(30, 100, 40, 0))
        self.assertEqual(self.collect()[0]['codex_tokens'], 300)
        codex_usage.collect(self.home, self.state, cutoff=START + 86400, prune_before=START + 1, step=300)
        self.assertEqual(codex_usage.combined_bins({}, self.state), {})

    def test_compressed_desktop_rollout_replaces_cursor_not_tokens(self):
        raw = ('{"type":"session_meta","payload":{"originator":"orca_desktop","source":"vscode"}}\n'
               + event(1, 120, 15, 90) + event(2, 120, 15, 90))
        self.file.write_text(raw)
        self.assertEqual(self.collect()[0]['desktop_tokens'], 120)
        self.state[self.file.name].pop('desktop')  # existing rollout cursor
        self.assertEqual(self.collect()[0]['desktop_tokens'], 120)
        compressed = self.file.with_suffix('.jsonl.zst')
        compressed.write_bytes(subprocess.check_output([codex_usage.ZSTD, '-cq'], input=raw.encode()))
        self.assertEqual(self.collect()[0]['codex_tokens'], 120)
        self.file.unlink()
        self.state.clear()
        result = self.collect()[0]
        self.assertEqual((result['desktop_tokens'], result['codex_tokens']), (120, 120))
        with patch.object(codex_usage.subprocess, 'Popen', side_effect=AssertionError('unchanged archive')):
            self.assertEqual(self.collect()[0], result)
        series = reporter.subscription_series(codex_usage.combined_bins({}, self.state), 'openai',
            datetime.fromtimestamp(START+86400, timezone.utc), 'test', 'ok')
        self.assertEqual((series['desktop_24h'], series['desktop_30d']), (0, 120))
        compressed.write_bytes(b'broken')
        self.assertEqual(codex_usage.collect(self.home, self.state, cutoff=START-86400,
                                             prune_before=START-172800, step=300), 'partial')
        self.assertEqual(self.state[self.file.name]['bins'][str(START)]['output'], 15)

    def test_child_does_not_replay_inherited_usage_and_move_is_idempotent(self):
        self.file.write_text(event(10, 700, 100, 0))
        child = self.file.with_name('rollout-child.jsonl')
        child.write_text(event(15, 1000, 200, 0, last={'total_tokens': 300, 'output_tokens': 100}))
        self.assertEqual(self.collect()[0]['codex_tokens'], 1000)
        archive = self.home / 'archived_sessions'
        archive.mkdir()
        self.file.rename(archive / self.file.name)
        self.assertEqual(self.collect()[0]['codex_tokens'], 1000)
        child.write_text(event(20, 500, 30, 0))
        self.assertEqual(self.collect()[0]['codex_tokens'], 1200)

    def test_non_openai_and_non_usage_records(self):
        self.file.write_text('{"type":"session_meta","payload":{"model_provider":"local"}}\n' + event(1, 500, 30, 0))
        other = self.file.with_name('other.jsonl')
        other.write_text('{"type":"token_count" invalid}\n' + event(0, 100, 10, 0, plan='api')
                         + '{"type":"event_msg","payload":{"type":"token_count","info":null}}\n'
                         + event(3, 120, 12, 0).replace('event_msg', 'response_item') + event(4, 140, 20, 0))
        self.assertEqual(self.collect()[0]['codex_tokens'], 40)
        self.assertEqual(self.state[other.name]['invalid'], 1)

    def test_dashboard_adds_sources_once_without_changing_relay_or_api(self):
        self.file.write_text(event(1, 150, 35, 55) + event(300, 200, 55, 80))
        self.collect()
        original = {str(START): {'openai': {'input': 100, 'output': 50, 'sent_tokens': 150, 'cost': 1.0},
                                 'gemini': {'output': 3}}}
        combined = codex_usage.combined_bins(original, self.state)
        self.assertEqual(original[str(START)]['openai']['input'], 100)
        self.assertEqual(codex_usage.combined_bins(original, self.state), combined)
        now = datetime.fromtimestamp(START + 300, timezone.utc)
        series = reporter.build_series_from_bins(combined, 'openai', now, 'test')
        self.assertEqual(series['window_tokens'], 350)
        self.assertEqual([x['tokens'] for x in series['points'][-2:]], [300, 50])
        self.assertEqual(reporter.build_series_from_bins(combined, 'gemini', now, 'test')['window_tokens'], 3)
        self.assertEqual(reporter.merge_series_points(series, series)['window_tokens'], 350)
        expired = reporter.build_series_from_bins(combined, 'openai', datetime.fromtimestamp(START + 86400, timezone.utc), 'test')
        self.assertEqual(expired['window_tokens'], 50)

    def test_reporter_backfills_without_gjc_login_or_codex_relay(self):
        self.file.write_text(event(1, 1000, 100, 800))
        state = self.home / 'state.json'
        local = self.home / 'local.json'
        repo = self.home / 'dashboard'
        (repo / '.git').mkdir(parents=True)
        (repo / 'data').mkdir()
        tokens = repo / 'data' / 'tokens.json'
        tokens.write_text(json.dumps({'providers': [{'id': 'openai', 'subscription_series': {'window_cost': 999}}]}))
        dt = datetime.fromtimestamp(START + 60, timezone.utc)
        with (patch.multiple(reporter, STATE=state, OTEL_USAGE=local, OTEL_USAGE_API=self.home / 'api.json',
                             GEMINI_CLI_DIR=self.home / 'no-gemini', SESS_DIR=self.home / 'no-gjc',
                             ANTIGRAVITY_BRAIN=self.home / 'no-agy', CLAUDE_PROJECTS=self.home / 'no-claude',
                             CODEX_HOME=self.home, DASHBOARD_DATA_REPO=repo, KG_LEDGER=self.home / 'no-kg',
                             CLAUDE_COWORK=self.home / 'no-cowork', GEMINI_APP=self.home / 'no-app'),
              patch.object(reporter, 'active_subscription_providers', return_value=set()),
              patch.object(reporter, 'post_with_circuit_breaker', side_effect=AssertionError('network')),
              patch.object(reporter, 'run_git') as git,
              patch.object(reporter.time, 'time', return_value=dt.timestamp()),
              patch.object(reporter, 'datetime', wraps=datetime) as clock):
            git.return_value.returncode = 0
            git.return_value.stdout = ''
            clock.now.return_value = dt
            reporter.main()
            reporter.main()
        self.assertEqual(json.loads(state.read_text())['bins'], {})
        self.assertEqual(json.loads(local.read_text())['bins'][str(START)]['openai']['tokens'], 1000)
        published = json.loads(tokens.read_text())['providers'][0]['subscription_series']
        self.assertEqual(published['window_tokens'], 1000)
        self.assertNotIn('window_cost', published)
        self.assertNotIn(self.file.name, tokens.read_text())


if __name__ == '__main__':
    unittest.main()
