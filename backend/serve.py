"""Serve the public web tree and the read-only timetable API."""
from contextlib import closing
import gzip
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit

from snapshot_layout import runtime_files


def main():
    root = Path(__file__).resolve().parent
    try:
        runtime_files(root)
    except (OSError, KeyError, ValueError) as error:
        raise SystemExit(str(error)) from error
    from server import Handler
    from seo_pages import render_dynamic_path
    from railway_graph import verify_packaged_snapshot
    from region_live import verify
    from build_relations import fingerprint
    from train_relations import TRACKS

    verify_packaged_snapshot(preview=os.getenv('RAILS_PREVIEW') == '1')
    with closing(sqlite3.connect(TRACKS.as_uri() + '?mode=ro', uri=True)) as db:
        if db.execute('SELECT signature FROM meta').fetchone()[0] != fingerprint():
            raise SystemExit('运行索引与源码或数据版本不匹配，请重新生成 relations.sqlite。')
    verify()

    class PublicHandler(Handler):
        def __init__(self, *args, **kwargs):
            SimpleHTTPRequestHandler.__init__(self, *args, directory=root / 'public', **kwargs)

        def _serve_seo(self, *, send_body: bool) -> bool:
            resolved = render_dynamic_path(urlsplit(self.path).path)
            if resolved is None:
                return False
            status, content_type, payload = resolved
            if status == 301 and isinstance(payload, str):
                self.send_response(301)
                self.send_header('Location', payload)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return True
            body = payload if isinstance(payload, bytes) else str(payload).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            if len(body) > 4096 and 'gzip' in self.headers.get('Accept-Encoding', ''):
                body = gzip.compress(body, compresslevel=3)
                self.send_header('Content-Encoding', 'gzip')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            if send_body:
                self.wfile.write(body)
            return True

        def do_GET(self):
            if self._serve_seo(send_body=True):
                return
            super().do_GET()

        def do_HEAD(self):
            if self._serve_seo(send_body=False):
                return
            super().do_HEAD()

    bind = os.getenv('RAILS_BIND', '127.0.0.1')
    port = int(os.getenv('RAILS_PORT', '8080'))
    with ThreadingHTTPServer((bind, port), PublicHandler) as httpd:
        print(f'中国铁路实况 http://{bind}:{port}', flush=True)
        httpd.serve_forever()


if __name__ == '__main__':
    main()
