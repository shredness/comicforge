import os
import zipfile

import pytest

from comicforge import cli, comicinfo, cvdb, parse
from test_cvdb import build_db, config


@pytest.mark.parametrize("name,series,number,year", [
    ("Binary 001 (2025).cbz", "Binary", "1", 2025),
    ("Binary 001 (2025) (Digital) (Zone-Empire).cbz", "Binary", "1", 2025),
    ("Binary #12 (of 12) (2025).cbz", "Binary", "12", 2025),
    ("Binary 012 of 12 (2025).cbz", "Binary", "12", 2025),
    ("Batman_-_The_Long_Halloween_003_(1996).cbr", "Batman - The Long Halloween", "3", 1996),
    ("Batman - 003 - The Joker Returns (1996).cbz", "Batman", "3", 1996),
    ("Batman 003 The Joker Returns.cbz", "Batman", "3", None),
    ("X-Men v2 012 (1992).cbz", "X-Men", "12", 1992),
    ("X-Men Vol. 2 #12 (1992).cbz", "X-Men", "12", 1992),
    ("Amazing Spider-Man 012.1 (2014).cbz", "Amazing Spider-Man", "12.1", 2014),
    ("Uncanny X-Men 012AU (1993).cbz", "Uncanny X-Men", "12AU", 1993),
    ("Spider-Man 2099 001 (1992).cbz", "Spider-Man 2099", "1", 1992),
    ("Spider-Man 2099.cbz", "Spider-Man 2099", None, None),
    ("Action Comics 1000 (2018).cbz", "Action Comics", "1000", 2018),
    ("Fantastic Four Annual 003 (1965).cbz", "Fantastic Four Annual", "3", 1965),
    ("Saga Issue 5.cbz", "Saga", "5", None),
    ("Saga No. 5 (2012).cbz", "Saga", "5", 2012),
    ("The Walking Dead 007 [2004].cbz", "The Walking Dead", "7", 2004),
    ("Maus.cbz", "Maus", None, None),
    ("Watchmen (1986).cbz", "Watchmen", None, 1986),
    ("Watchmen 1986.cbz", "Watchmen", None, 1986),
    ("Berserk 1st Edition.cbz", "Berserk 1st Edition", None, None),
])
def test_filename_styles(name, series, number, year):
    p = parse.parse_name(name)
    assert (p.series, p.number, p.year) == (series, number, year), p


def test_count_and_volume_recorded():
    p = parse.parse_name("Binary 003 (of 6) (2025).cbz")
    assert (p.number, p.count, p.year) == ("3", 6, 2025)
    assert parse.parse_name("X-Men v2 012.cbz").volume == 2


def test_folder_supplies_series_and_year_for_bare_numbers():
    p = parse.parse_path("/data/__Marvel/Binary/2025 Binary/001.cbz")
    assert (p.series, p.number, p.year, p.series_from, p.year_from, p.confidence) == \
        ("Binary", "1", 2025, "folder", "folder", "medium")


def test_file_wins_over_folder_and_file_year_wins():
    p = parse.parse_path("/data/__Image/Series/2020 Other/Binary 003 (2025).cbz")
    assert (p.series, p.year, p.series_from, p.year_from, p.confidence) == ("Binary", 2025, "file", "file", "high")


def test_folder_year_suffix_form():
    assert parse.folder_hint("/data/__DC/Batman/Batman (2016)/x.cbz") == ("Batman", 2016)


def test_underscore_folders_are_containers_not_series():
    assert parse.folder_hint("/data/___Misc/x.cbz") == ("", None)
    assert parse.folder_hint("/data/__Marvel/x.cbz") == ("", None)
    p = parse.parse_path("/data/___Misc/Maus.cbz")
    assert p.series == "Maus" and p.number is None and p.confidence == "low"


def test_generic_names_fall_back_to_folder():
    p = parse.parse_path("/lib/__DC/Batman/Issue 5.cbz")
    assert (p.series, p.number, p.series_from) == ("Batman", "5", "folder")


def test_unparseable_is_none_confidence():
    assert parse.parse_path("/data/___Misc/(2020).cbz").confidence == "none"


