import http.server
import json
import threading

import pytest

from comicforge import cli, comicinfo, metron

ISSUE = {
    "id": 777, "number": "1", "cover_date": "2025-03-12", "cv_id": 123456,
    "series": {"id": 5, "name": "Binary", "year_began": 2025, "language": "en",
               "genres": [{"id": 1, "name": "Sci-Fi"}]},
    "publisher": {"id": 1, "name": "Image"}, "imprint": None,
    "name": ["Pilot", "Backup"], "desc": "<p>First &amp; best.</p>",
    "characters": [{"id": 9, "name": "Hero"}], "teams": [], "arcs": [{"id": 3, "name": "Arc One"}],
    "credits": [{"id": 1, "creator": "Alice A", "role": [{"id": 1, "name": "Writer"}]},
                {"id": 2, "creator": "Bob B", "role": [{"id": 2, "name": "Penciller"}, {"id": 3, "name": "Inker"}]},
                {"id": 3, "creator": "Dee D", "role": [{"id": 4, "name": "Colorist"}]}],
    "resource_url": "https://metron.cloud/issue/binary-2025-1/",
}


class Handler(http.server.BaseHTTPRequestHandler):
    seen = []
    throttle = {"n": 0}

    def log_message(self, *a):
        pass

    def do_GET(self):
        Handler.seen.append((self.path, self.headers.get("Authorization")))
        if self.headers.get("Authorization") != "Bearer good-token":
            self.send_response(401)
            self.end_headers()
            return
        path = self.path.split("?")[0]
        if "throttle" in self.path and Handler.throttle["n"] < 1:
            Handler.throttle["n"] += 1
            self.send_response(429)
            self.send_header("Retry-After", "2")
            self.end_headers()
            return
        body = None
        if path == "/api/series/":
            body = {"results": [
                {"id": 5, "series": "Binary (2025)", "year_began": 2025, "issue_count": 6},
                {"id": 6, "series": "Binary Star (1999)", "year_began": 1999}]}
        elif path == "/api/issue/" and "series_id=5" in self.path:
            body = {"results": [{"id": 777}] if "number=1" in self.path else []}
        elif path == "/api/issue/777/":
            body = ISSUE
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def server(monkeypatch):
    Handler.seen.clear()
    Handler.throttle["n"] = 0
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}/api"
    monkeypatch.setenv("METRON_API_URL", base)
    monkeypatch.setenv("METRON_API_TOKEN", "good-token")
    yield base
    srv.shutdown()


def test_no_token_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("METRON_API_TOKEN", raising=False)
    monkeypatch.delenv("METRON_API_TOKEN_FILE", raising=False)
    with pytest.raises(metron.MetronError, match="METRON_API_TOKEN"):
        metron.Client()


def test_match_by_series_id(server):
    res = metron.match(metron.Client(), "", "01", series_id=5)
    assert res["status"] == "matched"
    f = res["fields"]
    assert f["Series"] == "Binary" and f["Volume"] == 2025 and f["Year"] == 2025 and f["Day"] == 12
    assert f["Title"] == "Pilot / Backup" and f["Summary"] == "First & best."
    assert f["Writer"] == ["Alice A"] and f["Penciller"] == ["Bob B"] and f["Inker"] == ["Bob B"]
    assert f["Colorist"] == ["Dee D"] and f["Genre"] == ["Sci-Fi"] and f["StoryArc"] == ["Arc One"]
    assert "urn:metron:issue:777" in f["Notes"] and "urn:comicvine:4000-123456" in f["Notes"]
    assert all(a == "Bearer good-token" for _, a in Handler.seen)


def test_match_by_name_requires_exact_and_year_disambiguates(server):
    res = metron.match(metron.Client(), "Binary", "1", year=2025)
    assert res["status"] == "matched"
    res = metron.match(metron.Client(), "Bin", "1")
    assert res["status"] == "no-volume" and res["candidates"]


def test_missing_issue(server):
    assert metron.match(metron.Client(), "", "9", series_id=5)["status"] == "no-issue"


def test_bad_token_message_does_not_leak_token(server, monkeypatch):
    monkeypatch.setenv("METRON_API_TOKEN", "wrong-token-xyz")
    with pytest.raises(metron.MetronError) as e:
        metron.Client().issue(777)
    assert "wrong-token-xyz" not in str(e.value) and "rejected" in str(e.value)


def test_retry_after_is_honored_then_succeeds(server):
    waited = []
    c = metron.Client(sleep=waited.append)
    assert c.get("series", {"name": "Binary", "x": "throttle"})["results"]
    assert waited == [2]


def test_long_retry_after_is_reported_not_slept(server):
    class H(Handler):
        def do_GET(self):
            self.send_response(429)
            self.send_header("Retry-After", "3600")
            self.end_headers()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    waited = []
    c = metron.Client(token="t", base=f"http://127.0.0.1:{srv.server_address[1]}/api", sleep=waited.append)
    with pytest.raises(metron.MetronError, match="3600"):
        c.series(1)
    srv.shutdown()
    assert waited == []


def test_cli_tag_metron_dry_run_then_run(server, tmp_path, capsys):
    import zipfile
    f = str(tmp_path / "x.cbz")
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("1.jpg", b"x")
    assert cli.main(["tag-metron", f, "--series-id", "5", "--number", "1"]) == 0
    assert "(dry run" in capsys.readouterr().out and not comicinfo.has_comicinfo(f)
    assert cli.main(["tag-metron", f, "--series-id", "5", "--number", "1", "--run"]) == 0
    assert comicinfo.read_comicinfo(f)["Series"] == "Binary"


def test_cli_needs_series_or_id(server, capsys):
    assert cli.main(["metron-lookup", "--number", "1"]) == 1
    assert "--series" in capsys.readouterr().err
