"""comicforge CLI. Every command that changes files is a dry run unless --run is given."""
import argparse
import json
import os
import sys

from . import comicinfo, config, convert, cvdb, parse


def _cmd_fix_names(a):
    changes = convert.fix_mislabelled(a.path, apply=a.run)
    for old, new in changes:
        print(f"{'renamed' if a.run else 'would rename'}: {old} -> {new}")
    print(f"{len(changes)} mislabelled archive(s)" + ("" if a.run else " (dry run; pass --run)"))
    return 0


def _cmd_convert(a):
    results = convert.convert_tree(
        a.path, apply=a.run, scratch_dir=a.scratch, keep_original=a.keep_original
    )
    counts = {}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
        if not a.run:
            print(f"would convert: {r.path}")
    print(json.dumps(counts))
    return 1 if counts.get("failed") else 0


def _cmd_info(a):
    print(json.dumps(comicinfo.read_comicinfo(a.file), indent=2, ensure_ascii=False))
    return 0


def _cmd_tag(a):
    fields = dict(kv.split("=", 1) for kv in a.set)
    return _apply(a, fields)


def _apply(a, fields):
    if not a.run:
        print(json.dumps(fields, indent=2, ensure_ascii=False))
        print("(dry run; pass --run to write)")
        return 0
    merged = comicinfo.write_comicinfo(a.file, fields, overwrite=not a.fill_blank, scratch_dir=a.scratch)
    print(json.dumps(merged, indent=2, ensure_ascii=False))
    return 0


def _cmd_sync(a):
    try:
        cvdb.sync(force=a.force, check_only=a.check)
    except cvdb.SyncError as e:
        print(f"error: {config.redact(e)}", file=sys.stderr)
        return 1
    return 0


def _cmd_status(a):
    print(json.dumps({"comicvine": cvdb.status(), "config": config.describe()}, indent=2))
    return 0


def _print_candidates(cands):
    for c in cands:
        flag = "exact" if c.get("exact") else "partial"
        print(f"  volume {c['id']}: {c['name']} ({c['start_year']}) {c.get('publisher') or ''} "
              f"[{c['count_of_issues']} issues, {flag}]", file=sys.stderr)


def _lookup(a):
    res = cvdb.match(a.series, a.number, year=a.year, volume_id=a.volume_id)
    return res


def _cmd_lookup(a):
    try:
        res = _lookup(a)
    except cvdb.SyncError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if res["status"] == "matched":
        print(json.dumps(res["fields"], indent=2, ensure_ascii=False))
        return 0
    print(f"{res['status']}: {a.series} #{a.number}", file=sys.stderr)
    _print_candidates(res.get("candidates", []))
    if res["status"] == "ambiguous":
        print("rerun with --volume-id to choose one", file=sys.stderr)
    return 2


def _rel(path, root):
    return os.path.relpath(path, root) if root else path


def _comic_files(root, exts):
    if os.path.isfile(root):
        return [root]
    return [p for p in convert.walk_library(root) if p.lower().endswith(exts)]


def _cmd_parse(a):
    counts = {}
    print("confidence\tseries\tnumber\tyear\tvolume\ttitle\tnotes\tpath")
    for path in _comic_files(a.path, parse.COMIC_EXTS):
        p = parse.parse_path(path)
        counts[p.confidence] = counts.get(p.confidence, 0) + 1
        if a.only and p.confidence not in a.only:
            continue
        print("\t".join(str(x if x is not None else "") for x in (
            p.confidence, p.series, p.number, p.year, p.volume, p.title,
            "; ".join(p.notes), _rel(path, a.path))))
    print(json.dumps(counts), file=sys.stderr)
    return 0


TAGGED = ("tagged", "would-tag")


def _cmd_tag_library(a):
    try:
        conn = cvdb.connect()
    except cvdb.SyncError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    rows, counts = [], {}
    hint_cache = {}

    def record(path, status, p=None, res=None, detail=""):
        counts[status] = counts.get(status, 0) + 1
        vol = (res or {}).get("volume") or {}
        rows.append((status, _rel(path, a.path), p.series if p else "", p.number if p else "",
                     p.year if p else "", vol.get("id", ""), vol.get("name", ""),
                     vol.get("start_year", ""), detail))
        if a.verbose or status not in TAGGED + ("skipped-has-comicinfo",):
            print(f"{status}: {_rel(path, a.path)}" + (f" - {detail}" if detail else ""))

    files = _comic_files(a.path, parse.COMIC_EXTS)
    if a.limit:
        files = files[:a.limit]
    failed = False
    try:
        for path in files:
            if not path.lower().endswith(".cbz"):
                record(path, "needs-convert", detail="convert to .cbz first")
                continue
            if not a.retag and comicinfo.has_comicinfo(path):
                record(path, "skipped-has-comicinfo")
                continue
            p = parse.parse_path(path)
            if p.confidence == "none":
                record(path, "unparsed", p, detail="no series name found")
                continue
            hint = parse.volume_hint(path, hint_cache)
            if hint["conflict"]:
                record(path, "hint-conflict", p, detail="cvinfo and series.json name different volumes")
                continue
            if hint["cv"]:
                res = cvdb.match(p.series, p.number, year=p.year, volume_id=hint["cv"], conn=conn)
                vol = res.get("volume") or {}
                if (res["status"] == "matched" and p.series_from == "file"
                        and not set(cvdb.tokens(p.series)) & set(cvdb.tokens(vol.get("name", "")))):
                    record(path, "volume-mismatch", p, res,
                           f"cvinfo says volume {hint['cv']} ({vol.get('name')}) but the filename says {p.series!r}")
                    continue
            else:
                res = None
                for name in [p.series] + p.alts:
                    res = cvdb.match(name, p.number, year=p.year, conn=conn, start_year=p.folder_year)
                    if res["status"] in ("matched", "ambiguous"):
                        break
            if res["status"] != "matched":
                cands = "; ".join(f"{c['id']}:{c['name']} ({c['start_year']})"
                                  for c in res.get("candidates", [])[:3])
                record(path, res["status"], p, res, res.get("detail") or cands)
                continue
            if not a.run:
                record(path, "would-tag", p, res)
                continue
            try:
                comicinfo.write_comicinfo(path, res["fields"], overwrite=True, scratch_dir=a.scratch)
                record(path, "tagged", p, res)
            except Exception as e:  # noqa: BLE001 - one bad file must not stop the run
                failed = True
                record(path, "error", p, res, f"{type(e).__name__}: {e}")
    finally:
        conn.close()
        if a.report:
            with open(a.report, "w", encoding="utf-8") as f:
                f.write("status\tpath\tseries\tnumber\tyear\tvolume_id\tcv_series\tcv_start_year\tdetail\n")
                for r in rows:
                    f.write("\t".join(str(x) for x in r) + "\n")
    print(json.dumps(counts))
    if not a.run:
        print("(dry run; pass --run to write)")
    return 1 if failed else 0


