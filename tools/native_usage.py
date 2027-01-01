"""Read Antigravity and Claude Code usage locally, without exporting transcript content."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path


FIELDS = ('input', 'output', 'cacheRead', 'cacheCreation')


def gemini_app_active(root: Path, now: float) -> bool:
    """Activity is not a token measurement. Read only the existence of a user turn."""
    # Core Data timestamps are seconds since 2001-01-01 UTC. The app's cached
    # chat payload is private and does not provide a usable token counter.
    end = now - 978307200
    try:
        for path in root.glob('*/ChatInfo2.store'):
            if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
                continue
            try:
                with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
                    db.execute('PRAGMA trusted_schema=OFF')
                    if db.execute('SELECT 1 FROM ZCHATMESSAGESTOREDMODEL WHERE ZISUSERTURN = 1 '
                                  'AND ZCREATEDTIME BETWEEN ? AND ? LIMIT 1', (end-86400, end)).fetchone():
                        return True
            except sqlite3.Error:
                continue
    except OSError:
        pass
    return False  # Absence of cached activity does not imply zero usage.


def _event(row, provider, conversation):
    if not isinstance(row, dict):
        return None
    if provider == 'gemini_sub':
        if (row.get('type') != 'PLANNER_RESPONSE' or row.get('status') != 'DONE'
                or not str(row.get('model')).lower().startswith('gemini-')):
            return None
        step = row.get('step_index')
        if type(step) is not int or step < 0:
            raise ValueError('invalid step index')
        key = f'{conversation}:{step}'
        when = row.get('created_at')
        usage = row
        cache_field = 'cache_read_tokens'
    else:
        message = row.get('message')
        if (row.get('type') != 'assistant' or row.get('isApiErrorMessage')
                or not isinstance(message, dict) or message.get('role') != 'assistant'
                or not str(message.get('model')).lower().startswith('claude-')):
            return None  # e.g. local Qwen models can also run through Claude Code.
        key = message.get('id') or row.get('requestId') or row.get('request_id')
        when = row.get('timestamp') or row.get('_audit_timestamp')
        usage = message.get('usage')
        cache_field = 'cache_read_input_tokens'
    if not usage:
        return None
    if not isinstance(usage, dict) or not isinstance(key, str) or not isinstance(when, str):
        raise ValueError('invalid usage metadata')
    stamp = datetime.fromisoformat(when.replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        raise ValueError('missing timezone')
    counts = [usage.get(k, 0) for k in ('input_tokens', 'output_tokens', cache_field, 'cache_creation_input_tokens')]
    if any(type(n) is not int or n < 0 for n in counts):
        raise ValueError('invalid token count')
    if not any(counts):
        return None
    return [hashlib.blake2s(key.encode(), digest_size=16).hexdigest(), int(stamp.timestamp()), counts]


def _scan(path, provider, cutoff, cowork):
    events = []
    invalid = 0
    with path.open('rb') as stream:
        stat = os.fstat(stream.fileno())
        for line in stream:
            if b'"input_tokens"' not in line and b'"output_tokens"' not in line:
                continue
            try:
                row = json.loads(line)
                record = _event(row, provider, path.parents[2].name)
            except (ValueError, OverflowError, OSError, RecursionError):
                if line.endswith(b'\n'):
                    invalid += 1
                continue
            if record and record[1] >= cutoff:
                if provider == 'anthropic':
                    record.append(cowork or row.get('entrypoint') in ('claude-desktop', 'local-agent'))
                events.append(record)
    return {'mtime': stat.st_mtime_ns, 'size': stat.st_size, 'events': events, 'invalid': invalid}


def _transcripts(root, provider, desktop):
    if provider == 'anthropic':
        yield from root.rglob('*.jsonl')
        # Only the app's own audit and project transcripts. Never traverse the
        # attached folders, outputs or workspaces under a Cowork session.
        if desktop and desktop.is_dir() and not desktop.is_symlink():
            for prefix in ('*/*/*', '*/*/*/*'):
                for suffix in ('audit.jsonl', '.claude/projects/*/*.jsonl',
                               '.claude/projects/*/*/subagents/*.jsonl'):
                    for path in desktop.glob(f'{prefix}/{suffix}'):
                        if path.resolve().is_relative_to(desktop.resolve()):
                            yield path
    else:
        # transcript_full.jsonl and chunks/ repeat the same planner responses.
        for folder in root.glob('*/.system_generated/logs'):
            for name in ('transcript.jsonl', 'transcript_full.jsonl'):
                path = folder / name
                if path.is_file() and not path.is_symlink():
                    yield path
                    break


def collect(root: Path, provider: str, cache: dict, *, cutoff: float, now: float, step: int, desktop=None):
    """Cache only numeric records and opaque IDs. Replace rewritten transcripts in full."""
    partial = False
    available = root.is_dir()
    try:
        for path in _transcripts(root, provider, desktop):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                stat = path.stat()
                if stat.st_mtime < cutoff:
                    continue
                key = hashlib.blake2s(str(path).encode(), digest_size=16).hexdigest()
                prior = cache.get(key, {})
                classify = provider == 'anthropic' and prior.get('events') and len(prior['events'][0]) == 3
                if classify or (stat.st_mtime_ns, stat.st_size) != (prior.get('mtime'), prior.get('size')):
                    cache[key] = _scan(path, provider, cutoff, bool(desktop and path.is_relative_to(desktop)))
            except OSError:
                partial = True
    except OSError:
        partial = True

    unique = {}
    for key, log in list(cache.items()):
        log['events'] = [event for event in log['events'] if event[1] >= cutoff]
        if not log['events'] and log['mtime'] < cutoff * 10**9:
            del cache[key]
            continue
        partial |= bool(log['invalid'])
        for event in log['events']:
            identity, stamp, counts = event[:3]
            if stamp > now:
                continue
            # Claude emits multiple content blocks per request, sometimes with
            # progressively higher totals. Never add intermediate snapshots.
            old = unique.get(identity)
            app = bool(len(event) > 3 and event[3])
            if old is None or (sum(counts), -stamp) > (sum(old[1]), -old[0]):
                unique[identity] = (stamp, counts, app or bool(old and old[2]))
            elif app:
                unique[identity] = (old[0], old[1], True)

    bins = {}
    for stamp, counts, app in unique.values():
        bucket = bins.setdefault(str(stamp // step * step), dict.fromkeys(FIELDS, 0))
        for field, count in zip(FIELDS, counts):
            bucket[field] += count
        if app:
            bucket['desktop_tokens'] = bucket.get('desktop_tokens', 0) + sum(counts)
    status = 'partial' if partial else 'ok' if available else 'missing'
    return bins, status


def add_to_dashboard(dashboard, provider, native):
    """Only mutate the combined display view, never the persistent GJC/relay totals."""
    for key, values in native.items():
        providers = dashboard.setdefault(key, {})
        record = dict(providers.get(provider, {}))
        for field in FIELDS:
            record[field] = record.get(field, 0) + values[field]
        record['native_tokens'] = sum(values[k] for k in FIELDS)
        if 'desktop_tokens' in values:
            record['desktop_tokens'] = values['desktop_tokens']
        providers[provider] = record
