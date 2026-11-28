"""CBR/RAR/7z -> CBZ conversion and mislabelled-archive repair.

Rules carried over from CLU: extraction is all-or-nothing, the new CBZ is
verified (opens, page count matches) before the original is touched, and library
folders beginning with an underscore are never skipped. Only names starting with
"." are hidden.
"""
import os
import shutil
import tempfile
import time
import zipfile
from dataclasses import dataclass

from . import archive

CONVERTIBLE = (".cbr", ".rar")


def _is_dot_hidden(name):
    return name.startswith(".")


def unique_path(path):
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    i = 1
    while os.path.exists(f"{base} ({i}){ext}"):
        i += 1
    return f"{base} ({i}){ext}"


def walk_library(root):
    """Yield file paths under root, skipping dot-hidden names but never underscore ones."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not _is_dot_hidden(d))
        for f in sorted(filenames):
            if not _is_dot_hidden(f):
                yield os.path.join(dirpath, f)


@dataclass
class Result:
    path: str
    status: str            # converted | skipped | failed | would-convert
    detail: str = ""
    cbz: str = ""


def verify_cbz(cbz, expected_pages):
    try:
        with zipfile.ZipFile(cbz) as zf:
            if zf.testzip() is not None:
                return False, "zip failed CRC test"
            pages = sum(
                1 for n in zf.namelist()
                if os.path.splitext(n)[1].lower() in archive.PAGE_IMAGE_EXTS
            )
    except (zipfile.BadZipFile, OSError) as e:
        return False, f"cannot reopen output: {e}"
    if pages == 0:
        return False, "output has no page images"
    if expected_pages is not None and pages < expected_pages:
        return False, f"output has {pages} of {expected_pages} pages"
    return True, ""


def convert_file(src, scratch_dir=None, keep_original=False, salvage=True):
    """Convert one RAR/7z archive to a CBZ beside it. Original deleted only after verify.

    A salvaged conversion (every tool complained, but all pages came out) never deletes
    the original: it is renamed to NAME.cbr.orig, which readers ignore, so nothing is lost.
    """
    cbz = os.path.splitext(src)[0] + ".cbz"
    if os.path.exists(cbz) and os.path.abspath(cbz) != os.path.abspath(src):
        return Result(src, "skipped", "a .cbz with this name already exists", cbz)

    work = tempfile.mkdtemp(prefix="comicforge_x_", dir=scratch_dir)
    try:
        ok, ext_reason = archive.extract(src, work, salvage=salvage)
        if not ok:
            return Result(src, "failed", ext_reason)
        salvaged = ok == "salvaged"
        archive.flatten_single_wrapper(work)
        pages = archive.count_pages(work)
        if pages == 0:
            return Result(src, "failed", "archive contains no page images")

        with archive.open_zip_for_write(cbz, scratch_dir=scratch_dir) as zf:
            for dirpath, dirs, files in os.walk(work):
                dirs.sort()
                for name in sorted(files):
                    full = os.path.join(dirpath, name)
                    arc = os.path.relpath(full, work)
                    info = zipfile.ZipInfo(arc)
                    info.compress_type = zipfile.ZIP_DEFLATED
                    t = time.localtime(os.stat(full).st_mtime)
                    info.date_time = (1980, 1, 1, 0, 0, 0) if t.tm_year < 1980 else t[:6]
                    with open(full, "rb") as fh:
                        zf.writestr(info, fh.read())

        ok, reason = verify_cbz(cbz, pages)
        if not ok:
            os.remove(cbz)
            return Result(src, "failed", reason)
        if salvaged:
            bad = archive.suspect_pages(work)
            keep = unique_path(src + ".orig")
            os.replace(src, keep)
            note = f"{pages} pages; " + (f"{len(bad)} page(s) look truncated ({', '.join(bad[:3])}); " if bad else "pages look intact; ")
            return Result(src, "salvaged", note + f"original kept as {os.path.basename(keep)}. {ext_reason}", cbz)
        if not keep_original:
            os.remove(src)
        return Result(src, "converted", f"{pages} pages", cbz)
    except Exception as e:  # noqa: BLE001 - a bad file must not stop the run
        if os.path.exists(cbz) and os.path.exists(src):
            try:
                os.remove(cbz)
            except OSError:
                pass
        return Result(src, "failed", f"{type(e).__name__}: {e}")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def find_convertible(root):
    return [p for p in walk_library(root) if p.lower().endswith(CONVERTIBLE)]


def find_mislabelled(root):
    """(path, real_format) for every .cbz that is really RAR or 7z."""
    out = []
    for p in walk_library(root):
        fmt = archive.mislabelled_cbz_format(p)
        if fmt:
            out.append((p, fmt))
    return out


def fix_mislabelled(root, apply=False):
    """Rename mislabelled .cbz to .cbr (7z too; the extractors read content, not names).

    Dry run unless apply=True. Returns list of (old, new).
    """
    changes = []
    for path, _fmt in find_mislabelled(root):
        new = unique_path(os.path.splitext(path)[0] + ".cbr")
        changes.append((path, new))
        if apply:
            os.replace(path, new)
    return changes


def convert_tree(root, apply=False, scratch_dir=None, keep_original=False, log=print, cancelled=None):
    results = []
    files = find_convertible(root)
    total = len(files)
    for i, src in enumerate(files, 1):
        if cancelled and cancelled():
            log("cancelled")
            break
        if not apply:
            results.append(Result(src, "would-convert"))
            continue
        res = convert_file(src, scratch_dir=scratch_dir, keep_original=keep_original)
        results.append(res)
        log(f"[{i}/{total}] {res.status}: {src}" + (f" - {res.detail}" if res.detail else ""))
    return results
