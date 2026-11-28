"""Work out series, issue number and year from a comic's filename and folders.

Handles the usual naming styles: "Series 012 (2019) (Digital) (group).cbz",
"Series #12 (of 12)", "Series v2 012", "Series - 012 - Title", "Series Annual 1",
decimal and lettered numbers ("12.1", "12AU"). Folders fill gaps: a file named
"001.cbz" takes its series from the nearest series folder, and a folder like
"2025 Binary" or "Binary (2025)" contributes the year.

Folders whose names start with an underscore are containers (publisher, misc) in
this library layout, never series, and are never skipped.
"""
import json
import os
import re
from dataclasses import dataclass, field
from datetime import date

COMIC_EXTS = (".cbz", ".cbr", ".cb7", ".zip", ".rar", ".7z")
YEAR_MAX = date.today().year + 1
GENERIC = {"issue", "issues", "chapter", "vol", "volume", "book", "part", "comic", "comics", "scans"}
ORDINAL = re.compile(r"^\d+(st|nd|rd|th)$", re.I)

_BRACKET = re.compile(r"\(([^()]*)\)|\[([^\[\]]*)\]")
_VOLUME = re.compile(r"(?<![A-Za-z])(?:vol(?:ume)?\.?|v)\s*(\d{1,2})(?![A-Za-z0-9])", re.I)
_OF = re.compile(r"(\d{1,4})\s+of\s+(\d{1,4})\s*$", re.I)
_NUM = re.compile(r"^#?(\d{1,4}(?:\.\d{1,2})?)([A-Za-z]{0,3})$")
_FOLDER_YEAR_PREFIX = re.compile(r"^((?:19|20)\d{2})\s*[-_. ]\s*(.+)$")
_FOLDER_YEAR_SUFFIX = re.compile(r"^(.+?)\s*[\(\[]((?:19|20)\d{2})[\)\]]$")
_LEADING_WORD = {"no", "no.", "nr", "issue", "iss", "iss.", "#"}
FORMAT_WORDS = {"tpb", "gn", "hc", "ogn", "sc"}      # edition labels, not part of the ComicVine name
_BARE_YEAR = re.compile(r"^(?:19|20)\d{2}$")
_CV_ID = re.compile(r"4050-(\d+)")
# Folders that split ONE series (by year or volume), so a cvinfo above them still applies:
# "2015", "2025 Series", "2016-2018", "(2016)", "Vol 2", "v3".
_SPLIT_FOLDER = re.compile(
    r"^(?:(?:19|20)\d{2}(?:\s*(?:series|[-\u2013]\s*(?:(?:19|20)\d{2}|present)))?"
    r"|\((?:19|20)\d{2}\)|(?:vol(?:ume)?\.?|v)\s*\d{1,3})$", re.I)


def is_split_folder(name):
    return bool(_SPLIT_FOLDER.match(name.strip()))


@dataclass
class Parsed:
    series: str = ""
    number: str = None
    year: int = None
    volume: int = None
    title: str = ""
    count: int = None
    alts: list = field(default_factory=list)   # fallback series names ("A - B" -> "A")
    folder_year: int = None     # year from a folder name; usually the volume's start year
    series_from: str = ""       # file | folder
    year_from: str = ""         # file | folder
    confidence: str = "none"    # high | medium | low | none
    notes: list = field(default_factory=list)


def _is_year(tok):
    return tok.isdigit() and len(tok) == 4 and 1930 <= int(tok) <= YEAR_MAX


def _year_from_bracket(text):
    text = text.strip()
    if re.fullmatch(r"(?:19|20)\d{2}", text):
        return int(text)
    m = re.match(r"((?:19|20)\d{2})[-.]\d{2}", text)
    return int(m.group(1)) if m else None


def strip_ext(name):
    base, ext = os.path.splitext(name)
    return base if ext.lower() in COMIC_EXTS else name


def _clean(s):
    return " ".join(s.replace("_", " ").split()).strip(" -.,:;")


