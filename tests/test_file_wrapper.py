"""A byte range of a public file must not read what comes before it. Run
with gunicorn's own file wrapper, which the test client doesn't have."""
import os

import pytest
from gunicorn.http.wsgi import FileWrapper

from app.config import Config
from app.db_utils import db_conn

SIZE = 1_000_000
DATA = os.urandom(SIZE)


class CountingWrapper(FileWrapper):
    read = 0

    def __next__(self):
        chunk = super().__next__()
        CountingWrapper.read += len(chunk)
        return chunk


@pytest.fixture()
def video(logged_in):
    with open(os.path.join(Config.UPLOAD_FOLDER, 'v.mp4'), 'wb') as fh:
        fh.write(DATA)
    with db_conn() as conn:
        conn.execute("INSERT INTO media.media (filepath, filehash, uploaded_by, ftype) "
                     "VALUES ('v.mp4', 'h', %s, 'video')", (logged_in,))
    CountingWrapper.read = 0


def get(client, **headers):
    return client.get('/media/v.mp4', headers=headers, buffered=True,
                      environ_overrides={'wsgi.file_wrapper': CountingWrapper})


@pytest.mark.parametrize('spec, start, end', [
    ('0-99', 0, 100), ('1-1', 1, 2), ('8191-8192', 8191, 8193),
    ('500000-500999', 500_000, 501_000), ('990000-', 990_000, SIZE), ('-10', SIZE - 10, SIZE)])
def test_a_range_is_exact_and_reads_only_itself(client, video, spec, start, end):
    r = get(client, Range=f'bytes={spec}')
    assert r.status_code == 206 and r.data == DATA[start:end]
    assert r.headers['Content-Range'] == f'bytes {start}-{end - 1}/{SIZE}'
    # At most one block (8 KB) more than was asked for.
    assert CountingWrapper.read <= end - start + 8192


def test_a_whole_file_still_reaches_the_server_in_its_own_wrapper(app, client, video):
    """Otherwise gunicorn could not use sendfile()."""
    seen = []

    def server(environ, start_response):
        body = inner(environ, start_response)
        seen.append(isinstance(body, environ['wsgi.file_wrapper'])
                    and isinstance(body, FileWrapper))
        return body
    inner, app.wsgi_app = app.wsgi_app, server
    assert get(client).data == DATA
    assert seen == [True]
