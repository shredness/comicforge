"""Local ComicVine database: keep it current, look issues up, map to ComicInfo.

The database is a public SQLite export (cv_volume, cv_issue, cv_publisher). No
credentials are involved. Sync is probe-first: one body-less HEAD yields a change
token, and the multi-hundred-MB download runs only when that token moved. The new
file is verified and swapped in atomically, so a failed run never damages the
installed copy.

Adapted from CLU core/comicvine_db_update.py, models/comicvine_sqlite.py and
models/comicvine.py (GPL-3.0). See NOTICE.
"""
import fcntl
import html.parser
import json
import os
import re
import shutil
import sqlite3
import urllib.error
import urllib.request
import zipfile
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config

ZIP_EXPANSION_ESTIMATE = 5      # preflight: zip + 5x unpacked
FREE_SPACE_FACTOR = 1.15
CHUNK = 4 * 1024 * 1024
STOPWORDS = {"the", "a", "an", "of", "and"}


class SyncError(Exception):
    pass


# --------------------------------------------------------------------------
# Sync
# --------------------------------------------------------------------------

def _paths():
    sd = config.state_dir()
    return sd, config.cv_db_path(), os.path.join(sd, "comicvine.state.json")


def _read_state():
    _, _, sp = _paths()
    try:
        with open(sp, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write_state(**updates):
    sd, _, sp = _paths()
    state = _read_state()
    state.update(updates)
    tmp = sp + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, sp)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def change_token(headers):
    """ETag, else Last-Modified + Content-Length together; None if neither."""
    etag = (headers.get("ETag") or "").strip()
    if etag:
        return etag
    mod = (headers.get("Last-Modified") or "").strip()
    length = (headers.get("Content-Length") or "").strip()
    return f"{mod}|{length}" if mod and length else None


def _open(url, method="GET", timeout=60):
    req = urllib.request.Request(url, method=method, headers={"User-Agent": config.USER_AGENT})
    return urllib.request.urlopen(req, timeout=timeout)


def probe(url=None):
    """One HEAD. Returns (token, error). Never an empty token for an unreadable reply."""
    url = url or config.dump_url()
    try:
        with _open(url, "HEAD", 30) as resp:
            headers = resp.headers
    except (urllib.error.URLError, OSError, ValueError) as e:
        return None, f"could not reach the update server: {e}"
    if (headers.get("Content-Type") or "").lower().startswith("text/html"):
        return None, "the update server returned a web page instead of the database"
    token = change_token(headers)
    if not token:
        return None, "the update server did not say which version it has"
    return token, None


