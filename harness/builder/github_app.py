"""The harness's own GitHub identity: a GitHub App installed on an organization.

With these set (in .env, never committed):

    VDH_GH_APP_ID        the App's numeric id
    VDH_GH_APP_KEY_FILE  path to the App's private key (.pem), kept outside the repository
    VDH_GH_ORG           the organization the App is installed on

the harness signs in as the App (a JWT signed with the key, exchanged for a one-hour
installation token), creates each product's repository in the organization, pushes its
commits there and opens its issues there. Commits carry the App's bot identity
(<slug>[bot]), so GitHub shows the App, not a person, as their author.

No personal credential is involved: the key belongs to the App, and the App can only touch
the organization it is installed on.
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

log = logging.getLogger("vdh.github")
API = "https://api.github.com"
_HDR = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}


@dataclass
class _Token:
    value: str = ""
    expires: float = 0.0


class GitHubApp:
    def __init__(self, app_id: str, key_pem: str, org: str):
        self.app_id, self.key_pem, self.org = app_id, key_pem, org
        self._token = _Token()
        self._installation: int | None = None
        self._identity: tuple[str, str] | None = None

    # ---- auth --------------------------------------------------------
    def _jwt(self) -> str:
        import jwt  # PyJWT with cryptography
        now = int(time.time())
        return jwt.encode({"iat": now - 60, "exp": now + 540, "iss": str(self.app_id)},
                          self.key_pem, algorithm="RS256")

    def _app_get(self, path: str) -> dict:
        r = httpx.get(API + path, headers={**_HDR, "Authorization": f"Bearer {self._jwt()}"}, timeout=20)
        r.raise_for_status()
        return r.json()

    def token(self) -> str:
        """An installation token, refreshed ten minutes before it expires."""
        if self._token.value and time.time() < self._token.expires - 600:
            return self._token.value
        if self._installation is None:
            self._installation = int(self._app_get(f"/orgs/{self.org}/installation")["id"])
        r = httpx.post(f"{API}/app/installations/{self._installation}/access_tokens",
                       headers={**_HDR, "Authorization": f"Bearer {self._jwt()}"}, timeout=20)
        r.raise_for_status()
        self._token = _Token(r.json()["token"], time.time() + 3600)
        return self._token.value

    def _h(self) -> dict:
        return {**_HDR, "Authorization": f"Bearer {self.token()}"}

    # ---- identity ----------------------------------------------------
    def identity(self) -> tuple[str, str]:
        """(name, email) that GitHub links to the App's bot account."""
        if self._identity is None:
            slug = self._app_get("/app")["slug"]
            bot = f"{slug}[bot]"
            uid = httpx.get(f"{API}/users/{bot}", headers=_HDR, timeout=20).json().get("id")
            self._identity = (bot, f"{uid}+{bot}@users.noreply.github.com")
        return self._identity

    # ---- repositories and issues --------------------------------------
    def ensure_repo(self, name: str, description: str = "") -> str:
        """Create <org>/<name> if it does not exist; returns its html url."""
        r = httpx.get(f"{API}/repos/{self.org}/{name}", headers=self._h(), timeout=20)
        if r.status_code == 200:
            return r.json()["html_url"]
        r = httpx.post(f"{API}/orgs/{self.org}/repos", headers=self._h(), timeout=30,
                       json={"name": name, "private": True, "has_issues": True, "auto_init": False,
                             "description": description[:300]})
        if r.status_code >= 300:
            raise RuntimeError(f"create repo {self.org}/{name}: {r.status_code} {r.text[:200]}")
        log.info("created repository %s/%s", self.org, name)
        return r.json()["html_url"]

    def push_url(self, name: str) -> str:
        """A push URL with a fresh token. Never log it."""
        return f"https://x-access-token:{self.token()}@github.com/{self.org}/{name}.git"

    def open_issue(self, name: str, title: str, body: str, labels: list[str] | None = None) -> tuple[int, str]:
        r = httpx.post(f"{API}/repos/{self.org}/{name}/issues", headers=self._h(), timeout=20,
                       json={"title": title, "body": body, "labels": labels or []})
        r.raise_for_status()
        return int(r.json()["number"]), r.json().get("html_url", "")

    def close_issue(self, name: str, n: int, note: str) -> None:
        httpx.post(f"{API}/repos/{self.org}/{name}/issues/{n}/comments", headers=self._h(), timeout=20,
                   json={"body": note})
        httpx.patch(f"{API}/repos/{self.org}/{name}/issues/{n}", headers=self._h(), timeout=20,
                    json={"state": "closed", "state_reason": "completed"})


_APP: GitHubApp | None = None
_TRIED = False


def app() -> GitHubApp | None:
    """The configured App, or None when the three variables are not all set."""
    global _APP, _TRIED
    if _TRIED:
        return _APP
    _TRIED = True
    app_id, key_file, org = (os.environ.get(k, "") for k in ("VDH_GH_APP_ID", "VDH_GH_APP_KEY_FILE", "VDH_GH_ORG"))
    if not (app_id and key_file and org):
        return None
    try:
        _APP = GitHubApp(app_id, Path(key_file).read_text(encoding="utf-8"), org)
    except OSError as e:
        log.warning("GitHub App key not readable (%s); product repositories stay local", e)
    return _APP


def reset() -> None:
    """For tests: forget the cached App."""
    global _APP, _TRIED
    _APP, _TRIED = None, False
