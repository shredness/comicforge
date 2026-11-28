import http.server
import io
import json
import os
import sqlite3
import threading
import zipfile

import pytest

from comicforge import cli, comicinfo, config, cvdb

SCHEMA = """
CREATE TABLE cv_publisher(id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE cv_volume(id INTEGER PRIMARY KEY, name TEXT, aliases TEXT, start_year INTEGER,
  publisher_id INTEGER, count_of_issues INTEGER, description TEXT, image_url TEXT, site_detail_url TEXT);
CREATE TABLE cv_issue(id INTEGER PRIMARY KEY, volume_id INTEGER, name TEXT, issue_number TEXT,
  cover_date TEXT, store_date TEXT, description TEXT, image_url TEXT, site_detail_url TEXT,
  character_credits TEXT, person_credits TEXT, team_credits TEXT, location_credits TEXT,
  story_arc_credits TEXT, associated_images TEXT);
"""


def build_db(path, extra_volumes=()):
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO cv_publisher VALUES (1,'Image'),(2,'Marvel')")
    vols = [
        (10, "Binary", "", 2025, 1, 6),
        (11, "Batman", "", 1940, 2, 700),
        (12, "Batman", "", 2016, 2, 100),
        (13, "Batman: Year One", "", 1987, 2, 4),
    ] + list(extra_volumes)
    conn.executemany("INSERT INTO cv_volume(id,name,aliases,start_year,publisher_id,count_of_issues) "
                     "VALUES (?,?,?,?,?,?)", vols)
    people = json.dumps([{"id": 1, "name": "Alice A", "role": "writer"},
                         {"id": 2, "name": "Bob B", "role": "penciler, inker"},
                         {"id": 3, "name": "Cy C", "role": "cover"},
                         {"id": 4, "name": "Dee D", "role": "colorist"}])
    chars = json.dumps([{"id": 9, "name": "Hero"}, {"id": 8, "name": "Sidekick"}])
    conn.execute("INSERT INTO cv_issue VALUES (100,10,'Pilot','1','2025-03-12','2025-03-05',"
                 "'<p>First &amp; best.</p><ul><li>One</li></ul>','', 'https://cv/100',?,?,'[]','[]',"
                 "'[{\"id\":5,\"name\":\"Arc One\"}]','')", (chars, people))
    conn.execute("INSERT INTO cv_issue VALUES (101,10,'','2','2025-04-09','', '', '', '', '[]','[]','[]','[]','[]','')")
    conn.execute("INSERT INTO cv_issue VALUES (200,11,'','1','1940-04-01','','','','','[]','[]','[]','[]','[]','')")
    conn.execute("INSERT INTO cv_issue VALUES (201,12,'','1','2016-06-01','','','','','[]','[]','[]','[]','[]','')")
    conn.execute("INSERT INTO cv_issue VALUES (202,11,'','50','2018-01-01','','','','','[]','[]','[]','[]','[]','')")
    conn.commit()
    conn.close()


def make_zip(tmp_path, name="cv.db", **kw):
    dbp = tmp_path / name
    if dbp.exists():
        dbp.unlink()
    build_db(str(dbp), **kw)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(dbp, "comicvine.db")
    return buf.getvalue()


class Mirror:
    def __init__(self, payload, etag='"v1"', content_type="application/zip"):
        self.payload, self.etag, self.ct = payload, etag, content_type
        self.gets = 0
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def _headers(self):
                self.send_response(200)
                self.send_header("Content-Type", outer.ct)
                self.send_header("Content-Length", str(len(outer.payload)))
                if outer.etag:
                    self.send_header("ETag", outer.etag)
                self.end_headers()

            def do_HEAD(self):
                self._headers()

            def do_GET(self):
                outer.gets += 1
                self._headers()
                self.wfile.write(outer.payload)

            def log_message(self, *a):
                pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}/localcv.zip"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()


@pytest.fixture
def mirror(tmp_path, env):
    m = Mirror(make_zip(tmp_path))
    yield m
    m.close()


def quiet(*a, **k):
    pass


# ---- config ---------------------------------------------------------------

def test_file_secret_wins_and_is_redacted(tmp_path, monkeypatch, env):
    f = tmp_path / "tok"
    f.write_text("file-token-123\n")
    monkeypatch.setenv("METRON_API_TOKEN", "env-token-456")
    assert config.get("METRON_API_TOKEN") == "env-token-456"
    monkeypatch.setenv("METRON_API_TOKEN_FILE", str(f))
    assert config.get("METRON_API_TOKEN") == "file-token-123"
    assert config.redact("auth failed for file-token-123!") == "auth failed for ***!"
    d = config.describe()
    assert d["METRON_API_TOKEN"] == {"status": "set", "source": "file"}
    assert "file-token-123" not in json.dumps(d)


def test_unreadable_secret_file_is_an_error_not_a_fallback(monkeypatch, env):
    monkeypatch.setenv("METRON_API_TOKEN", "env-token")
    monkeypatch.setenv("METRON_API_TOKEN_FILE", "/nonexistent/secret")
    with pytest.raises(config.ConfigError):
        config.get("METRON_API_TOKEN")


