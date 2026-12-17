import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def data_dir() -> Path:
    """Working files: VDH_DATA_DIR, else the sandbox's SIMHOURS_WORKDIR, else ./data."""
    d = os.environ.get("VDH_DATA_DIR") or os.environ.get("SIMHOURS_WORKDIR")
    return Path(d) if d else ROOT / "data"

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


_FROM_DOTENV: dict[str, str] = {}


def _load_dotenv(path: str = ".env") -> None:
    """Apply .env to os.environ. Values from the real environment win, and so does
    anything set at runtime by someone else: only values .env itself put there are
    refreshed when the file changes."""
    for k, v in _read_dotenv(path).items():
        if k in _PROCESS_ENV:
            continue
        if k in os.environ and os.environ[k] != _FROM_DOTENV.get(k):
            continue
        os.environ[k] = v
        _FROM_DOTENV[k] = v


def load() -> Settings:
    _load_dotenv()
    data_dir().mkdir(parents=True, exist_ok=True)
    return Settings(
        secret=os.environ.get("VDH_SECRET", ""),
        sig_tolerance=int(os.environ.get("VDH_SIG_TOLERANCE", "300")),
        auth_disabled=os.environ.get("VDH_AUTH_DISABLED", "0") == "1",
        db_path=os.environ.get("VDH_DB_PATH") or str(data_dir() / "harness.db"),
        repo_url=os.environ.get("VDH_REPO_URL", ""),
        port=int(os.environ.get("PORT") or os.environ.get("VDH_PORT") or "8000"),   # the platform's PORT wins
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