# ---- one-shots in the matcher --------------------------------------------

@pytest.fixture
def db(env):
    os.makedirs(env, exist_ok=True)
    build_db(config.cv_db_path(), extra_volumes=[(20, "Maus", "", 1986, 1, 1)])
    import sqlite3
    c = sqlite3.connect(config.cv_db_path())
    c.execute("INSERT INTO cv_issue VALUES (300,20,'A Survivor''s Tale','1','1986-01-01','','<p>Holocaust memoir.</p>',"
              "'','','[]','[]','[]','[]','[]','')")
    c.commit()
    c.close()
    return config.cv_db_path()


def test_one_shot_without_number_matches_single_issue_volume(db):
    res = cvdb.match("Maus", None)
    assert res["status"] == "matched" and res["issue"]["id"] == 300


def test_no_number_on_a_long_series_is_not_guessed(db):
    res = cvdb.match("Binary", None, year=2025)
    assert res["status"] == "no-issue" and "not a one-shot" in res["detail"]


# ---- tag-library -----------------------------------------------------------

def lib(tmp_path):
    root = tmp_path / "lib"
    layout = {
        "__Image/Binary/2025 Binary/Binary 001 (2025).cbz": 3,
        "__Image/Binary/2025 Binary/002.cbz": 3,                  # series+year from folder
        "___Misc/Maus.cbz": 2,                                    # one-shot, underscore folder
        "__DC/Batman/Batman 001.cbz": 3,                          # ambiguous
        "__DC/Nothing/Nothing 001.cbz": 3,                        # no volume
        "__Image/Binary/2025 Binary/Binary 099 (2025).cbz": 3,    # no issue
        ".hidden/Binary 001.cbz": 3,                              # dot-hidden: skipped entirely
    }
    for rel, pages in layout.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w") as zf:
            for i in range(pages):
                zf.writestr(f"{i}.jpg", b"x")
    with zipfile.ZipFile(root / "__Image/Binary/2025 Binary/Old.cbz", "w") as zf:   # already tagged
        zf.writestr("0.jpg", b"x")
        zf.writestr("ComicInfo.xml", b"<ComicInfo><Series>Keep</Series></ComicInfo>")
    (root / "__Image/Binary/2025 Binary/Issue 3.cbr").write_bytes(b"Rar!\x1a\x07\x00")
    return root


def test_tag_library_dry_run_changes_nothing_and_reports(db, tmp_path, capsys):
    root = lib(tmp_path)
    report = tmp_path / "r.tsv"
    assert cli.main(["tag-library", str(root), "--report", str(report)]) == 0
    out = capsys.readouterr().out
    assert '"would-tag": 3' in out and "dry run" in out
    assert not comicinfo.has_comicinfo(str(root / "___Misc/Maus.cbz"))
    text = report.read_text()
    assert "ambiguous" in text and "no-volume" in text and "no-issue" in text
    assert "needs-convert" in text and "skipped-has-comicinfo" in text
    assert ".hidden" not in text


def test_tag_library_run_tags_only_confident_matches(db, tmp_path):
    root = lib(tmp_path)
    assert cli.main(["tag-library", str(root), "--run"]) == 0
    b1 = comicinfo.read_comicinfo(str(root / "__Image/Binary/2025 Binary/Binary 001 (2025).cbz"))
    assert b1["Series"] == "Binary" and b1["Number"] == "1" and b1["Writer"] == "Alice A"
    b2 = comicinfo.read_comicinfo(str(root / "__Image/Binary/2025 Binary/002.cbz"))
    assert b2["Number"] == "2"                                    # number from filename, series from folder
    maus = comicinfo.read_comicinfo(str(root / "___Misc/Maus.cbz"))
    assert maus["Series"] == "Maus" and maus["Title"].startswith("A Survivor")
    assert not comicinfo.has_comicinfo(str(root / "__DC/Batman/Batman 001.cbz"))
    assert not comicinfo.has_comicinfo(str(root / "__DC/Nothing/Nothing 001.cbz"))
    assert not comicinfo.has_comicinfo(str(root / "__Image/Binary/2025 Binary/Binary 099 (2025).cbz"))
    assert comicinfo.read_comicinfo(str(root / "__Image/Binary/2025 Binary/Old.cbz"))["Series"] == "Keep"
    assert not comicinfo.has_comicinfo(str(root / ".hidden/Binary 001.cbz"))


