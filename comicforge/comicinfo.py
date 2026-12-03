"""ComicInfo.xml read/write for CBZ files.

Output follows what ComicRack/Grimmory/Kavita read: no XML namespaces, UTF-8 with
declaration, only non-empty elements, ComicInfo.xml at the archive root.
Adapted from CLU core/comicinfo.py (GPL-3.0). See NOTICE.
"""
import os
import xml.etree.ElementTree as ET
import zipfile

try:  # parse untrusted XML safely when available
    import defusedxml.ElementTree as _SafeET
except ImportError:  # pragma: no cover
    _SafeET = ET

from . import archive

# Element order from the ComicInfo v2.1 schema; anything outside is dropped.
TAGS = [
    "Title", "Series", "Number", "Count", "Volume", "AlternateSeries",
    "AlternateNumber", "AlternateCount", "Summary", "Notes", "Year", "Month",
    "Day", "Writer", "Penciller", "Inker", "Colorist", "Letterer", "CoverArtist",
    "Editor", "Translator", "Publisher", "Imprint", "Genre", "Tags", "Web",
    "PageCount", "LanguageISO", "Format", "BlackAndWhite", "Manga", "Characters",
    "Teams", "Locations", "ScanInformation", "StoryArc", "StoryArcNumber",
    "SeriesGroup", "AgeRating", "CommunityRating", "MainCharacterOrTeam", "Review",
]
_INT_TAGS = {"Count", "Volume", "AlternateCount", "Year", "Month", "Day", "PageCount"}


def _text(value):
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v).strip() for v in value if str(v).strip())
    return str(value).strip()


def _clean(tag, value):
    val = _text(value)
    if not val:
        return ""
    if tag in _INT_TAGS:
        try:
            return str(int(float(val.lstrip("vV"))))
        except ValueError:
            return ""
    if tag == "Number":
        # whole numbers lose leading zeros; "12.1" and "12AU" stay as given
        if val.isdigit():
            return str(int(val))
        if val.endswith(".0") and val[:-2].isdigit():
            return str(int(val[:-2]))
    return val


def build_xml(fields):
    root = ET.Element("ComicInfo")
    for tag in TAGS:
        val = _clean(tag, fields.get(tag))
        if val:
            ET.SubElement(root, tag).text = val
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def parse_xml(data):
    try:
        root = _SafeET.fromstring(data)
    except ET.ParseError:
        return {}
    return {el.tag: (el.text or "").strip() for el in root if el.tag in TAGS}


def find_comicinfo(zf):
    for name in zf.namelist():
        if os.path.basename(name).lower() == "comicinfo.xml":
            return name
    return None


def read_comicinfo(cbz):
    with zipfile.ZipFile(cbz) as zf:
        name = find_comicinfo(zf)
        return parse_xml(zf.read(name)) if name else {}


def has_comicinfo(cbz):
    try:
        with zipfile.ZipFile(cbz) as zf:
            return find_comicinfo(zf) is not None
    except (zipfile.BadZipFile, OSError):
        return False


def has_comicinfo_safe(cbz):
    """has_comicinfo for a whole-library walk: any unreadable archive is simply untagged."""
    try:
        return has_comicinfo(cbz)
    except Exception:  # noqa: BLE001 - e.g. an unsupported or corrupt zip directory
        return False


def merge_fields(existing, fields, overwrite=True, clear=()):
    """The ComicInfo that writing would produce (without PageCount)."""
    merged = dict(existing)
    for tag in clear:
        merged.pop(tag, None)
    for tag, val in fields.items():
        if tag not in TAGS or not _clean(tag, val):
            continue
        if overwrite or not existing.get(tag):
            merged[tag] = _clean(tag, val) if tag in _INT_TAGS or tag == "Number" else val
    return merged


def validate_manual(fields):
    """Check hand-entered fields. Returns (to_set, to_clear); raises ValueError naming the field."""
    to_set, to_clear = {}, []
    for tag, raw in (fields or {}).items():
        if tag not in TAGS or tag == "PageCount":
            raise ValueError(f"{tag} is not an editable ComicInfo field")
        val = "" if raw is None else str(raw).strip()
        if len(val) > (20000 if tag in ("Summary", "Notes", "Review") else 2000):
            raise ValueError(f"{tag} is too long")
        if not val:
            to_clear.append(tag)
            continue
        if tag in _INT_TAGS:
            if not val.isdigit():
                raise ValueError(f"{tag} must be a whole number")
            n = int(val)
            if (tag == "Month" and not 1 <= n <= 12) or (tag == "Day" and not 1 <= n <= 31) \
                    or (tag in ("Year", "Volume") and not 1800 <= n <= 2200 and not (tag == "Volume" and n < 100)):
                raise ValueError(f"{tag} {n} is out of range")
        to_set[tag] = val
    return to_set, to_clear


def preview_comicinfo(cbz, fields, clear=()):
    """What write_comicinfo(cbz, fields, clear=clear) would store, without writing."""
    return merge_fields(read_comicinfo(cbz), fields, True, clear)


def write_comicinfo(cbz, fields, overwrite=True, scratch_dir=None, clear=()):
    """Write fields into the CBZ's root ComicInfo.xml, preserving every page.

    overwrite=True: given fields replace existing ones; fields not given are kept.
    overwrite=False: only blank fields are filled. Tags in clear are removed first.
    The archive is rebuilt to a temp file and swapped in only after it reopens
    and its page count matches.
    """
    with zipfile.ZipFile(cbz) as old:
        existing_name = find_comicinfo(old)
        existing = parse_xml(old.read(existing_name)) if existing_name else {}
        pages_before = sum(
            1 for n in old.namelist()
            if os.path.splitext(n)[1].lower() in archive.PAGE_IMAGE_EXTS
        )
        merged = merge_fields(existing, fields, overwrite, clear)
        merged["PageCount"] = pages_before
        xml = build_xml(merged)

        with archive.open_zip_for_write(cbz, scratch_dir=scratch_dir) as new:
            for item in old.infolist():
                if item.filename == existing_name:
                    continue
                new.writestr(item, old.read(item.filename))
            new.writestr("ComicInfo.xml", xml)

    with zipfile.ZipFile(cbz) as check:
        pages_after = sum(
            1 for n in check.namelist()
            if os.path.splitext(n)[1].lower() in archive.PAGE_IMAGE_EXTS
        )
        if pages_after != pages_before or find_comicinfo(check) is None:
            raise RuntimeError(f"verification failed after writing {cbz}")
    return merged
