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

## Docker
Every push to `main` runs tests (Python 3.10/3.12/3.13), builds the image, smoke-tests it under the same restrictions as `compose.yaml` (non-root, read-only root, no capabilities), and publishes `ghcr.io/shredness/comicforge:latest` plus a `:<sha>` tag. Pull requests run the same checks without publishing.

The image bundles `unrar`, `7z` and `unar`. Run it as a one-shot tool (dry run unless `--run`):

```
export COMICS_DIR=/path/to/comics SCRATCH_DIR=/path/to/local/scratch
docker compose run --rm comicforge fix-names /data
docker compose run --rm comicforge convert /data --run
```

`SCRATCH_DIR` should be a local disk, not the data mount. Extraction and zip assembly happen there. Default user is `99:100` (OMV `nobody:users`); override with `PUID`/`PGID`.

GHCR packages from a private repo are private: add `ghcr.io` as a registry with a token that has `read:packages`, or change the package visibility.

## Roadmap
ComicVine SQLite dump sync, Metron client, matcher, `run` command for the full sequence.