def test_retag_overwrites_existing(db, tmp_path):
    root = lib(tmp_path)
    old = root / "__Image/Binary/2025 Binary/Binary 001 (2025).cbz"
    comicinfo.write_comicinfo(str(old), {"Series": "Wrong", "Number": "1"})
    cli.main(["tag-library", str(root), "--run"])
    assert comicinfo.read_comicinfo(str(old))["Series"] == "Wrong"        # skipped by default
    cli.main(["tag-library", str(root), "--run", "--retag"])
    assert comicinfo.read_comicinfo(str(old))["Series"] == "Binary"


def test_parse_command_lists_and_counts(tmp_path, capsys):
    root = lib(tmp_path)
    assert cli.main(["parse", str(root), "--only", "low", "none"]) == 0
    cap = capsys.readouterr()
    assert "Maus" in cap.out and "Binary 001" not in cap.out
    assert '"high"' in cap.err


# ---- real names from the library -------------------------------------------

@pytest.mark.parametrize("name,series,number,year", [
    ("24 Panels (2018) (Digital) (DR & Quinch-Empire).cbr", "24 Panels", None, 2018),
    ("Apocalypse Al Vol 1 TPB (2014) (Digital) (DR & Quinch-Empire).cbr", "Apocalypse Al", None, 2014),
    ("Dancer (2012) TPB (Zone-Empire).cbr", "Dancer", None, 2012),
    ("America's Got Powers TPB (2014) (Digital) (DR & Quinch-Empire).cbr", "America's Got Powers", None, 2014),
    ("Economix GN (2012) (Digital) (Vee-Empire).cbz", "Economix", None, 2012),
    ("Astronauts In Trouble 010(2016)(Digital)(TLK-EMPIRE-HD).cbr", "Astronauts In Trouble", "10", 2016),
    ("Infinite Vacation 03 (of 05) (2011) (digital-Empire).cbz", "Infinite Vacation", "3", 2011),
    ("After the Cape 01 (of 03) [Image] (2007) (Digital) (G85-Empire).cbr", "After the Cape", "1", 2007),
    ("Neonomicon 01 (of 04) (2010) (2 covers) (Minutemen-DTermined).cbz", "Neonomicon", "1", 2010),
    ("Our Love is Real 001 (2011) (1650px) (Empire-Zone).cbz", "Our Love is Real", "1", 2011),
    ("Fashion Beast 010 (of 10) (2013) (Minutemen-Resin).cbz", "Fashion Beast", "10", 2013),
    ("Promethea 032 (Number Order).cbz", "Promethea", "32", None),
    ("Monstress 063 (2026) (Series) (Image Comics) (Digital) (LeDuch-DCP).cbz", "Monstress", "63", 2026),
])
def test_real_library_names(name, series, number, year):
    p = parse.parse_name(name)
    assert (p.series, p.number, p.year) == (series, number, year), p


def test_subtitle_alternative_offered():
    p = parse.parse_name("Blue Estate - The Graphic Novel (2014) (digital) (Son of Ultron-Empire).cbr")
    assert p.series == "Blue Estate - The Graphic Novel" and p.alts == ["Blue Estate"]


def test_bare_year_folder_is_a_year_hint_not_a_series():
    assert parse.folder_hint("/data/__Image/Monstress/2015/x.cbz") == ("Monstress", 2015)
    assert parse.folder_hint("/data/__Image/Lady Mechanika/2026 The Mechanical Menagerie/x.cbz") == \
        ("The Mechanical Menagerie", 2026)
    p = parse.parse_path("/data/__Image/Monstress/2015/Monstress 063 (2026) (Digital).cbz")
    assert (p.series, p.number, p.year, p.folder_year) == ("Monstress", "63", 2026, 2015)


