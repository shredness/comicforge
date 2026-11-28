import os
import zipfile

import pytest

from comicforge import archive, comicinfo, convert

RAR_MAGIC = b"Rar!\x1a\x07\x00" + b"x" * 20


def make_cbz(path, pages=3, extra=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(pages):
            zf.writestr(f"{i:03d}.jpg", b"img%d" % i)
        for name, data in (extra or {}).items():
            zf.writestr(name, data)


def test_sniff_by_bytes_not_name(tmp_path):
    p = tmp_path / "a.cbz"
    p.write_bytes(RAR_MAGIC)
    assert archive.sniff_archive_format(p) == "rar"
    assert archive.mislabelled_cbz_format(p) == "rar"
    (tmp_path / "b.cbz").write_bytes(b"7z\xbc\xaf\x27\x1c" + b"0" * 10)
    assert archive.mislabelled_cbz_format(tmp_path / "b.cbz") == "7z"
    make_cbz(str(tmp_path / "real.cbz"))
    assert archive.mislabelled_cbz_format(tmp_path / "real.cbz") is None
    (tmp_path / "c.cbr").write_bytes(RAR_MAGIC)
    assert archive.mislabelled_cbz_format(tmp_path / "c.cbr") is None  # only .cbz is "mislabelled"


def test_walk_keeps_underscore_skips_dot(tmp_path):
    for d in ("__Marvel", "___Misc", ".hidden", "plain"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "x.cbr").write_bytes(RAR_MAGIC)
    (tmp_path / "__Marvel" / ".dot.cbr").write_bytes(RAR_MAGIC)
    found = {os.path.relpath(p, tmp_path) for p in convert.walk_library(str(tmp_path))}
    assert found == {"__Marvel/x.cbr", "___Misc/x.cbr", "plain/x.cbr"}


def test_fix_names_dry_run_then_apply(tmp_path):
    bad = tmp_path / "__Pub" / "Series" / "one.cbz"
    bad.parent.mkdir(parents=True)
    bad.write_bytes(RAR_MAGIC)
    make_cbz(str(tmp_path / "ok.cbz"))
    assert convert.fix_mislabelled(str(tmp_path)) == [(str(bad), str(bad.with_suffix(".cbr")))]
    assert bad.exists()  # dry run changed nothing
    convert.fix_mislabelled(str(tmp_path), apply=True)
    assert not bad.exists() and bad.with_suffix(".cbr").exists()
    assert (tmp_path / "ok.cbz").exists()


def test_fix_names_does_not_clobber(tmp_path):
    (tmp_path / "a.cbz").write_bytes(RAR_MAGIC)
    (tmp_path / "a.cbr").write_bytes(b"existing")
    convert.fix_mislabelled(str(tmp_path), apply=True)
    assert (tmp_path / "a.cbr").read_bytes() == b"existing"
    assert (tmp_path / "a (1).cbr").exists()


def _fake_extract(pages, ok=True):
    def fake(src, dest, salvage=False):
        if not ok:
            return False, "boom"
        os.makedirs(os.path.join(dest, "wrap"), exist_ok=True)
        for i in range(pages):
            with open(os.path.join(dest, "wrap", f"{i:03d}.jpg"), "wb") as f:
                f.write(b"p%d" % i)
        return True, ""
    return fake


def test_convert_success_deletes_original_after_verify(tmp_path, monkeypatch):
    monkeypatch.setattr(archive, "extract", _fake_extract(4))
    src = tmp_path / "Issue 1.cbr"
    src.write_bytes(RAR_MAGIC)
    res = convert.convert_file(str(src))
    assert res.status == "converted"
    assert not src.exists()
    with zipfile.ZipFile(res.cbz) as zf:
        assert sorted(zf.namelist()) == [f"{i:03d}.jpg" for i in range(4)]  # wrapper flattened


def test_convert_failure_keeps_original(tmp_path, monkeypatch):
    monkeypatch.setattr(archive, "extract", _fake_extract(0, ok=False))
    src = tmp_path / "bad.cbr"
    src.write_bytes(RAR_MAGIC)
    res = convert.convert_file(str(src))
    assert res.status == "failed" and src.exists()
    assert not (tmp_path / "bad.cbz").exists()


def test_convert_skips_when_cbz_exists(tmp_path, monkeypatch):
    monkeypatch.setattr(archive, "extract", _fake_extract(2))
    (tmp_path / "x.cbr").write_bytes(RAR_MAGIC)
    make_cbz(str(tmp_path / "x.cbz"))
    res = convert.convert_file(str(tmp_path / "x.cbr"))
    assert res.status == "skipped" and (tmp_path / "x.cbr").exists()


def test_convert_tree_dry_run(tmp_path):
    (tmp_path / "__A").mkdir()
    (tmp_path / "__A" / "1.cbr").write_bytes(RAR_MAGIC)
    results = convert.convert_tree(str(tmp_path))
    assert [r.status for r in results] == ["would-convert"]
    assert (tmp_path / "__A" / "1.cbr").exists()


def test_comicinfo_roundtrip_preserves_pages(tmp_path):
    cbz = str(tmp_path / "t.cbz")
    make_cbz(cbz, pages=5)
    assert not comicinfo.has_comicinfo(cbz)
    comicinfo.write_comicinfo(cbz, {"Series": "Binary", "Number": "007", "Year": "2025", "Writer": ["A", "B"]})
    info = comicinfo.read_comicinfo(cbz)
    assert info["Series"] == "Binary" and info["Number"] == "7" and info["Year"] == "2025"
    assert info["Writer"] == "A, B" and info["PageCount"] == "5"
    with zipfile.ZipFile(cbz) as zf:
        assert sum(n.endswith(".jpg") for n in zf.namelist()) == 5
        assert zf.namelist().count("ComicInfo.xml") == 1


def test_comicinfo_merge_and_fill_blank(tmp_path):
    cbz = str(tmp_path / "t.cbz")
    make_cbz(cbz)
    comicinfo.write_comicinfo(cbz, {"Series": "Keep", "Title": "T"})
    comicinfo.write_comicinfo(cbz, {"Series": "Ignored", "Publisher": "Image"}, overwrite=False)
    info = comicinfo.read_comicinfo(cbz)
    assert info["Series"] == "Keep" and info["Publisher"] == "Image" and info["Title"] == "T"
    comicinfo.write_comicinfo(cbz, {"Series": "New"})
    assert comicinfo.read_comicinfo(cbz)["Series"] == "New"


def test_comicinfo_replaces_nested_existing(tmp_path):
    cbz = str(tmp_path / "t.cbz")
    make_cbz(cbz, extra={"sub/ComicInfo.xml": b"<ComicInfo><Series>Old</Series></ComicInfo>"})
    comicinfo.write_comicinfo(cbz, {"Title": "x"})
    with zipfile.ZipFile(cbz) as zf:
        assert [n for n in zf.namelist() if n.lower().endswith("comicinfo.xml")] == ["ComicInfo.xml"]
    assert comicinfo.read_comicinfo(cbz)["Series"] == "Old"


def test_unknown_and_bad_values_dropped():
    xml = comicinfo.build_xml({"Volume": "v2", "Year": "abc", "Bogus": "x", "Title": " "})
    assert b"<Volume>2</Volume>" in xml
    assert b"Year" not in xml and b"Bogus" not in xml and b"Title" not in xml


def test_verify_cbz_rejects_short(tmp_path):
    cbz = str(tmp_path / "t.cbz")
    make_cbz(cbz, pages=2)
    assert convert.verify_cbz(cbz, 2)[0]
    assert not convert.verify_cbz(cbz, 3)[0]
    assert not convert.verify_cbz(str(tmp_path / "missing.cbz"), 1)[0]


def test_open_zip_failure_leaves_dest(tmp_path):
    dest = tmp_path / "d.cbz"
    dest.write_bytes(b"orig")
    with pytest.raises(RuntimeError):
        with archive.open_zip_for_write(str(dest)) as zf:
            zf.writestr("a", b"b")
            raise RuntimeError("x")
    assert dest.read_bytes() == b"orig"


def test_rar_fixture_is_valid_rar4(tmp_path):
    rarfile = pytest.importorskip("rarfile")
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "make_rar", os.path.join(os.path.dirname(__file__), "..", "scripts", "make_rar.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    p = tmp_path / "f.rar"
    p.write_bytes(mod.build([("w/001.jpg", b"abc" * 10), ("w/002.jpg", b"xyz" * 10)]))
    assert archive.sniff_archive_format(p) == "rar"
    r = rarfile.RarFile(str(p))
    assert r.namelist() == ["w/001.jpg", "w/002.jpg"]
    assert r.read("w/002.jpg") == b"xyz" * 10  # rarfile verifies the CRC on read


def test_extract_makes_pages_owner_accessible(tmp_path, monkeypatch):
    d = tmp_path / "x"
    (d / "w").mkdir(parents=True)
    f = d / "w" / "001.jpg"
    f.write_bytes(b"x")
    os.chmod(f, 0o040)
    os.chmod(d / "w", 0o500)
    archive.make_owner_accessible(str(d))
    assert os.stat(f).st_mode & 0o600 == 0o600
    assert os.stat(d / "w").st_mode & 0o700 == 0o700


def test_place_file_replaces_atomically_without_touching_foreign_metadata(tmp_path, monkeypatch):
    import os
    from comicforge import archive
    dest = tmp_path / "lib" / "a.cbz"
    dest.parent.mkdir()
    dest.write_bytes(b"old")
    src = tmp_path / "new.cbz"
    src.write_bytes(b"new contents")
    # simulate a file owned by someone else: any attempt to chmod/utime the destination fails
    real_chmod, real_utime = os.chmod, os.utime
    def guard(path, *a, **k):
        if os.path.abspath(str(path)) == str(dest):
            raise PermissionError(1, "Operation not permitted")
        return (real_chmod if guard.which == "chmod" else real_utime)(path, *a, **k)
    guard.which = "chmod"
    monkeypatch.setattr(os, "chmod", guard)
    monkeypatch.setattr(os, "utime", lambda p, *a, **k: guard(p, *a, **k))
    archive.place_file(str(src), str(dest))
    assert dest.read_bytes() == b"new contents" and not src.exists()
    assert not [f for f in os.listdir(dest.parent) if f.endswith(".part")]


def test_place_file_failure_leaves_dest_untouched(tmp_path, monkeypatch):
    import os
    import pytest
    from comicforge import archive
    dest = tmp_path / "a.cbz"
    dest.write_bytes(b"old")
    src = tmp_path / "s.cbz"
    src.write_bytes(b"new")
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("boom")))
    with pytest.raises(OSError):
        archive.place_file(str(src), str(dest))
    assert dest.read_bytes() == b"old"
    assert not [f for f in os.listdir(tmp_path) if f.endswith(".part")]