def test_unset_secrets_reported_unset(env):
    assert config.describe()["COMICVINE_API_KEY"] == {"status": "not set", "source": "unset"}


# ---- sync -----------------------------------------------------------------

def test_sync_installs_then_is_current(mirror, env):
    assert cvdb.sync(url=mirror.url, say=quiet) == "updated"
    assert os.path.exists(config.cv_db_path())
    assert cvdb.verify_database(config.cv_db_path())[0]
    assert mirror.gets == 1
    assert cvdb.sync(url=mirror.url, say=quiet) == "up-to-date"
    assert mirror.gets == 1                      # probe only; no second download
    assert cvdb.status()["token"] == '"v1"'


def test_sync_updates_when_token_changes_and_check_only_does_not_download(mirror, env):
    cvdb.sync(url=mirror.url, say=quiet)
    mirror.etag = '"v2"'
    assert cvdb.sync(url=mirror.url, check_only=True, say=quiet) == "update-available"
    assert mirror.gets == 1
    assert cvdb.sync(url=mirror.url, say=quiet) == "updated"
    assert mirror.gets == 2 and cvdb.status()["token"] == '"v2"'


def test_force_redownloads(mirror, env):
    cvdb.sync(url=mirror.url, say=quiet)
    assert cvdb.sync(url=mirror.url, force=True, say=quiet) == "updated"
    assert mirror.gets == 2


