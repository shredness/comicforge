"""Metron (metron.cloud) client: look up an issue and map it to ComicInfo fields.

Auth is a Bearer API token (METRON_API_TOKEN or METRON_API_TOKEN_FILE). Metron rate-limits
(at least 20 requests/minute, 5,000/day) and answers 429 with Retry-After; this client waits
that long, a bounded number of times, and then gives up with an error instead of hammering.
The token is never included in an error or log message.
"""
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

from . import config, cvdb

BASE = "https://metron.cloud/api"
MAX_RETRIES = 3
MAX_WAIT = 75           # seconds; a longer Retry-After is reported, not slept through


class MetronError(Exception):
    pass


class Client:
    def __init__(self, token=None, base=None, sleep=time.sleep, timeout=30):
        base = base or config.get("METRON_API_URL") or BASE
        self.token = token if token is not None else config.get("METRON_API_TOKEN")
        if not self.token:
            raise MetronError("METRON_API_TOKEN is not set (or METRON_API_TOKEN_FILE); "
                              "create a token on your metron.cloud account page")
        self.base, self.sleep, self.timeout = base.rstrip("/"), sleep, timeout

    def get(self, resource, params=None, ident=None):
        url = f"{self.base}/{resource}/" + (f"{int(ident)}/" if ident is not None else "")
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
        for attempt in range(MAX_RETRIES + 1):
            req = urllib.request.Request(url, headers={
                "Authorization": f"Bearer {self.token}", "Accept": "application/json",
                "User-Agent": config.USER_AGENT})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    wait = _retry_after(e)
                    if attempt >= MAX_RETRIES or wait > MAX_WAIT:
                        raise MetronError(f"Metron rate limit reached; retry after {wait}s "
                                          "(daily limit starts at 5,000 requests)") from None
                    self.sleep(wait)
                    continue
                if e.code in (401, 403):
                    raise MetronError("Metron rejected the API token (check METRON_API_TOKEN)") from None
                if e.code == 404:
                    return None
                raise MetronError(f"Metron returned HTTP {e.code} for {resource}") from None
            except (urllib.error.URLError, OSError, ValueError) as e:
                raise MetronError(f"cannot reach Metron: {getattr(e, 'reason', e)}") from None
        raise MetronError("Metron request failed")

    # ---- lookups -------------------------------------------------------
    def search_series(self, name, year=None):
        data = self.get("series", {"name": name, "year_began": year}) or {}
        return data.get("results", [])

    def issues(self, series_id, number=None):
        data = self.get("issue", {"series_id": series_id, "number": number}) or {}
        return data.get("results", [])

    def all_issues(self, series_id, pages=5):
        """Issues of a series for picking by hand (follows pagination, bounded)."""
        out, page = [], 1
        while page <= pages:
            data = self.get("issue", {"series_id": series_id, "page": page}) or {}
            out += data.get("results", [])
            if not data.get("next"):
                break
            page += 1
        return [{"id": i.get("id"), "number": i.get("number", ""), "title": i.get("issue", "") or "",
                 "date": (i.get("cover_date") or "")[:10]} for i in out]

    def issue(self, issue_id):
        return self.get("issue", ident=issue_id)

    def series(self, series_id):
        return self.get("series", ident=series_id)


def _retry_after(err):
    try:
        return max(1, int(float(err.headers.get("Retry-After", "60"))))
    except (TypeError, ValueError):
        return 60


def _series_name(s):
    """List results carry a display name like 'Batman (2016)'; detail results carry 'name'."""
    if s.get("name"):
        return s["name"]
    return re.sub(r"\s*\(\d{4}(?:\s*[-–]\s*(?:\d{4}|present))?\)\s*$", "", s.get("series") or "", flags=re.I)


def _candidate(s, exact):
    return {"id": s.get("id"), "name": _series_name(s),
            "start_year": s.get("year_began"), "count_of_issues": s.get("issue_count"),
            "publisher": (s.get("publisher") or {}).get("name", ""), "exact": exact}


