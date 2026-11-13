"""Schedule policy previews only: no lock commands, no access enforcement.

All inputs and outputs are PIN-free. Time zone is fixed to Europe/Stockholm.
"""
from __future__ import annotations
from datetime import datetime, date, time
from zoneinfo import ZoneInfo
import re

ZONE = ZoneInfo('Europe/Stockholm')
DAYS = frozenset(range(7))
CLOCK = re.compile(r'^([01]\d|2[0-3]):[0-5]\d$')


def _local_datetime(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}', value):
        raise ValueError('invalid_date_time')
    dt = datetime.fromisoformat(value)
    # Refuse wall times that do not map uniquely to an instant across DST.
    a = dt.replace(tzinfo=ZONE, fold=0)
    b = dt.replace(tzinfo=ZONE, fold=1)
    if a.utcoffset() != b.utcoffset():
        if a.astimezone(ZoneInfo('UTC')).astimezone(ZONE).replace(tzinfo=None) != dt:
            raise ValueError('nonexistent_dst_time')
        raise ValueError('ambiguous_dst_time')
    if a.astimezone(ZoneInfo('UTC')).astimezone(ZONE).replace(tzinfo=None) != dt:
        raise ValueError('nonexistent_dst_time')
    return a



def validate_schedule(raw, now=None):
    """Produce normalized, policy-only data or raise ValueError."""
    if not isinstance(raw, dict):
        raise ValueError('invalid_schedule')
    mode = raw.get('mode')
    if mode == 'permanent':
        return {'mode': 'permanent'}
    if mode == 'range':
        # Blank start means 'now' in the lock's configured Stockholm timezone.
        # Resolve only on save, never while displaying an already saved schedule.
        raw_start = raw.get('start')
        if raw_start is None or raw_start == '':
            current = (now or datetime.now(ZONE)).astimezone(ZONE)
            raw_start = current.strftime('%Y-%m-%dT%H:%M')
        start, end = _local_datetime(raw_start), _local_datetime(raw.get('end'))
        if start >= end or (end - start).total_seconds() > 366 * 86400:
            raise ValueError('invalid_range')
        return {'mode':'range', 'start':raw_start, 'end':raw['end']}
    if mode == 'weekly':
        days = raw.get('days')
        start, end = raw.get('start_time'), raw.get('end_time')
        if not isinstance(days, list) or not days or any(type(d) is not int or d not in DAYS for d in days):
            raise ValueError('invalid_days')
        if len(set(days)) != len(days):
            raise ValueError('duplicate_days')
        if not isinstance(start, str) or not isinstance(end, str) or not CLOCK.fullmatch(start) or not CLOCK.fullmatch(end) or start >= end:
            raise ValueError('invalid_time')
        return {'mode':'weekly', 'days':sorted(days), 'start_time':start, 'end_time':end}
    raise ValueError('invalid_mode')


def preview(schedule, now=None):
    """A calendar preview; NEVER a statement about actual lock permissions."""
    if not schedule:
        return {'mode':'permanent', 'window':'not_configured', 'enforced':False}
    try:
        s = validate_schedule(schedule)
    except ValueError:
        return {'mode':'invalid', 'window':'invalid', 'enforced':False}
    now = now or datetime.now(ZONE)
    now = now.astimezone(ZONE)
    if s['mode'] == 'permanent':
        window = 'no_restriction_defined'
    elif s['mode'] == 'range':
        start = _local_datetime(s['start']); end = _local_datetime(s['end'])
        window = 'before_window' if now < start else ('after_window' if now >= end else 'inside_window')
    else:
        clock = now.strftime('%H:%M')
        window = 'inside_window' if now.weekday() in s['days'] and s['start_time'] <= clock < s['end_time'] else 'outside_window'
    return {'mode':s['mode'], 'window':window, 'enforced':False}
