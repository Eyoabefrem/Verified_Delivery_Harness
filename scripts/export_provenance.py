"""Copy what the product repositories and the order intake hold into this repository.

  python scripts/export_provenance.py [--db data/harness2.db] [--repos data/repos]

Product repositories (github.com/vdh-factory-eyoab/<product>) are created by the harness's
GitHub App and are not part of this repository, so their history is copied here:

  provenance/orders.md         every order and change order the harness received: run, order id,
                               kind, product, time, and the client's request text, verbatim
  provenance/<product>.md      one product repository: remote, every commit (full sha, author,
                               UTC time, message) and every issue (number, title, opened, closed)

The order's world block (it holds the run's tokens) and model gateway keys are never read.
"""
from __future__ import annotations

import argparse
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "provenance"


def _utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def orders(db: Path) -> None:
    con = sqlite3.connect(db)
    rows = con.execute(
        "select run_id, order_id, kind, product_id, client_name, created_at, request_text "
        "from orders order by created_at").fetchall()
    out = ["# Orders received", "",
           f"Copied from the harness store (`{db.as_posix()}`, table `orders`, column `request_text`)",
           "by `scripts/export_provenance.py`. The text is the client's request as Sim Hours sent it",
           "in the `deliver_order` call, unedited.", ""]
    for run, oid, kind, product, client, ts, text in rows:
        out += [f"## {oid} · run {run}", "",
                f"- kind: `{kind}`", f"- product: `{product}`", f"- client: {client}",
                f"- received: {_utc(ts)}", "", "> " + (text or "").replace("\n", "\n> "), ""]
    (OUT / "orders.md").write_text("\n".join(out), encoding="utf-8")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          encoding="utf-8", check=True).stdout


def repo(path: Path) -> None:
    # The harness pushes with a short-lived App token in the URL and keeps no remote, so the
    # remote is named from the org, as the issue URLs show it.
    remote = f"https://github.com/vdh-factory-eyoab/{path.name}"
    log = _git(path, "log", "--reverse", "--date=format-local:%Y-%m-%d %H:%M:%S",
               "--format=%H%x1f%an <%ae>%x1f%ad%x1f%s")
    out = [f"# {path.name}", "",
           f"Product repository created and written by the harness's GitHub App. Remote: `{remote}`.",
           "Copied by `scripts/export_provenance.py` from the harness's working copy",
           f"(`data/repos/{path.name}`). Times are UTC.", "", "## Commits", "",
           "| sha | author | time (UTC) | message |", "|---|---|---|---|"]
    for line in log.splitlines():
        sha, author, when, msg = line.split("\x1f")
        out.append(f"| `{sha}` | {author} | {when} | {msg.replace('|', '/')} |")
    out += ["", "## Issues", ""]
    for f in sorted((path / "issues").glob("*.md")) if (path / "issues").exists() else []:
        text = f.read_text(encoding="utf-8").splitlines()
        title = text[0][2:] if text and text[0].startswith("# ") else f.stem
        meta = [l for l in text if l.startswith(("labels:", "opened:", "url:", "closed:"))]
        out.append(f"- **{title}** — " + "; ".join(meta))
    (OUT / f"{path.name}.md").write_text("\n".join(out) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="data/harness2.db")
    ap.add_argument("--repos", default="data/repos")
    a = ap.parse_args()
    OUT.mkdir(exist_ok=True)
    orders(ROOT / a.db)
    for p in sorted((ROOT / a.repos).glob("larkspur-pantry-*")):
        repo(p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