def parse_name(name):
    """Parse a bare filename. Returns Parsed with no folder information used."""
    p = Parsed()
    base = strip_ext(os.path.basename(name))

    def grab(m):
        text = m.group(1) if m.group(1) is not None else m.group(2)
        y = _year_from_bracket(text)
        if y and p.year is None:
            p.year, p.year_from = y, "file"
        else:
            of = re.fullmatch(r"\s*of\s+(\d{1,4})\s*", text, re.I)
            if of:
                p.count = int(of.group(1))
        return " "

    base = _BRACKET.sub(grab, base)
    base = base.replace("_", " ")

    m = _VOLUME.search(base)
    if m:
        p.volume = int(m.group(1))
        base = base[:m.start()] + " " + base[m.end():]

    base = " ".join(base.split())
    m = _OF.search(base)
    if m:
        p.count = p.count or int(m.group(2))
        base = base[:m.start()] + m.group(1)

    # "Series - 012 - Title": a dash-delimited segment that is only a number
    parts = [x.strip() for x in re.split(r"\s+[-–—]\s+", base)]
    if len(parts) > 1:
        for i, seg in enumerate(parts):
            mm = _NUM.match(seg)
            if i > 0 and mm and not _is_year(mm.group(1)) and not ORDINAL.match(seg):
                p.number = _norm_num(mm.group(1), mm.group(2))
                p.series = _clean(" - ".join(parts[:i]))
                p.title = _clean(" - ".join(parts[i + 1:]))
                _finish_series(p)
                return p

    tokens = base.split()
    idx = None
    for i in range(len(tokens) - 1, -1, -1):          # explicit "#12" wins
        if tokens[i].startswith("#") and _NUM.match(tokens[i]):
            idx = i
            break
    if idx is None:
        for i in range(len(tokens) - 1, -1, -1):
            tok = tokens[i]
            mm = _NUM.match(tok)
            if not mm or ORDINAL.match(tok):
                continue
            digits = mm.group(1)
            if len(digits.split(".")[0]) == 4 and (_is_year(digits) or int(digits.split(".")[0]) > 1929):
                continue                                # 1930+ four-digit tokens are years, not issues
            idx = i
            break
    if idx == 0 and len(tokens) > 1:
        idx = None              # "24 Panels": a leading number belongs to the name
    if idx is not None:
        mm = _NUM.match(tokens[idx])
        p.number = _norm_num(mm.group(1), mm.group(2))
        head = tokens[:idx]
        if head and head[-1].lower() in _LEADING_WORD:
            head = head[:-1]
        p.series = _clean(" ".join(head))
        p.title = _clean(" ".join(tokens[idx + 1:]))
    else:
        # no number: a trailing bare year is a year, not part of the name
        if tokens and _is_year(tokens[-1]) and p.year is None:
            p.year, p.year_from = int(tokens[-1]), "file"
            tokens = tokens[:-1]
        p.series = _clean(" ".join(tokens))
    _finish_series(p)
    return p


def _norm_num(digits, suffix):
    head, _, frac = digits.partition(".")
    head = str(int(head)) if head.isdigit() else head
    return head + ("." + frac if frac else "") + suffix.upper()


def _finish_series(p):
    toks = p.series.split()
    while len(toks) > 1 and toks[-1].lower().strip(".") in FORMAT_WORDS:
        toks.pop()
        p.notes.append("dropped edition word")
    p.series = " ".join(toks)
    for sep in (" - ", ": "):
        head = p.series.split(sep)[0].strip()
        if sep in p.series and head and head not in p.alts:
            p.alts.append(head)
    if p.series.lower() in GENERIC:
        p.notes.append(f"generic series word {p.series!r}")
        p.series = ""
    if p.series:
        p.series_from = "file"


def folder_hint(path):
    """(series, year) from the folders above path, nearest first.

    A bare-year folder ("Monstress/2015/") gives the year and the series comes from
    the folder above it. "2025 Binary" and "Binary (2025)" give both. Folders starting
    with an underscore are containers (publisher, creator, misc): the search stops there.
    """
    series, year = "", None
    d = os.path.dirname(path)
    while d and d != os.path.dirname(d):
        name = os.path.basename(d)
        if not name or name.startswith("_"):
            break
        if _BARE_YEAR.match(name):
            year = year or int(name)
        else:
            m = _FOLDER_YEAR_PREFIX.match(name)
            if m:
                return _clean(m.group(2)), year or int(m.group(1))
            m = _FOLDER_YEAR_SUFFIX.match(name)
            if m:
                return _clean(m.group(1)), year or int(m.group(2))
            return _clean(name), year
        d = os.path.dirname(d)
    return series, year


