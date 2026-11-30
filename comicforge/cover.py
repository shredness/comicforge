"""The first page of a .cbz, for checking a match by eye. Reads one member, writes nothing."""
import os
import re
import zipfile

MAX_BYTES = 25 * 1024 * 1024
_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif"}


def _type_of(data):
    """Image type from the bytes themselves (names inside archives lie), or None."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"BM"):
        return "image/bmp"
    if data[4:12] in (b"ftypavif", b"ftypavis"):
        return "image/avif"
    return None


def _natural(name):
    """page2 before page10, ignoring case."""
    return [(0, int(p), "") if p.isdecimal() else (1, 0, p) for p in re.split(r"(\d+)", name.casefold()) if p]


def _is_page(info):
    parts = info.filename.split("/")
    return (not info.is_dir() and os.path.splitext(parts[-1])[1].lower() in _EXTS
            and not any(p.startswith(".") or p == "__MACOSX" for p in parts))


def read_cover(path):
    """(bytes, content type) of the first page in name order, or None when there is no usable one."""
    with zipfile.ZipFile(path) as zf:
        pages = sorted((i for i in zf.infolist() if _is_page(i)), key=lambda i: _natural(i.filename))
        if not pages or pages[0].file_size > MAX_BYTES:
            return None
        with zf.open(pages[0]) as f:
            data = f.read(MAX_BYTES + 1)
    kind = _type_of(data)
    return (data, kind) if kind and len(data) <= MAX_BYTES else None
