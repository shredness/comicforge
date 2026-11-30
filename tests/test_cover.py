import zipfile

from comicforge import cover

JPG = b"\xff\xd8\xff\xe0page"
PNG = b"\x89PNG\r\n\x1a\npage"


def cbz(path, members):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members:
            zf.writestr(name, data)
    return str(path)


def test_first_page_in_natural_order_skipping_junk(tmp_path):
    p = cbz(tmp_path / "a.cbz", [("__MACOSX/0.jpg", PNG), (".hidden.jpg", PNG), ("ComicInfo.xml", b"<x/>"),
                                  ("p10.jpg", PNG), ("P2.jpg", JPG)])
    assert cover.read_cover(p) == (JPG, "image/jpeg")


def test_type_comes_from_bytes_and_non_images_are_refused(tmp_path):
    assert cover.read_cover(cbz(tmp_path / "a.cbz", [("1.jpg", PNG)]))[1] == "image/png"
    assert cover.read_cover(cbz(tmp_path / "b.cbz", [("1.jpg", b"<svg onload=x>")])) is None
    assert cover.read_cover(cbz(tmp_path / "c.cbz", [("readme.txt", b"x")])) is None


def test_oversized_page_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(cover, "MAX_BYTES", 4)
    assert cover.read_cover(cbz(tmp_path / "a.cbz", [("1.jpg", JPG)])) is None