# ---- cvinfo / series.json hints ---------------------------------------------

def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_cvinfo_and_series_json_supply_volume_ids(tmp_path):
    root = tmp_path / "lib"
    write(root / "_Alan Moore/Unearthing/cvinfo", "https://comicvine.gamespot.com/unearthing/4050-93080/\n")
    write(root / "_Alan Moore/Miracleman/2022 The Silver Age/cvinfo",
          "https://comicvine.gamespot.com/miracleman-the-silver-age/4050-145578/\nseries_id: 6833\n")
    write(root / "_Alan Moore/Promethea/series.json", '{"metadata": {"comicid": "777", "metron_id": 55}}')
    f = lambda rel: str(root / rel)  # noqa: E731
    assert parse.volume_hint(f("_Alan Moore/Unearthing/Unearthing.cbz"))["cv"] == 93080
    h = parse.volume_hint(f("_Alan Moore/Miracleman/2022 The Silver Age/x.cbz"))
    assert (h["cv"], h["metron"]) == (145578, 6833)
    h = parse.volume_hint(f("_Alan Moore/Promethea/Promethea 001.cbz"))
    assert (h["cv"], h["metron"]) == (777, 55)
    # a sibling or parent folder never inherits another series' hint
    assert parse.volume_hint(f("_Alan Moore/Miracleman/1990 The Golden Age/x.cbz"))["cv"] is None


def test_cvinfo_in_a_container_folder_is_ignored(tmp_path):
    root = tmp_path / "lib"
    write(root / "___Misc/cvinfo", "https://comicvine.gamespot.com/volume/4050-58025/\nstart_year: 1994\n")
    write(root / "___Misc/Akira/cvinfo", "https://comicvine.gamespot.com/akira/4050-111/\n")
    assert parse.volume_hint(str(root / "___Misc/Maus.cbz"))["cv"] is None
    assert parse.volume_hint(str(root / "___Misc/Akira/Akira 01.cbz"))["cv"] == 111


def test_disagreeing_cvinfo_and_series_json_is_a_conflict(tmp_path):
    d = tmp_path / "lib/Series"
    write(d / "cvinfo", "https://comicvine.gamespot.com/x/4050-1/")
    write(d / "series.json", '{"metadata": {"comicid": 2}}')
    assert parse.volume_hint(str(d / "a.cbz"))["conflict"] is True


def test_tag_library_uses_cvinfo_over_name_guessing(db, tmp_path):
    root = tmp_path / "lib"
    # "Binary" is exact-unique here, but the filename is useless: the hint carries it.
    make = lambda rel: (root / rel).parent.mkdir(parents=True, exist_ok=True) or \
        zipfile.ZipFile(root / rel, "w").writestr("0.jpg", b"x")  # noqa: E731
    write(root / "__Image/Weird Folder/cvinfo", "https://comicvine.gamespot.com/binary/4050-10/\n")
    make("__Image/Weird Folder/Binary - 002 (2025).cbz")
    # hint disagrees with the filename's series -> refuse rather than mis-tag
    write(root / "__Image/Other/cvinfo", "https://comicvine.gamespot.com/binary/4050-10/\n")
    make("__Image/Other/Totally Different Series 001.cbz")
    # a cvinfo in a container folder must not tag everything beneath it
    write(root / "___Misc/cvinfo", "https://comicvine.gamespot.com/volume/4050-10/\n")
    make("___Misc/Maus.cbz")
    assert cli.main(["tag-library", str(root), "--run"]) == 0
    ok = comicinfo.read_comicinfo(str(root / "__Image/Weird Folder/Binary - 002 (2025).cbz"))
    assert ok["Series"] == "Binary" and ok["Number"] == "2"
    assert not comicinfo.has_comicinfo(str(root / "__Image/Other/Totally Different Series 001.cbz"))
    maus = comicinfo.read_comicinfo(str(root / "___Misc/Maus.cbz"))
    assert maus["Series"] == "Maus"                    # matched by its own name, not by ___Misc/cvinfo


