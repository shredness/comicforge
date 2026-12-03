"""Untagged-file counts per folder, for the web UI's folder picker.

Untagged means a comic with no ComicInfo.xml: a .cbz without one, a broken one, or
anything not yet converted to .cbz. Counts include every subfolder. The library is
walked in a background thread; a file is only reopened when its size or modification
time changes, and the answers are kept in the state folder across restarts.
"""
import json
import os
import threading
import time

from . import comicinfo, parse

MAX_AGE = 60        # seconds before changes made outside comicforge are looked for


class Index:
    def __init__(self, root, state_dir):
        self.root = root
        self.cache_file = os.path.join(state_dir, "untagged.json")
        self._lock = threading.Lock()
        self._files = {}            # relative path -> [mtime_ns, size, tagged]
        self._totals = None         # folder ("" is the root) -> [untagged, comics]
        self._wanted = 1            # bumped by invalidate()
        self._done = 0              # the _wanted value the last finished scan covers
        self._finished = 0.0
        self._thread = None
        try:
            with open(self.cache_file, encoding="utf-8") as f:
                self._files = json.load(f)
            self._totals = _totals(self._files)
        except (OSError, ValueError, TypeError, IndexError, AttributeError):
            self._files, self._totals = {}, None

    def invalidate(self):
        """Something in the library changed: count again on the next request."""
        with self._lock:
            self._wanted += 1

    def counts(self, folder, names):
        """Counts for folder and its named subfolders, from the latest finished scan.

        Never blocks on the library: starts a scan if one is due and says so.
        """
        with self._lock:
            stale = self._done != self._wanted or time.monotonic() - self._finished > MAX_AGE
            if stale and self._thread is None:
                self._thread = threading.Thread(target=self._scan, daemon=True, name="untagged-scan")
                self._thread.start()
            scanning = self._done != self._wanted
            totals = self._totals
        if totals is None:
            return {"scanning": True, "here": None, "dirs": {}}
        return {"scanning": scanning, "here": totals.get(folder, [0, 0]),
                "dirs": {n: totals.get(f"{folder}/{n}" if folder else n, [0, 0]) for n in names}}

    def _scan(self):
        with self._lock:
            covering, old = self._wanted, self._files
        try:
            files = {}
            for dirpath, dirnames, filenames in os.walk(self.root):
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                for name in filenames:
                    if name.startswith(".") or not name.lower().endswith(parse.COMIC_EXTS):
                        continue
                    full = os.path.join(dirpath, name)
                    try:
                        st = os.stat(full)
                    except OSError:
                        continue            # renamed or removed while we walked
                    rel = os.path.relpath(full, self.root).replace(os.sep, "/")
                    seen = old.get(rel)
                    if seen and seen[:2] == [st.st_mtime_ns, st.st_size]:
                        files[rel] = seen
                    else:
                        tagged = name.lower().endswith(".cbz") and comicinfo.has_comicinfo_safe(full)
                        files[rel] = [st.st_mtime_ns, st.st_size, tagged]
            totals = _totals(files)
            with self._lock:
                self._files, self._totals = files, totals
            if files != old:
                self._save(files)
        finally:
            with self._lock:
                self._done, self._finished, self._thread = covering, time.monotonic(), None

    def _save(self, files):
        tmp = self.cache_file + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(files, f)
            os.replace(tmp, self.cache_file)
        except OSError:
            pass                            # only costs a slower first scan after a restart


def _totals(files):
    """{folder: [untagged, comics]}, each folder including everything beneath it."""
    out = {"": [0, 0]}
    for rel, (_, _, tagged) in files.items():
        folder = rel
        while folder:
            folder = folder.rpartition("/")[0]
            t = out.setdefault(folder, [0, 0])
            t[0] += not tagged
            t[1] += 1
    return out
