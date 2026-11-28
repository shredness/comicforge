"""Archive helpers: format sniffing, all-or-nothing RAR/7z extraction, safe zip writing.

Adapted from Comic Library Utilities (CLU), GPL-3.0, https://github.com/allaboutduncan/clu-comics
Private use. See NOTICE.
"""
import contextlib
import os
import shutil
import subprocess
import tempfile
import zipfile

PAGE_IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".avif",
}

_NON_ZIP_MAGIC = (
    (b"Rar!\x1a\x07", "rar"),
    (b"7z\xbc\xaf\x27\x1c", "7z"),
)

LIST_TIMEOUT = 120
EXTRACT_TIMEOUT_MIN = 300
EXTRACT_TIMEOUT_MAX = 3600
EXTRACT_BYTES_PER_SECOND = 5 * 1024 * 1024


def sniff_archive_format(path):
    """'rar' or '7z' when the file starts with that signature, else None. Bytes, not names."""
    try:
        with open(path, "rb") as f:
            head = f.read(6)
    except OSError:
        return None
    for magic, name in _NON_ZIP_MAGIC:
        if head.startswith(magic):
            return name
    return None


def mislabelled_cbz_format(path):
    """Real format of a RAR/7z named .cbz, else None."""
    if not str(path).lower().endswith(".cbz"):
        return None
    return sniff_archive_format(path)


def _run(cmd, timeout):
    return subprocess.run(
        cmd, capture_output=True, stdin=subprocess.DEVNULL,
        start_new_session=True, timeout=timeout,
    )


def _timeout_for(path):
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    return int(min(max(size / EXTRACT_BYTES_PER_SECOND, EXTRACT_TIMEOUT_MIN), EXTRACT_TIMEOUT_MAX))


def _parse_listing(tool, stdout):
    lines = (stdout or b"").decode("utf-8", errors="replace").splitlines()
    if tool == "lsar" and lines:
        lines = lines[1:]
    names = []
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if tool == "7z":
            if line.startswith("Path = "):
                names.append(line[len("Path = "):].strip())
            continue
        names.append(line)
    return names


def list_entries(path):
    """Member names without extracting, or None when every tool failed."""
    commands = [
        ("unrar", ["unrar", "lb", "-p-", "-y", "--", path]),
        ("7z", ["7z", "l", "-ba", "-slt", path]),
        ("lsar", ["lsar", path]),
    ]
    for tool, cmd in commands:
        try:
            res = _run(cmd, LIST_TIMEOUT)
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            continue
        if res.returncode != 0:
            continue
        names = _parse_listing(tool, res.stdout)
        if names:
            return names
    return None


def expected_page_count(path):
    names = list_entries(path)
    if names is None:
        return None
    return sum(1 for n in names if os.path.splitext(n)[1].lower() in PAGE_IMAGE_EXTS)


def count_pages(root):
    n = 0
    for _d, _s, files in os.walk(root):
        for name in files:
            if os.path.splitext(name)[1].lower() in PAGE_IMAGE_EXTS:
                n += 1
    return n


def _extract_cmd(tool, src, dest):
    if tool == "unrar":
        return ["unrar", "x", "-y", "-o+", "-p-", src, dest + "/"]
    if tool == "7z":
        return ["7z", "x", f"-o{dest}", "-y", src]
    return ["unar", "-f", "-o", dest, src]


def _reset(path):
    shutil.rmtree(path, ignore_errors=True)
    os.makedirs(path, exist_ok=True)


def _why(res):
    """Last meaningful line a tool printed, for the report."""
    text = (res.stderr or b"").decode("utf-8", "replace") + "\n" + (res.stdout or b"").decode("utf-8", "replace")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    keys = ("crc", "error", "corrupt", "unexpected", "cannot", "failed", "checksum", "damaged", "password")
    hits = [ln for ln in lines if any(k in ln.lower() for k in keys)]
    line = (hits or lines or [""])[-1]
    return line[:160]


