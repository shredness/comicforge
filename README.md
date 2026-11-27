# comicforge

Headless CBR/RAR/7z → CBZ conversion and ComicInfo.xml tagging for a self-hosted comic library. No web UI, no accounts, no library database. Private use.

Derived in part from [CLU](https://github.com/allaboutduncan/clu-comics) (GPL-3.0). See `NOTICE`.

## Requirements
Python 3.10+, `defusedxml`, and one of `unrar` / `7z` / `unar` on the PATH.

## Commands
Anything that changes files is a dry run unless `--run` is passed.

```
comicforge fix-names PATH              # list .cbz files that are really RAR/7z
comicforge fix-names PATH --run        # rename them to .cbr
comicforge convert PATH                # list what would convert
comicforge convert PATH --run --scratch /tmp
comicforge info FILE.cbz               # print ComicInfo fields as JSON
comicforge tag FILE.cbz --set Series=Binary --set Number=1 [--fill-blank]
```

Conversion is all-or-nothing and the original is deleted only after the new CBZ reopens, passes a CRC test, and has at least as many pages as the source. Only dot-hidden names are skipped; folders starting with `_` are always included.

## Roadmap
ComicVine SQLite dump sync, Metron client, matcher, `run` command for the full sequence.
