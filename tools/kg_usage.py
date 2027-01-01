"""Read paper-curation's local five-minute totals. No transcript or event IDs."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from native_usage import FIELDS

# Antigravity CLI already has a transcript. Never add it a second time.
CHANNELS = {'anthropic': 'anthropic', 'openai': 'openai', 'anthropic_api': 'anthropic_api',
            'gemini_api': 'gemini', 'anthropic_overage': 'anthropic_overage'}


def _read(path: Path, cutoff: int, end: int):
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError('invalid ledger')
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('BEGIN')
        [(started,)] = db.execute('SELECT started FROM coverage LIMIT 2')
        if type(started) is not int or started <= 0 or started >= end + 300:
            raise ValueError('invalid coverage')
        rows = db.execute('SELECT t,kind,input,output,cache_read,cache_creation,missed FROM bins '
                          'WHERE t BETWEEN ? AND ?', (cutoff, end)).fetchall()
    return started, rows


def add_to_dashboard(path: Path, dashboard: dict, status: dict, *, now: float, cutoff: float, required: bool):
    """Apply one fresh snapshot to the display copy, never to relay/persistent GJC bins."""
    end = int(now) // 300 * 300
    first = end - 287 * 300
    if not required and not path.exists() and not path.is_symlink():
        return False
    try:
        started, rows = _read(path, int(cutoff) // 300 * 300, end)
    except (OSError, sqlite3.Error, ValueError, TypeError):
        status['openai'] = status['anthropic'] = 'partial'
        status['kg'] = {'openai': 'KG 계측 미연결', 'anthropic': 'KG 계측 미연결', 'gemini_sub': 'KG API 계측 미연결'}
        return True

    missed = set()
    recent = dict.fromkeys(CHANNELS, 0)
    for stamp, kind, inp, out, read, create, missing in rows:
        counts = (inp, out, read, create)
        if (kind not in CHANNELS or type(stamp) is not int or stamp % 300 or
                any(type(n) is not int or n < 0 for n in (*counts, missing))):
            missed.update(CHANNELS)
            continue
        total = sum(counts)
        if stamp >= first:
            if missing:
                missed.add(kind)
            recent[kind] += total
        if not total or kind == 'anthropic_overage':
            continue
        provider = CHANNELS[kind]
        group = dashboard.setdefault(str(stamp), {})
        # The top-level display copy still shares some GJC records with the relay.
        record = dict(group.get(provider, {}))
        for field, count in zip(FIELDS, counts):
            record[field] = record.get(field, 0) + count
        record['kg_tokens'] = total
        group[provider] = record

    labels = {}
    for provider in ('anthropic', 'openai'):
        label = 'KG 포함'
        if recent[provider]:
            label = f"KG {recent[provider]:,} 포함"
        if started > first:
            label += datetime.fromtimestamp(started).strftime(' (%m/%d %H:%M부터)')
        if (started > first or status[provider] != 'ok' or provider in missed
                or (provider == 'anthropic' and 'anthropic_overage' in missed)):
            status[provider] = 'partial'
        labels[provider] = label
    if recent['anthropic_overage']:
        labels['anthropic'] += f" · 추가 크레딧 {recent['anthropic_overage']:,} 별도"
    for kind, provider in (('anthropic_api', 'anthropic'), ('gemini_api', 'gemini_sub')):
        if kind in missed:
            labels[provider] = (labels.get(provider, '') + ' · KG API 계측 누락').lstrip(' ·')
    status['kg'] = labels
    return True