def test_new_files_get_group_permissions_and_existing_keep_theirs(tmp_path):
    import os
    import stat
    from comicforge import archive
    old = os.umask(0o002)
    try:
        src = tmp_path / "s.cbz"
        src.write_bytes(b"x")
        new = tmp_path / "new.cbz"
        archive.place_file(str(src), str(new))
        assert stat.S_IMODE(os.stat(new).st_mode) == 0o664
        keep = tmp_path / "keep.cbz"
        keep.write_bytes(b"old")
        os.chmod(keep, 0o640)
        src.write_bytes(b"y")
        archive.place_file(str(src), str(keep))
        assert stat.S_IMODE(os.stat(keep).st_mode) == 0o640
    finally:
        os.umask(old)


def test_cli_applies_umask(monkeypatch):
    import os
    from comicforge import cli
    old = os.umask(0o077)
    try:
        monkeypatch.setenv("UMASK", "002")
        cli.apply_umask()
        assert os.umask(0o002) == 0o002
    finally:
        os.umask(old)


def test_cli_tag_clear(tmp_path, capsys):
    import zipfile
    from comicforge import cli, comicinfo
    f = str(tmp_path / "a.cbz")
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("1.jpg", b"x")
    assert cli.main(["tag", f, "--set", "Series=A", "--set", "Writer=W", "--run"]) == 0
    assert cli.main(["tag", f, "--clear", "Writer", "--run"]) == 0
    assert "Writer" not in comicinfo.read_comicinfo(f) and comicinfo.read_comicinfo(f)["Series"] == "A"
    assert cli.main(["tag", f, "--set", "Bogus=1"]) == 1


