"""comicforge CLI. Every command that changes files is a dry run unless --run is given."""
import argparse
import json
import os
import sys

from . import comicinfo, config, convert, cvdb, metron, parse, tagging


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
    fields = dict(kv.split("=", 1) for kv in (a.set or []))
    if not fields and not a.clear:
        print("error: give --set TAG=VALUE and/or --clear TAG", file=sys.stderr)
        return 1
    bad = [t for t in list(fields) + list(a.clear or []) if t not in comicinfo.TAGS or t == "PageCount"]
    if bad:
        print(f"error: not editable ComicInfo field(s): {', '.join(bad)}", file=sys.stderr)
        return 1
    return _apply(a, fields)


def _apply(a, fields):
    clear = getattr(a, "clear", None) or []
    if not a.run:
        print(json.dumps(comicinfo.merge_fields(comicinfo.read_comicinfo(a.file), fields, not a.fill_blank, clear),
                         indent=2, ensure_ascii=False))
        print("(dry run; pass --run to write)")
        return 0
    merged = comicinfo.write_comicinfo(a.file, fields, overwrite=not a.fill_blank, scratch_dir=a.scratch, clear=clear)
    print(json.dumps(merged, indent=2, ensure_ascii=False))
    return 0


def _cmd_sync(a):
    try:
        cvdb.sync(force=a.force, check_only=a.check)
    except (cvdb.SyncError, config.ConfigError) as e:
        print(f"error: {config.redact(e)}", file=sys.stderr)
        return 1
    return 0


def _cmd_serve(a):
    from . import web
    web.serve(host=a.host, port=a.port, library=a.library)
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
    cv = getattr(a, "cv_id", None)
    if cv:
        parsed = cvdb.parse_cv_id(cv)
        if not parsed:
            raise cvdb.SyncError("--cv-id must look like 4000-123456, 4050-12345 or a ComicVine URL")
        kind, num = parsed
        if kind == "issue":
            return cvdb.match_issue_id(num)
        a.volume_id = num
    if not a.series and not a.volume_id:
        raise cvdb.SyncError("give --series, --volume-id or --cv-id")
    return cvdb.match(a.series or "", a.number, year=a.year, volume_id=a.volume_id)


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


def _cmd_tag_library(a):
    try:
        conn = cvdb.connect()
        client = metron.Client() if a.metron else None
    except (cvdb.SyncError, metron.MetronError, config.ConfigError) as e:
        print(f"error: {config.redact(e)}", file=sys.stderr)
        return 1
    try:
        rows, counts, failed = tagging.tag_tree(
            a.path, run=a.run, retag=a.retag, scratch=a.scratch, limit=a.limit, conn=conn, metron_client=client,
            log=(print if a.verbose else (lambda m: None)))
    finally:
        conn.close()
    for r in rows:
        if r["status"] not in tagging.QUIET:
            print(f"{r['status']}: {r['path']}" + (f" - {r['detail']}" if r["detail"] else ""))
    if a.report:
        cols = ["status", "path", "series", "number", "year", "volume_id", "cv_series", "cv_start_year", "source", "detail"]
        with open(a.report, "w", encoding="utf-8") as f:
            f.write("\t".join(cols) + "\n")
            for r in rows:
                f.write("\t".join(str(r[c]) for c in cols) + "\n")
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


def _metron_match(a):
    if not a.series and not a.series_id:
        raise metron.MetronError("give --series or --series-id")
    return metron.match(metron.Client(), a.series or "", a.number, year=a.year, series_id=a.series_id)


def _cmd_metron_lookup(a):
    try:
        res = _metron_match(a)
    except (metron.MetronError, config.ConfigError) as e:
        print(f"error: {config.redact(e)}", file=sys.stderr)
        return 1
    if res["status"] == "matched":
        print(json.dumps(res["fields"], indent=2, ensure_ascii=False))
        return 0
    print(f"{res['status']}: {a.series} #{a.number} {res.get('detail', '')}".rstrip(), file=sys.stderr)
    _print_candidates(res.get("candidates", []))
    if res["status"] == "ambiguous":
        print("rerun with --series-id to choose one", file=sys.stderr)
    return 2


