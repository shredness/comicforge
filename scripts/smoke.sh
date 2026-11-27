#!/bin/sh
# Runs INSIDE the image. Proves the extractors are installed and the whole
# fix-names -> convert -> tag path works against a real archive (7z; there is no
# RAR writer in the image, so RAR extraction is covered by the tools' presence only).
set -eu
for t in unrar 7z unar lsar; do command -v "$t" >/dev/null || { echo "missing tool: $t"; exit 1; }; done

W=$(mktemp -d)
mkdir -p "$W/pages" "$W/lib/__Pub/Series"
for i in 001 002 003; do head -c 2048 /dev/urandom > "$W/pages/$i.jpg"; done
( cd "$W/pages" && 7z a -t7z "$W/lib/__Pub/Series/Issue 1.cbz" ./*.jpg >/dev/null )

# 1. dry run must change nothing
comicforge fix-names "$W/lib" | grep -q "1 mislabelled"
[ -f "$W/lib/__Pub/Series/Issue 1.cbz" ]

# 2. rename, then convert
comicforge fix-names "$W/lib" --run >/dev/null
[ -f "$W/lib/__Pub/Series/Issue 1.cbr" ]
comicforge convert "$W/lib" --run
[ -f "$W/lib/__Pub/Series/Issue 1.cbz" ]
[ ! -f "$W/lib/__Pub/Series/Issue 1.cbr" ]
python - "$W/lib/__Pub/Series/Issue 1.cbz" <<'PY'
import sys, zipfile
z = zipfile.ZipFile(sys.argv[1])
assert z.testzip() is None
assert sorted(z.namelist()) == ["001.jpg", "002.jpg", "003.jpg"], z.namelist()
PY

# 3. tag and read back
comicforge tag "$W/lib/__Pub/Series/Issue 1.cbz" --set Series=Smoke --set Number=007 >/dev/null
comicforge info "$W/lib/__Pub/Series/Issue 1.cbz" | grep -q '"Series": "Smoke"'
comicforge info "$W/lib/__Pub/Series/Issue 1.cbz" | grep -q '"PageCount": "3"'
echo "smoke ok"
