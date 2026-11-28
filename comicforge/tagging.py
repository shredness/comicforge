"""Tag a library (or one file) from the local ComicVine database.

Shared by the CLI and the web UI. Nothing here prints: callers pass log() and
cancelled() callbacks.
"""
import os

from . import comicinfo, convert, cvdb, metron, parse

TAGGED = ("tagged", "would-tag")
QUIET = TAGGED + ("skipped-has-comicinfo",)


def plan_file(conn, path, hint_cache=None):
    """Decide what to do with one .cbz. Returns dict(status, parsed, res, detail).

    status is 'matched' or the reason it was not: unparsed, hint-conflict,
    volume-mismatch, ambiguous, no-volume, no-issue.
    """
    p = parse.parse_path(path)
    if p.confidence == "none":
        return {"status": "unparsed", "parsed": p, "res": None, "detail": "no series name found"}
    hint = parse.volume_hint(path, hint_cache)
    if hint["conflict"]:
        return {"status": "hint-conflict", "parsed": p, "res": None,
                "detail": "cvinfo and series.json name different volumes"}
    if hint["cv"]:
        number = p.number
        if number is None and p.volume:
            # a folder pinned to one volume: "Series - Volume 2" means issue 2 of it
            number = str(p.volume)
        res = cvdb.match(p.series, number, year=p.year, volume_id=hint["cv"], conn=conn)
        vol = res.get("volume") or {}
        if (res["status"] == "matched" and p.series_from == "file" and not hint.get("pinned")
                and not set(cvdb.tokens(p.series)) & set(cvdb.tokens(vol.get("name", "")))):
            return {"status": "volume-mismatch", "parsed": p, "res": res,
                    "detail": f"cvinfo says volume {hint['cv']} ({vol.get('name')}) "
                              f"but the filename says {p.series!r}"}
    else:
        res = None
        for name in [p.series] + p.alts:
            res = cvdb.match(name, p.number, year=p.year, conn=conn, start_year=p.folder_year)
            if res["status"] in ("matched", "ambiguous"):
                break
    if res["status"] == "matched":
        return {"status": "matched", "parsed": p, "res": res, "detail": ""}
    cands = "; ".join(f"{c['id']}:{c['name']} ({c['start_year']})"
                      for c in res.get("candidates", [])[:3])
    detail = "; ".join(x for x in (res.get("detail") or cands, hint.get("ignored")) if x)
    return {"status": res["status"], "parsed": p, "res": res, "detail": detail}


FALLBACK_FROM = ("ambiguous", "no-volume", "no-issue")


def metron_fallback(client, path, plan, hint_cache):
    """Try Metron for a row ComicVine could not settle, using the folder's Metron series id.

    Name-only searches are deliberately not attempted in bulk (Metron allows ~20 requests/min).
    Returns a new matched plan, or None. MetronError propagates so the caller can stop using Metron.
    """
    if plan["status"] not in FALLBACK_FROM:
        return None
    sid = parse.volume_hint(path, hint_cache).get("metron")
    if not sid:
        return None
    p = plan["parsed"]
    res = metron.match(client, p.series, p.number, series_id=sid)
    if res["status"] != "matched":
        return None
    return {"status": "matched", "parsed": p, "res": res, "detail": "via Metron", "source": "metron"}


def _row(rel, status, p=None, res=None, detail="", source="comicvine"):
    vol = (res or {}).get("volume") or {}
    return {"status": status, "path": rel, "series": p.series if p else "",
            "number": p.number if p and p.number is not None else "",
            "year": p.year if p and p.year else "", "volume_id": vol.get("id", ""),
            "cv_series": vol.get("name", ""), "cv_start_year": vol.get("start_year", ""),
            "source": source if status in ("tagged", "would-tag") else "", "detail": detail}


def tag_tree(root, run=False, retag=False, scratch=None, limit=None,
             cancelled=None, log=None, conn=None, metron_client=None):
    """Tag every confident match under root. Returns (rows, counts, failed).

    With metron_client, rows ComicVine cannot settle fall back to Metron where the folder
    names a Metron series id. A Metron error (bad token, rate limit) ends Metron use for
    the rest of the run; ComicVine tagging carries on.
    """
    cancelled = cancelled or (lambda: False)
    log = log or (lambda msg: None)
    own = conn is None
    conn = conn or cvdb.connect()
    base = root if os.path.isdir(root) else os.path.dirname(root)
    files = [root] if os.path.isfile(root) else [
        p for p in convert.walk_library(root) if p.lower().endswith(parse.COMIC_EXTS)]
    if limit:
        files = files[:limit]
    rows, counts, cache, failed = [], {}, {}, False

    def record(path, status, p=None, res=None, detail="", source="comicvine"):
        counts[status] = counts.get(status, 0) + 1
        rel = os.path.relpath(path, base)
        rows.append(_row(rel, status, p, res, detail, source))
        if status not in QUIET:
            log(f"{status}: {rel}" + (f" - {detail}" if detail else ""))
        elif status == "tagged":
            log(f"tagged: {rel}")

    try:
        for path in files:
            if cancelled():
                log("cancelled")
                break
            if not path.lower().endswith(".cbz"):
                record(path, "needs-convert", detail="convert to .cbz first")
                continue
            if not retag and comicinfo.has_comicinfo(path):
                record(path, "skipped-has-comicinfo")
                continue
            plan = plan_file(conn, path, cache)
            if plan["status"] in FALLBACK_FROM and metron_client is not None:
                try:
                    alt = metron_fallback(metron_client, path, plan, cache)
                except metron.MetronError as e:
                    log(f"Metron disabled for the rest of this run: {e}")
                    metron_client = None
                    alt = None
                if alt:
                    plan = alt
            if plan["status"] != "matched":
                record(path, plan["status"], plan["parsed"], plan["res"], plan["detail"])
                continue
            src = plan.get("source", "comicvine")
            if not run:
                record(path, "would-tag", plan["parsed"], plan["res"], plan["detail"], src)
                continue
            try:
                comicinfo.write_comicinfo(path, plan["res"]["fields"], overwrite=True, scratch_dir=scratch)
                record(path, "tagged", plan["parsed"], plan["res"], plan["detail"], src)
            except Exception as e:  # noqa: BLE001 - one bad file must not stop the run
                failed = True
                record(path, "error", plan["parsed"], plan["res"], f"{type(e).__name__}: {e}")
    finally:
        if own:
            conn.close()
    return rows, counts, failed


def apply_volume(path, volume_id, number=None, run=False, scratch=None, conn=None, source="comicvine",
                 issue_id=None):
    """Tag one .cbz from a chosen ComicVine volume/issue or Metron series (manual resolve)."""
    if not path.lower().endswith(".cbz"):
        raise ValueError("only .cbz files can be tagged; convert it first")
    if issue_id is not None and source == "comicvine":
        res = cvdb.match_issue_id(issue_id, conn=conn)
    elif source == "metron":
        res = metron.match(metron.Client(), "", number, series_id=volume_id)
    elif source == "comicvine":
        res = cvdb.match("", number, volume_id=volume_id, conn=conn)
    else:
        raise ValueError(f"unknown source {source!r}")
    if res["status"] == "matched" and run:
        comicinfo.write_comicinfo(path, res["fields"], overwrite=True, scratch_dir=scratch)
    return res
