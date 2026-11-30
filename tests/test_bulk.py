import os

import pytest

from comicforge import bulk, comicinfo

import test_web
from test_web import jcall, make_cbz, wait

srv_ctx = test_web.srv_ctx  # shared fixture

PATTERN = "{*} - {number} - {title} (REMIX){*}"
PARAMS = {"fields": {"Series": "Strips", "Writer": "A Writer", "Genre": ""},
          "pattern": PATTERN, "number_map": "M=12"}


def folder(tmp_path):
    for n in ("Set - 06 - It's 'Here' (REMIX)", "Set - M - Misc (REMIX) (FIXED v1.2)", "Other"):
        make_cbz(str(tmp_path / f"{n}.cbz"))
    make_cbz(str(tmp_path / "sub" / "Set - 07 - Deep (REMIX).cbz"))
    return tmp_path


def test_dry_run_then_apply(tmp_path):
    d = folder(tmp_path)
    rows = bulk.edit_folder(str(d), PARAMS)
    assert [r["status"] for r in rows] == ["no-match", "would-edit", "would-edit"]
    first = d / "Set - 06 - It's 'Here' (REMIX).cbz"
    assert not comicinfo.has_comicinfo(str(first))

    bulk.edit_folder(str(d), PARAMS, run=True)
    info = comicinfo.read_comicinfo(str(first))
    assert (info["Series"], info["Number"], info["Title"]) == ("Strips", "6", "It's 'Here'")
    misc = comicinfo.read_comicinfo(str(d / "Set - M - Misc (REMIX) (FIXED v1.2).cbz"))
    assert (misc["Number"], misc["Title"]) == ("12", "Misc")
    assert not comicinfo.has_comicinfo(str(d / "Other.cbz"))
    assert not comicinfo.has_comicinfo(str(d / "sub" / "Set - 07 - Deep (REMIX).cbz"))
    assert [r["status"] for r in bulk.edit_folder(str(d), PARAMS, run=True)] == [
        "no-match", "unchanged", "unchanged"]


def test_fill_blank_keeps_existing(tmp_path):
    make_cbz(str(tmp_path / "a.cbz"))
    comicinfo.write_comicinfo(str(tmp_path / "a.cbz"), {"Series": "Old"})
    bulk.edit_folder(str(tmp_path), {"fields": {"Series": "New", "Writer": "W"}, "fill_blank": True}, run=True)
    info = comicinfo.read_comicinfo(str(tmp_path / "a.cbz"))
    assert (info["Series"], info["Writer"]) == ("Old", "W")


def test_broken_file_does_not_stop_the_folder(tmp_path):
    (tmp_path / "a.cbz").write_bytes(b"nope")
    make_cbz(str(tmp_path / "b.cbz"))
    rows = bulk.edit_folder(str(tmp_path), {"fields": {"Series": "S"}}, run=True)
    assert [r["status"] for r in rows] == ["failed", "edited"]


@pytest.mark.parametrize("params", [
    {}, {"pattern": "{*}"}, {"pattern": "{nope}"}, {"pattern": "{title}{title}"},
    {"fields": {"Series": "S"}, "number_map": "M"}, {"fields": {"Month": "13"}},
    {"fields": {"Bogus": "x"}},
])
def test_bad_requests(params):
    with pytest.raises(ValueError):
        bulk.prepare(params)


def test_job_over_http(srv_ctx):
    code, r = jcall(srv_ctx, "POST", "/api/jobs", {"kind": "bulk-edit", "params": {"path": "_Image"}})
    assert code == 400 and "at least one field" in r["error"]
    code, r = jcall(srv_ctx, "POST", "/api/jobs", {"kind": "bulk-edit", "params": {
        "path": "_Image", "fields": {"Series": "S"}, "run": True}})
    assert code == 200
    assert wait(srv_ctx, r["id"])["status"] == "done"
    _, rows = jcall(srv_ctx, "GET", f"/api/jobs/{r['id']}/rows")
    assert rows["counts"] == {"edited": 2}
    assert all(x["path"].startswith("_Image" + os.sep) for x in rows["rows"])