def extract(src, dest, salvage=False):
    """Extract RAR/7z into an empty dir. All or nothing.

    Tries unrar, 7z, unar. An attempt counts only if the tool exited 0 and left at
    least as many page images as the archive lists. Returns (ok, reason): ok is True,
    False, or "salvaged".

    salvage=True: if every tool reported an error but one of them still produced every
    expected page, that extraction is kept and ok is "salvaged" (reason says what the
    tools complained about). The caller must keep the original in that case.
    """
    os.makedirs(dest, exist_ok=True)
    if os.listdir(dest):
        raise ValueError(f"extraction dir must be empty: {dest}")
    expected = expected_page_count(src)
    timeout = _timeout_for(src)
    notes, rescue = [], None
    for tool in ("unrar", "7z", "unar"):
        try:
            res = _run(_extract_cmd(tool, src, dest), timeout)
        except FileNotFoundError:
            continue
        except subprocess.TimeoutExpired:
            notes.append(f"{tool} timed out after {timeout}s")
            _reset(dest)
            continue
        pages = count_pages(dest)
        if not os.listdir(dest):
            notes.append(f"{tool} produced no files (rc={res.returncode}: {_why(res)})")
            _reset(dest)
            continue
        short = max(expected - pages, 0) if expected is not None else 0
        if res.returncode == 0 and not short:
            make_owner_accessible(dest)
            return True, ""
        notes.append(f"{tool} rc={res.returncode}, {pages}/{expected} pages: {_why(res)}")
        if not short and pages and rescue is None:
            rescue = tool
        _reset(dest)
    if not notes:
        return False, "no extraction tool succeeded (need unrar, 7z or unar installed)"
    if salvage and rescue:
        res = _run(_extract_cmd(rescue, src, dest), timeout)
        if count_pages(dest) and (expected is None or count_pages(dest) >= expected):
            make_owner_accessible(dest)
            return "salvaged", f"kept {rescue}'s extraction despite errors; " + " | ".join(notes)
        _reset(dest)
    return False, " | ".join(notes)


_END_MARKS = {".jpg": (b"\xff\xd9",), ".jpeg": (b"\xff\xd9",), ".png": (b"IEND\xaeB`\x82",)}


def suspect_pages(root):
    """Page images that look truncated (JPEG/PNG missing their end marker)."""
    bad = []
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            ext = os.path.splitext(name)[1].lower()
            full = os.path.join(dirpath, name)
            if ext not in PAGE_IMAGE_EXTS:
                continue
            try:
                size = os.path.getsize(full)
                with open(full, "rb") as f:
                    f.seek(max(size - 64, 0))
                    tail = f.read()
            except OSError:
                bad.append(name)
                continue
            if size == 0 or (ext in _END_MARKS and not any(m in tail for m in _END_MARKS[ext])):
                bad.append(name)
    return sorted(bad)


def make_owner_accessible(root):
    """Give the owner rwx on dirs and rw on files under root.

    RAR/7z can carry arbitrary stored Unix modes (e.g. 040), and the extractors
    honour them, which leaves pages the converter itself cannot read.
    """
    for dirpath, dirs, files in os.walk(root):
        for d in dirs:
            p = os.path.join(dirpath, d)
            os.chmod(p, os.stat(p).st_mode | 0o700)
        for f in files:
            p = os.path.join(dirpath, f)
            os.chmod(p, os.stat(p).st_mode | 0o600)


def flatten_single_wrapper(root):
    """If extraction produced one wrapper folder holding everything, hoist its contents.

    The wrapper is renamed out of the way first, so a child with the same name as the
    wrapper ("X/X/...") does not collide with it.
    """
    entries = os.listdir(root)
    if len(entries) != 1:
        return
    only = os.path.join(root, entries[0])
    if not os.path.isdir(only) or os.path.islink(only):
        return
    hold = tempfile.mkdtemp(prefix=".wrap-", dir=root)
    os.rmdir(hold)
    os.replace(only, hold)
    for name in os.listdir(hold):
        os.replace(os.path.join(hold, name), os.path.join(root, name))
    os.rmdir(hold)


@contextlib.contextmanager
def open_zip_for_write(dest, scratch_dir=None, compression=zipfile.ZIP_DEFLATED):
    """Build a zip on a local seekable volume, then move it onto dest.

    mergerfs/FUSE mounts can fail zipfile's backward seek ("Illegal seek"), so the
    archive is assembled in scratch_dir (default: system temp) and moved sequentially.
    On any error the temp file is removed and dest is untouched.
    """
    fd, tmp = tempfile.mkstemp(suffix=".cbz", prefix="comicforge_", dir=scratch_dir)
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp, "w", compression) as zf:
            yield zf
        place_file(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def place_file(src, dest):
    """Atomically put src at dest, which may be on another filesystem and owned by someone else.

    Copies into a hidden temp file beside dest (sequential writes only), fsyncs it, then
    renames it over dest. Never writes into dest in place, and never changes the owner,
    mode or times of a file it does not own: a rename needs write access to the folder only.
    If anything fails, dest is untouched and the temp file is removed.
    """
    folder = os.path.dirname(os.path.abspath(dest))
    try:
        mode = os.stat(dest).st_mode & 0o777
    except FileNotFoundError:
        mode = None
    fd, part = tempfile.mkstemp(prefix=".comicforge-", suffix=".part", dir=folder)
    try:
        with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
            shutil.copyfileobj(inp, out, 1024 * 1024)
            out.flush()
            os.fsync(out.fileno())
        if mode is None:                      # new file: normal permissions under the umask
            cur = os.umask(0)
            os.umask(cur)
            mode = 0o666 & ~cur
        try:
            os.chmod(part, mode)              # our own new file, so this is allowed
        except OSError:
            pass
        os.replace(part, dest)
    except BaseException:
        try:
            os.remove(part)
        except OSError:
            pass
        raise
    try:
        os.remove(src)
    except OSError:
        pass
