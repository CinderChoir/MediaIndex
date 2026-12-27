"""The figures of the Library tab, computed from the media rows and the
sizes of the files on disk."""
import os
import shutil
import statistics
from collections import Counter
from datetime import timedelta

from ..admin.integrity import file_sizes
from ..config import Config
from ..media.crypto import strip_enc
from ..media.routes import media_url
from ..media.tagging import tag_list
from . import db

TYPES = ('image', 'video', 'gif')

_MB = 1024 ** 2
#: (upper bound in bytes, label)
_SIZES = ((_MB, 'under 1 MB'), (5 * _MB, '1–5 MB'), (20 * _MB, '5–20 MB'),
          (100 * _MB, '20–100 MB'), (500 * _MB, '100–500 MB'),
          (float('inf'), 'over 500 MB'))
#: (upper bound of the short side in pixels, label)
_RESOLUTIONS = ((480, 'below 480p'), (720, '480p'), (1080, '720p'),
                (1440, '1080p'), (2160, '1440p'), (float('inf'), '4K and up'))


def _bucket(value, bounds):
    return next(label for limit, label in bounds if value < limit)


def _months(first, last):
    """Every 'YYYY-MM' from one date to another, both included."""
    year, month = first.year, first.month
    while (year, month) <= (last.year, last.month):
        yield f'{year}-{month:02}'
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def _longest_streak(days):
    """The most days in a row out of a set of dates."""
    best = 0
    for day in days:
        if day - timedelta(days=1) in days:
            continue
        length = 1
        while day + timedelta(days=length) in days:
            length += 1
        best = max(best, length)
    return best


def item_json(row, **more):
    name = strip_enc(row['filepath'])
    return {'id': row['id'], 'name': name, 'type': row['ftype'],
            'url': media_url(row['filepath'], row['filehash']), **more}


def library_stats(viewer_id, tz, now):
    """`now` is the current time in `tz`, naive like the stored times come
    back from the database."""
    rows = db.visible_items(viewer_id, tz)
    sizes = file_sizes(Config.UPLOAD_FOLDER)
    for row in rows:
        row['bytes'] = sizes.get(row['filepath'], 0)

    types = {t: [0, 0] for t in TYPES}
    uploaders, formats, tags = {}, {}, Counter()
    by_size = Counter()
    by_resolution, by_shape, measured = Counter(), Counter(), 0
    months, weekhours, days = {}, [0] * 168, Counter()
    untagged = 0

    def add(table, key, size):
        entry = table.setdefault(key, [0, 0])
        entry[0] += 1
        entry[1] += size

    for row in rows:
        size = row['bytes']
        kind = row['ftype'] if row['ftype'] in types else 'image'
        add(types, kind, size)
        add(uploaders, row['username'] or 'Unknown', size)
        ext = os.path.splitext(strip_enc(row['filepath']))[1].lstrip('.').lower()
        add(formats, {'jpeg': 'jpg'}.get(ext, ext) or '?', size)
        if size:
            by_size[_bucket(size, _SIZES)] += 1
        # `user:<name>` is added by itself, and a type tag says nothing the
        # type doesn't.
        own_tags = {t for t in tag_list(row['tags'] or '')
                    if not t.startswith('user:') and t not in TYPES}
        tags.update(own_tags)
        untagged += not own_tags
        if row['width'] and row['height']:
            measured += 1
            by_resolution[_bucket(min(row['width'], row['height']), _RESOLUTIONS)] += 1
            ratio = row['width'] / row['height']
            by_shape['Landscape' if ratio > 1.05 else
                     'Portrait' if ratio < 0.95 else 'Square'] += 1
        when = row['uploaded']
        if when:
            month = months.setdefault(f'{when:%Y-%m}', dict.fromkeys((*TYPES, 'bytes'), 0))
            month[kind] += 1
            month['bytes'] += size
            weekhours[when.weekday() * 24 + when.hour] += 1
            days[when.date()] += 1

    dates = [r['uploaded'] for r in rows if r['uploaded']]
    known_sizes = [r['bytes'] for r in rows if r['bytes']]
    busiest = max(days.items(), key=lambda d: (d[1], d[0]), default=None)
    empty = dict.fromkeys((*TYPES, 'bytes'), 0)

    def table(data):
        return [{'name': name, 'count': n, 'bytes': b} for name, (n, b)
                in sorted(data.items(), key=lambda e: (-e[1][0], e[0]))]

    def ordered(counts, bounds):
        return [{'name': label, 'count': counts[label]} for _, label in bounds]

    return {
        'totals': {
            'items': len(rows),
            'bytes': sum(known_sizes),
            'private': sum(r['is_private'] for r in rows),
            'tags': len(tags),
            'untagged': untagged,
            'tags_per_item': sum(tags.values()) / len(rows) if rows else 0,
            'last_7_days': sum(d > now - timedelta(days=7) for d in dates),
            'last_30_days': sum(d > now - timedelta(days=30) for d in dates),
        },
        'types': [{'name': t, 'count': types[t][0], 'bytes': types[t][1]}
                  for t in TYPES],
        'months': [{'month': m, **months.get(m, empty)}
                   for m in (_months(min(dates), now) if dates else ())],
        'weekhours': weekhours,
        'uploaders': table(uploaders),
        'formats': table(formats),
        'sizes': ordered(by_size, _SIZES),
        'measured': measured,
        'resolutions': ordered(by_resolution, _RESOLUTIONS),
        'shapes': [{'name': n, 'count': by_shape[n]}
                   for n in ('Portrait', 'Landscape', 'Square')],
        'top_tags': [{'name': t, 'count': n} for t, n in
                     sorted(tags.items(), key=lambda e: (-e[1], e[0]))[:15]],
        'largest': [item_json(r, bytes=r['bytes']) for r in
                    sorted(rows, key=lambda r: -r['bytes'])[:10] if r['bytes']],
        'records': {
            'first_day': min(days).isoformat() if days else None,
            'active_days': len(days),
            'busiest_day': busiest[0].isoformat() if busiest else None,
            'busiest_count': busiest[1] if busiest else 0,
            'longest_streak': _longest_streak(set(days)),
            'average_bytes': statistics.fmean(known_sizes) if known_sizes else 0,
            'median_bytes': statistics.median(known_sizes) if known_sizes else 0,
        },
    }


def server_stats():
    """The whole installation, private items included, for admins."""
    media = file_sizes(Config.UPLOAD_FOLDER)
    thumbs = file_sizes(Config.THUMB_FOLDER)
    disk = shutil.disk_usage(Config.UPLOAD_FOLDER)
    return {
        **db.server_counts(),
        'media_bytes': sum(media.values()),
        'thumb_bytes': sum(thumbs.values()),
        'thumbs': len(thumbs),
        'disk_total': disk.total,
        'disk_used': disk.total - disk.free,
        'disk_free': disk.free,
    }
