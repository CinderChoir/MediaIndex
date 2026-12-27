"""All SQL of the Stats page.

Two viewers see different things here. Library figures cover what the
viewer may see in the gallery: public items and their own private ones.
Traffic is `user_id`'s own, or everybody's when it is None (admins).
"""
import psycopg
from psycopg.rows import dict_row

from ..db_utils import db_conn

#: Same rule as media.db._build_where.
_VISIBLE = '((NOT m.is_private) OR m.uploaded_by = %s)'


# ── Library ───────────────────────────────────────────────────────────────
def visible_items(viewer_id, tz):
    """Every item the viewer may see, with its upload time in `tz`."""
    with db_conn() as conn:
        return conn.cursor(row_factory=dict_row).execute(
            "SELECT m.id, m.filepath, m.filehash, m.ftype, m.tags, "
            "m.is_private, u.username, "
            "m.upload_date AT TIME ZONE %s AS uploaded, h.width, h.height "
            "FROM media.media m "
            "LEFT JOIN users.users u ON u.id = m.uploaded_by "
            "LEFT JOIN media.media_hash_meta h ON h.media_id = m.id "
            f"WHERE {_VISIBLE} ORDER BY m.id", (tz, viewer_id)).fetchall()


def server_counts():
    """Figures about the whole installation, for admins."""
    with db_conn() as conn:
        row = conn.execute(
            "SELECT pg_database_size(current_database()), "
            "(SELECT count(*) FROM users.users), "
            "(SELECT count(*) FROM media.media), "
            "(SELECT count(*) FROM media.staging), "
            "(SELECT count(*) FROM media.dupe_quarantine), "
            "(SELECT count(*) FROM users.failed_logins WHERE banned)").fetchone()
    return dict(zip(('database_bytes', 'users', 'items', 'inbox',
                     'quarantined', 'banned'), row))


# ── Traffic: writing ──────────────────────────────────────────────────────
def add_traffic(traffic, items):
    """Add the counter's sums (see traffic.py) to the stored ones. Sorted,
    so two workers saving at once lock the rows in the same order."""
    with db_conn() as conn, conn.cursor() as cur:
        if traffic:
            cur.executemany(
                "INSERT INTO stats.traffic AS t (hour, user_id, kind, device, "
                "status, requests, sent, received, wait_ms) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (hour, user_id, kind, device, status) DO UPDATE SET "
                "requests = t.requests + EXCLUDED.requests, "
                "sent = t.sent + EXCLUDED.sent, "
                "received = t.received + EXCLUDED.received, "
                "wait_ms = t.wait_ms + EXCLUDED.wait_ms",
                [(*key, *values) for key, values in sorted(traffic.items())])
        if items:
            # Joined on the item, which may have been deleted meanwhile.
            cur.executemany(
                "INSERT INTO stats.media_traffic AS t "
                "(day, media_id, user_id, requests, sent) "
                "SELECT %s, id, %s, %s, %s FROM media.media WHERE filehash = %s "
                "FOR KEY SHARE "
                "ON CONFLICT (day, media_id, user_id) DO UPDATE SET "
                "requests = t.requests + EXCLUDED.requests, "
                "sent = t.sent + EXCLUDED.sent",
                [(day, user_id, *values, filehash)
                 for (day, filehash, user_id), values in sorted(items.items())])


# ── Traffic: reading ──────────────────────────────────────────────────────
def timezone_known(name):
    # Asked by using it: the pg_timezone_names view reads every zone file.
    try:
        with db_conn() as conn:
            conn.execute("SELECT now() AT TIME ZONE %s", (name,))
        return True
    except psycopg.DataError:
        return False


def tracking_start(user_id=None):
    """The first hour with counted traffic, or None."""
    with db_conn() as conn:
        return conn.execute(
            "SELECT min(hour) FROM stats.traffic "
            "WHERE %(user)s::bigint IS NULL OR user_id = %(user)s",
            {'user': user_id}).fetchone()[0]


