"""Lets a byte range start in the middle of a file without reading up to it.

Werkzeug sends a file through the server's `wsgi.file_wrapper` and, for a
Range request, jumps to the first byte if that wrapper is seekable.
gunicorn's isn't, although the file inside it is, so Werkzeug read
everything before the range and threw it away. For the end of a 9 GB video
that took 24 seconds, and a browser asks for the end first when an MP4 has
its index there.
"""
from functools import lru_cache


@lru_cache(maxsize=None)
def _seekable(wrapper):
    """A subclass, because gunicorn recognises its wrapper by the class it
    finds in the environ, and then sends a whole file with sendfile()."""
    class SeekableFileWrapper(wrapper):
        def seekable(self):
            return self.filelike.seekable()

        def seek(self, *args):
            return self.filelike.seek(*args)

        def tell(self):
            return self.filelike.tell()

    return SeekableFileWrapper


def seekable_files(app):
    """WSGI middleware that makes the server's file wrapper seekable."""
    def wrapped(environ, start_response):
        wrapper = environ.get('wsgi.file_wrapper')
        if isinstance(wrapper, type) and not hasattr(wrapper, 'seekable'):
            environ['wsgi.file_wrapper'] = _seekable(wrapper)
        return app(environ, start_response)
    return wrapped
