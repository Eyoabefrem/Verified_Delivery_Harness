"""A home per product: its own git repository, its issues, and its ledger.

Commits are made under the harness's own identity (never a person's) and
every message names its issue and the run that made it:

    #3 implement: app v1.0.0 attempt 2 [run 01a2...] [order o-1]

Issues are opened on GitHub when VDH_GITHUB_TOKEN and VDH_GITHUB_REPO (owner/name
of the product's repository) are set; otherwise they are kept as files under
issues/ in the product repository, numbered the same way. When
VDH_PRODUCT_REMOTE (a git URL; "{product}" is replaced) or SIMHOURS_GIT_REMOTE
is set, each commit is pushed there.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from pathlib import Path

import httpx

from ..config import data_dir

log = logging.getLogger("vdh.repo")
ROOT = Path(__file__).resolve().parents[2]
IDENTITY = ("vdh-harness[bot]", "vdh-harness@users.noreply.local")


class ProductRepo:
    def __init__(self, product_id: str, root: Path | None = None):
        self.product_id = product_id
        self.path = Path(root or os.environ.get("VDH_REPOS_DIR") or data_dir() / "repos") / product_id
        self.path.mkdir(parents=True, exist_ok=True)
        remote = os.environ.get("VDH_PRODUCT_REMOTE") or os.environ.get("SIMHOURS_GIT_REMOTE") or ""
        # A remote per product ("{product}" in the URL) takes main; one shared remote (the
        # sandbox's SIMHOURS_GIT_REMOTE) takes a branch per product so products never collide.
        self.branch = "main" if "{product}" in remote else f"products/{product_id}"
        self.remote = remote.replace("{product}", product_id)
        if not (self.path / ".git").exists():
            self._git("init", "-q")
            self._git("checkout", "-q", "-b", "main")
            (self.path / "README.md").write_text(
                f"# {product_id}\n\nBuilt by the Verified Delivery Harness. The mold in mold/ is the source;\n"
                "app/app.py is regenerated from it. ledger/ holds every stage run.\n", encoding="utf-8")
            self.commit("#0 init: product repository", run_id="-", allow_empty=True)

    # ---- git ----------------------------------------------------------
    def _git(self, *args: str, check: bool = True) -> str:
        env = {**os.environ, "GIT_AUTHOR_NAME": IDENTITY[0], "GIT_AUTHOR_EMAIL": IDENTITY[1],
               "GIT_COMMITTER_NAME": IDENTITY[0], "GIT_COMMITTER_EMAIL": IDENTITY[1]}
        r = subprocess.run(["git", *args], cwd=self.path, capture_output=True, text=True, env=env, timeout=60)
        if check and r.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()[:300]}")
        return r.stdout.strip()

    def write(self, rel: str, text: str) -> Path:
        p = self.path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def commit(self, message: str, run_id: str, order_id: str = "", allow_empty: bool = False) -> str:
        self._git("add", "-A")
        msg = f"{message} [run {run_id}]" + (f" [order {order_id}]" if order_id else "")
        args = ["commit", "-q", "-m", msg] + (["--allow-empty"] if allow_empty else [])
        if not allow_empty and not self._git("status", "--porcelain"):
            return self.head()
        self._git(*args)
        sha = self.head()
        if self.remote:
            r = subprocess.run(["git", "push", "-q", self.remote, f"HEAD:refs/heads/{self.branch}"], cwd=self.path,
                               capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                log.warning("push to product remote failed: %s", r.stderr.strip()[:200])
        return sha

    def head(self) -> str:
        return self._git("rev-parse", "HEAD")

    # ---- issues -------------------------------------------------------
    def open_issue(self, title: str, body: str, labels: list[str] | None = None) -> int:
        token, repo = os.environ.get("VDH_GITHUB_TOKEN"), os.environ.get("VDH_GITHUB_REPO", "")
        if token and repo:
            try:
                r = httpx.post(f"https://api.github.com/repos/{repo.replace('{product}', self.product_id)}/issues",
                               json={"title": title, "body": body, "labels": labels or []},
                               headers={"Authorization": f"Bearer {token}",
                                        "Accept": "application/vnd.github+json"}, timeout=20)
                if r.status_code < 300:
                    n = int(r.json()["number"])
                    self._record_issue(n, title, body, labels, url=r.json().get("html_url", ""))
                    return n
                log.warning("GitHub issue failed %s: %s", r.status_code, r.text[:200])
            except httpx.HTTPError as e:
                log.warning("GitHub issue failed: %s", e)
        n = len(list((self.path / "issues").glob("*.md"))) + 1 if (self.path / "issues").exists() else 1
        self._record_issue(n, title, body, labels)
        return n

    def _record_issue(self, n: int, title: str, body: str, labels, url: str = "") -> None:
        head = f"# #{n} {title}\n\nlabels: {', '.join(labels or [])}\nopened: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}\n"
        self.write(f"issues/{n:03d}.md", head + (f"url: {url}\n" if url else "") + f"\n{body}\n")

    def close_issue(self, n: int, note: str) -> None:
        p = self.path / "issues" / f"{n:03d}.md"
        if p.exists():
            p.write_text(p.read_text(encoding="utf-8") + f"\n---\nclosed: {note}\n", encoding="utf-8")

    # ---- ledger -------------------------------------------------------
    def ledger_append(self, row: dict) -> None:
        p = self.path / "ledger" / "stages.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, default=str) + "\n")
