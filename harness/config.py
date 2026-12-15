import os
from dataclasses import dataclass

# Variables set in the real environment before start-up always win over .env.
_PROCESS_ENV = set(os.environ)
_cache: tuple[float | None, "Settings | None"] = (None, None)


@dataclass(frozen=True)
class Settings:
    secret: str
    sig_tolerance: int
    auth_disabled: bool
    db_path: str
    repo_url: str
    port: int
    public_url: str


def _read_dotenv(path: str = ".env") -> dict[str, str]:
    if not os.path.exists(path):
        return {}
    out = {}
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _load_dotenv(path: str = ".env") -> None:
    """Apply .env to os.environ; values from the real environment win."""
    for k, v in _read_dotenv(path).items():
        if k not in _PROCESS_ENV:
            os.environ[k] = v


def load() -> Settings:
    _load_dotenv()
    return Settings(
        secret=os.environ.get("VDH_SECRET", ""),
        sig_tolerance=int(os.environ.get("VDH_SIG_TOLERANCE", "300")),
        auth_disabled=os.environ.get("VDH_AUTH_DISABLED", "0") == "1",
        db_path=os.environ.get("VDH_DB_PATH", "data/harness.db"),
        repo_url=os.environ.get("VDH_REPO_URL", ""),
        port=int(os.environ.get("VDH_PORT", "8000")),
        public_url=os.environ.get("VDH_PUBLIC_URL", "").rstrip("/"),
    )


def current(path: str = ".env") -> Settings:
    """Settings, re-read whenever .env changes on disk (no restart needed for
    the secret, auth switch or repo_url; db_path and port need a restart)."""
    global _cache
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = None
    if _cache[1] is None or _cache[0] != mtime:
        _cache = (mtime, load())
    return _cache[1]