def test_folder_start_year_disambiguates_same_named_volumes(db, tmp_path):
    root = tmp_path / "lib"
    p = root / "__DC/Batman/2016/Batman 001 (2016).cbz"
    p.parent.mkdir(parents=True)
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("0.jpg", b"x")
    assert cli.main(["tag-library", str(root), "--run"]) == 0
    assert comicinfo.read_comicinfo(str(p))["Volume"] == "2016"


def test_subtitle_alt_is_tried_when_full_name_has_no_volume(db, tmp_path):
    root = tmp_path / "lib"
    p = root / "__Image/Binary - The Graphic Novel 001 (2025).cbz"
    p.parent.mkdir(parents=True)
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("0.jpg", b"x")
    assert cli.main(["tag-library", str(root), "--run"]) == 0
    assert comicinfo.read_comicinfo(str(p))["Series"] == "Binary"


def test_scan_reports_metadata_state(tmp_path):
    import zipfile
    from comicforge import comicinfo, parse
    def cbz(p, xml=None):
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("1.jpg", b"x")
            if xml is not None:
                z.writestr("ComicInfo.xml", xml)
    cbz(tmp_path / "Plain 001.cbz")
    cbz(tmp_path / "Tagged 001.cbz")
    comicinfo.write_comicinfo(str(tmp_path / "Tagged 001.cbz"),
                              {"Series": "Tagged", "Number": "1", "Notes": "[Issue ID 4000-1] urn:comicvine:4000-1"})
    cbz(tmp_path / "Other 001.cbz")
    comicinfo.write_comicinfo(str(tmp_path / "Other 001.cbz"), {"Title": "x"})
    (tmp_path / "Old 001.cbr").write_bytes(b"Rar!\x1a\x07\x00")
    (tmp_path / "Broken 001.cbz").write_bytes(b"not a zip")
    rows = {r["path"]: r for r in parse.scan(str(tmp_path))}
    assert rows["Plain 001.cbz"]["status"] == "untagged"
    assert rows["Tagged 001.cbz"]["status"] == "tagged" and rows["Tagged 001.cbz"]["tagged_by"] == "comicvine"
    assert rows["Tagged 001.cbz"]["tagged_series"] == "Tagged"
    assert rows["Other 001.cbz"]["tagged_by"] == "other" and "missing Series" in rows["Other 001.cbz"]["detail"]
    assert rows["Old 001.cbr"]["status"] == "needs-convert"
    assert rows["Broken 001.cbz"]["status"] == "unreadable"
    assert rows["Plain 001.cbz"]["name"] == "high"


def test_pin_folder_writes_updates_and_refuses(tmp_path):
    import pytest
    from comicforge import parse
    d = tmp_path / "Binary"
    d.mkdir()
    parse.pin_folder(str(d), "comicvine", 10)
    assert parse._read_hint(str(d))["cv"] == 10
    parse.pin_folder(str(d), "metron", 5)                 # adds Metron, keeps ComicVine
    h = parse._read_hint(str(d))
    assert h["cv"] == 10 and h["metron"] == 5
    parse.pin_folder(str(d), "comicvine", 10)             # same series again is fine
    with pytest.raises(parse.PinError, match="already pinned"):
        parse.pin_folder(str(d), "comicvine", 11)
    c = tmp_path / "___Misc"
    c.mkdir()
    with pytest.raises(parse.PinError, match="container"):
        parse.pin_folder(str(c), "comicvine", 10)


def test_foreign_cvinfo_still_guarded_but_own_pin_trusted(tmp_path, env):
    import os
    from comicforge import config, parse, tagging
    from test_cvdb import build_db, make_cbz
    os.makedirs(env, exist_ok=True)
    build_db(config.cv_db_path())
    a, b = tmp_path / "A", tmp_path / "B"
    for d in (a, b):
        d.mkdir()
        make_cbz(str(d / "Weird Title 001.cbz"))
    (a / "cvinfo").write_text("https://comicvine.gamespot.com/x/4050-10/\n")        # e.g. left by Mylar
    parse.pin_folder(str(b), "comicvine", 10)
    assert tagging.tag_tree(str(a))[1] == {"volume-mismatch": 1}
    assert tagging.tag_tree(str(b))[1] == {"would-tag": 1}