def _cmd_tag_cv(a):
    try:
        res = _lookup(a)
    except cvdb.SyncError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if res["status"] != "matched":
        print(f"{res['status']}: {a.series} #{a.number}; nothing written", file=sys.stderr)
        _print_candidates(res.get("candidates", []))
        return 2
    return _apply(a, res["fields"])


def main(argv=None):
    p = argparse.ArgumentParser(prog="comicforge")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("fix-names", help="rename .cbz files that are really RAR/7z to .cbr")
    s.add_argument("path")
    s.add_argument("--run", action="store_true")
    s.set_defaults(fn=_cmd_fix_names)

    s = sub.add_parser("convert", help="convert .cbr/.rar to .cbz (verified before original is deleted)")
    s.add_argument("path")
    s.add_argument("--run", action="store_true")
    s.add_argument("--keep-original", action="store_true")
    s.add_argument("--scratch", help="local dir for temp work (use a local disk, not the data mount)")
    s.set_defaults(fn=_cmd_convert)

    s = sub.add_parser("info", help="print a CBZ's ComicInfo.xml fields as JSON")
    s.add_argument("file")
    s.set_defaults(fn=_cmd_info)

    s = sub.add_parser("tag", help="write ComicInfo fields: tag FILE --set Series=X --set Number=1 --run")
    s.add_argument("file")
    s.add_argument("--set", action="append", required=True, metavar="TAG=VALUE")
    s.add_argument("--fill-blank", action="store_true", help="only fill empty fields")
    s.add_argument("--run", action="store_true")
    s.add_argument("--scratch")
    s.set_defaults(fn=_cmd_tag)

    s = sub.add_parser("sync-comicvine", help="download/refresh the local ComicVine database (probe first)")
    s.add_argument("--check", action="store_true", help="only report whether an update exists")
    s.add_argument("--force", action="store_true", help="download even if unchanged")
    s.set_defaults(fn=_cmd_sync)

    s = sub.add_parser("status", help="show database state and which settings are configured (no secrets)")
    s.set_defaults(fn=_cmd_status)

    def _match_args(sp):
        sp.add_argument("--series", required=True)
        sp.add_argument("--number", required=True)
        sp.add_argument("--year", type=int, help="issue cover year; helps pick the right volume")
        sp.add_argument("--volume-id", type=int, help="ComicVine volume id, to resolve an ambiguous series")

    s = sub.add_parser("lookup", help="find an issue in the local ComicVine database and print its ComicInfo")
    _match_args(s)
    s.set_defaults(fn=_cmd_lookup)

    s = sub.add_parser("parse", help="show how each comic's name and folders parse (no database, no changes)")
    s.add_argument("path")
    s.add_argument("--only", nargs="+", choices=["high", "medium", "low", "none"],
                   help="show only these confidence levels, e.g. --only low none")
    s.set_defaults(fn=_cmd_parse)

    s = sub.add_parser("tag-library", help="tag every .cbz under PATH from the local ComicVine database (dry run without --run)")
    s.add_argument("path")
    s.add_argument("--run", action="store_true")
    s.add_argument("--retag", action="store_true", help="also rewrite files that already have ComicInfo.xml")
    s.add_argument("--report", help="write a per-file TSV report here")
    s.add_argument("--limit", type=int, help="stop after this many files")
    s.add_argument("--verbose", action="store_true")
    s.add_argument("--scratch")
    s.set_defaults(fn=_cmd_tag_library)

    s = sub.add_parser("tag-cv", help="look an issue up and write its ComicInfo into FILE (dry run without --run)")
    s.add_argument("file")
    _match_args(s)
    s.add_argument("--fill-blank", action="store_true")
    s.add_argument("--run", action="store_true")
    s.add_argument("--scratch")
    s.set_defaults(fn=_cmd_tag_cv)

    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
