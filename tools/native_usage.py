"""Read Antigravity and Claude Code usage locally, without exporting transcript content."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path


FIELDS = ('input', 'output', 'cacheRead', 'cacheCreation')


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
        key = message.get('id') or row.get('requestId')
        when = row.get('timestamp')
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


def _scan(path, provider, cutoff):
    events = []
    invalid = 0
    with path.open('rb') as stream:
        stat = os.fstat(stream.fileno())
        for line in stream:
            if b'"input_tokens"' not in line and b'"output_tokens"' not in line:
                continue
            try:
                record = _event(json.loads(line), provider, path.parents[2].name)
            except (ValueError, OverflowError, OSError, RecursionError):
                if line.endswith(b'\n'):
                    invalid += 1
                continue
            if record and record[1] >= cutoff:
                events.append(record)
    return {'mtime': stat.st_mtime_ns, 'size': stat.st_size, 'events': events, 'invalid': invalid}


def _transcripts(root, provider):
    if provider == 'anthropic':
        yield from root.rglob('*.jsonl')
    else:
        # transcript_full.jsonl and chunks/ repeat the same planner responses.
        for folder in root.glob('*/.system_generated/logs'):
            for name in ('transcript.jsonl', 'transcript_full.jsonl'):
                path = folder / name
                if path.is_file() and not path.is_symlink():
                    yield path
                    break


def collect(root: Path, provider: str, cache: dict, *, cutoff: float, now: float, step: int):
    """Cache only numeric records and opaque IDs. Replace rewritten transcripts in full."""
    partial = False
    available = root.is_dir()
    try:
        for path in _transcripts(root, provider):
            if path.is_symlink():
                continue
            try:
                stat = path.stat()
                if stat.st_mtime < cutoff:
                    continue
                key = hashlib.blake2s(str(path).encode(), digest_size=16).hexdigest()
                prior = cache.get(key, {})
                if (stat.st_mtime_ns, stat.st_size) != (prior.get('mtime'), prior.get('size')):
                    cache[key] = _scan(path, provider, cutoff)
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
        for identity, stamp, counts in log['events']:
            if stamp > now:
                continue
            # Claude emits multiple content blocks per request, sometimes with
            # progressively higher totals. Never add intermediate snapshots.
            old = unique.get(identity)
            if old is None or (sum(counts), -stamp) > (sum(old[1]), -old[0]):
                unique[identity] = (stamp, counts)

    bins = {}
    for stamp, counts in unique.values():
        bucket = bins.setdefault(str(stamp // step * step), dict.fromkeys(FIELDS, 0))
        for field, count in zip(FIELDS, counts):
            bucket[field] += count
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
        providers[provider] = record
