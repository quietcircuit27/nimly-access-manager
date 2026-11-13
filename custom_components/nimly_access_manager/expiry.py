"""Opt-in one-shot expiry for a PIN already programmed on the pilot lock.

Never persist a PIN and never automatically activate/retry. Scheduling is best effort:
the lock must acknowledge deletion and can remain accessible if HA/Z2M is down.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from .schedules import ZONE, _local_datetime, validate_schedule

MIN_LEAD = timedelta(minutes=2)
MAX_LEAD = timedelta(days=30)


def arm_check(options, profile_id, now=None):
    """Return (error, end_datetime, slot) for an explicit admin arm."""
    now = (now or datetime.now(ZONE)).astimezone(ZONE)
    if (options.get('expiry_job') or {}).get('state') in ('armed', 'submitted', 'uncertain', 'failed_open'):
        return ('expiry_exists', None, None)
    profile = next((p for p in options.get('profiles', []) if p.get('id') == profile_id), None)
    if not profile or profile.get('category') not in ('guest', 'service'):
        return ('guest_or_service_only', None, None)
    schedule = options.get('schedules', {}).get(profile_id)
    try:
        schedule = validate_schedule(schedule)
    except (ValueError, TypeError):
        return ('invalid_schedule', None, None)
    if schedule['mode'] != 'range':
        return ('date_range_only', None, None)
    start, end = _local_datetime(schedule['start']), _local_datetime(schedule['end'])
    if not start <= now < end:
        return ('not_inside_window', None, None)
    if not MIN_LEAD <= (end - now) <= MAX_LEAD:
        return ('expiry_window_limits', None, None)
    slot = profile.get('slot')
    if options.get('managed_slots', {}).get(str(slot)) != profile_id:
        return ('pin_not_managed', None, None)
    return (None, end, slot)


def job_due(job, now=None):
    if not job or job.get('state') != 'armed':
        return False
    now = (now or datetime.now(ZONE)).astimezone(ZONE)
    try:
        return now >= _local_datetime(job['end'])
    except (KeyError, TypeError, ValueError):
        return False


def is_locked(job):
    return bool(job and job.get('state') in ('armed', 'submitted', 'uncertain'))
