"""The Stats page: what is counted, and who may see which figures.

A request is counted when the server closes its response, which the test
client does only with `buffered=True` or an explicit close().
"""
import base64
import io
import json
import os
from datetime import datetime, timedelta, timezone

import pytest
from werkzeug.security import generate_password_hash

from app.config import Config
from app.db_utils import db_conn
from app.stats import traffic
from app.stats.library import _longest_streak, _months
from app.stats.traffic import TrafficCounter, device_of

BROWSER = {'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) Firefox/140.0'}


@pytest.fixture(autouse=True)
def empty_counter():
    traffic._traffic.clear()
    traffic._items.clear()
    yield
    traffic._traffic.clear()
    traffic._items.clear()


def rows(query="SELECT user_id, kind, device, status, requests, sent, received "
               "FROM stats.traffic ORDER BY kind"):
    traffic.flush()
    with db_conn() as conn:
        return conn.execute(query).fetchall()


def add_item(uid, name, data=b'x' * 1000, private=False, tags='', ftype='image',
             when=None):
    os.makedirs(Config.UPLOAD_FOLDER, exist_ok=True)
    with open(os.path.join(Config.UPLOAD_FOLDER, name), 'wb') as fh:
        fh.write(data)
    with db_conn() as conn:
        return conn.execute(
            "INSERT INTO media.media (filepath, thumb, tags, filehash, uploaded_by, "
            "upload_date, is_private, ftype) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
            "RETURNING id",
            (name, 't-' + name, tags, 'hash-' + name, uid,
             when or datetime.now(timezone.utc), private, ftype)).fetchone()[0]


def add_user(name, admin=False):
    from app.auth.db import fetch_user_for_login, insert_user, set_user_admin
    insert_user(name, generate_password_hash('password123'))
    uid = fetch_user_for_login(name)[0]
    set_user_admin(uid, admin)
    return uid


def login(app, name):
    client = app.test_client()
    assert client.post('/login', data={'username': name, 'password': 'password123'},
                       buffered=True).status_code == 302
    return client


# ── Counting ──────────────────────────────────────────────────────────────
def test_a_media_file_is_counted_for_its_viewer(client, logged_in):
    add_item(logged_in, 'a.jpg')
    rows()
    with db_conn() as conn:
        conn.execute('TRUNCATE stats.traffic')
    client.get('/media/a.jpg', headers=BROWSER).close()
    assert rows() == [(logged_in, 'media', 'desktop', 2, 1, 1000, 0)]
    assert rows("SELECT user_id, requests, sent FROM stats.media_traffic") == \
        [(logged_in, 1, 1000)]


def test_a_range_counts_only_what_was_sent(client, logged_in):
    add_item(logged_in, 'a.mp4', ftype='video')
    client.get('/media/a.mp4', headers={**BROWSER, 'Range': 'bytes=0-99'}).close()
    assert rows("SELECT sent FROM stats.media_traffic") == [(100,)]


def test_sums_grow_across_flushes(client, logged_in):
    add_item(logged_in, 'a.jpg')
    for _ in range(3):
        client.get('/media/a.jpg').close()
        traffic.flush()
    assert rows("SELECT requests, sent FROM stats.media_traffic") == [(3, 3000)]


def test_an_upload_counts_as_received(client, logged_in):
    client.post('/upload', data={'files': (io.BytesIO(b'y' * 5000), 'note.txt')},
                content_type='multipart/form-data', buffered=True)
    (user, received), = rows("SELECT user_id, received FROM stats.traffic "
                             "WHERE kind = 'upload'")
    assert user == logged_in and 5000 < received < 6000


def test_webdav_and_the_api_count_for_the_app_password_user(client, dav_user):
    uid, name, token = dav_user
    auth = {'Authorization': 'Basic ' + base64.b64encode(f'{name}:{token}'.encode()).decode()}
    assert client.put('/dav/a.jpg', data=b'z' * 700, headers=auth,
                      buffered=True).status_code == 201
    client.post('/api/upload', headers=auth, data={}, buffered=True)
    found = {r[1]: r for r in rows()}
    assert found['webdav'][0] == uid and found['webdav'][6] == 700
    assert found['upload'][0] == uid


def test_the_webdav_key_is_the_real_one():
    from app.dav.dc import ENVIRON_USER_ID
    assert traffic.ENVIRON_USER_ID == ENVIRON_USER_ID


def test_pages_actions_and_strangers(client, user):
    client.get('/login', buffered=True)
    client.get('/', buffered=True)                 # sent to /login
    client.get('/no-such-page', buffered=True)
    found = {(r[1], r[3]): r for r in rows()}
    assert found[('page', 2)][0] == 0
    assert ('other', 3) in found and ('other', 4) in found


