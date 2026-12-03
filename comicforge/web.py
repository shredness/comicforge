"""Small web UI for comicforge: stdlib server, one password, one job at a time.

This UI can rename, convert (deleting originals) and rewrite files in the library, so:
  * it refuses to start without COMICFORGE_UI_PASSWORD (or _FILE), unless
    COMICFORGE_UI_ALLOW_NO_AUTH=1 is set explicitly;
  * every state-changing request needs the X-Requested-With header and, when the browser
    sends one, an Origin matching the Host (a cross-site page cannot forge either);
  * every path a request names is resolved inside the library root;
  * file names are only ever rendered as text by the front end.
"""
import hmac
import json
import os
import shutil
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, comicinfo, config, cover, cvdb, jobs, metron, parse, tagging

STATIC = os.path.join(os.path.dirname(__file__), "static")
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}
CSP = "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
MAX_BODY = 64 * 1024


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def make_handler(manager, password, library):
    class Handler(BaseHTTPRequestHandler):
        server_version = "comicforge"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):      # request lines only; never headers or bodies
            if os.environ.get("COMICFORGE_UI_ACCESS_LOG"):
                super().log_message(fmt, *args)

        # ---- plumbing --------------------------------------------------
        def _send(self, status, body, ctype, extra=None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", CSP)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, status=200):
            self._send(status, json.dumps(obj).encode(), "application/json")

        def _authed(self):
            if password is None:
                return True
            header = self.headers.get("Authorization", "")
            if header.startswith("Basic "):
                try:
                    import base64
                    _, _, given = base64.b64decode(header[6:]).decode("utf-8").partition(":")
                    if hmac.compare_digest(given.encode(), password.encode()):
                        return True
                except (ValueError, UnicodeDecodeError):
                    pass
            time.sleep(0.5)                      # blunt brute-force throttle
            self._send(401, b"authentication required", "text/plain",
                       {"WWW-Authenticate": 'Basic realm="comicforge", charset="UTF-8"'})
            return False

        def _guard_write(self):
            if self.headers.get("X-Requested-With") != "comicforge":
                raise ApiError(403, "missing X-Requested-With header")
            origin = self.headers.get("Origin")
            if origin:
                host = self.headers.get("Host", "")
                if urllib.parse.urlparse(origin).netloc != host:
                    raise ApiError(403, "cross-origin request refused")

        def _body(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ApiError(400, "bad Content-Length") from None
            if n > MAX_BODY:
                raise ApiError(413, "request too large")
            if not n:
                return {}
            try:
                data = json.loads(self.rfile.read(n))
            except ValueError:
                raise ApiError(400, "body is not JSON") from None
            if not isinstance(data, dict):
                raise ApiError(400, "body must be a JSON object")
            return data

        def _dispatch(self, method):
            url = urllib.parse.urlparse(self.path)
            q = {k: v[-1] for k, v in urllib.parse.parse_qs(url.query).items()}
            path = url.path
            if method == "GET" and path == "/healthz":
                return self._send(200, b"ok", "text/plain")
            if not self._authed():
                return
            try:
                if method == "POST":
                    self._guard_write()
                if method == "GET" and not path.startswith("/api/"):
                    return self._static(path)
                if method == "GET" and path == "/api/cover":
                    return self._send(200, *self._cover(q.get("path", "")))
                result = self._route(method, path, q)
            except ApiError as e:
                return self._json({"error": e.message}, e.status)
            except jobs.Busy as e:
                return self._json({"error": str(e)}, 409)
            except jobs.BadRequest as e:
                return self._json({"error": str(e)}, 400)
            except cvdb.SyncError as e:
                return self._json({"error": config.redact(e)}, 409)
            except Exception as e:  # noqa: BLE001 - never leak a traceback to the browser
                self.log_error("unhandled %s: %s", type(e).__name__, config.redact(e))
                return self._json({"error": "internal error"}, 500)
            self._json(result)

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def _static(self, path):
            name = {"/": "index.html"}.get(path, path.lstrip("/"))
            if name not in ("index.html", "app.js", "style.css", "icon.svg"):
                return self._send(404, b"not found", "text/plain")
            with open(os.path.join(STATIC, name), "rb") as f:
                self._send(200, f.read(), TYPES[os.path.splitext(name)[1]])

        # ---- API -------------------------------------------------------
        def _route(self, method, path, q):
            parts = [p for p in path.split("/") if p][1:]      # drop "api"
            if method == "GET":
                if parts == ["status"]:
                    return self._status()
                if parts == ["jobs"]:
                    return {"jobs": manager.list()}
                if len(parts) == 2 and parts[0] == "jobs":
                    return self._job(parts[1], q)
                if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "rows":
                    return self._rows(parts[1], q)
                if parts == ["browse"]:
                    return self._browse(q.get("path", ""))
                if parts == ["untagged"]:
                    return self._untagged(q.get("path", ""))
                if parts == ["search"]:
                    return self._search(q)
                if parts == ["issues"]:
                    return self._issues(q)
                if parts == ["comicinfo"]:
                    return self._read_info(q.get("path", ""))
            else:
                if parts == ["jobs"]:
                    body = self._body()
                    return manager.start(body.get("kind", ""), body.get("params") or {}).meta()
                if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "cancel":
                    return {"cancelled": manager.cancel(parts[1])}
                if parts in (["preview"], ["apply"]):
                    return self._resolve(parts[0] == "apply", self._body())
                if parts == ["edit"]:
                    return self._edit(self._body())
                if parts == ["pin"]:
                    return self._pin(self._body())
            raise ApiError(404, "not found")

        def _status(self):
            return {
                "version": __version__,
                "build": (os.environ.get("COMICFORGE_BUILD") or "dev")[:7],
                "library": {"path": library, "exists": os.path.isdir(library),
                            "writable": os.access(library, os.W_OK)},
                "comicvine": cvdb.status(),
                "config": config.describe(),
                "tools": {t: shutil.which(t) is not None for t in ("unrar", "7z", "unar")},
                "active": manager.active(),
            }

        def _job(self, job_id, q):
            j = manager.get(job_id)
            if not j:
                raise ApiError(404, "no such job")
            since = max(int(q.get("since", 0) or 0), 0) if str(q.get("since", "0")).isdigit() else 0
            return dict(j.meta(), log=j.lines[since:], next=len(j.lines))

        def _rows(self, job_id, q):
            j = manager.get(job_id)
            if not j:
                raise ApiError(404, "no such job")
            rows = j.rows
            counts = jobs._counts(rows)
            if q.get("status"):
                rows = [r for r in rows if r["status"] == q["status"]]
            elif q.get("hide"):
                hide = set(q["hide"].split(","))
                rows = [r for r in rows if r["status"] not in hide]
            offset = int(q["offset"]) if q.get("offset", "").isdigit() else 0
            limit = min(int(q["limit"]), 2000) if q.get("limit", "").isdigit() else 500
            return {"total": len(rows), "counts": counts, "rows": rows[offset:offset + limit]}

        def _browse(self, rel):
            full = manager.resolve(rel)
            if not os.path.isdir(full):
                raise ApiError(400, "not a folder")
            dirs, comics = [], 0
            with os.scandir(full) as it:
                for e in it:
                    if e.name.startswith("."):
                        continue
                    if e.is_dir(follow_symlinks=False):
                        dirs.append(e.name)
                    elif e.name.lower().endswith(parse.COMIC_EXTS):
                        comics += 1
            rel = manager.relative(full)
            return {"path": "" if rel == "." else rel,
                    "parent": None if full == manager.root else ("" if os.path.dirname(rel) in ("", ".") else os.path.dirname(rel)),
                    "dirs": sorted(dirs, key=str.lower), "comics": comics}

        def _untagged(self, rel):
            d = self._browse(rel)
            return dict(manager.untagged.counts(d["path"], d["dirs"]), path=d["path"],
                        job=bool(manager.active()))

        def _search(self, q):
            series = (q.get("series") or "").strip()
            if not series:
                raise ApiError(400, "series is required")
            year = int(q["year"]) if str(q.get("year", "")).isdigit() else None
            if q.get("source") == "metron":
                try:
                    found = metron.Client().search_series(series, year)[:30]
                except metron.MetronError as e:
                    raise ApiError(409, config.redact(e)) from None
                out = [metron._candidate(s, cvdb.tokens(metron._series_name(s)) == cvdb.tokens(series))
                       for s in found]
                return {"candidates": out}
            conn = cvdb.connect()
            try:
                cands = cvdb.search_volumes(conn, series, year)[:30]
            finally:
                conn.close()
            return {"candidates": [{k: c[k] for k in ("id", "name", "start_year", "publisher", "count_of_issues", "exact")}
                                   for c in cands]}

        def _issues(self, q):
            vid = q.get("volume_id", "")
            if not vid.isdigit():
                raise ApiError(400, "volume_id is required")
            if q.get("source") == "metron":
                try:
                    return {"issues": metron.Client().all_issues(int(vid))}
                except metron.MetronError as e:
                    raise ApiError(409, config.redact(e)) from None
            conn = cvdb.connect()
            try:
                return {"issues": cvdb.list_issues(conn, int(vid))}
            finally:
                conn.close()

        def _pin(self, body):
            if manager.active():
                raise ApiError(409, "a job is running; wait for it to finish")
            full = manager.resolve(body.get("path", ""))
            folder = full if os.path.isdir(full) else os.path.dirname(full)
            vid, source = str(body.get("volume_id") or ""), body.get("source") or "comicvine"
            if not vid.isdigit() or source not in ("comicvine", "metron"):
                raise ApiError(400, "choose a series first")
            try:
                parse.pin_folder(folder, source, int(vid))
            except parse.PinError as e:
                raise ApiError(409, str(e)) from None
            params = {"path": manager.relative(folder), "run": True, "resolve_in": body.get("job_id") or ""}
            if source == "metron":
                params["metron"] = True
            job = manager.start("tag-library", params)
            return {"pinned": manager.relative(folder), "job": job.meta()}

        def _cbz(self, rel):
            full = manager.resolve(rel)
            if not full.lower().endswith(".cbz") or not os.path.isfile(full):
                raise ApiError(400, "only .cbz files can be edited; convert it first")
            return full

        def _cover(self, rel):
            full = self._cbz(rel)
            try:
                found = cover.read_cover(full)
            except Exception as e:  # noqa: BLE001 - broken archive is reported, not raised
                raise ApiError(400, f"cannot read this file: {type(e).__name__}") from None
            if not found:
                raise ApiError(404, "no cover image in this file")
            return found

        def _read_info(self, rel):
            full = self._cbz(rel)
            try:
                fields = comicinfo.read_comicinfo(full)
            except Exception as e:  # noqa: BLE001 - broken archive is reported, not raised
                raise ApiError(400, f"cannot read this file: {type(e).__name__}") from None
            p = parse.parse_path(full)
            suggested = {k: v for k, v in {"Series": p.series, "Number": p.number, "Year": p.year,
                                           "Title": p.title, "Count": p.count}.items() if v not in (None, "")}
            return {"fields": fields, "tagged": bool(fields), "suggested": suggested}

        def _edit(self, body):
            write = bool(body.get("run"))
            if write and manager.active():
                raise ApiError(409, "a job is running; wait for it to finish")
            full = self._cbz(body.get("path", ""))
            try:
                to_set, to_clear = comicinfo.validate_manual(body.get("fields"))
            except ValueError as e:
                raise ApiError(400, str(e)) from None
            if not to_set and not to_clear:
                raise ApiError(400, "nothing to change")
            if write:
                merged = comicinfo.write_comicinfo(full, to_set, overwrite=True, scratch_dir=manager.scratch, clear=to_clear)
            else:
                merged = comicinfo.preview_comicinfo(full, to_set, to_clear)
            out = {"wrote": write, "fields": merged}
            if write:
                manager.untagged.invalidate()
                out["marked"] = manager.mark_resolved(body.get("job_id"), manager.relative(full), "edited by hand")
            return out

        def _resolve(self, write, body):
            if write and manager.active():
                raise ApiError(409, "a job is running; wait for it to finish")
            full = manager.resolve(body.get("path", ""))
            vid, iid = body.get("volume_id"), None
            source = body.get("source") or "comicvine"
            if body.get("cv_id"):
                parsed = cvdb.parse_cv_id(body["cv_id"])
                if not parsed:
                    raise ApiError(400, "enter a ComicVine id like 4000-123456 (issue) or 4050-12345 (volume), or paste its URL")
                kind, num = parsed
                source = "comicvine"
                if kind == "issue":
                    iid, vid = num, 0
                else:
                    vid = num
            if iid is None and not str(vid).isdigit():
                raise ApiError(400, "volume_id is required")
            number = str(body.get("number") or "").strip() or None
            try:
                res = tagging.apply_volume(full, int(vid), number, run=write, scratch=manager.scratch,
                                           source=source, issue_id=iid)
            except ValueError as e:
                raise ApiError(400, str(e)) from None
            except metron.MetronError as e:
                raise ApiError(409, config.redact(e)) from None
            out = {"status": res["status"], "wrote": bool(write and res["status"] == "matched"),
                   "detail": res.get("detail", "")}
            if out["wrote"]:
                manager.untagged.invalidate()
                f = res["fields"]
                how = f"tagged as {f.get('Series', '')} #{f.get('Number', '')}".strip() + f" ({source})"
                out["marked"] = manager.mark_resolved(body.get("job_id"), manager.relative(full), how)
            if res["status"] == "matched":
                out["fields"] = res["fields"]
            return out

    return Handler


def serve(host="0.0.0.0", port=26642, library=None):
    library = os.path.realpath(library or os.environ.get("COMICFORGE_LIBRARY") or "/data")
    if not os.path.isdir(library):
        raise SystemExit(f"error: library folder {library} does not exist")
    password = config.get("COMICFORGE_UI_PASSWORD") or None
    if password is None:
        if os.environ.get("COMICFORGE_UI_ALLOW_NO_AUTH") != "1":
            raise SystemExit("error: set COMICFORGE_UI_PASSWORD (or COMICFORGE_UI_PASSWORD_FILE). "
                             "This UI can modify and delete library files, so it will not start "
                             "unauthenticated. To override on a trusted loopback, set COMICFORGE_UI_ALLOW_NO_AUTH=1.")
        print("warning: running WITHOUT authentication", flush=True)
    scratch = os.environ.get("TMPDIR")
    for what, d in (("state", config.state_dir()), ("scratch", scratch)):
        if d and not (os.path.isdir(d) and os.access(d, os.W_OK | os.X_OK)):
            raise SystemExit(
                f"error: the {what} folder {d} is missing or not writable by uid {os.getuid()}. "
                f"On the host, create the folder mounted there and chown it to that user, e.g. "
                f"`mkdir -p <folder> && chown -R {os.getuid()}:{os.getgid()} <folder>`.")
    manager = jobs.Manager(library, scratch=scratch)
    srv = ThreadingHTTPServer((host, port), make_handler(manager, password, library))
    srv.daemon_threads = True
    print(f"comicforge UI on http://{host}:{port} (library: {library})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return srv