def test_cvinfo_does_not_reach_through_named_subfolders(tmp_path):
    from comicforge import parse
    bat = tmp_path / "Batman"
    for sub in ("Batman (2016)/2016", "Detective Comics", "Batman (2016)/Vol 2"):
        (bat / sub).mkdir(parents=True)
    (bat / "cvinfo").write_text("https://comicvine.gamespot.com/x/4050-1/\n")
    loose = str(bat / "Batman 001.cbz")
    nested = str(bat / "Detective Comics" / "Detective Comics 001.cbz")
    deep = str(bat / "Batman (2016)" / "2016" / "Batman 001.cbz")
    assert parse.volume_hint(loose)["cv"] == 1                       # its own folder: applies
    h = parse.volume_hint(nested)
    assert h["cv"] is None and "Detective Comics/" in h["ignored"]
    assert parse.volume_hint(deep)["cv"] is None                     # passes through "Batman (2016)"
    (bat / "Batman (2016)" / "cvinfo").write_text("https://comicvine.gamespot.com/x/4050-2/\n")
    assert parse.volume_hint(deep)["cv"] == 2                         # 2016/ is a split folder
    assert parse.volume_hint(str(bat / "Batman (2016)" / "Vol 2" / "x.cbz"))["cv"] == 2


def test_split_folder_names():
    from comicforge import parse
    for ok in ("2015", "2025 Series", "2016-2018", "2019 - present", "(2016)", "Vol 2", "v3", "Volume 12"):
        assert parse.is_split_folder(ok), ok
    for no in ("Batman", "Detective Comics", "Batman (2016)", "2025 Binary", "Covers"):
        assert not parse.is_split_folder(no), no


def test_pin_refuses_folder_holding_other_series(tmp_path):
    import pytest
    from comicforge import parse
    bat = tmp_path / "Batman"
    (bat / "Detective Comics").mkdir(parents=True)
    (bat / "2016").mkdir()
    with pytest.raises(parse.PinError, match="Detective Comics"):
        parse.pin_folder(str(bat), "comicvine", 1)
    only_years = tmp_path / "Monstress"
    (only_years / "2015").mkdir(parents=True)
    parse.pin_folder(str(only_years), "comicvine", 1)               # year splits are fine


def test_check_comics_reports_folder_pin(tmp_path):
    import zipfile
    from comicforge import parse
    def cbz(p):
        p.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("1.jpg", b"x")
    cbz(tmp_path / "Batman" / "Detective Comics" / "Detective Comics 001.cbz")
    cbz(tmp_path / "Monstress" / "Monstress 001.cbz")
    cbz(tmp_path / "Plain" / "Plain 001.cbz")
    (tmp_path / "Batman" / "cvinfo").write_text("4050-1\n")
    parse.pin_folder(str(tmp_path / "Monstress"), "comicvine", 7)
    rows = {r["path"].split("/")[0]: r for r in parse.scan(str(tmp_path))}
    assert rows["Batman"]["series_id"] == "ignored" and "more than one series" in rows["Batman"]["detail"]
    assert rows["Monstress"]["series_id"] == "pinned"
    assert rows["Plain"]["series_id"] == ""


def test_series_json_gets_the_same_scope(tmp_path):
    import json
    import zipfile
    from comicforge import parse
    bat = tmp_path / "Batman"
    (bat / "Detective Comics").mkdir(parents=True)
    (bat / "series.json").write_text(json.dumps({"metadata": {"comicid": 796}}))
    h = parse.volume_hint(str(bat / "Detective Comics" / "Detective Comics 001.cbz"))
    assert h["cv"] is None and h["ignored"].startswith("series.json in Batman/")
    assert parse.volume_hint(str(bat / "Batman 001.cbz"))["cv"] == 796
    with zipfile.ZipFile(bat / "Batman 001.cbz", "w") as z:
        z.writestr("1.jpg", b"x")
    row = [r for r in parse.scan(str(tmp_path)) if r["path"].endswith("Batman 001.cbz")][0]
    assert row["series_id"] == "series.json"
