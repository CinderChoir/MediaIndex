"""The Stats page and its JSON.

Everyone signed in gets the page: the library as they see it in the
gallery, and their own traffic. Admins get everybody's traffic and the
figures about the server. The page is drawn by static/js/stats.js.
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import g, jsonify, render_template, request

from . import db, stats_bp, traffic
from .library import item_json, library_stats, server_stats
from .signins import signin_stats
from ..auth.routes import login_required

#: Range -> days it covers; None is everything counted so far.
RANGES = {'24h': 1, '7d': 7, '30d': 30, '90d': 90, '1y': 365, 'all': None}
DEFAULT_RANGE = '30d'

#: A chart of more days than this is drawn by month.
_MAX_DAY_COLUMNS = 92


@stats_bp.route('/stats')
@login_required
def library():
    return render_template('stats.html', tab='library')


@stats_bp.route('/stats/traffic')
@login_required
def traffic_page():
    return render_template('stats.html', tab='traffic', ranges=RANGES,
                           default_range=DEFAULT_RANGE)


def _timezone():
    """The browser's time zone (`tz`), or UTC if we or the database don't
    know it."""
    name = request.args.get('tz', '')
    try:
        zone = ZoneInfo(name)
    except (ValueError, OSError, KeyError):
        return ZoneInfo('UTC')
    return zone if db.timezone_known(name) else ZoneInfo('UTC')


@stats_bp.route('/api/stats/library')
@login_required
def api_library():
    zone = _timezone()
    now = datetime.now(zone).replace(tzinfo=None)
    data = library_stats(g.user['id'], zone.key, now)
    if g.user['is_admin']:
        data['server'] = server_stats()
    return jsonify(data)


def _columns(first, last, unit):
    """The local start time of every chart column between two local times."""
    step = first.replace(minute=0, second=0, microsecond=0)
    if unit != 'hour':
        step = step.replace(hour=0)
    if unit == 'month':
        step = step.replace(day=1)
    while step <= last:
        yield step
        if unit == 'hour':
            step += timedelta(hours=1)
        elif unit == 'day':
            step += timedelta(days=1)
        else:
            step = (step + timedelta(days=32)).replace(day=1)


def _user_rows(rows):
    names = db.usernames([r['key'] for r in rows])
    for row in rows:
        uid = row['key']
        row['key'] = ('Not signed in' if uid == 0
                      else names.get(uid, f'Deleted user {uid}'))
    return sorted(rows, key=lambda r: -(r['sent'] + r['received']))


@stats_bp.route('/api/stats/traffic')
@login_required
def api_traffic():
    # What this worker counted up to now; another one's is at most
    # traffic.FLUSH_SECONDS old.
    traffic.flush()
    zone = _timezone()
    tz = zone.key
    viewer, is_admin = g.user['id'], g.user['is_admin']
    user_id = None if is_admin else viewer
    name = request.args.get('range')
    if name not in RANGES:
        name = DEFAULT_RANGE
    days = RANGES[name]

    now = datetime.now(timezone.utc)
    local_now = now.astimezone(zone)
    started = db.tracking_start(user_id) or now.replace(minute=0, second=0, microsecond=0)
    if name == '24h':
        since = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=23)
    elif days:
        # Whole local days, today included.
        midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        since = (midnight - timedelta(days=days - 1)).astimezone(timezone.utc)
    else:
        since = started

    # Nothing before the counting began is drawn: it is unknown, not zero.
    first = max(since, started).astimezone(zone)
    if name == '24h':
        unit = 'hour'
    else:
        unit = 'day' if (local_now - first).days < _MAX_DAY_COLUMNS else 'month'
    found = {r['key']: r for r in db.traffic_by(unit, since, tz, user_id)}
    columns = []
    for start in _columns(first.replace(tzinfo=None), local_now.replace(tzinfo=None), unit):
        row = found.get(start, {})
        columns.append({'start': start.isoformat(timespec='minutes'),
                        **{k: row.get(k, 0) for k in ('requests', 'sent', 'received')}})

    weekhours = [0] * 168
    for row in db.traffic_by('weekhour', since, tz, user_id):
        weekhours[row['key']] = row['requests']
    items, item_count = db.busiest_items(viewer, since.date(), user_id)

    data = {
        'range': name,
        'since': since.isoformat(),
        'started': started.isoformat(),
        'unit': unit,
        'everyone': is_admin,
        'totals': {**db.traffic_totals(since, user_id), 'items': item_count},
        'columns': columns,
        'weekhours': weekhours,
        'items': [item_json(r, sent=r['sent'], requests=r['requests']) for r in items],
        **{group: db.traffic_by(group, since, tz, user_id)
           for group in ('kind', 'device', 'status')},
    }
    if is_admin:
        data['users'] = _user_rows(db.traffic_by('user', since, tz))
        # 'all' means all that was counted, so sign-ins cover the same time.
        data['signins'] = signin_stats(since, now)
    return jsonify(data)
