import time
import zipfile

from comicforge import comicinfo, untagged

from test_web import jcall, make_cbz

pytest_plugins = ["test_web"]


def settled(index, folder, names):
    for _ in range(200):
        c = index.counts(folder, names)
        if not c["scanning"]:
            return c
        time.sleep(0.02)
    raise AssertionError("scan did not finish")


def test_counts_roll_up_and_clear_when_resolved(tmp_path):
    lib, state = tmp_path / "lib", tmp_path / "state"
    state.mkdir()
    deep = lib / "_Pub" / "Series" / "2020" / "A 001.cbz"
    make_cbz(str(deep))
    make_cbz(str(lib / "_Pub" / "B 001.cbz"))
    (lib / "_Pub" / "C 001.cbr").write_bytes(b"rar")
    (lib / "_Pub" / "broken.cbz").write_bytes(b"nope")
    make_cbz(str(lib / ".hidden" / "D.cbz"))
    (lib / "Empty").mkdir()
    index = untagged.Index(str(lib), str(state))
    c = settled(index, "", ["_Pub", "Empty"])
    assert c["here"] == [4, 4] and c["dirs"] == {"_Pub": [4, 4], "Empty": [0, 0]}
    comicinfo.write_comicinfo(str(deep), {"Series": "A", "Number": "1"})
    index.invalidate()
    assert settled(index, "_Pub", ["Series"])["dirs"]["Series"] == [0, 1]
    assert settled(index, "", ["_Pub"])["dirs"]["_Pub"] == [3, 4]
    # a restart answers from the saved cache straight away
    assert untagged.Index(str(lib), str(state)).counts("", ["_Pub"])["dirs"]["_Pub"] == [3, 4]


def test_unchanged_files_are_not_reopened(tmp_path, monkeypatch):
    make_cbz(str(tmp_path / "lib" / "A 001.cbz"))
    index = untagged.Index(str(tmp_path / "lib"), str(tmp_path))
    settled(index, "", [])

    def boom(*a, **k):
        raise AssertionError("reopened")
    monkeypatch.setattr(zipfile, "ZipFile", boom)
    index.invalidate()
    assert settled(index, "", [])["here"] == [1, 1]


def test_endpoint_updates_after_a_hand_edit(srv_ctx):
    def get():
        for _ in range(200):
            code, d = jcall(srv_ctx, "GET", "/api/untagged?path=")
            assert code == 200
            if not d["scanning"]:
                return d
            time.sleep(0.02)
        raise AssertionError("scan did not finish")
    assert get()["dirs"]["_Image"] == [2, 2]
    jcall(srv_ctx, "POST", "/api/edit", {"path": "_Image/Mystery Thing 001.cbz",
                                         "fields": {"Series": "Mystery Thing"}, "run": True})
    assert get()["dirs"]["_Image"] == [1, 2]
    assert jcall(srv_ctx, "GET", "/api/untagged?path=../..")[0] == 400