def test_the_health_check_is_not_counted(client):
    client.get('/robots.txt', buffered=True)
    assert rows() == []
    client.get('/robots.txt', buffered=True, environ_overrides={'REMOTE_ADDR': '203.0.113.5'})
    assert len(rows()) == 1


def test_a_deleted_item_does_not_stop_the_flush(client, logged_in):
    mid = add_item(logged_in, 'a.jpg')
    client.get('/media/a.jpg').close()
    with db_conn() as conn:
        conn.execute('DELETE FROM media.media WHERE id = %s', (mid,))
    assert rows("SELECT count(*) FROM stats.media_traffic") == [(0,)]
    assert rows()


def test_numbers_survive_a_failed_flush(client, monkeypatch):
    client.get('/login', buffered=True)
    with monkeypatch.context() as m:
        m.setattr(traffic.db, 'add_traffic', lambda *a: 1 / 0)
        traffic.flush()
        client.get('/login', buffered=True)
        traffic.flush()
    assert rows()[0][4] == 2


def run(app, environ=None, stop_after=None):
    """Serve one request like a server does, hanging up after some chunks."""
    body = TrafficCounter(app)({'PATH_INFO': '/x', 'REMOTE_ADDR': '203.0.113.5',
                                **(environ or {})}, lambda *a: None)
    for i, _ in enumerate(body, 1):
        if i == stop_after:
            break
    body.close()
    body.close()


def test_a_client_that_hangs_up_counts_what_it_got(app):
    def ten_chunks(environ, start_response):
        start_response('200 OK', [('Content-Length', '1000')])
        return [b'x' * 100] * 10
    run(ten_chunks, stop_after=3)
    assert [(r[4], r[5]) for r in rows()] == [(1, 300)]


def test_a_crash_counts_as_a_server_error(app):
    def crash(environ, start_response):
        raise RuntimeError
    with pytest.raises(RuntimeError):
        run(crash)
    assert rows()[0][3] == 5


@pytest.mark.parametrize('position, expected', [(0, 1000), (400, 400)])
def test_a_file_sent_with_sendfile(app, tmp_path, position, expected):
    """The server gets its own wrapper back, and the file position tells
    how much was sent (see _count_file)."""
    from gunicorn.http.wsgi import FileWrapper
    path = tmp_path / 'f'
    path.write_bytes(b'x' * 1000)

    def send(environ, start_response):
        start_response('200 OK', [('Content-Length', '1000')])
        return environ['wsgi.file_wrapper'](open(path, 'rb'))
    body = TrafficCounter(send)({'PATH_INFO': '/x', 'wsgi.file_wrapper': FileWrapper},
                                lambda *a: None)
    assert isinstance(body, FileWrapper)
    body.filelike.seek(position)
    body.close()
    assert body.filelike.closed
    assert rows()[0][5] == expected


@pytest.mark.parametrize('agent, device', [
    ('Mozilla/5.0 (Windows NT 10.0) Chrome/140.0', 'desktop'),
    ('Mozilla/5.0 (iPhone; CPU iPhone OS 26_0) Mobile/15E148', 'mobile'),
    ('Mozilla/5.0 (Linux; Android 16) Chrome/140.0', 'mobile'),
    ('Mozilla/5.0 (compatible; Googlebot/2.1)', 'tool'),
    ('Python/3.11 aiohttp/3.9', 'tool'), ('', 'tool'), (None, 'tool')])
def test_device_of(agent, device):
    assert device_of(agent) == device


# ── The page ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize('url', ['/stats', '/stats/traffic', '/api/stats/library',
                                 '/api/stats/traffic'])
def test_needs_a_login(client, url):
    assert client.get(url).status_code == 302


def test_the_pages_render(client, logged_in):
    assert b'data-stats-tab="library"' in client.get('/stats').data
    html = client.get('/stats/traffic').data
    assert b'data-range="24h"' in html and b'What you download' in html


def test_library_figures(client, logged_in):
    day = datetime(2026, 3, 4, 23, 30, tzinfo=timezone.utc)
    add_item(logged_in, 'a.jpg', tags='user:alice,image,cat', when=day)
    add_item(logged_in, 'b.jpeg', b'x' * 3000, tags='cat,dog', when=day)
    add_item(logged_in, 'c.mp4', tags='user:alice,video', ftype='video',
             when=day + timedelta(days=40))
    d = client.get('/api/stats/library?tz=Europe/Berlin').get_json()
    assert d['totals']['items'] == 3 and d['totals']['bytes'] == 5000
    assert d['totals']['tags'] == 2 and d['totals']['untagged'] == 1
    assert d['top_tags'] == [{'name': 'cat', 'count': 2}, {'name': 'dog', 'count': 1}]
    assert d['formats'][0] == {'name': 'jpg', 'count': 2, 'bytes': 4000}
    assert d['largest'][0]['name'] == 'b.jpeg'
    # 23:30 UTC is already the next day in Berlin, a Thursday.
    assert d['records']['busiest_day'] == '2026-03-05'
    assert d['weekhours'][3 * 24 + 0] == 2
    assert [m['month'] for m in d['months']][:2] == ['2026-03', '2026-04']
    assert 'server' not in d


