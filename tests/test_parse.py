import os
import zipfile

import pytest

from comicforge import cli, comicinfo, cvdb, parse
from test_cvdb import build_db, config, env, make_cbz  # noqa: F401  (fixtures)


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
