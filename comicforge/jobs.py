"""Background jobs for the web UI: one at a time, with a live log and a results table.

Every job is a dry run unless params["run"] is true. A job's log and rows persist
under STATE_DIR/jobs so they survive a page reload or a restart; a job that was
running when the process died is marked 'interrupted', never silently resumed.
"""
import json
import os
import secrets
import threading
import time
import traceback

from . import bulk, config, convert, cvdb, metron, parse, tagging, untagged

KINDS = ("sync-comicvine", "parse", "fix-names", "convert", "tag-library", "bulk-edit")
KEEP = 60                       # job records kept on disk
MAX_LOG_LINES = 20000


class Busy(Exception):
    pass


class BadRequest(Exception):
    pass


class Job:
    def __init__(self, kind, params):
        self.id = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
        self.kind, self.params = kind, params
        self.status = "queued"
        self.started = self.ended = None
        self.summary = {}
        self.lines = []
        self.rows = []
        self.cancel_flag = threading.Event()

    def log(self, msg):
        if len(self.lines) < MAX_LOG_LINES:
            self.lines.append(config.redact(str(msg)))

    def cancelled(self):
        return self.cancel_flag.is_set()

    def meta(self):
        return {"id": self.id, "kind": self.kind, "params": self.params, "status": self.status,
                "started": self.started, "ended": self.ended, "summary": self.summary,
                "lines": len(self.lines), "rows": len(self.rows)}


