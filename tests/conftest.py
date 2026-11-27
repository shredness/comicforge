import pytest


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated state dir and no secrets in the environment."""
    state = tmp_path / "state"
    monkeypatch.setenv("COMICFORGE_STATE_DIR", str(state))
    monkeypatch.delenv("COMICFORGE_CV_DB", raising=False)
    for k in ("METRON_API_TOKEN", "METRON_API_TOKEN_FILE", "COMICVINE_API_KEY", "COMICVINE_API_KEY_FILE"):
        monkeypatch.delenv(k, raising=False)
    return state
