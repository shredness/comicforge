import zipfile

from comicforge import cover

from test_web import call, srv_ctx  # noqa: F401 - fixture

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


def test_endpoint(srv_ctx):  # noqa: F811
    lib = srv_ctx["lib"]
    cbz(lib / "_Image" / "Cover 001.cbz", [("1.jpg", JPG)])
    (lib / "_Image" / "Broken.cbz").write_bytes(b"not a zip")
    cbz(srv_ctx["tmp"] / "outside" / "x.cbz", [("1.jpg", JPG)])
    url = "/api/cover?path=_Image/"
    assert call(srv_ctx, "GET", url + "Cover%20001.cbz") == (200, JPG)
    assert call(srv_ctx, "GET", url + "Cover%20001.cbz", pw=None)[0] == 401
    assert call(srv_ctx, "GET", url + "Broken.cbz")[0] == 400
    assert call(srv_ctx, "GET", url + "Binary%20001%20(2025).cbz")[0] == 404
    assert call(srv_ctx, "GET", "/api/cover?path=../outside/x.cbz")[0] == 400
