"""Counts what the web app receives and sends, for the Stats page.

`TrafficCounter` is WSGI middleware around Flask *and* the WebDAV app. It
counts bytes as they are really read and sent, not the Content-Length: a
browser that opens a video asks for all of it and hangs up as soon as the
viewer moves on. Only bodies are counted, no headers and no TLS overhead.
"Sent" ends at the reverse proxy: one that buffers (nginx does by default,
up to 1 GB per response) may have fetched more than its client took.

Every request adds to a few numbers in memory. A thread writes them to the
database every FLUSH_SECONDS, as sums per hour, user, kind of request, kind
of device and outcome (stats.traffic), and per day, item and user
(stats.media_traffic). No address and no URL is stored. A worker that is
killed loses at most the last FLUSH_SECONDS.

Flask knows things the middleware can't see (who is signed in, which
endpoint ran, which item was served), so both share one `Hit` through the
WSGI environ: see init_traffic().
"""
import atexit
import ipaddress
import logging
import re
import threading
import time
from datetime import datetime, timezone

from flask import g, request

from . import db

FLUSH_SECONDS = 10
#: False in tests, which call flush() themselves.
AUTO_FLUSH = True

_ENVIRON_KEY = 'mediaindex.traffic'
#: Where the WebDAV app leaves the signed-in user's id. The same as
#: dav.dc.ENVIRON_USER_ID, which can't be imported without wsgidav.
ENVIRON_USER_ID = 'mediaindex.user_id'

#: Endpoint -> kind of request. An HTML answer from any other endpoint is a
#: 'page', the rest is 'other'.
_KINDS = {
    'media.serve_media': 'media',
    'media.staging_file': 'media',
    'media.serve_thumb': 'thumb',
    'media.staging_thumb': 'thumb',
    'media.api_upload': 'upload',
    'static': 'static',
    'main.favicon': 'static',
}

_BOT = re.compile(r'bot|crawl|spider|scan|curl|wget|python|httpx?-|go-http', re.I)
_MOBILE = re.compile(r'Mobile|Android|iPhone|iPad', re.I)


def device_of(user_agent):
    """'mobile', 'desktop', or 'tool' for everything that isn't a browser."""
    ua = user_agent or ''
    if not ua.startswith('Mozilla/') or _BOT.search(ua):
        return 'tool'
    return 'mobile' if _MOBILE.search(ua) else 'desktop'


class Hit:
    """One request while it is being answered."""
    __slots__ = ('started', 'environ', 'kind', 'device', 'user_id',
                 'filehash', 'status', 'wait_ms', 'length', 'received')

    def __init__(self, environ, kind, device):
        self.environ = environ
        self.started = time.monotonic()
        self.kind = kind
        self.device = device
        self.user_id = 0            # 0: not signed in
        self.filehash = None
        self.status = 500           # until the app answers
        self.wait_ms = 0
        self.length = 0
        self.received = 0


# ── The numbers not written yet ───────────────────────────────────────────
_lock = threading.Lock()
_flush_lock = threading.Lock()
_traffic = {}       # (hour, user, kind, device, status) -> [requests, sent, received, wait_ms]
_items = {}         # (day, filehash, user) -> [requests, sent]
_thread = None
_failing = False


def _add(table, key, values):
    row = table.get(key)
    if row is None:
        table[key] = list(values)
    else:
        for i, value in enumerate(values):
            row[i] += value