def _read_hint(folder):
    """ComicVine volume id (and Metron series id) written into one folder by Mylar/CLU."""
    cv = metron = None
    conflict = pinned = False
    files = []
    try:
        with open(os.path.join(folder, "cvinfo"), encoding="utf-8", errors="replace") as f:
            text = f.read()
        pinned = PIN_MARK in text
        m = _CV_ID.search(text)
        cv = int(m.group(1)) if m else None
        m = re.search(r"^\s*series_id\s*:\s*(\d+)", text, re.M)
        metron = int(m.group(1)) if m else None
        if cv or metron:
            files.append("cvinfo")
    except OSError:
        pass
    try:
        with open(os.path.join(folder, "series.json"), encoding="utf-8") as f:
            md = (json.load(f) or {}).get("metadata") or {}
        jid = str(md.get("comicid") or "").strip()
        jid = int(jid) if jid.isdigit() else None
        if cv and jid and cv != jid:
            conflict = True
        cv = cv or jid
        mid = str(md.get("metron_id") or "").strip()
        metron = metron or (int(mid) if mid.isdigit() else None)
        if jid or mid.isdigit():
            files.append("series.json")
    except (OSError, ValueError, AttributeError):
        pass
    return {"cv": cv, "metron": metron, "conflict": conflict, "pinned": pinned, "files": files}


PIN_MARK = "# pinned with comicforge"


class PinError(Exception):
    pass


def pin_folder(folder, source, ident):
    """Write (or update) a folder's cvinfo so everything below it uses one series.

    source 'comicvine' writes the volume URL; 'metron' writes 'series_id: N'. The other
    source's line, if any, is kept. Refuses '_' container folders and a folder already
    pinned to a different series (by cvinfo or series.json). Returns the cvinfo path.
    """
    name = os.path.basename(os.path.normpath(folder))
    if name.startswith("_"):
        raise PinError(f"{name} is a container folder (it starts with _); its files are different series. "
                       "Move the file into its own series folder first, or fix it on its own.")
    try:
        subs = sorted(e.name for e in os.scandir(folder)
                      if e.is_dir(follow_symlinks=False) and not e.name.startswith(".")
                      and not is_split_folder(e.name))
    except OSError:
        subs = []
    if subs:
        shown = ", ".join(subs[:3]) + (f" and {len(subs) - 3} more" if len(subs) > 3 else "")
        raise PinError(f"{name} holds other series folders ({shown}), so one series can't cover it. "
                       "Pin each series folder instead.")
    cur = _read_hint(folder)
    have = cur["cv"] if source == "comicvine" else cur["metron"]
    if cur["conflict"]:
        raise PinError("this folder's cvinfo and series.json already disagree; fix them by hand first")
    if have and have != int(ident):
        raise PinError(f"this folder is already pinned to {'ComicVine volume 4050-' if source == 'comicvine' else 'Metron series '}"
                       f"{have}. Edit or delete its cvinfo/series.json if that is wrong.")
    path = os.path.join(folder, "cvinfo")
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        lines = []
    if source == "comicvine":
        lines = [ln for ln in lines if not _CV_ID.search(ln)]
        lines.insert(0, f"https://comicvine.gamespot.com/volume/4050-{int(ident)}/")
    elif source == "metron":
        lines = [ln for ln in lines if not re.match(r"^\s*series_id\s*:", ln)]
        lines.append(f"series_id: {int(ident)}")
    else:
        raise PinError(f"unknown source {source!r}")
    lines = [ln for ln in lines if ln.strip() != PIN_MARK] + [PIN_MARK]
    tmp = path + ".comicforge-tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, path)
    return path


