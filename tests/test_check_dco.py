#!/usr/bin/env python3
"""Unit tests for actions/dco-check/check_dco.py."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ACTION_DIR = Path(__file__).resolve().parent.parent / "actions" / "dco-check"
if str(ACTION_DIR) not in sys.path:
    sys.path.insert(0, str(ACTION_DIR))

import check_dco as dco  # noqa: E402


class _FakeResponse:
    def __init__(self, payload: object, headers: dict[str, str] | None = None) -> None:
        self._body = json.dumps(payload).encode("utf-8")
        self.headers = headers or {}

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


class SignoffTests(unittest.TestCase):
    def test_valid_signoff(self) -> None:
        msg = "fix(hal): improve reconnect\n\nSigned-off-by: Alice Dev <alice@example.org>\n"
        self.assertTrue(dco.has_valid_signoff(msg))

    def test_case_insensitive_signoff(self) -> None:
        msg = "chore: update docs\n\nsigned-off-by: Bob <bob@example.com>"
        self.assertTrue(dco.has_valid_signoff(msg))

    def test_invalid_or_missing_signoff(self) -> None:
        self.assertFalse(dco.has_valid_signoff(""))
        self.assertFalse(dco.has_valid_signoff(None))
        self.assertFalse(dco.has_valid_signoff("feat: no trailer here"))
        self.assertFalse(dco.has_valid_signoff("Signed-off-by: Alice without email"))
        self.assertFalse(dco.has_valid_signoff("Signed-off-by: Alice <invalid-email>"))
        self.assertFalse(dco.has_valid_signoff("  Signed-off-by: Indented <a@b.co>"))

    def test_merge_commit_detection(self) -> None:
        self.assertTrue(dco.is_merge_commit({"parents": [{"sha": "a"}, {"sha": "b"}]}))
        self.assertFalse(dco.is_merge_commit({"parents": [{"sha": "a"}]}))
        self.assertFalse(dco.is_merge_commit({}))

    def test_bot_commit_detection(self) -> None:
        self.assertTrue(dco.is_bot_commit({"author": {"login": "dependabot[bot]"}}))
        self.assertTrue(dco.is_bot_commit({"author": {"login": "renovate", "type": "Bot"}}))
        self.assertTrue(
            dco.is_bot_commit(
                {"commit": {"author": {"email": "41898282+github-actions[bot]@users.noreply.github.com"}}}
            )
        )
        self.assertFalse(
            dco.is_bot_commit(
                {
                    "author": {"login": "alice", "type": "User"},
                    "commit": {"author": {"email": "alice@example.org"}},
                }
            )
        )


class CheckCommitsTests(unittest.TestCase):
    def test_passes_with_signed_commits_and_skips_merge_and_bot(self) -> None:
        commits = [
            {
                "sha": "111111111111aaaa",
                "parents": [{"sha": "0000"}],
                "author": {"login": "alice", "type": "User"},
                "commit": {
                    "author": {"email": "alice@example.org"},
                    "message": "feat: add thing\n\nSigned-off-by: Alice <alice@example.org>",
                },
            },
            {
                "sha": "222222222222bbbb",
                "parents": [{"sha": "0000"}, {"sha": "1111"}],
                "author": {"login": "alice", "type": "User"},
                "commit": {"author": {"email": "alice@example.org"}, "message": "Merge branch 'main'"},
            },
            {
                "sha": "333333333333cccc",
                "parents": [{"sha": "1111"}],
                "author": {"login": "github-actions[bot]", "type": "Bot"},
                "commit": {
                    "author": {"email": "41898282+github-actions[bot]@users.noreply.github.com"},
                    "message": "chore: automated update",
                },
            },
        ]
        checked, missing = dco.check_commits(commits)
        self.assertEqual(checked, 1)
        self.assertEqual(missing, [])

    def test_reports_missing_signoff(self) -> None:
        commits = [
            {
                "sha": "abcdef1234567890",
                "parents": [{"sha": "0000"}],
                "author": {"login": "alice", "type": "User"},
                "commit": {"author": {"email": "alice@example.org"}, "message": "fix: forgot -s\n\ndetails"},
            }
        ]
        checked, missing = dco.check_commits(commits)
        self.assertEqual(checked, 1)
        self.assertEqual(missing, [("abcdef123456", "fix: forgot -s")])


class PaginationTests(unittest.TestCase):
    def test_fetch_pr_commits_follows_next_link(self) -> None:
        page1 = [{"sha": "1", "parents": [{"sha": "0"}], "commit": {"message": "one"}}]
        page2 = [{"sha": "2", "parents": [{"sha": "1"}], "commit": {"message": "two"}}]

        responses = [
            _FakeResponse(
                page1,
                headers={
                    "Link": '<https://api.github.com/repos/o/r/pulls/5/commits?page=2>; rel="next", '
                    '<https://api.github.com/repos/o/r/pulls/5/commits?page=2>; rel="last"'
                },
            ),
            _FakeResponse(page2, headers={}),
        ]

        with mock.patch("urllib.request.urlopen", side_effect=responses) as urlopen_mock:
            result = dco.fetch_pr_commits("o/r", 5, token="dummy-token")

        self.assertEqual(len(result), 2)
        self.assertEqual([c["sha"] for c in result], ["1", "2"])
        self.assertEqual(urlopen_mock.call_count, 2)


if __name__ == "__main__":
    unittest.main()