def match(client, series, number, year=None, series_id=None):
    """Same contract as cvdb.match: matched / ambiguous / no-volume / no-issue."""
    if series_id is None:
        want = cvdb.tokens(series)
        found = client.search_series(series)
        exact = [s for s in found if cvdb.tokens(_series_name(s)) == want]
        pool = exact or []
        if year:
            narrowed = [s for s in pool if s.get("year_began") == year]
            pool = narrowed or pool
        if not pool:
            return {"status": "no-volume", "candidates": [_candidate(s, False) for s in found[:8]]}
        if len(pool) > 1:
            return {"status": "ambiguous", "candidates": [_candidate(s, True) for s in pool[:8]]}
        series_id = pool[0]["id"]
    rows = client.issues(series_id, None if number in (None, "") else _norm(number))
    if number in (None, "") and len(rows) != 1:
        return {"status": "no-issue", "candidates": [], "detail": "no number given and the series is not a one-shot"}
    if len(rows) != 1:
        return {"status": "no-issue", "candidates": [],
                "detail": f"{len(rows)} issues in Metron series {series_id} for number {number!r}"}
    full = client.issue(rows[0]["id"])
    if not full:
        return {"status": "no-issue", "candidates": []}
    ser = full.get("series") or {}
    return {"status": "matched", "issue": full, "fields": to_comicinfo(full),
            "volume": {"id": ser.get("id", series_id), "name": ser.get("name", ""),
                       "start_year": ser.get("year_began", "")}}


def _norm(number):
    n = str(number).strip().lstrip("0")
    return n or "0"


_ROLES = (
    (("cover",), "CoverArtist"), (("editor",), "Editor"), (("translat",), "Translator"),
    (("letter",), "Letterer"), (("color", "colour"), "Colorist"),
    (("ink", "finish"), "Inker"), (("writer", "script", "plot", "story"), "Writer"),
    (("pencil", "artist", "illustrat", "breakdown", "layout", "painter"), "Penciller"),
)


def _names(items):
    return [i["name"] for i in (items or []) if isinstance(i, dict) and i.get("name")]


def to_comicinfo(issue):
    series = issue.get("series") or {}
    date = issue.get("cover_date") or issue.get("store_date") or ""
    y = m = d = None
    try:
        dt = datetime.strptime(date[:10], "%Y-%m-%d")
        y, m, d = dt.year, dt.month, dt.day
    except ValueError:
        pass
    notes = f"Metadata from Metron. [Metron Issue ID {issue['id']}] urn:metron:issue:{issue['id']}"
    if issue.get("cv_id"):
        notes += f" [Issue ID 4000-{issue['cv_id']}] urn:comicvine:4000-{issue['cv_id']}"
    titles = [t for t in issue.get("name", []) or [] if t]
    fields = {
        "Series": series.get("name"), "Number": issue.get("number"),
        "Volume": series.get("year_began"),
        "Title": " / ".join(titles) or issue.get("title") or None,
        "Publisher": (issue.get("publisher") or {}).get("name"),
        "Imprint": (issue.get("imprint") or {}).get("name"),
        "Summary": cvdb.html_to_text(issue.get("desc")),
        "Year": y, "Month": m, "Day": d,
        "Genre": _names(series.get("genres")),
        "Characters": _names(issue.get("characters")), "Teams": _names(issue.get("teams")),
        "StoryArc": _names(issue.get("arcs")),
        "Web": issue.get("resource_url"), "LanguageISO": series.get("language") or "en",
        "Notes": notes,
    }
    for c in issue.get("credits") or []:
        name = c.get("creator")
        for role in c.get("role") or []:
            tok = str(role.get("name", "")).lower()
            for needles, field in _ROLES:
                if any(n in tok for n in needles):
                    names = fields.setdefault(field, [])
                    if name and name not in names:
                        names.append(name)
                    break
    return {k: v for k, v in fields.items() if v not in (None, "", [])}