def test_flatten_wrapper_with_same_named_child(tmp_path):
    from comicforge import archive
    root = tmp_path / "x"
    inner = root / "Devil's week" / "Devil's week"
    inner.mkdir(parents=True)
    (inner / "01.jpg").write_bytes(b"\xff\xd8x\xff\xd9")
    (root / "Devil's week" / "cover.jpg").write_bytes(b"\xff\xd8x\xff\xd9")
    archive.flatten_single_wrapper(str(root))
    assert sorted(p.name for p in root.iterdir()) == ["Devil's week", "cover.jpg"]
    assert (root / "Devil's week" / "01.jpg").exists()


def _fake_tools(monkeypatch, behaviour):
    """behaviour: tool -> (rc, pages written)."""
    import subprocess
    from comicforge import archive

    def run(cmd, timeout):
        tool = cmd[0]
        rc, pages = behaviour[tool]
        dest = cmd[3][2:] if tool == "7z" else (cmd[-1].rstrip("/") if tool == "unrar" else cmd[3])
        for i in range(pages):
            with open(f"{dest}/{i:02}.jpg", "wb") as f:
                f.write(b"\xff\xd8data\xff\xd9")
        return subprocess.CompletedProcess(cmd, rc, b"", f"{tool}: CRC failed in 00.jpg".encode())
    monkeypatch.setattr(archive, "_run", run)
    monkeypatch.setattr(archive, "expected_page_count", lambda src: 3)


