"""Move a product repository that was built locally into the organization, as the GitHub App.

    python -m harness.builder.publish pine-demo [--dry-run]

The App creates <org>/<product>, pushes every commit (history unchanged: those commits keep
the identity they were made with), and opens the product's issues from issues/NNN.md in
number order, so "#N" in a commit message points at the issue it names. Issues whose file
records a close are closed. A product whose repository already has issues is pushed only.
"""
from __future__ import annotations

import argparse
import re
import sys

import httpx

from .. import config
from . import github_app
from .github_app import API, _HDR
from .repo import ProductRepo


def _issues(repo: ProductRepo) -> list[tuple[int, str, str, str]]:
    out = []
    for p in sorted((repo.path / "issues").glob("*.md")):
        text = p.read_text(encoding="utf-8")
        m = re.match(r"# #(\d+) (.*)\n", text)
        if not m:
            continue
        body, _, closed = text.partition("\n---\nclosed: ")
        out.append((int(m.group(1)), m.group(2), body.split("\n", 1)[1].strip(), closed.strip()))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("product")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    config.load()
    gh = github_app.app()
    if not gh:
        print("GitHub App not configured: set VDH_GH_APP_ID, VDH_GH_APP_KEY_FILE, VDH_GH_ORG in .env", file=sys.stderr)
        return 2
    repo = ProductRepo(a.product)
    issues = _issues(repo)
    print(f"{a.product}: {len(issues)} issues, head {repo.head()[:8]} -> {gh.org}/{repo.gh_name}")
    if a.dry_run:
        return 0
    repo.gh = gh
    if not repo.push_to_app():
        print("push failed (see log)", file=sys.stderr)
        return 1
    existing = httpx.get(f"{API}/repos/{gh.org}/{repo.gh_name}/issues?state=all&per_page=1",
                         headers={**_HDR, "Authorization": f"Bearer {gh.token()}"}, timeout=20).json()
    if existing:
        print("repository already has issues; pushed commits only")
        return 0
    for n, title, body, closed in issues:
        got, _ = gh.open_issue(repo.gh_name, title, body)
        if got != n:
            print(f"warning: issue #{n} became #{got} on GitHub", file=sys.stderr)
        if closed:
            gh.close_issue(repo.gh_name, got, closed.splitlines()[0])
    print(f"published: {repo.gh_url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
