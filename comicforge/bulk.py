"""Bulk edit: the same ComicInfo values for every .cbz in one folder, plus per-file
values read from the file name by a simple pattern.

A pattern is the file name (without .cbz) with placeholders for the parts that vary:
    {*} - {number} - {title} (REMIX){*}
{*} skips any text. Everything else must match literally (case ignored).
"""
import os
import re

from . import comicinfo

CAPTURES = {"{series}": "Series", "{number}": "Number", "{title}": "Title",
            "{volume}": "Volume", "{year}": "Year"}
_TOKEN = re.compile(r"(\{[^{}]*\})")


def compile_pattern(pattern):
    parts = _TOKEN.split(pattern)
    out, used = [], set()
    for i, part in enumerate(parts):
        if i % 2 == 0:
            out.append(re.escape(part))
        elif part == "{*}":
            # lazy in the middle; a trailing {*} swallows the rest
            out.append(".*?")
        elif part in CAPTURES and part not in used:
            used.add(part)
            digits = {"{year}": r"\d{4}", "{volume}": r"\d+"}.get(part, ".+?")
            out.append(f"(?P<{CAPTURES[part]}>{digits})")
        else:
            raise ValueError(f"pattern: unknown or repeated placeholder {part}; "
                             f"use {', '.join(CAPTURES)} or {{*}}")
    if sum(p.count("{*}") for p in parts[1::2]) > 4:
        raise ValueError("pattern: use {*} at most 4 times")
    return re.compile("".join(out), re.IGNORECASE)


def parse_number_map(text):
    """'M=12, S=13' -> {'m': '12', 's': '13'}"""
    out = {}
    for item in filter(None, (x.strip() for x in (text or "").split(","))):
        old, sep, new = (x.strip() for x in item.partition("="))
        if not (old and sep and new):
            raise ValueError(f"number map: expected OLD=NEW, got {item!r}")
        out[old.lower()] = new
    return out


def prepare(params):
    """Validate a request. Returns (fields, regex or None, number_map); raises ValueError."""
    raw = params.get("fields") or {}
    if not isinstance(raw, dict):
        raise ValueError("fields must be an object")
    # blank means "leave alone" here, never "clear"
    fields, _ = comicinfo.validate_manual({k: v for k, v in raw.items() if str(v or "").strip()})
    pattern = str(params.get("pattern") or "").strip()
    if len(pattern) > 500:
        raise ValueError("pattern is too long")
    regex = compile_pattern(pattern) if pattern else None
    if not fields and not (regex and regex.groupindex):
        raise ValueError("fill in at least one field, or a pattern with a placeholder such as {number}")
    return fields, regex, parse_number_map(str(params.get("number_map") or ""))


def edit_folder(folder, params, run=False, scratch=None, cancelled=None, log=None):
    """Apply to the .cbz files directly in folder (not subfolders). Returns rows."""
    fields, regex, numbers = prepare(params)
    cancelled = cancelled or (lambda: False)
    log = log or (lambda msg: None)
    overwrite = not params.get("fill_blank")
    names = sorted((n for n in os.listdir(folder)
                    if n.lower().endswith(".cbz") and not n.startswith(".")
                    and os.path.isfile(os.path.join(folder, n))
                    and not os.path.islink(os.path.join(folder, n))), key=str.lower)
    rows = []

    def record(name, status, new=None, detail=""):
        new = new or {}
        rows.append({"status": status, "path": name, "series": new.get("Series", ""),
                     "number": new.get("Number", ""), "title": new.get("Title", ""),
                     "year": new.get("Year", ""), "detail": detail})
        log(f"{status}: {name}" + (f" - {detail}" if detail else ""))

    for name in names:
        if cancelled():
            log("cancelled")
            break
        path = os.path.join(folder, name)
        values = dict(fields)
        if regex:
            m = regex.fullmatch(name[:-4])
            if not m:
                record(name, "no-match", detail="name does not fit the pattern; file left alone")
                continue
            found = {k: v.strip() for k, v in m.groupdict().items() if v and v.strip()}
            if "Number" in found:
                found["Number"] = numbers.get(found["Number"].lower(), found["Number"])
            values.update(found)
        try:
            values, _ = comicinfo.validate_manual(values)
            old = comicinfo.read_comicinfo(path)
            new = comicinfo.merge_fields(old, values, overwrite)
            changed = [t for t in values if str(new.get(t, "")) != str(old.get(t, ""))]
            if not changed:
                record(name, "unchanged", new)
                continue
            if run:
                new = comicinfo.write_comicinfo(path, values, overwrite=overwrite, scratch_dir=scratch)
            record(name, "edited" if run else "would-edit", new, "changes " + ", ".join(changed))
        except Exception as e:  # noqa: BLE001 - one bad file must not stop the folder
            record(name, "failed", detail=f"{type(e).__name__}: {e}")
    return rows