def _cmd_tag_metron(a):
    try:
        res = _metron_match(a)
    except (metron.MetronError, config.ConfigError) as e:
        print(f"error: {config.redact(e)}", file=sys.stderr)
        return 1
    if res["status"] != "matched":
        print(f"{res['status']}: nothing written", file=sys.stderr)
        _print_candidates(res.get("candidates", []))
        return 2
    return _apply(a, res["fields"])


def apply_umask():
    """Honor UMASK (default 002) so files stay group-writable for SMB users and readers."""
    raw = os.environ.get("UMASK", "002").strip() or "002"
    try:
        os.umask(int(raw, 8) & 0o777)
    except ValueError:
        print(f"warning: ignoring invalid UMASK={raw!r}", file=sys.stderr)


def main(argv=None):
    apply_umask()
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
    s.add_argument("--set", action="append", metavar="TAG=VALUE")
    s.add_argument("--clear", action="append", metavar="TAG", help="remove a field")
    s.add_argument("--fill-blank", action="store_true", help="only fill empty fields")
    s.add_argument("--run", action="store_true")
    s.add_argument("--scratch")
    s.set_defaults(fn=_cmd_tag)

    s = sub.add_parser("sync-comicvine", help="download/refresh the local ComicVine database (probe first)")
    s.add_argument("--check", action="store_true", help="only report whether an update exists")
    s.add_argument("--force", action="store_true", help="download even if unchanged")
    s.set_defaults(fn=_cmd_sync)

    s = sub.add_parser("serve", help="run the web UI (needs COMICFORGE_UI_PASSWORD)")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=26642)
    s.add_argument("--library", help="library folder (default: $COMICFORGE_LIBRARY or /data)")
    s.set_defaults(fn=_cmd_serve)

    s = sub.add_parser("status", help="show database state and which settings are configured (no secrets)")
    s.set_defaults(fn=_cmd_status)

    def _match_args(sp):
        sp.add_argument("--series", help="series name (not needed with --volume-id or --cv-id)")
        sp.add_argument("--number", help="issue number; omit for a one-shot or with an issue id")
        sp.add_argument("--cv-id", help="ComicVine id or URL: 4000-N (issue, exact) or 4050-N (volume)")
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
    s.add_argument("--metron", action="store_true",
                   help="for rows ComicVine cannot settle, try Metron via the folder's series_id/metron_id (needs METRON_API_TOKEN)")
    s.set_defaults(fn=_cmd_tag_library)

    s = sub.add_parser("tag-cv", help="look an issue up and write its ComicInfo into FILE (dry run without --run)")
    s.add_argument("file")
    _match_args(s)
    s.add_argument("--fill-blank", action="store_true")
    s.add_argument("--run", action="store_true")
    s.add_argument("--scratch")
    s.set_defaults(fn=_cmd_tag_cv)

    def _metron_args(sp):
        sp.add_argument("--series", help="series name (not needed with --series-id)")
        sp.add_argument("--series-id", type=int, help="Metron series id (cvinfo 'series_id' / series.json metron_id)")
        sp.add_argument("--number", help="issue number; omit for a one-shot")
        sp.add_argument("--year", type=int, help="series start year, to pick between same-name series")

    s = sub.add_parser("metron-lookup", help="find an issue on Metron and print its ComicInfo (needs METRON_API_TOKEN)")
    _metron_args(s)
    s.set_defaults(fn=_cmd_metron_lookup)

    s = sub.add_parser("tag-metron", help="write an issue's Metron ComicInfo into FILE (dry run without --run)")
    s.add_argument("file")
    _metron_args(s)
    s.add_argument("--fill-blank", action="store_true")
    s.add_argument("--run", action="store_true")
    s.add_argument("--scratch")
    s.set_defaults(fn=_cmd_tag_metron)

    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