def volume_hint(path, cache=None):
    """The cvinfo/series.json that applies to path, if any.

    A cvinfo covers its own folder's files and year/volume split folders below it
    ("Series/2015/", "Series/Vol 2/"). It does NOT reach through a named subfolder:
    a cvinfo in a character folder like "Batman/" says nothing about
    "Batman/Detective Comics/". Such a cvinfo is reported in 'ignored' instead.
    The search also stops at the first underscore container folder.
    """
    none = {"cv": None, "metron": None, "conflict": False, "pinned": False, "folder": "", "ignored": ""}
    d = os.path.dirname(path)
    crossed = ""            # first named (non-split) folder passed on the way up
    while d and d != os.path.dirname(d):
        name = os.path.basename(d)
        if not name or name.startswith("_"):
            break
        if cache is not None and d in cache:
            hint = cache[d]
        else:
            hint = _read_hint(d)
            if cache is not None:
                cache[d] = hint
        if hint["cv"] or hint["metron"] or hint["conflict"]:
            if crossed:
                what = " and ".join(hint.get("files") or ["cvinfo"])
                return dict(none, ignored=f"{what} in {name}/ ignored: it covers more than one series ({crossed}/ is below it)")
            return dict(hint, folder=d, ignored="")
        if not crossed and not is_split_folder(name):
            crossed = name
        d = os.path.dirname(d)
    return none


def parse_path(path):
    """Parse a comic path using its filename first and its folders to fill gaps."""
    p = parse_name(path)
    fseries, fyear = folder_hint(path)
    if not p.series and fseries:
        p.series, p.series_from = fseries, "folder"
    p.folder_year = fyear
    if p.year is None and fyear:
        p.year, p.year_from = fyear, "folder"
    if not p.series:
        p.confidence = "none"
    elif p.number is None:
        p.confidence = "low"
        p.notes.append("no issue number")
    elif p.series_from == "file":
        p.confidence = "high"
    else:
        p.confidence = "medium"
    return p


def metadata_state(path):
    """(state, tagged_by, info) for one comic file, reading only its ComicInfo.xml.

    state: tagged | untagged | needs-convert | unreadable. tagged_by: comicvine, metron,
    other or "". info: the existing ComicInfo fields (empty when there are none).
    """
    import zipfile
    from . import comicinfo
    if not path.lower().endswith(".cbz"):
        return "needs-convert", "", {}
    try:
        info = comicinfo.read_comicinfo(path)
    except (zipfile.BadZipFile, OSError, ValueError, KeyError) as e:
        return "unreadable", "", {"error": f"{type(e).__name__}: {e}"}
    except Exception as e:  # noqa: BLE001 - a malformed ComicInfo.xml is a finding, not a crash
        return "unreadable", "", {"error": f"bad ComicInfo.xml: {type(e).__name__}"}
    if not info:
        return "untagged", "", {}
    notes = str(info.get("Notes", "")).lower()
    by = "comicvine" if "urn:comicvine" in notes or "comicvine" in notes else \
         "metron" if "urn:metron" in notes or "metron" in notes else "other"
    return "tagged", by, info


def scan(root, cancelled=None):
    """Check every comic under root: is it tagged, and how does its name read?

    Rows: status = metadata state (tagged, untagged, needs-convert, unreadable),
    name = parse confidence (high, medium, low, none). Read-only.
    """
    from . import convert
    base = root if os.path.isdir(root) else os.path.dirname(root)
    files = [root] if os.path.isfile(root) else [
        f for f in convert.walk_library(root) if f.lower().endswith(COMIC_EXTS)]
    rows, hints = [], {}
    for path in files:
        if cancelled and cancelled():
            break
        p = parse_path(path)
        state, by, info = metadata_state(path)
        h = volume_hint(path, hints)
        if h["conflict"]:
            pin = "conflict"
        elif h["cv"] or h["metron"]:
            pin = "pinned" if h["pinned"] else " + ".join(h.get("files") or ["cvinfo"])
        else:
            pin = "ignored" if h["ignored"] else ""
        detail = info.get("error") if state == "unreadable" else (
            "missing Series or Number" if state == "tagged" and not (info.get("Series") and info.get("Number")) else "")
        if p.notes or h["ignored"]:
            detail = "; ".join(x for x in [detail, h["ignored"]] + p.notes if x)
        rows.append({"status": state, "path": os.path.relpath(path, base),
                     "series": p.series, "number": p.number if p.number is not None else "",
                     "year": p.year or "", "name": p.confidence, "tagged_by": by, "series_id": pin,
                     "tagged_series": info.get("Series", "") if state == "tagged" else "",
                     "detail": detail})
    return rows