def test_failed_extraction_reports_every_tool(tmp_path, monkeypatch):
    from comicforge import archive
    _fake_tools(monkeypatch, {"unrar": (3, 1), "7z": (2, 0), "unar": (1, 2)})
    ok, why = archive.extract(str(tmp_path / "a.cbr"), str(tmp_path / "w"), salvage=True)
    assert ok is False and "unrar rc=3, 1/3 pages: unrar: CRC failed" in why and "unar rc=1, 2/3" in why


def test_salvage_keeps_complete_extraction_and_original(tmp_path, monkeypatch):
    from comicforge import convert, comicinfo
    _fake_tools(monkeypatch, {"unrar": (3, 3), "7z": (2, 0), "unar": (1, 3)})
    src = tmp_path / "Old 001.cbr"
    src.write_bytes(b"Rar!\x1a\x07\x00")
    r = convert.convert_file(str(src), scratch_dir=str(tmp_path))
    assert r.status == "salvaged" and "kept unrar's extraction" in r.detail and "pages look intact" in r.detail
    assert not src.exists() and (tmp_path / "Old 001.cbr.orig").exists()
    assert comicinfo.read_comicinfo(str(tmp_path / "Old 001.cbz")) == {}
    assert str(tmp_path / "Old 001.cbr.orig") not in convert.find_convertible(str(tmp_path))


def test_no_salvage_when_pages_missing(tmp_path, monkeypatch):
    from comicforge import convert
    _fake_tools(monkeypatch, {"unrar": (3, 2), "7z": (2, 2), "unar": (1, 2)})
    src = tmp_path / "Old 002.cbr"
    src.write_bytes(b"Rar!\x1a\x07\x00")
    r = convert.convert_file(str(src), scratch_dir=str(tmp_path))
    assert r.status == "failed" and src.exists() and not (tmp_path / "Old 002.cbz").exists()


def test_suspect_pages_finds_truncated_jpeg(tmp_path):
    from comicforge import archive
    (tmp_path / "ok.jpg").write_bytes(b"\xff\xd8abc\xff\xd9")
    (tmp_path / "cut.jpg").write_bytes(b"\xff\xd8abc")
    assert archive.suspect_pages(str(tmp_path)) == ["cut.jpg"]