class Manager:
    def __init__(self, library_root, state_dir=None, scratch=None):
        self.root = os.path.realpath(library_root)
        self.dir = os.path.join(state_dir or config.state_dir(), "jobs")
        os.makedirs(self.dir, exist_ok=True)
        self.scratch = scratch
        self.untagged = untagged.Index(self.root, state_dir or config.state_dir())
        self._lock = threading.Lock()
        self._jobs = {}
        self._active = None
        self._load()

    # ---- paths ---------------------------------------------------------
    def resolve(self, rel):
        """Absolute path for a library-relative path, refusing anything outside the library."""
        rel = (rel or "").strip().lstrip("/\\")
        full = os.path.realpath(os.path.join(self.root, rel))
        if full != self.root and not full.startswith(self.root + os.sep):
            raise BadRequest("path is outside the library")
        if not os.path.exists(full):
            raise BadRequest("path does not exist")
        return full

    def relative(self, full):
        return os.path.relpath(full, self.root)

    # ---- persistence ---------------------------------------------------
    def _load(self):
        for name in sorted(os.listdir(self.dir)):
            if not name.endswith(".json") or name.endswith(".rows.json"):
                continue
            try:
                with open(os.path.join(self.dir, name), encoding="utf-8") as f:
                    m = json.load(f)
                j = Job(m["kind"], m["params"])
            except (OSError, ValueError, KeyError, TypeError):
                continue
            j.id, j.status, j.started, j.ended, j.summary = m["id"], m["status"], m["started"], m["ended"], m["summary"]
            if j.status in ("queued", "running"):
                j.status = "interrupted"
            base = os.path.join(self.dir, j.id)
            try:
                with open(base + ".log", encoding="utf-8") as f:
                    j.lines = f.read().splitlines()
                with open(base + ".rows.json", encoding="utf-8") as f:
                    j.rows = json.load(f)
            except (OSError, ValueError):
                pass
            self._jobs[j.id] = j

    def _save(self, j, status=None):
        base = os.path.join(self.dir, j.id)
        with open(base + ".log", "w", encoding="utf-8") as f:
            f.write("\n".join(j.lines) + ("\n" if j.lines else ""))
        with open(base + ".rows.json", "w", encoding="utf-8") as f:
            json.dump(j.rows, f)
        tmp = base + ".json.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(dict(j.meta(), status=status or j.status), f)
        os.replace(tmp, base + ".json")

    def _prune(self):
        old = sorted(self._jobs.values(), key=lambda j: j.id)[:-KEEP]
        for j in old:
            if j.status in ("queued", "running"):
                continue
            for ext in (".json", ".log", ".rows.json"):
                try:
                    os.remove(os.path.join(self.dir, j.id + ext))
                except OSError:
                    pass
            self._jobs.pop(j.id, None)

    # ---- API -----------------------------------------------------------
    def list(self):
        return [j.meta() for j in sorted(self._jobs.values(), key=lambda j: j.id, reverse=True)]

    def get(self, job_id):
        return self._jobs.get(job_id)

    def active(self):
        return self._active.meta() if self._active else None

    def cancel(self, job_id):
        j = self._jobs.get(job_id)
        if not j or j.status != "running":
            return False
        j.cancel_flag.set()
        return True

    def start(self, kind, params):
        if kind not in KINDS:
            raise BadRequest(f"unknown job kind {kind!r}")
        params = dict(params or {})
        if kind != "sync-comicvine":
            rel = self.relative(self.resolve(params.get("path", "")))
            params["path"] = "" if rel == "." else rel
        if kind == "bulk-edit":
            if not os.path.isdir(self.resolve(params["path"])):
                raise BadRequest("bulk edit needs a folder")
            try:
                bulk.prepare(params)
            except ValueError as e:
                raise BadRequest(str(e)) from None
        with self._lock:
            if self._active is not None:
                raise Busy(f"job {self._active.id} ({self._active.kind}) is still running")
            job = Job(kind, params)
            self._jobs[job.id] = job
            self._active = job
        threading.Thread(target=self._run, args=(job,), daemon=True, name=f"job-{job.id}").start()
        return job

    # ---- execution -----------------------------------------------------
    def _run(self, job):
        job.status, job.started = "running", _now()
        final = "done"
        try:
            getattr(self, "_do_" + job.kind.replace("-", "_"))(job)
            final = "cancelled" if job.cancelled() else (
                "failed" if job.summary.get("had_failures") else "done")
        except Exception as e:  # noqa: BLE001 - the job reports its own failure
            final = "failed"
            job.summary = dict(job.summary, error=config.redact(f"{type(e).__name__}: {e}"))
            job.log(f"error: {job.summary['error']}")
            job.log(config.redact(traceback.format_exc(limit=3)))
        finally:
            job.ended = _now()
            self.untagged.invalidate()
            try:
                self._save(job, final)
                job.status = final
                self._prune()
            finally:
                with self._lock:
                    self._active = None

    def _target(self, job):
        return self.resolve(job.params["path"])

    def _do_sync_comicvine(self, job):
        result = cvdb.sync(force=bool(job.params.get("force")), check_only=bool(job.params.get("check")),
                           say=lambda m, **k: job.log(m))
        job.summary = {"result": result}

    def _rebase(self, job, rows):
        """Make row paths relative to the library root (scans report them relative to their folder)."""
        base = self._target(job)
        base = base if os.path.isdir(base) else os.path.dirname(base)
        prefix = os.path.relpath(base, self.root)
        if prefix != ".":
            for r in rows:
                r["path"] = os.path.normpath(os.path.join(prefix, r["path"]))
        return rows

    def mark_resolved(self, job_id, path, how):
        """Record that one row of a finished job was fixed by hand, and persist it."""
        j = self._jobs.get(job_id or "")
        if not j or j.status in ("queued", "running"):
            return False
        for r in j.rows:
            if r.get("path") == path:
                r["was"] = r.get("was") or r["status"]
                r["status"], r["detail"] = "resolved", how
                with self._lock:
                    self._save(j)
                return True
        return False

    def _do_parse(self, job):
        job.rows = self._rebase(job, parse.scan(self._target(job), cancelled=job.cancelled))
        job.summary = _counts(job.rows)
        job.log(f"parsed {len(job.rows)} files")

    def _do_fix_names(self, job):
        run = bool(job.params.get("run"))
        changes = convert.fix_mislabelled(self._target(job), apply=run)
        job.rows = [{"status": "renamed" if run else "would-rename",
                     "path": self.relative(old), "detail": "-> " + os.path.basename(new)}
                    for old, new in changes]
        job.summary = _counts(job.rows)
        job.log(f"{len(changes)} mislabelled archive(s)" + ("" if run else " (dry run)"))

    def _do_convert(self, job):
        run = bool(job.params.get("run"))
        root = self._target(job)
        results = convert.convert_tree(root, apply=run, scratch_dir=self.scratch,
                                       keep_original=bool(job.params.get("keep_original")),
                                       log=job.log, cancelled=job.cancelled)
        job.rows = [{"status": r.status, "path": self.relative(r.path), "detail": r.detail} for r in results]
        job.summary = _counts(job.rows)
        job.summary["had_failures"] = job.summary.get("failed", 0) > 0

    def _do_bulk_edit(self, job):
        rows = bulk.edit_folder(self._target(job), job.params, run=bool(job.params.get("run")),
                                scratch=self.scratch, cancelled=job.cancelled, log=job.log)
        job.rows = self._rebase(job, rows)
        job.summary = _counts(job.rows)
        job.summary["had_failures"] = job.summary.get("failed", 0) > 0
        if not rows:
            job.log("no .cbz files directly in this folder (subfolders are not included)")

    def _do_tag_library(self, job):
        conn = cvdb.connect()
        client = None
        try:
            if job.params.get("metron"):
                client = metron.Client()
            limit = int(job.params["limit"]) if str(job.params.get("limit") or "").isdigit() else None
            rows, counts, failed = tagging.tag_tree(
                self._target(job), run=bool(job.params.get("run")), retag=bool(job.params.get("retag")),
                scratch=self.scratch, limit=limit, cancelled=job.cancelled, log=job.log, conn=conn,
                metron_client=client)
        finally:
            conn.close()
        job.rows = self._rebase(job, rows)
        origin = job.params.get("resolve_in")
        if origin and job.params.get("run"):
            n = 0
            for r in job.rows:
                if r["status"] == "tagged" and self.mark_resolved(origin, r["path"], "tagged with its folder (" + (r.get("source") or "comicvine") + ")"):
                    n += 1
            job.log(f"marked {n} file(s) resolved in job {origin}")
        job.rows, job.summary = rows, dict(counts, had_failures=failed)


def _now():
    """Timestamp with UTC offset, so the browser can show local and relative times."""
    from datetime import datetime
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _counts(rows):
    out = {}
    for r in rows:
        out[r["status"]] = out.get(r["status"], 0) + 1
    return out
