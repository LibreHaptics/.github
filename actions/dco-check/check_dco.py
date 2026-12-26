#!/usr/bin/env python3
"""
Verify Developer Certificate of Origin (DCO) Signed-off-by trailers on all
non-merge, non-bot commits of a GitHub Pull Request via REST API.

No PR code checkout or secrets are required beyond a read-only GITHUB_TOKEN.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from typing import Any

GITHUB_API_VERSION = "2022-11-28"
USER_AGENT = "LibreHaptics-DCO-Check/1.0 (+https://github.com/LibreHaptics)"
NEXT_LINK_RE = re.compile(r'<([^>]+)>\s*;\s*rel="next"')
SIGNOFF_RE = re.compile(
    r"^Signed-off-by:\s+.+\s+<[^@\s<>]+@[^@\s<>]+>\s*$",
    re.IGNORECASE | re.MULTILINE,
)


def has_valid_signoff(message: str | None) -> bool:
    """Return True if commit message contains a valid Signed-off-by trailer."""
    if not message:
        return False
    return bool(SIGNOFF_RE.search(message.replace("\r\n", "\n")))


def is_merge_commit(commit_item: dict[str, Any]) -> bool:
    """Return True for merge commits (more than one parent)."""
    parents = commit_item.get("parents") or []
    return len(parents) > 1


def is_bot_commit(commit_item: dict[str, Any]) -> bool:
    """Return True for automated bot commits."""
    author = commit_item.get("author") or {}
    login = str(author.get("login") or "").strip().lower()
    if login.endswith("[bot]") or author.get("type") == "Bot":
        return True

    commit_obj = commit_item.get("commit") or {}
    commit_author = commit_obj.get("author") or {}
    email = str(commit_author.get("email") or "").strip().lower()
    if "[bot]@users.noreply.github.com" in email:
        return True

    return False


def github_get_json(url: str, token: str | None = None) -> tuple[Any, dict[str, str]]:
    """Fetch JSON from GitHub REST API."""
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
        "User-Agent": USER_AGENT,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=20) as resp:
        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
        body = resp.read().decode("utf-8")
        return (json.loads(body) if body.strip() else []), resp_headers


def fetch_pr_commits(
    repo: str,
    pr_number: int,
    token: str | None = None,
    api_base: str = "https://api.github.com",
) -> list[dict[str, Any]]:
    """Fetch all commits belonging to a Pull Request, handling pagination."""
    base = api_base.rstrip("/")
    next_url: str | None = f"{base}/repos/{repo}/pulls/{pr_number}/commits?per_page=100"
    commits: list[dict[str, Any]] = []

    while next_url:
        data, resp_headers = github_get_json(next_url, token=token)
        if not isinstance(data, list):
            raise RuntimeError(f"Unexpected API response for PR #{pr_number} commits.")
        commits.extend(item for item in data if isinstance(item, dict))

        link_header = resp_headers.get("link", "")
        match = NEXT_LINK_RE.search(link_header)
        next_url = match.group(1) if match else None

    return commits


def check_commits(commits: list[dict[str, Any]]) -> tuple[int, list[tuple[str, str]]]:
    """
    Validate DCO sign-off across PR commits.

    Returns (checked_count, missing_list) where each item in missing_list is
    (short_sha, subject_line).
    """
    checked = 0
    missing: list[tuple[str, str]] = []

    for item in commits:
        if is_merge_commit(item) or is_bot_commit(item):
            continue

        checked += 1
        sha = str(item.get("sha") or "")[:12] or "<unknown>"
        message = str((item.get("commit") or {}).get("message") or "")
        subject = message.splitlines()[0].strip() if message.splitlines() else "(no message)"

        if not has_valid_signoff(message):
            missing.append((sha, subject))

    return checked, missing


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify DCO Signed-off-by trailers on a GitHub Pull Request.")
    parser.add_argument("--repo", required=True, help="Repository slug (owner/repo).")
    parser.add_argument("--pr", required=True, type=int, help="Pull Request number.")
    parser.add_argument(
        "--api-base",
        default="https://api.github.com",
        help="GitHub REST API base URL.",
    )
    args = parser.parse_args()

    if args.pr <= 0:
        print(f"::error::Invalid PR number: {args.pr}", file=sys.stderr)
        return 1

    token = (os.environ.get("GITHUB_TOKEN") or "").strip() or None
    try:
        commits = fetch_pr_commits(args.repo.strip(), args.pr, token=token, api_base=args.api_base)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        print(f"::error::Failed to fetch PR commits (HTTP {exc.code}): {body}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"::error::Failed to fetch PR commits: {exc}", file=sys.stderr)
        return 1

    checked, missing = check_commits(commits)
    if missing:
        print(
            f"::error::{len(missing)} commit(s) in PR #{args.pr} are missing a DCO Signed-off-by trailer.",
            file=sys.stderr,
        )
        print("Commits missing Signed-off-by:", file=sys.stderr)
        for sha, subject in missing:
            print(f"  - {sha}: {subject}", file=sys.stderr)
        print(
            "\nTo fix, sign off your commits and force-push your PR branch:\n"
            "  git rebase --signoff origin/<base-branch>\n"
            "  git push --force-with-lease\n"
            "(For a single commit: git commit --amend --signoff && git push --force-with-lease)",
            file=sys.stderr,
        )
        return 1

    print(f"[OK] All {checked} PR commit(s) carry valid DCO Signed-off-by trailers.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
