"""Incremental, local-only accounting for Codex CLI and app rollout logs."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path


ZSTD = shutil.which('zstd', path='/opt/homebrew/bin:/usr/local/bin:/usr/bin')


def _timestamp(value):
    if isinstance(value, str):
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if stamp.tzinfo is None:
            raise ValueError('missing timezone')
        return int(stamp.timestamp())
    if type(value) in (int, float):
        return int(value / 1000 if value > 1e12 else value)
    raise ValueError('missing timestamp')


def _counts(usage):
    if not isinstance(usage, dict):
        return None
    total = usage.get('total_tokens')
    output = usage.get('output_tokens', 0)
    cached = usage.get('cached_input_tokens', 0)
    if any(type(v) is not int or v < 0 for v in (total, output, cached)):
        return None
    if not total or output + cached > total:
        return None
    # Cached input is included in input_tokens, reasoning in output_tokens.
    # Partition total_tokens rather than adding either subset a second time.
    return total, output, cached


def _record(log, event, cutoff, step):
    payload = event.get('payload')
    if not isinstance(payload, dict):
        return
    if event.get('type') == 'session_meta':
        # Forks can contain another copy of their parent's metadata. Their
        # own rollout filename, not the parent's session_id, is the cursor key.
        log.setdefault('openai', payload.get('model_provider', 'openai') in ('openai', 'openai-codex'))
        log.setdefault('desktop', payload.get('originator') in ('orca_desktop', 'codex_desktop'))
        return
    if event.get('type') != 'event_msg' or payload.get('type') != 'token_count':
        return
    if not log.get('openai', True):
        return
    info = payload.get('info')
    if not isinstance(info, dict):
        return
    current = _counts(info.get('total_token_usage'))
    if not current:
        return
    stamp = _timestamp(event.get('timestamp'))
    previous = log.get('last')
    if previous and current[0] == previous[0]:
        return  # Rate-limit notifications often replay the latest totals.
    log['last'] = current
    limits = payload.get('rate_limits')
    if stamp < cutoff or (isinstance(limits, dict) and limits.get('plan_type') == 'api'):
        return
    if previous and current[0] > previous[0]:
        total, output, cached = (a - b for a, b in zip(current, previous))
    else:
        # On first observation or after a counter reset, don't import inherited
        # context from an earlier session into this request's five-minute bin.
        total, output, cached = _counts(info.get('last_token_usage')) or current
    if output < 0 or cached < 0 or cached + output > total:
        return
    key = str(stamp // step * step)
    bucket = log['bins'].setdefault(key, {'input': 0, 'output': 0, 'cacheRead': 0})
    bucket['input'] += total - output - cached
    bucket['output'] += output
    bucket['cacheRead'] += cached


def _consume(stream, log, cutoff, step):
    for line in stream:
        if not line.endswith(b'\n'):
            break  # Retry an incomplete final record on the next run.
        if b'"token_count"' in line or b'"session_meta"' in line:
            try:
                event = json.loads(line)
                if isinstance(event, dict):
                    _record(log, event, cutoff, step)
            except (ValueError, OverflowError, OSError, RecursionError):
                log['invalid'] = log.get('invalid', 0) + 1
        log['offset'] += len(line)


def _scan(path, previous, cutoff, step):
    with path.open('rb') as stream:
        stat = os.fstat(stream.fileno())
        if stat.st_mtime < cutoff:
            return previous
        if path.suffix == '.zst':
            if (previous and previous.get('compressed_size') == stat.st_size
                    and previous['inode'] == stat.st_ino and previous['mtime'] == stat.st_mtime_ns):
                return previous
            if not ZSTD:
                raise FileNotFoundError('zstd')
            # Never write an uncompressed transcript or commit a partial decode.
            log = {'inode': stat.st_ino, 'mtime': stat.st_mtime_ns, 'compressed_size': stat.st_size,
                   'offset': 0, 'bins': {}}
            with subprocess.Popen([ZSTD, '-dcq'], stdin=stream, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL) as process:
                _consume(process.stdout, log, cutoff, step)
                if process.wait() or not log['offset']:
                    raise OSError('incomplete zstd rollout')
            return log
        log = previous
        if (not log or 'compressed_size' in log or log['inode'] != stat.st_ino or stat.st_size < log['offset']
                or (stat.st_size == log['offset'] and stat.st_mtime_ns != log['mtime'])):
            # Rebuild only this log on replacement/truncation. Its old totals
            # are not embedded in the reporter's persistent GJC buckets.
            log = {'inode': stat.st_ino, 'offset': 0, 'bins': {}}
        log['mtime'] = stat.st_mtime_ns
        if log['offset'] and 'desktop' not in log:
            # Existing cursors predate desktop classification. Read metadata
            # only, leaving the already counted deltas untouched.
            try:
                first = json.loads(stream.readline())
                if isinstance(first, dict) and first.get('type') == 'session_meta':
                    _record(log, first, cutoff, step)
            except (ValueError, RecursionError):
                pass
            log.setdefault('desktop', False)
        stream.seek(log['offset'])
        _consume(stream, log, cutoff, step)
        return log


def collect(home: Path, logs: dict, *, cutoff: float, prune_before: int, step: int):
    """Update per-rollout cursors in the reporter state, keeping only numeric usage."""
    seen = set()
    partial = False
    for pattern in ('*.jsonl', '*.jsonl.zst'):
        paths = (p for folder in ('sessions', 'archived_sessions') for p in (home / folder).rglob(pattern))
        for path in paths:
            # Both names can coexist while Codex compresses the same session.
            name = path.name.removesuffix('.zst')
            if name in seen or path.is_symlink() or not path.is_file():
                continue
            try:
                log = _scan(path, logs.get(name), cutoff, step)
            except OSError as exc:
                if not partial:
                    print(f'codex usage: cannot read rollout ({type(exc).__name__})', flush=True)
                partial = True
                continue
            if log:
                logs[name] = log
                seen.add(name)
    for name, log in list(logs.items()):
        for key in list(log['bins']):
            if int(key) < prune_before:
                del log['bins'][key]
        if not log['bins'] and log['mtime'] < prune_before * 10**9:
            del logs[name]
    if partial or any(log.get('invalid') for log in logs.values()):
        return 'partial'
    return 'ok' if seen or (home / 'sessions').is_dir() else 'missing'


def combined_bins(gjc_bins: dict, logs: dict) -> dict:
    """Add Codex once to the local dashboard view, never to the GJC relay stream."""
    combined = {key: dict(providers) for key, providers in gjc_bins.items()}
    for log in logs.values():
        for key, values in log['bins'].items():
            providers = combined.setdefault(key, {})
            if 'codex_tokens' not in providers.get('openai', {}):
                providers['openai'] = dict(providers.get('openai', {}), codex_tokens=0)
            record = providers['openai']
            for field, value in values.items():
                record[field] = record.get(field, 0) + value
                record['codex_tokens'] += value
            if log.get('desktop'):
                record['desktop_tokens'] = record.get('desktop_tokens', 0) + sum(values.values())
    return combined