def test_library_without_items_and_with_a_wrong_timezone(client, logged_in):
    for tz in ('', 'No/Where', '../etc/passwd', 'a\0b', '/etc/passwd'):
        r = client.get('/api/stats/library', query_string={'tz': tz})
        assert r.status_code == 200 and r.get_json()['months'] == []


def test_others_private_items_stay_hidden(app, user):
    """From everyone, admins included, as in the gallery."""
    uid = user[0]
    boss = add_user('boss', admin=True)
    add_item(uid, 'secret.jpg', private=True, tags='hush')
    add_item(uid, 'open.jpg')
    alice, admin = login(app, 'alice'), login(app, 'boss')
    alice.get('/media/secret.jpg').close()
    alice.get('/media/open.jpg').close()
    assert alice.get('/api/stats/library').get_json()['totals']['items'] == 2
    for url in ('/api/stats/library', '/api/stats/traffic'):
        text = admin.get(url).get_data(as_text=True)
        assert 'secret.jpg' not in text and 'hush' not in text
        assert 'open.jpg' in text
    assert admin.get('/api/stats/library').get_json()['server']['items'] == 2
    assert boss != uid


def test_a_user_sees_only_their_own_traffic(app, user):
    uid = user[0]
    add_user('boss', admin=True)
    add_item(uid, 'open.jpg')
    alice, admin = login(app, 'alice'), login(app, 'boss')
    admin.get('/media/open.jpg').close()
    mine = alice.get('/api/stats/traffic', buffered=True).get_json()
    assert 'users' not in mine and 'signins' not in mine and not mine['everyone']
    assert mine['totals']['sent'] < 1000 and mine['items'] == []
    everyone = admin.get('/api/stats/traffic').get_json()
    assert {u['key'] for u in everyone['users']} == {'alice', 'boss', 'Not signed in'}
    assert everyone['items'][0]['sent'] == 1000
    assert everyone['totals']['items'] == 1
    assert everyone['signins']['logins'] == 2


@pytest.mark.parametrize('name, unit', [('24h', 'hour'), ('7d', 'day'), ('30d', 'day'),
                                        ('1y', 'month'), ('all', 'month'), ('junk', 'day')])
def test_ranges(client, logged_in, name, unit):
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    with db_conn() as conn:
        for days in (0, 5, 20, 200, 500):
            conn.execute("INSERT INTO stats.traffic VALUES (%s, %s, 'media', "
                         "'desktop', 2, 1, 10, 0, 5)", (now - timedelta(days=days), logged_in))
    d = client.get('/api/stats/traffic', query_string={'range': name, 'tz': 'Europe/Berlin'}
                   ).get_json()
    assert d['unit'] == unit
    media = next(k for k in d['kind'] if k['key'] == 'media')
    assert media['requests'] == {'24h': 1, '7d': 2, '30d': 3, '1y': 4, 'all': 5, 'junk': 3}[name]
    # The chart leaves nothing out.
    assert sum(c['sent'] for c in d['columns']) == d['totals']['sent']


def test_nothing_is_drawn_from_before_the_counting_began(client, logged_in):
    d = client.get('/api/stats/traffic?range=90d').get_json()
    assert len(d['columns']) <= 2


def test_signins_come_from_the_security_log(app):
    from app.stats.signins import signin_stats
    now = datetime.now(timezone.utc)
    folder = os.path.join(Config.LOG_FOLDER, 'security')
    os.makedirs(folder)
    with open(os.path.join(folder, f'security-{now:%Y-%m-%d}.log'), 'w') as fh:
        for event, ip in (('login', 'a'), ('login_failed', 'b'), ('login_failed', 'b')):
            fh.write(json.dumps({'time': now.strftime('%Y-%m-%dT%H:%M:%SZ'),
                                 'event': event, 'ip': ip}) + '\n')
        fh.write('not json\n[]\n')
    assert signin_stats(now - timedelta(days=3), now) == \
        {'logins': 1, 'failed': 2, 'bans': 0, 'addresses': 1}
    assert signin_stats(now + timedelta(seconds=5), now + timedelta(minutes=1))['logins'] == 0


def test_months_and_streaks():
    d = datetime(2025, 11, 30).date()
    assert list(_months(d, datetime(2026, 1, 1))) == ['2025-11', '2025-12', '2026-01']
    days = {d, d + timedelta(1), d + timedelta(2), d + timedelta(9)}
    assert _longest_streak(days) == 3 and _longest_streak(set()) == 0