def _record(hit, sent):
    if hit.kind == 'webdav':
        # Read only now: WsgiDAV checks the password when the server starts
        # to take the response from it.
        hit.user_id = hit.environ.get(ENVIRON_USER_ID) or 0
    hit.environ = None      # it holds this Hit: don't leave a cycle behind
    now = datetime.now(timezone.utc)
    hour = now.replace(minute=0, second=0, microsecond=0)
    with _lock:
        _add(_traffic,
             (hour, hit.user_id, hit.kind, hit.device, hit.status // 100),
             (1, sent, hit.received, hit.wait_ms))
        if hit.filehash and sent:
            _add(_items, (now.date(), hit.filehash, hit.user_id), (1, sent))
    if AUTO_FLUSH:
        _ensure_thread()


def flush():
    """Write the counted numbers to the database. What can't be written is
    kept for the next try."""
    global _traffic, _items, _failing
    with _flush_lock:
        with _lock:
            traffic, _traffic = _traffic, {}
            items, _items = _items, {}
        if not traffic and not items:
            return
        try:
            db.add_traffic(traffic, items)
            _failing = False
        except Exception:
            with _lock:
                for key, values in traffic.items():
                    _add(_traffic, key, values)
                for key, values in items.items():
                    _add(_items, key, values)
            if not _failing:        # once, not every FLUSH_SECONDS
                logging.exception('traffic stats: could not be saved, will retry')
            _failing = True


def _ensure_thread():
    # Started by the first request, so after gunicorn has forked.
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    with _lock:
        if _thread is not None and _thread.is_alive():
            return
        if _thread is None:
            atexit.register(flush)
        _thread = threading.Thread(target=_flush_loop, name='traffic-flush',
                                   daemon=True)
        _thread.start()


def _flush_loop():
    while True:
        time.sleep(FLUSH_SECONDS)
        flush()


# ── Counting ──────────────────────────────────────────────────────────────
class _Input:
    """wsgi.input that counts what the app reads from it."""

    def __init__(self, stream, hit):
        self._stream = stream
        self._hit = hit

    def _count(self, data):
        self._hit.received += len(data)
        return data

    def read(self, *args):
        return self._count(self._stream.read(*args))

    def readline(self, *args):
        return self._count(self._stream.readline(*args))

    def readlines(self, *args):
        lines = self._stream.readlines(*args)
        self._hit.received += sum(map(len, lines))
        return lines

    def __iter__(self):
        for line in self._stream:
            yield self._count(line)

    def _readinto(self, buffer):
        n = self._stream.readinto(buffer)
        self._hit.received += n or 0
        return n

    def __getattr__(self, name):
        # Callers look for readinto() and fall back to read(), so it must
        # be missing here when the server's stream hasn't got it.
        value = getattr(self._stream, name)
        return self._readinto if name == 'readinto' else value


class _Body:
    """A response body that counts what the server takes from it."""

    def __init__(self, body, hit):
        self._body = body
        self._iter = iter(body)
        self._hit = hit
        self._sent = 0
        self._done = False

    def __iter__(self):
        return self

    def __next__(self):
        chunk = next(self._iter)
        self._sent += len(chunk)
        return chunk

    def close(self):
        try:
            if hasattr(self._body, 'close'):
                self._body.close()
        finally:
            if not self._done:
                self._done = True
                _record(self._hit, self._sent)


def _count_file(body, hit):
    """Count a body gunicorn sends with sendfile(), which works only if the
    server gets its own file wrapper back, so nothing here sees the bytes.

    The file position says how far it got: gunicorn puts it back to the
    start after sending everything, and leaves it where the client hung up
    otherwise.
    """
    close, done = body.close, []

    def counted_close():
        try:
            if not done:
                done.append(True)
                try:
                    position = body.filelike.tell()
                except (OSError, ValueError):
                    position = 0
                _record(hit, position or hit.length)
        finally:
            close()

    body.close = counted_close
    return body


def _is_health_check(environ):
    """The container's own check (Dockerfile), twice a minute."""
    if environ.get('PATH_INFO') != '/robots.txt':
        return False
    try:
        return ipaddress.ip_address(environ.get('REMOTE_ADDR') or '').is_loopback
    except ValueError:
        return False


class TrafficCounter:
    def __init__(self, app):
        self.app = app

    def __call__(self, environ, start_response):
        if _is_health_check(environ):
            return self.app(environ, start_response)
        path = environ.get('PATH_INFO', '')
        is_dav = path == '/dav' or path.startswith('/dav/')
        hit = Hit(environ, 'webdav' if is_dav else 'other',
                  device_of(environ.get('HTTP_USER_AGENT')))
        environ[_ENVIRON_KEY] = hit
        if environ.get('wsgi.input') is not None:
            environ['wsgi.input'] = _Input(environ['wsgi.input'], hit)

        def counted_start(status, headers, *exc_info):
            hit.status = int(status[:3])
            hit.wait_ms = int((time.monotonic() - hit.started) * 1000)
            for name, value in headers:
                if name.lower() == 'content-length' and value.isdigit():
                    hit.length = int(value)
            return start_response(status, headers, *exc_info)

        try:
            body = self.app(environ, counted_start)
        except BaseException:
            _record(hit, 0)
            raise
        wrapper = environ.get('wsgi.file_wrapper')
        if (isinstance(wrapper, type) and isinstance(body, wrapper)
                and hasattr(body, 'close')):
            return _count_file(body, hit)
        return _Body(body, hit)


def init_traffic(app):
    """Tell the counter what only Flask knows about a request."""
    @app.after_request
    def describe_hit(response):
        hit = request.environ.get(_ENVIRON_KEY)
        if hit is None:
            return response
        user = g.get('user')
        hit.user_id = user['id'] if user else g.get('api_user_id', 0)
        hit.filehash = g.get('served_filehash')
        kind = _KINDS.get(request.endpoint)
        if request.endpoint == 'media.upload' and request.method == 'POST':
            kind = 'upload'
        elif kind is None and response.mimetype == 'text/html' \
                and response.status_code == 200:
            kind = 'page'
        hit.kind = kind or 'other'
        return response
