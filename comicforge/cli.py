"""comicforge CLI. Every command that changes files is a dry run unless --run is given."""
import argparse
import json
import sys

from . import comicinfo, config, convert, cvdb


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