_SUMS = ('sum(requests)::bigint AS requests, sum(sent)::bigint AS sent, '
         'sum(received)::bigint AS received')

#: What traffic can be broken down by -> SQL expression.
_GROUPS = {
    'hour': "date_trunc('hour', hour AT TIME ZONE %(tz)s)",
    'day': "date_trunc('day', hour AT TIME ZONE %(tz)s)",
    'month': "date_trunc('month', hour AT TIME ZONE %(tz)s)",
    'weekhour': "(extract(isodow FROM hour AT TIME ZONE %(tz)s)::int - 1) * 24 "
                "+ extract(hour FROM hour AT TIME ZONE %(tz)s)::int",
    'user': 'user_id',
    'kind': 'kind',
    'device': 'device',
    'status': 'status',
}

_WHERE = ('hour >= %(since)s '
          'AND (%(user)s::bigint IS NULL OR user_id = %(user)s)')


def traffic_by(group, since, tz, user_id=None):
    """[{key, requests, sent, received}] since a time, by one of _GROUPS."""
    with db_conn() as conn:
        return conn.cursor(row_factory=dict_row).execute(
            f"SELECT {_GROUPS[group]} AS key, {_SUMS} FROM stats.traffic "
            f"WHERE {_WHERE} GROUP BY 1 ORDER BY 1",
            {'tz': tz, 'since': since, 'user': user_id}).fetchall()


def traffic_totals(since, user_id=None):
    with db_conn() as conn:
        return conn.cursor(row_factory=dict_row).execute(
            "SELECT coalesce(sum(requests), 0)::bigint AS requests, "
            "coalesce(sum(sent), 0)::bigint AS sent, "
            "coalesce(sum(received), 0)::bigint AS received, "
            "coalesce(sum(requests) FILTER (WHERE kind = 'page'), 0)::bigint AS pages, "
            "coalesce(sum(requests) FILTER (WHERE status = 5), 0)::bigint AS errors, "
            "coalesce(sum(requests) FILTER (WHERE user_id = 0), 0)::bigint AS signed_out, "
            "count(DISTINCT user_id) FILTER (WHERE user_id <> 0) AS users, "
            # Uploads wait for the client's own upload speed.
            "(sum(wait_ms) FILTER (WHERE kind NOT IN ('upload', 'webdav')) "
            " / nullif(sum(requests) FILTER (WHERE kind NOT IN ('upload', 'webdav')), 0)"
            ")::int AS wait_ms "
            f"FROM stats.traffic WHERE {_WHERE}",
            {'since': since, 'user': user_id}).fetchone()


def busiest_items(viewer_id, since_day, user_id=None, limit=10):
    """The items most data was sent for, among those the viewer may see, and
    how many of them were loaded at all: (rows, count)."""
    where = (f"WHERE {_VISIBLE} AND t.day >= %s "
             "AND (%s::bigint IS NULL OR t.user_id = %s)")
    params = (viewer_id, since_day, user_id, user_id)
    source = "FROM stats.media_traffic t JOIN media.media m ON m.id = t.media_id "
    with db_conn() as conn:
        rows = conn.cursor(row_factory=dict_row).execute(
            "SELECT m.id, m.filepath, m.filehash, m.ftype, "
            "sum(t.sent)::bigint AS sent, sum(t.requests)::bigint AS requests "
            f"{source}{where} GROUP BY m.id ORDER BY sent DESC, m.id DESC LIMIT %s",
            (*params, limit)).fetchall()
        count = conn.execute(
            f"SELECT count(DISTINCT t.media_id) {source}{where}", params).fetchone()[0]
    return rows, count


def usernames(ids):
    with db_conn() as conn:
        return dict(conn.execute(
            "SELECT id, username FROM users.users WHERE id = ANY(%s)",
            (list(ids),)).fetchall())
