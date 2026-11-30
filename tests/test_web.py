import base64
import json
import os
import threading
import time
import urllib.error
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer

import pytest

from comicforge import comicinfo, config, jobs, web

from test_cvdb import build_db

PW = "s3cret"


def make_cbz(path, n=3):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(n):
            zf.writestr(f"{i}.jpg", b"x")


@pytest.fixture
def srv_ctx(tmp_path, env):
    os.makedirs(env, exist_ok=True)
    build_db(config.cv_db_path())
    lib = tmp_path / "lib"
    make_cbz(str(lib / "_Image" / "Binary 001 (2025).cbz"))
    make_cbz(str(lib / "_Image" / "Mystery Thing 001.cbz"))
    (tmp_path / "outside").mkdir()
    mgr = jobs.Manager(str(lib), state_dir=str(env), scratch=None)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(mgr, PW, str(lib)))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield {"url": f"http://127.0.0.1:{srv.server_address[1]}", "lib": lib, "mgr": mgr, "tmp": tmp_path}
    srv.shutdown()


def call(srv_ctx, method, path, body=None, pw=PW, headers=None):
    h = {"X-Requested-With": "comicforge", "Content-Type": "application/json"}
    if pw is not None:
        h["Authorization"] = "Basic " + base64.b64encode(f"u:{pw}".encode()).decode()
    h.update(headers or {})
    req = urllib.request.Request(srv_ctx["url"] + path, method=method, headers=h,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def jcall(*a, **k):
    code, data = call(*a, **k)
    return code, json.loads(data)


def wait(srv_ctx, jid):
    for _ in range(100):
        code, j = jcall(srv_ctx, "GET", f"/api/jobs/{jid}")
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_healthz_open_everything_else_needs_password(srv_ctx):
    assert call(srv_ctx, "GET", "/healthz", pw=None)[0] == 200
    assert call(srv_ctx, "GET", "/api/status", pw=None)[0] == 401
    assert call(srv_ctx, "GET", "/", pw="wrong")[0] == 401
    assert call(srv_ctx, "GET", "/api/status")[0] == 200


def test_static_page_and_security_headers(srv_ctx):
    req = urllib.request.Request(srv_ctx["url"] + "/", headers={
        "Authorization": "Basic " + base64.b64encode(f"u:{PW}".encode()).decode()})
    with urllib.request.urlopen(req) as r:
        assert b"comicforge" in r.read()
        assert "script-src 'self'" in r.headers["Content-Security-Policy"]
        assert r.headers["X-Frame-Options"] == "DENY"
    assert call(srv_ctx, "GET", "/icon.svg")[0] == 200
    assert call(srv_ctx, "GET", "/../etc/passwd")[0] == 404
    assert call(srv_ctx, "GET", "/web.py")[0] == 404


def test_post_requires_csrf_header_and_same_origin(srv_ctx):
    body = {"kind": "parse", "params": {"path": ""}}
    code, r = jcall(srv_ctx, "POST", "/api/jobs", body, headers={"X-Requested-With": ""})
    assert code == 403
    code, r = jcall(srv_ctx, "POST", "/api/jobs", body, headers={"Origin": "http://evil.example"})
    assert code == 403
    assert jcall(srv_ctx, "POST", "/api/jobs", body)[0] == 200


def test_path_traversal_rejected(srv_ctx):
    for bad in ("..", "../outside", "_Image/../../outside", "/etc"):
        code, r = jcall(srv_ctx, "POST", "/api/jobs", {"kind": "parse", "params": {"path": bad}})
        assert code == 400, bad
    assert jcall(srv_ctx, "GET", "/api/browse?path=..")[0] == 400


def test_symlink_escape_rejected(srv_ctx):
    os.symlink(str(srv_ctx["tmp"] / "outside"), str(srv_ctx["lib"] / "link"))
    assert jcall(srv_ctx, "GET", "/api/browse?path=link")[0] == 400


def test_browse_lists_underscore_folders(srv_ctx):
    code, d = jcall(srv_ctx, "GET", "/api/browse?path=")
    assert d["dirs"] == ["_Image"] and d["parent"] is None
    code, d = jcall(srv_ctx, "GET", "/api/browse?path=_Image")
    assert d["comics"] == 2 and d["parent"] == ""


def test_parse_job_and_rows(srv_ctx):
    code, j = jcall(srv_ctx, "POST", "/api/jobs", {"kind": "parse", "params": {"path": ""}})
    j = wait(srv_ctx, j["id"])
    assert j["status"] == "done"
    code, r = jcall(srv_ctx, "GET", f"/api/jobs/{j['id']}/rows?status=untagged")
    assert code == 200 and r["counts"] == {"untagged": 2}
    assert {x["name"] for x in r["rows"]} <= {"high", "medium", "low", "none"}


def test_tag_dry_run_writes_nothing_then_apply_writes(srv_ctx):
    f = str(srv_ctx["lib"] / "_Image" / "Binary 001 (2025).cbz")
    code, j = jcall(srv_ctx, "POST", "/api/jobs", {"kind": "tag-library", "params": {"path": "_Image", "run": False}})
    j = wait(srv_ctx, j["id"])
    assert j["summary"]["would-tag"] == 1 and not comicinfo.has_comicinfo(f)
    code, rows = jcall(srv_ctx, "GET", f"/api/jobs/{j['id']}/rows")
    assert {r["path"] for r in rows["rows"]} == {"_Image/Binary 001 (2025).cbz", "_Image/Mystery Thing 001.cbz"}
    code, j = jcall(srv_ctx, "POST", "/api/jobs", {"kind": "tag-library", "params": {"path": "_Image", "run": True}})
    assert wait(srv_ctx, j["id"])["status"] == "done" and comicinfo.has_comicinfo(f)


def test_second_job_while_running_is_409(srv_ctx, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(jobs.Manager, "_do_parse", lambda self, job: gate.wait(5))
    code, j = jcall(srv_ctx, "POST", "/api/jobs", {"kind": "parse", "params": {"path": ""}})
    assert code == 200
    code, r = jcall(srv_ctx, "POST", "/api/jobs", {"kind": "parse", "params": {"path": ""}})
    assert code == 409
    gate.set()
    wait(srv_ctx, j["id"])


def test_cancel_stops_job(srv_ctx, monkeypatch):
    def slow(self, job):
        while not job.cancelled():
            time.sleep(0.01)
    monkeypatch.setattr(jobs.Manager, "_do_parse", slow)
    code, j = jcall(srv_ctx, "POST", "/api/jobs", {"kind": "parse", "params": {"path": ""}})
    assert jcall(srv_ctx, "POST", f"/api/jobs/{j['id']}/cancel")[1]["cancelled"] is True
    assert wait(srv_ctx, j["id"])["status"] == "cancelled"


def test_unknown_kind_and_bad_json(srv_ctx):
    assert jcall(srv_ctx, "POST", "/api/jobs", {"kind": "rm-rf", "params": {}})[0] == 400
    req = urllib.request.Request(srv_ctx["url"] + "/api/jobs", method="POST", data=b"{nope", headers={
        "X-Requested-With": "comicforge",
        "Authorization": "Basic " + base64.b64encode(f"u:{PW}".encode()).decode()})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 400


def test_jobs_persist_and_running_ones_become_interrupted(srv_ctx, env):
    code, j = jcall(srv_ctx, "POST", "/api/jobs", {"kind": "parse", "params": {"path": ""}})
    wait(srv_ctx, j["id"])
    again = jobs.Manager(str(srv_ctx["lib"]), state_dir=str(env))
    assert again.get(j["id"]).status == "done" and again.get(j["id"]).rows
    meta = os.path.join(str(env), "jobs", j["id"] + ".json")
    d = json.load(open(meta))
    d["status"] = "running"
    json.dump(d, open(meta, "w"))
    assert jobs.Manager(str(srv_ctx["lib"]), state_dir=str(env)).get(j["id"]).status == "interrupted"


def test_resolve_search_preview_apply(srv_ctx):
    f = "_Image/Mystery Thing 001.cbz"
    code, s = jcall(srv_ctx, "GET", "/api/search?series=Binary")
    assert code == 200 and s["candidates"][0]["id"] == 10
    code, p = jcall(srv_ctx, "POST", "/api/preview", {"path": f, "volume_id": 10, "number": "1"})
    assert p["status"] == "matched" and p["wrote"] is False
    assert not comicinfo.has_comicinfo(str(srv_ctx["lib"] / f))
    code, a = jcall(srv_ctx, "POST", "/api/apply", {"path": f, "volume_id": 10, "number": "1"})
    assert a["wrote"] is True and comicinfo.has_comicinfo(str(srv_ctx["lib"] / f))
    assert jcall(srv_ctx, "POST", "/api/apply", {"path": "../x.cbz", "volume_id": 10})[0] == 400
    assert jcall(srv_ctx, "POST", "/api/apply", {"path": f, "volume_id": "abc"})[0] == 400


def test_status_never_contains_secrets(srv_ctx, monkeypatch):
    monkeypatch.setenv("METRON_API_TOKEN", "tok-123456")
    code, data = call(srv_ctx, "GET", "/api/status")
    assert b"tok-123456" not in data and PW.encode() not in data


def test_serve_refuses_without_password(tmp_path, env, monkeypatch):
    monkeypatch.delenv("COMICFORGE_UI_PASSWORD", raising=False)
    monkeypatch.delenv("COMICFORGE_UI_PASSWORD_FILE", raising=False)
    monkeypatch.delenv("COMICFORGE_UI_ALLOW_NO_AUTH", raising=False)
    with pytest.raises(SystemExit) as e:
        web.serve(library=str(tmp_path), port=0)
    assert "COMICFORGE_UI_PASSWORD" in str(e.value)


def test_serve_explains_unwritable_state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("COMICFORGE_UI_PASSWORD", "x")
    monkeypatch.setenv("COMICFORGE_STATE_DIR", str(tmp_path / "missing"))
    with pytest.raises(SystemExit) as e:
        web.serve(library=str(tmp_path), port=0)
    assert "state folder" in str(e.value) and "chown" in str(e.value)


def test_resolve_with_known_comicvine_id(srv_ctx):
    f = "_Image/Mystery Thing 001.cbz"
    code, p = jcall(srv_ctx, "POST", "/api/preview", {"path": f, "cv_id": "https://comicvine.gamespot.com/x/4000-101/"})
    assert p["status"] == "matched" and p["fields"]["Number"] == "2" and not p["wrote"]
    code, a = jcall(srv_ctx, "POST", "/api/apply", {"path": f, "cv_id": "4050-10", "number": "1"})
    assert a["wrote"] and comicinfo.read_comicinfo(str(srv_ctx["lib"] / f))["Number"] == "1"
    assert jcall(srv_ctx, "POST", "/api/apply", {"path": f, "cv_id": "12345"})[0] == 400
    code, m = jcall(srv_ctx, "POST", "/api/preview", {"path": f, "cv_id": "4000-999999"})
    assert m["status"] == "no-issue" and "not in the local database" in m["detail"]


def test_manual_edit_read_preview_save_and_clear(srv_ctx):
    f = "_Image/Mystery Thing 001.cbz"
    full = str(srv_ctx["lib"] / f)
    code, info = jcall(srv_ctx, "GET", "/api/comicinfo?path=" + urllib.request.quote(f))
    assert code == 200 and not info["tagged"] and info["suggested"]["Series"] == "Mystery Thing"
    body = {"path": f, "fields": {"Series": "Mystery Thing", "Number": "001", "Year": "1994", "Writer": "A. Writer"}}
    code, p = jcall(srv_ctx, "POST", "/api/edit", body)
    assert p["wrote"] is False and p["fields"]["Number"] == "1" and not comicinfo.has_comicinfo(full)
    code, w = jcall(srv_ctx, "POST", "/api/edit", dict(body, run=True))
    assert w["wrote"] and comicinfo.read_comicinfo(full)["Writer"] == "A. Writer"
    code, c = jcall(srv_ctx, "POST", "/api/edit", {"path": f, "fields": {"Writer": ""}, "run": True})
    stored = comicinfo.read_comicinfo(full)
    assert "Writer" not in stored and stored["Series"] == "Mystery Thing" and stored["PageCount"] == "3"


def test_manual_edit_validation(srv_ctx):
    f = "_Image/Mystery Thing 001.cbz"
    for fields, msg in (({"Month": "13"}, "out of range"), ({"Year": "abc"}, "whole number"),
                        ({"PageCount": "9"}, "not an editable"), ({"Bogus": "x"}, "not an editable"),
                        ({}, "nothing to change")):
        code, r = jcall(srv_ctx, "POST", "/api/edit", {"path": f, "fields": fields})
        assert code == 400 and msg in r["error"], fields
    assert jcall(srv_ctx, "POST", "/api/edit", {"path": "../x.cbz", "fields": {"Series": "x"}})[0] == 400
    assert jcall(srv_ctx, "GET", "/api/comicinfo?path=..%2Fx.cbz")[0] == 400


def test_fixed_rows_are_marked_resolved_and_hidden(srv_ctx):
    code, j = jcall(srv_ctx, "POST", "/api/jobs", {"kind": "tag-library", "params": {"path": "_Image"}})
    jid = wait(srv_ctx, j["id"])["id"]
    f = "_Image/Mystery Thing 001.cbz"
    code, a = jcall(srv_ctx, "POST", "/api/apply", {"path": f, "cv_id": "4000-100", "job_id": jid})
    assert a["wrote"] and a["marked"]
    code, r = jcall(srv_ctx, "GET", f"/api/jobs/{jid}/rows?hide=resolved")
    assert f not in {x["path"] for x in r["rows"]} and r["counts"]["resolved"] == 1
    code, r = jcall(srv_ctx, "GET", f"/api/jobs/{jid}/rows?status=resolved")
    assert r["rows"][0]["was"] == "no-volume" and "Binary" in r["rows"][0]["detail"]
    again = jobs.Manager(str(srv_ctx["lib"]), state_dir=str(srv_ctx["mgr"].dir).rsplit("/jobs", 1)[0])
    assert any(x["status"] == "resolved" for x in again.get(jid).rows)


def test_check_comics_paths_are_library_relative(srv_ctx):
    code, j = jcall(srv_ctx, "POST", "/api/jobs", {"kind": "parse", "params": {"path": "_Image"}})
    j = wait(srv_ctx, j["id"])
    code, r = jcall(srv_ctx, "GET", f"/api/jobs/{j['id']}/rows")
    assert all(x["path"].startswith("_Image/") for x in r["rows"])
    code, e = jcall(srv_ctx, "POST", "/api/edit", {"path": r["rows"][0]["path"], "fields": {"Series": "X"},
                                                   "run": True, "job_id": j["id"]})
    assert e["marked"]


def test_issue_list_for_picking(srv_ctx):
    code, d = jcall(srv_ctx, "GET", "/api/issues?volume_id=10")
    assert code == 200 and [i["number"] for i in d["issues"]][:2] == ["1", "2"]
    assert d["issues"][0]["id"] == 100
    assert jcall(srv_ctx, "GET", "/api/issues?volume_id=abc")[0] == 400


def test_pin_folder_tags_siblings_and_resolves_them(srv_ctx):
    lib = srv_ctx["lib"]
    folder = lib / "_Image" / "Odd Name"
    for n in ("Weird Title 001.cbz", "Weird Title 002.cbz", "Weird Title - Volume 1.cbz"):
        make_cbz(str(folder / n))
    code, j = jcall(srv_ctx, "POST", "/api/jobs", {"kind": "tag-library", "params": {"path": "_Image"}})
    orig = wait(srv_ctx, j["id"])["id"]
    code, p = jcall(srv_ctx, "POST", "/api/pin", {"path": "_Image/Odd Name/Weird Title 001.cbz",
                                                  "volume_id": 10, "source": "comicvine", "job_id": orig})
    assert code == 200 and p["pinned"] == "_Image/Odd Name"
    done = wait(srv_ctx, p["job"]["id"])
    assert done["summary"]["tagged"] == 3                 # 001, 002, and "Volume 1" as issue 1
    assert comicinfo.read_comicinfo(str(folder / "Weird Title 002.cbz"))["Number"] == "2"
    code, r = jcall(srv_ctx, "GET", f"/api/jobs/{orig}/rows?status=resolved")
    assert len(r["rows"]) == 3
    code, e = jcall(srv_ctx, "POST", "/api/pin", {"path": "_Image/Odd Name/Weird Title 001.cbz", "volume_id": 11})
    assert code == 409 and "already pinned" in e["error"]
    code, e = jcall(srv_ctx, "POST", "/api/pin", {"path": "_Image/Mystery Thing 001.cbz", "volume_id": 10})
    assert code == 409 and "container" in e["error"]


def write_zip(path, name, data):
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(name, data)


def test_cover_endpoint(srv_ctx):
    lib = srv_ctx["lib"]
    jpg = b"\xff\xd8\xff\xe0page"
    write_zip(lib / "_Image" / "Cover 001.cbz", "1.jpg", jpg)
    (lib / "_Image" / "Broken.cbz").write_bytes(b"not a zip")
    write_zip(srv_ctx["tmp"] / "outside" / "x.cbz", "1.jpg", jpg)
    url = "/api/cover?path=_Image/"
    assert call(srv_ctx, "GET", url + "Cover%20001.cbz") == (200, jpg)
    assert call(srv_ctx, "GET", url + "Cover%20001.cbz", pw=None)[0] == 401
    assert call(srv_ctx, "GET", url + "Broken.cbz")[0] == 400
    assert call(srv_ctx, "GET", url + "Binary%20001%20(2025).cbz")[0] == 404
    assert call(srv_ctx, "GET", "/api/cover?path=../outside/x.cbz")[0] == 400
