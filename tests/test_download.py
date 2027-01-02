"""snapshot.download: a cut connection resumes, a file replaced in between is never glued to the old part."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest

from sillage import snapshot

OLD, NEW = b"a" * 300_000, b"b" * 200_000


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        s = self.server
        s.asked.append(self.headers.get("Range"))
        body, etag, cut, status = s.plan[min(len(s.asked), len(s.plan)) - 1]
        if status != 200:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        start = 0
        if etag and self.headers.get("Range") and self.headers.get("If-Range") == etag:
            start = int(self.headers["Range"][6:-1])
        self.send_response(206 if start else 200)
        if start:
            self.send_header("Content-Range", f"bytes {start}-{len(body) - 1}/{len(body)}")
        if etag:
            self.send_header("ETag", etag)
        self.send_header("Content-Length", str(len(body) - start))
        self.end_headers()
        self.wfile.write(body[start:cut] if cut else body[start:])
        self.close_connection = True


@pytest.fixture()
def server(monkeypatch):
    monkeypatch.setattr(snapshot.time, "sleep", lambda s: None)
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    srv.asked, srv.plan = [], []
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def get(srv, tmp_path, **kw):
    dest = tmp_path / "f.bin"
    snapshot.download(f"http://127.0.0.1:{srv.server_port}/f", dest, **kw)
    assert not (tmp_path / "f.bin.part").exists()
    return dest.read_bytes()


def test_a_cut_download_resumes_where_it_stopped(server, tmp_path):
    server.plan = [(OLD, '"v1"', 100_000, 200), (OLD, '"v1"', None, 200)]
    assert get(server, tmp_path) == OLD
    assert server.asked == [None, "bytes=100000-"]


def test_a_file_replaced_in_between_is_read_whole(server, tmp_path):
    server.plan = [(OLD, '"v1"', 100_000, 200), (NEW, '"v2"', None, 200)]
    assert get(server, tmp_path) == NEW


@pytest.mark.parametrize("etag", [None, 'W/"v1"'])
def test_without_a_strong_etag_it_starts_again(server, tmp_path, etag):
    server.plan = [(OLD, etag, 100_000, 200), (OLD, etag, None, 200)]
    assert get(server, tmp_path) == OLD
    assert server.asked == [None, None]


def test_a_missing_file_is_not_asked_again(server, tmp_path):
    server.plan = [(b"", None, None, 404)]
    with pytest.raises(httpx.HTTPStatusError):
        get(server, tmp_path)
    assert len(server.asked) == 1


def test_always_cut_fails_and_leaves_no_snapshot(server, tmp_path):
    server.plan = [(OLD, None, 1000, 200)]
    with pytest.raises(httpx.HTTPError):
        get(server, tmp_path, retries=3)
    assert len(server.asked) == 3 and not (tmp_path / "f.bin").exists()


def test_a_server_that_cuts_often_is_read_to_the_end(server, tmp_path, monkeypatch):
    monkeypatch.setattr(snapshot, "PROGRESS", 1000)
    server.plan = [(OLD, '"v1"', 25_000 * i, 200) for i in range(1, 12)] + [(OLD, '"v1"', None, 200)]
    assert get(server, tmp_path, retries=2) == OLD
    assert len(server.asked) == 12


def test_cuts_without_progress_stop_the_run(server, tmp_path):
    server.plan = [(OLD, '"v1"', 1000, 200)]  # then every resumed answer is empty
    with pytest.raises(httpx.HTTPError):
        get(server, tmp_path, retries=3)
    assert len(server.asked) == 3


def test_a_web_page_sent_instead_of_an_archive_says_so(server, tmp_path):
    """data.assemblee-nationale.fr, 30 Dec 2026: status 200, and a page "Site en cours de maintenance" where the zip should be."""
    server.plan = [(b"<!DOCTYPE html>\n<html><head><title>Site en cours de maintenance</title>", None, None, 200)]
    dest = tmp_path / "f.zip"
    with pytest.raises(RuntimeError, match="page web.*Site en cours de maintenance"):
        snapshot.download(f"http://127.0.0.1:{server.server_port}/f", dest)
    assert server.asked == [None] and list(tmp_path.iterdir()) == []


def test_a_real_archive_passes(server, tmp_path):
    server.plan = [(b"PK\x03\x04" + OLD, None, None, 200)]
    dest = tmp_path / "f.zip"
    snapshot.download(f"http://127.0.0.1:{server.server_port}/f", dest)
    assert dest.read_bytes()[:2] == b"PK"