def test_corrupt_archive_leaves_installed_db_untouched(tmp_path, mirror, env):
    cvdb.sync(url=mirror.url, say=quiet)
    db = config.cv_db_path()
    before = open(db, "rb").read()
    bad = bytearray(make_zip(tmp_path))
    bad[len(bad) // 2] ^= 0xFF
    bad[len(bad) // 2 + 1] ^= 0xFF
    mirror.payload, mirror.etag = bytes(bad), '"v2"'
    with pytest.raises(cvdb.SyncError):
        cvdb.sync(url=mirror.url, say=quiet)
    assert open(db, "rb").read() == before
    assert cvdb.status()["token"] == '"v1"'      # not stamped with the failed version
    assert not os.path.exists(os.path.join(str(env), "tmp"))


def test_wrong_schema_rejected(tmp_path, env):
    dbp = tmp_path / "other.db"
    sqlite3.connect(dbp).executescript("CREATE TABLE unrelated(x);")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.write(dbp, "other.db")
    m = Mirror(buf.getvalue())
    try:
        with pytest.raises(cvdb.SyncError, match="not usable"):
            cvdb.sync(url=m.url, say=quiet)
        assert not os.path.exists(config.cv_db_path())
    finally:
        m.close()


def test_html_error_page_is_not_a_database(env):
    m = Mirror(b"<html>oops</html>", content_type="text/html")
    try:
        with pytest.raises(cvdb.SyncError, match="web page"):
            cvdb.sync(url=m.url, say=quiet)
    finally:
        m.close()


def test_unreachable_server_is_an_error_not_up_to_date(env):
    with pytest.raises(cvdb.SyncError, match="could not reach"):
        cvdb.sync(url="http://127.0.0.1:1/x.zip", say=quiet)


def test_reply_without_validators_is_an_error_not_up_to_date(env):
    m = Mirror(b"x", etag=None)         # no ETag and no Last-Modified
    try:
        token, err = cvdb.probe(m.url)
        assert token is None and "did not say which version" in err
        with pytest.raises(cvdb.SyncError):
            cvdb.sync(url=m.url, say=quiet)
    finally:
        m.close()


def test_single_token_series_with_article_and_punctuation_found(db):
    res = cvdb.search_volumes(cvdb.connect(), "The Binary!", 2025)
    assert res and res[0]["exact"] and res[0]["id"] == 10


# ---- lookup ---------------------------------------------------------------

@pytest.fixture
def db(tmp_path, env):
    os.makedirs(env, exist_ok=True)
    build_db(config.cv_db_path())
    return config.cv_db_path()


def test_match_single_volume_maps_credits_and_text(db):
    res = cvdb.match("Binary", "1", year=2025)
    assert res["status"] == "matched"
    f = res["fields"]
    assert f["Series"] == "Binary" and f["Publisher"] == "Image" and f["Title"] == "Pilot"
    assert f["Writer"] == ["Alice A"] and f["Penciller"] == ["Bob B"] and f["Inker"] == ["Bob B"]
    assert f["CoverArtist"] == ["Cy C"] and f["Colorist"] == ["Dee D"]
    assert f["Characters"] == ["Hero", "Sidekick"] and f["StoryArc"] == ["Arc One"]
    assert (f["Year"], f["Month"], f["Day"]) == (2025, 3, 12)
    assert f["Volume"] == 2025                    # series start year, as CLU writes it
    assert f["Summary"] == "First & best.\nOne"
    assert "[Issue ID 4000-100] urn:comicvine:4000-100" in f["Notes"]
    assert "Volume ID: 10" in f["Notes"]


def test_leading_zeros_and_unpadded_numbers(db):
    assert cvdb.match("Binary", "001", year=2025)["status"] == "matched"
    assert cvdb.match("Binary", "2")["issue"]["id"] == 101


def test_ambiguous_without_year_lists_candidates(db):
    res = cvdb.match("Batman", "1")
    assert res["status"] == "ambiguous"
    assert {c["id"] for c in res["candidates"]} == {11, 12}


def test_year_disambiguates_by_start_year(db):
    assert cvdb.match("Batman", "1", year=2016)["volume"]["id"] == 12
    assert cvdb.match("Batman", "1", year=1940)["volume"]["id"] == 11


def test_year_disambiguates_by_issue_cover_year_for_long_runs(db):
    # Batman #50 exists only in the 1940 volume, published 2018: start_year can't tell.
    res = cvdb.match("Batman", "50", year=2018)
    assert res["status"] == "matched" and res["volume"]["id"] == 11


def test_volume_id_resolves_ambiguity(db):
    assert cvdb.match("Batman", "1", volume_id=12)["issue"]["id"] == 201


def test_partial_name_is_not_a_confident_match(db):
    res = cvdb.match("Year One", "1")
    assert res["status"] == "no-volume" and res["candidates"][0]["id"] == 13


def test_missing_issue_and_missing_series(db):
    assert cvdb.match("Binary", "99", year=2025)["status"] == "no-issue"
    assert cvdb.match("Nonexistent Series", "1")["status"] == "no-volume"


def test_the_and_punctuation_do_not_block_exact(db):
    assert cvdb.match("The Binary!", "1", year=2025)["status"] == "matched"


def test_lookup_without_database_says_to_sync(env):
    with pytest.raises(cvdb.SyncError, match="sync-comicvine"):
        cvdb.match("Binary", "1")


# ---- end to end: cli ------------------------------------------------------

def make_cbz(path):
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(3):
            zf.writestr(f"{i}.jpg", b"x")


def test_tag_cv_dry_run_then_run(db, tmp_path, capsys):
    cbz = str(tmp_path / "b.cbz")
    make_cbz(cbz)
    args = ["tag-cv", cbz, "--series", "Binary", "--number", "1", "--year", "2025"]
    assert cli.main(args) == 0
    assert not comicinfo.has_comicinfo(cbz)       # dry run wrote nothing
    assert cli.main(args + ["--run"]) == 0
    info = comicinfo.read_comicinfo(cbz)
    assert info["Series"] == "Binary" and info["Writer"] == "Alice A" and info["PageCount"] == "3"


def test_tag_cv_refuses_ambiguous_and_writes_nothing(db, tmp_path, capsys):
    cbz = str(tmp_path / "b.cbz")
    make_cbz(cbz)
    rc = cli.main(["tag-cv", cbz, "--series", "Batman", "--number", "1", "--run"])
    assert rc == 2 and not comicinfo.has_comicinfo(cbz)
    assert "volume 11" in capsys.readouterr().err


def test_status_never_prints_secrets(db, monkeypatch, capsys):
    monkeypatch.setenv("METRON_API_TOKEN", "super-secret-token")
    cli.main(["status"])
    out = capsys.readouterr().out
    assert "super-secret-token" not in out and '"set"' in out


def test_dump_url_accepts_bare_host_and_rejects_other_schemes(monkeypatch):
    monkeypatch.setenv("COMICVINE_DUMP_URL", "localcv.nerdfirehurricane.com")
    assert config.dump_url() == "https://localcv.nerdfirehurricane.com/localcv.zip"
    monkeypatch.setenv("COMICVINE_DUMP_URL", "mirror.example/x/db.zip")
    assert config.dump_url() == "https://mirror.example/x/db.zip"
    monkeypatch.setenv("COMICVINE_DUMP_URL", "ftp://mirror.example/db.zip")
    with pytest.raises(config.ConfigError):
        config.dump_url()
    assert "invalid" in config.describe()["comicvine_dump_url"]


def test_parse_cv_id_forms():
    assert cvdb.parse_cv_id("4000-100") == ("issue", 100)
    assert cvdb.parse_cv_id("https://comicvine.gamespot.com/binary-1/4000-100/") == ("issue", 100)
    assert cvdb.parse_cv_id("https://comicvine.gamespot.com/binary/4050-10/") == ("volume", 10)
    assert cvdb.parse_cv_id("100") is None and cvdb.parse_cv_id("") is None


def test_match_by_issue_id_and_cli(db, tmp_path, capsys):
    res = cvdb.match_issue_id(100)
    assert res["status"] == "matched" and res["fields"]["Series"] == "Binary" and res["fields"]["Number"] == "1"
    assert cvdb.match_issue_id(999999)["status"] == "no-issue"
    cbz = str(tmp_path / "x.cbz")
    make_cbz(cbz)
    assert cli.main(["tag-cv", cbz, "--cv-id", "https://comicvine.gamespot.com/x/4000-101/", "--run"]) == 0
    assert comicinfo.read_comicinfo(cbz)["Number"] == "2"
    assert cli.main(["tag-cv", cbz, "--cv-id", "4050-10", "--number", "1", "--run"]) == 0
    assert comicinfo.read_comicinfo(cbz)["Number"] == "1"
    assert cli.main(["lookup", "--number", "1"]) == 1
