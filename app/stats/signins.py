"""Sign-in figures for admins, read from the security log, which goes back
further than the traffic counter."""
import json
import os
from collections import Counter
from datetime import timedelta

from ..security_log import log_dir


def signin_stats(since, until):
    """Events between two aware UTC times: {'logins', 'failed', 'bans',
    'addresses'}, the last being how many addresses failed to sign in."""
    events, addresses = Counter(), set()
    stamp = since.strftime('%Y-%m-%dT%H:%M:%SZ')
    day = since.date()
    while day <= until.date():
        path = os.path.join(log_dir(), f'security-{day:%Y-%m-%d}.log')
        day += timedelta(days=1)
        try:
            with open(path, encoding='utf-8', errors='replace') as fh:
                lines = fh.readlines()
        except OSError:
            continue        # nothing happened that day
        for line in lines:
            try:
                entry = json.loads(line)
                if entry['time'] < stamp:
                    continue
                events[entry['event']] += 1
                if entry['event'] == 'login_failed':
                    addresses.add(entry.get('ip'))
            except (ValueError, KeyError, TypeError):
                continue
    return {'logins': events['login'], 'failed': events['login_failed'],
            'bans': events['ip_banned'], 'addresses': len(addresses)}
