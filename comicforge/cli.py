"""comicforge CLI. Every command that changes files is a dry run unless --run is given."""
import argparse
import json
import sys

from . import comicinfo, convert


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
    merged = comicinfo.write_comicinfo(a.file, fields, overwrite=not a.fill_blank, scratch_dir=a.scratch)
    print(json.dumps(merged, indent=2, ensure_ascii=False))
    return 0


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

    s = sub.add_parser("tag", help="write ComicInfo fields: tag FILE --set Series=X --set Number=1")
    s.add_argument("file")
    s.add_argument("--set", action="append", required=True, metavar="TAG=VALUE")
    s.add_argument("--fill-blank", action="store_true", help="only fill empty fields")
    s.add_argument("--scratch")
    s.set_defaults(fn=_cmd_tag)

    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
