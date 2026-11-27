#!/bin/sh
# Runs INSIDE the image. Proves the extractors are installed and the whole
# fix-names -> convert -> tag path works against a real archive (7z; there is no
# RAR writer in the image, so RAR extraction is covered by the tools' presence only).
set -eu
for t in unrar 7z unar lsar; do command -v "$t" >/dev/null || { echo "missing tool: $t"; exit 1; }; done

W=$(mktemp -d)
L="$W/lib/__Pub/Series"
mkdir -p "$W/pages" "$L"
for i in 001 002 003; do head -c 2048 /dev/urandom > "$W/pages/$i.jpg"; done

# Issue 1: a real 7z named .cbz.  Issue 2: a real RAR named .cbr, pages inside a
# wrapper folder.  Issue 3: a real RAR named .cbz.
( cd "$W/pages" && 7z a -t7z "$L/Issue 1.cbz" ./*.jpg >/dev/null )
python /scripts/make_rar.py "$L/Issue 2.cbr" --pages 3 --wrap Wrapper
# mode 040: the owner has no permissions on the extracted pages
python /scripts/make_rar.py "$L/Issue 3.cbz" --pages 3 --mode 40

# 1. dry run must change nothing
comicforge fix-names "$W/lib" | grep -q "2 mislabelled"
[ -f "$L/Issue 1.cbz" ] && [ -f "$L/Issue 3.cbz" ]

# 2. rename, then convert all three through the real extractors
comicforge fix-names "$W/lib" --run >/dev/null
[ -f "$L/Issue 1.cbr" ] && [ -f "$L/Issue 3.cbr" ]
comicforge convert "$W/lib" --run
for n in 1 2 3; do
  [ -f "$L/Issue $n.cbz" ]
  [ ! -f "$L/Issue $n.cbr" ]
done
python - "$L" <<'PY'
import sys, zipfile
for n in (1, 2, 3):
    z = zipfile.ZipFile(f"{sys.argv[1]}/Issue {n}.cbz")
    assert z.testzip() is None
    names = sorted(z.namelist())
    assert len(names) == 3 and all(x.endswith(".jpg") and "/" not in x for x in names), (n, names)
PY

# 3. tag and read back
comicforge tag "$L/Issue 1.cbz" --set Series=Smoke --set Number=007 --run >/dev/null
comicforge info "$L/Issue 1.cbz" | grep -q '"Series": "Smoke"'
comicforge info "$L/Issue 1.cbz" | grep -q '"PageCount": "3"'
# 4. web UI: refuses to start unauthenticated, then serves with a password
if COMICFORGE_UI_PASSWORD= timeout 5 comicforge serve --library "$W/lib" --port 8099 2>/dev/null; then
  echo "serve started without a password"; exit 1
fi
COMICFORGE_UI_PASSWORD=smoke-pass comicforge serve --library "$W/lib" --port 8099 >/dev/null 2>&1 &
SRV=$!
python - <<'PY'
import base64, json, time, urllib.error, urllib.request
base = "http://127.0.0.1:8099"
for _ in range(50):
    try:
        urllib.request.urlopen(base + "/healthz", timeout=1)
        break
    except OSError:
        time.sleep(0.2)
else:
    raise SystemExit("ui did not start")
try:
    urllib.request.urlopen(base + "/api/status", timeout=3)
    raise SystemExit("status served without auth")
except urllib.error.HTTPError as e:
    assert e.code == 401
auth = "Basic " + base64.b64encode(b"u:smoke-pass").decode()
d = json.load(urllib.request.urlopen(urllib.request.Request(base + "/api/status", headers={"Authorization": auth}), timeout=3))
assert d["tools"] == {"unrar": True, "7z": True, "unar": True}, d["tools"]
assert d["library"]["writable"], d["library"]
assert "smoke-pass" not in json.dumps(d)
PY
kill $SRV
echo "smoke ok"