@contextmanager
def _lock(state_dir):
    os.makedirs(state_dir, exist_ok=True)
    fd = os.open(os.path.join(state_dir, ".sync.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SyncError("another sync is already running") from None
        yield
    finally:
        os.close(fd)


def _human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def _require_space(directory, needed, what):
    free = shutil.disk_usage(directory).free
    if free < needed:
        raise SyncError(f"not enough free space for {what}: need about {_human(needed)}, "
                        f"{_human(free)} free in {directory}")


def _download(url, dest, say):
    try:
        resp = _open(url, "GET", 300)
    except (urllib.error.URLError, OSError) as e:
        raise SyncError(f"download failed: {e}") from None
    with resp:
        if (resp.headers.get("Content-Type") or "").lower().startswith("text/html"):
            raise SyncError("the update server returned a web page instead of the database")
        token = change_token(resp.headers)
        try:
            total = int(resp.headers.get("Content-Length") or 0)
        except ValueError:
            total = 0
        if total:
            _require_space(os.path.dirname(dest), total * (1 + ZIP_EXPANSION_ESTIMATE),
                           "downloading and unpacking the update")
        done = 0
        with open(dest, "wb") as out:
            while True:
                block = resp.read(CHUNK)
                if not block:
                    break
                out.write(block)
                done += len(block)
        if total and done < total:
            raise SyncError(f"the download stopped early ({_human(done)} of {_human(total)})")
        say(f"downloaded {_human(done)}")
    return token


def _extract_db(zip_path, dest, say):
    try:
        with zipfile.ZipFile(zip_path) as zf:
            members = [i for i in zf.infolist()
                       if not i.is_dir() and i.filename.lower().endswith(".db")]
            if len(members) != 1:
                raise SyncError("the archive does not contain exactly one .db file "
                                f"(found {len(members)})")
            member = members[0]
            _require_space(os.path.dirname(dest), member.file_size * FREE_SPACE_FACTOR,
                           "unpacking the update")
            with zf.open(member) as src, open(dest, "wb") as out:
                while True:      # reading to EOF verifies the member's CRC-32
                    block = src.read(CHUNK)
                    if not block:
                        break
                    out.write(block)
    except (zipfile.BadZipFile, zlib.error, EOFError) as e:
        raise SyncError(f"the downloaded archive is damaged ({e}); nothing was changed") from None
    say("unpacked database")


def verify_database(path):
    """(ok, message): has the tables and columns the lookup needs."""
    conn = None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        missing = {"cv_volume", "cv_issue", "cv_publisher"} - tables
        if missing:
            return False, "missing table(s): " + ", ".join(sorted(missing))
        conn.execute("SELECT id, name, aliases, start_year, publisher_id, count_of_issues "
                     "FROM cv_volume LIMIT 1").fetchall()
        conn.execute("SELECT id, volume_id, name, issue_number, cover_date, store_date, "
                     "description, site_detail_url, character_credits, person_credits, "
                     "team_credits, location_credits, story_arc_credits "
                     "FROM cv_issue LIMIT 1").fetchall()
        return True, "ok"
    except sqlite3.Error as e:
        return False, str(e)
    finally:
        if conn is not None:
            conn.close()


def status():
    _, db, _ = _paths()
    state = _read_state()
    return {
        "installed": os.path.exists(db),
        "path": db,
        "size": os.path.getsize(db) if os.path.exists(db) else None,
        "token": state.get("token"),
        "last_check": state.get("last_check"),
        "last_update": state.get("last_update"),
    }


def sync(force=False, check_only=False, say=print, url=None):
    """Bring the local database up to date. Returns 'up-to-date', 'update-available' or 'updated'."""
    url = url or config.dump_url()
    sd, db, _ = _paths()
    with _lock(sd):
        remote, err = probe(url)
        if err:
            _write_state(last_check=_now(), last_error=err)
            raise SyncError(err)
        _write_state(last_check=_now(), last_error=None)
        current = os.path.exists(db) and _read_state().get("token") == remote
        if current and not force:
            say("comicvine database is up to date")
            return "up-to-date"
        if check_only:
            say("an update is available")
            return "update-available"

        tmp = os.path.join(sd, "tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp)
        try:
            zip_path = os.path.join(tmp, "dump.zip")
            new_db = os.path.join(tmp, "comicvine.db")
            token = _download(url, zip_path, say) or remote
            _extract_db(zip_path, new_db, say)
            ok, msg = verify_database(new_db)
            if not ok:
                raise SyncError(f"the downloaded database is not usable: {msg}")
            os.replace(new_db, db) if _same_device(new_db, db) else _move(new_db, db)
            for ext in ("-wal", "-shm", "-journal"):
                try:
                    os.remove(db + ext)
                except OSError:
                    pass
        except SyncError as e:
            _write_state(last_error=str(e))
            raise
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        _write_state(token=token, last_update=_now(), last_error=None)
        say("comicvine database updated")
        return "updated"


def _same_device(a, b):
    try:
        return os.stat(a).st_dev == os.stat(os.path.dirname(b) or ".").st_dev
    except OSError:
        return False


def _move(src, dst):
    # Different filesystem: copy beside the target, then rename, so the swap is atomic.
    part = dst + ".part"
    shutil.copyfile(src, part)
    os.replace(part, dst)


# --------------------------------------------------------------------------
# Lookup
# --------------------------------------------------------------------------

def connect():
    db = config.cv_db_path()
    if not os.path.exists(db):
        raise SyncError(f"no ComicVine database at {db}; run: comicforge sync-comicvine")
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def normalize(s):
    s = (s or "").lower().replace("&", " and ")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def tokens(s):
    return [t for t in normalize(s).split() if t not in STOPWORDS]


def norm_number(n):
    n = str(n).strip()
    return str(int(n)) if n.isdigit() else n


_VOL_SELECT = ("SELECT v.id, v.name, v.aliases, v.start_year, v.count_of_issues, "
               "p.name AS publisher FROM cv_volume v "
               "LEFT JOIN cv_publisher p ON p.id = v.publisher_id")


def search_volumes(conn, series, year=None):
    """Candidate volumes for a series name, best first.

    Each has exact (token-for-token name match), year_match (start_year == year).
    """
    toks = tokens(series)
    if not toks:
        return []
    rows = conn.execute(_VOL_SELECT + " WHERE v.name LIKE ? OR v.aliases LIKE ? "
                        "ORDER BY v.count_of_issues DESC LIMIT 200",
                        (f"%{series}%", f"%{series}%")).fetchall()
    if not any(tokens(r["name"]) == toks for r in rows):
        # The literal substring is exact about punctuation and stopwords ("The Binary!"
        # never finds "Binary"), so also require every content token, in any order.
        cond = " AND ".join(["v.name LIKE ?"] * len(toks))
        extra = conn.execute(_VOL_SELECT + f" WHERE {cond} ORDER BY v.count_of_issues DESC LIMIT 500",
                             [f"%{t}%" for t in toks]).fetchall()
        seen = {r["id"] for r in rows}
        rows = list(rows) + [r for r in extra if r["id"] not in seen]
    out = []
    for r in rows:
        d = dict(r)
        d["exact"] = tokens(d["name"]) == toks
        d["year_match"] = bool(year) and d["start_year"] == year
        out.append(d)
    out.sort(key=lambda d: (not d["exact"], not d["year_match"], -(d["count_of_issues"] or 0)))
    return out


_ISSUE_SELECT = ("SELECT i.id, i.volume_id, i.name, i.issue_number, i.cover_date, i.store_date, "
                 "i.description, i.site_detail_url, i.character_credits, i.person_credits, "
                 "i.team_credits, i.location_credits, i.story_arc_credits, "
                 "v.name AS volume_name, v.start_year AS volume_start_year, "
                 "p.name AS publisher FROM cv_issue i JOIN cv_volume v ON v.id = i.volume_id "
                 "LEFT JOIN cv_publisher p ON p.id = v.publisher_id")


def list_issues(conn, volume_id, limit=500):
    """Every issue of a volume, in number order, for picking by hand."""
    rows = conn.execute("SELECT id, issue_number, name, cover_date, store_date FROM cv_issue "
                        "WHERE volume_id = ? LIMIT ?", (int(volume_id), int(limit))).fetchall()

    def key(r):
        n = norm_number(r["issue_number"] or "")
        try:
            return (0, float(n), n)
        except ValueError:
            return (1, 0.0, n)
    return [{"id": r["id"], "number": r["issue_number"] or "", "title": r["name"] or "",
             "date": (r["cover_date"] or r["store_date"] or "")[:10]} for r in sorted(rows, key=key)]


def get_issue(conn, volume_id, number):
    n = norm_number(number)
    cands = {n, str(number).strip()}
    if n.isdigit():
        cands.add(n.zfill(2)); cands.add(n.zfill(3))
    marks = ",".join("?" * len(cands))
    return conn.execute(_ISSUE_SELECT + f" WHERE i.volume_id = ? AND i.issue_number IN ({marks}) LIMIT 1",
                        [int(volume_id), *cands]).fetchone()


def _issue_year(row):
    d = (row["cover_date"] or row["store_date"] or "")[:4]
    return int(d) if d.isdigit() else None


def _only_issue(conn, volume_id):
    """The volume's single issue row, or None when it has none or several."""
    rows = conn.execute(_ISSUE_SELECT + " WHERE i.volume_id = ? LIMIT 2", (int(volume_id),)).fetchall()
    return rows[0] if len(rows) == 1 else None


def _row_for(conn, volume_id, number):
    return _only_issue(conn, volume_id) if number in (None, "") else get_issue(conn, volume_id, number)


def _pick(conn, exact, number, year, start_year=None):
    """One volume out of the exact-name candidates, or None when it cannot be decided."""
    if len(exact) == 1:
        return exact[0]
    if start_year:                      # a folder year is normally the volume's start year
        by_folder = [c for c in exact if c["start_year"] == start_year]
        if len(by_folder) == 1:
            return by_folder[0]
    if year:
        by_start = [c for c in exact if c["year_match"]]
        if len(by_start) == 1:
            return by_start[0]
        by_issue = [c for c in exact
                    if (row := _row_for(conn, c["id"], number)) and _issue_year(row) == year]
        if len(by_issue) == 1:
            return by_issue[0]
    return None


def match(series, number, year=None, volume_id=None, conn=None, start_year=None):
    """Find one issue. Returns a dict with status and, when matched, ComicInfo fields.

    status: matched | ambiguous | no-volume | no-issue. A series name alone never
    gets guessed when several volumes fit: that is 'ambiguous' with the candidates
    listed, and the caller supplies volume_id.

    number=None means a one-shot: only volumes holding exactly one issue qualify.
    """
    own = conn is None
    conn = conn or connect()
    try:
        if volume_id:
            vol = conn.execute(_VOL_SELECT + " WHERE v.id = ?", (int(volume_id),)).fetchone()
            if not vol:
                return {"status": "no-volume", "candidates": []}
            chosen, cands = dict(vol), []
        else:
            cands = search_volumes(conn, series, year)
            exact = [c for c in cands if c["exact"]]
            if not exact:
                return {"status": "no-volume", "candidates": cands[:10]}
            if number in (None, ""):
                single = [c for c in exact if _only_issue(conn, c["id"])]
                if not single:
                    return {"status": "no-issue", "volume": exact[0], "candidates": exact[:10],
                            "detail": "no issue number and the series is not a one-shot"}
                exact = single
            chosen = _pick(conn, exact, number, year, start_year)
            if chosen is None:
                return {"status": "ambiguous", "candidates": exact[:10]}
        row = _row_for(conn, chosen["id"], number)
        if not row:
            return {"status": "no-issue", "volume": chosen, "candidates": cands[:10]}
        return {"status": "matched", "volume": chosen, "issue": dict(row),
                "fields": to_comicinfo(dict(row))}
    finally:
        if own:
            conn.close()


_ID_RE = re.compile(r"(?:^|[^0-9])(4000|4050)-(\d+)")


def parse_cv_id(text):
    """('issue'|'volume', id) from '4000-123', '4050-456', a ComicVine URL or a cvinfo line.

    A bare number is refused: it could be either kind, and guessing would tag the wrong book.
    """
    m = _ID_RE.search(str(text or ""))
    if not m:
        return None
    return ("issue" if m.group(1) == "4000" else "volume", int(m.group(2)))


def match_issue_id(issue_id, conn=None):
    """Exact lookup by ComicVine issue id (4000-N)."""
    own = conn is None
    conn = conn or connect()
    try:
        row = conn.execute(_ISSUE_SELECT + " WHERE i.id = ?", (int(issue_id),)).fetchone()
        if not row:
            return {"status": "no-issue", "candidates": [], "detail": f"issue 4000-{issue_id} is not in the local database"}
        vol = conn.execute(_VOL_SELECT + " WHERE v.id = ?", (row["volume_id"],)).fetchone()
        return {"status": "matched", "volume": dict(vol) if vol else {"id": row["volume_id"]},
                "issue": dict(row), "fields": to_comicinfo(dict(row))}
    finally:
        if own:
            conn.close()


# --------------------------------------------------------------------------
# ComicInfo mapping
# --------------------------------------------------------------------------

# First matcher a role token hits wins, so "cover" must precede the penciller group.
_ROLE_MATCHERS = (
    (("cover",), "CoverArtist"),
    (("editor",), "Editor"),
    (("translat",), "Translator"),
    (("letter",), "Letterer"),
    (("color", "colour"), "Colorist"),
    (("ink", "finish", "embellish"), "Inker"),
    (("writer", "script", "plot", "story"), "Writer"),
    (("pencil", "illustrat", "artist", "painter", "breakdown", "layout"), "Penciller"),
)


def _json_list(value):
    if not value:
        return []
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return []
    return parsed if isinstance(parsed, list) else []


def _names(value):
    return [e["name"] for e in _json_list(value) if isinstance(e, dict) and e.get("name")]


def credit_buckets(person_credits):
    out = {}
    for c in _json_list(person_credits):
        if not isinstance(c, dict) or not c.get("name"):
            continue
        for tok in str(c.get("role") or c.get("roles") or "").lower().split(","):
            tok = tok.strip()
            for needles, field in _ROLE_MATCHERS:
                if tok and any(n in tok for n in needles):
                    names = out.setdefault(field, [])
                    if c["name"] not in names:
                        names.append(c["name"])
                    break
    return out


class _Text(html.parser.HTMLParser):
    BLOCK = {"p", "br", "li", "div", "h1", "h2", "h3", "h4", "tr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def html_to_text(value):
    if not value:
        return ""
    p = _Text()
    p.feed(value)
    lines = (" ".join(line.split()) for line in "".join(p.parts).splitlines())
    return "\n".join(line for line in lines if line)


def to_comicinfo(issue):
    """ComicInfo fields for a cv_issue row dict. Notes carry the ComicVine ids."""
    date = issue.get("cover_date") or issue.get("store_date") or ""
    y = m = d = None
    try:
        dt = datetime.strptime(date[:10], "%Y-%m-%d")
        y, m, d = dt.year, dt.month, dt.day
    except ValueError:
        if date[:4].isdigit():
            y = int(date[:4])
    notes = (f"Metadata from ComicVine (Local DB). Volume ID: {issue['volume_id']} — "
             f"retrieved {datetime.now().strftime('%Y-%m-%d')}.")
    if date:
        notes += f" Cover/Store Date: {date}."
    notes += f" [Issue ID 4000-{issue['id']}] urn:comicvine:4000-{issue['id']}"

    fields = {
        "Series": issue.get("volume_name"),
        "Number": issue.get("issue_number"),
        # Series start year, like CLU, so files tagged by either tool agree.
        "Volume": issue.get("volume_start_year"),
        "Title": issue.get("name"),
        "Publisher": issue.get("publisher"),
        "Summary": html_to_text(issue.get("description")),
        "Year": y, "Month": m, "Day": d,
        "Characters": _names(issue.get("character_credits")),
        "Teams": _names(issue.get("team_credits")),
        "Locations": _names(issue.get("location_credits")),
        "StoryArc": _names(issue.get("story_arc_credits")),
        "Web": issue.get("site_detail_url"),
        "LanguageISO": "en",
        "Notes": notes,
    }
    for field, names in credit_buckets(issue.get("person_credits")).items():
        fields[field] = names
    return {k: v for k, v in fields.items() if v not in (None, "", [])}
