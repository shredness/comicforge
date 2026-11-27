"""Configuration from the environment, with file-based secrets.

Any setting NAME can instead be supplied as NAME_FILE=/path/to/file (Docker
secrets mount at /run/secrets/...). When both are set the file wins, and a
NAME_FILE that cannot be read is an error rather than a silent fallback.

Secrets never appear in output: describe() reports only set / not set, and
redact() scrubs known secret values out of any text.
"""
import os
from urllib.parse import urlsplit

# Secret settings. Everything here is masked by redact() and describe().
SECRETS = ("METRON_API_TOKEN", "COMICVINE_API_KEY", "COMICFORGE_UI_PASSWORD")

# Community mirror of the ComicVine database (same source CLU uses). Needs no
# credentials. Override with COMICVINE_DUMP_URL.
DEFAULT_DUMP_URL = "https://localcv.nerdfirehurricane.com/localcv.zip"

USER_AGENT = "comicforge/0.1 (+https://github.com/shredness/comicforge)"


class ConfigError(Exception):
    pass


def get(name, default=""):
    """Value of NAME, or of the file named by NAME_FILE (which wins)."""
    path = os.environ.get(f"{name}_FILE", "").strip()
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                return f.read().strip()
        except OSError as e:
            raise ConfigError(f"{name}_FILE={path}: {e.strerror or e}") from None
    return os.environ.get(name, default).strip()


def source_of(name):
    if os.environ.get(f"{name}_FILE", "").strip():
        return "file"
    return "env" if os.environ.get(name, "").strip() else "unset"


def state_dir():
    return os.environ.get("COMICFORGE_STATE_DIR") or os.path.expanduser("~/.local/share/comicforge")


def cv_db_path():
    return os.environ.get("COMICFORGE_CV_DB") or os.path.join(state_dir(), "comicvine.db")


def _safe(fn):
    try:
        return fn()
    except ConfigError as e:
        return f"invalid: {e}"


def dump_url():
    """The dump URL. A bare host or host/path gets https://; only http(s) is accepted."""
    url = get("COMICVINE_DUMP_URL", DEFAULT_DUMP_URL) or DEFAULT_DUMP_URL
    if "://" not in url:
        url = "https://" + url.lstrip("/")
    if not url.lower().startswith(("http://", "https://")):
        raise ConfigError(f"COMICVINE_DUMP_URL must be an http(s) URL, got {url.split('://')[0]}://")
    if urlsplit(url).path in ("", "/"):          # bare host: use the mirror's usual file name
        url = url.rstrip("/") + "/localcv.zip"
    return url


def describe():
    """Non-secret summary of the effective configuration."""
    out = {
        "state_dir": state_dir(),
        "comicvine_db": cv_db_path(),
        "comicvine_dump_url": _safe(dump_url),
    }
    for name in SECRETS:
        out[name] = {"status": "set" if source_of(name) != "unset" else "not set",
                     "source": source_of(name)}
    return out


def redact(text):
    """Replace any configured secret value found in text with ***."""
    text = str(text)
    for name in SECRETS:
        try:
            val = get(name)
        except ConfigError:
            continue
        if len(val) >= 4:
            text = text.replace(val, "***")
    return text
