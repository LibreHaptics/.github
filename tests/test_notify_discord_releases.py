#!/usr/bin/env python3
"""Unit tests for scripts/notify_discord_releases.py."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import notify_discord_releases as notifier  # noqa: E402


class _FakeHttpResponse:
    def __init__(self, body: str, headers: dict[str, str] | None = None) -> None:
        self._body = body.encode("utf-8")
        self.headers = headers or {}

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeHttpResponse":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


class ClassificationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog = {
            "standalone-lambda1vr": {
                "id": "standalone-Lambda1VR",
                "name": "Half-Life (Lambda1VR)",
                "categories": ["standalone"],
                "targets": {"standalone": {"targetScope": "standalone"}},
            },
            "mod-minecraft": {
                "id": "mod-Minecraft",
                "name": "Minecraft (QuestCraft / Vivecraft / Fabric)",
                "categories": ["standalone", "pcvr"],
                "targets": {
                    "standalone": {"targetScope": "standalone"},
                    "pcvr": {"targetScope": "pcvr"},
                },
            },
            "pc-cs2": {
                "id": "pc-CS2",
                "name": "Counter-Strike 2",
                "categories": ["pc"],
                "targets": {"pc": {"targetScope": "pc"}},
            },
        }

    def test_special_repos(self) -> None:
        meta = notifier.classify_repo({"name": "LibreHaptics", "topics": []}, self.catalog)
        self.assertEqual(meta["display_name"], "LibreHaptics Player")
        self.assertEqual(meta["badge"], "Player")
        self.assertEqual(meta["color"], notifier.COLOR_PLAYER)

        packs = notifier.classify_repo({"name": "LibreHaptics-Packs", "topics": []}, self.catalog)
        self.assertEqual(packs["badge"], "Effect Packs")
        self.assertEqual(packs["color"], notifier.COLOR_ECOSYSTEM)

    def test_catalog_entries(self) -> None:
        st = notifier.classify_repo({"name": "standalone-Lambda1VR", "topics": []}, self.catalog)
        self.assertEqual(st["display_name"], "Half-Life (Lambda1VR)")
        self.assertEqual(st["badge"], "Standalone Quest")
        self.assertEqual(st["color"], notifier.COLOR_STANDALONE)

        both = notifier.classify_repo({"name": "mod-Minecraft", "topics": []}, self.catalog)
        self.assertEqual(both["badge"], "Quest + PCVR")
        self.assertEqual(both["color"], notifier.COLOR_BOTH)

        pc = notifier.classify_repo({"name": "pc-CS2", "topics": []}, self.catalog)
        self.assertEqual(pc["badge"], "PC")
        self.assertEqual(pc["color"], notifier.COLOR_PC)

    def test_topic_and_prefix_fallbacks(self) -> None:
        hl2 = notifier.classify_repo({"name": "pc-HL2VR", "topics": ["pcvr"]}, {})
        self.assertEqual(hl2["badge"], "PCVR")
        self.assertEqual(hl2["color"], notifier.COLOR_PC)

        jkxrl = notifier.classify_repo({"name": "pcvr-JKXRL", "topics": ["pcvr"]}, {})
        self.assertEqual(jkxrl["badge"], "PCVR")
        self.assertEqual(jkxrl["color"], notifier.COLOR_PC)

        bs = notifier.classify_repo({"name": "standalone-BeatSaber", "topics": []}, {})
        self.assertEqual(bs["badge"], "Standalone Quest")
        self.assertEqual(bs["color"], notifier.COLOR_STANDALONE)

        mod = notifier.classify_repo({"name": "mod-Unknown", "topics": []}, {})
        self.assertEqual(mod["badge"], "Game Mod")
        self.assertEqual(mod["color"], notifier.COLOR_BOTH)

        eco = notifier.classify_repo({"name": "some-tool", "topics": []}, {})
        self.assertEqual(eco["badge"], "Ecosystem")
        self.assertEqual(eco["color"], notifier.COLOR_ECOSYSTEM)

    def test_prerelease_override(self) -> None:
        pre = notifier.classify_repo(
            {"name": "LibreHaptics", "topics": []}, self.catalog, is_prerelease=True
        )
        self.assertEqual(pre["color"], notifier.COLOR_PRERELEASE)
        self.assertTrue(pre["badge"].startswith("Pre-release • "))


class FormattingTests(unittest.TestCase):
    def test_smart_release_title(self) -> None:
        self.assertEqual(
            notifier.format_release_title("Minecraft", "v1.1.2", "v1.1.2", False),
            "Minecraft v1.1.2",
        )
        self.assertEqual(
            notifier.format_release_title("LibreHaptics Player", "LibreHaptics Player v0.5.6", "v0.5.6", False),
            "LibreHaptics Player v0.5.6",
        )
        self.assertEqual(
            notifier.format_release_title("LibreHaptics Player", "LibreHaptics Player v0.6.0-beta.1", "v0.6.0-beta.1", True),
            "LibreHaptics Player v0.6.0-beta.1",
        )
        self.assertEqual(
            notifier.format_release_title("Half-Life", "v1.7.4.3", "v1.7.4.3", True),
            "Half-Life v1.7.4.3 (Pre-release)",
        )

    def test_clean_release_body_and_compare_url(self) -> None:
        raw = (
            "<!-- hidden -->\r\n"
            "# Release Highlights\r\n"
            "## Fixed\r\n"
            "- Fixed BLE retry — works now\r\n"
            "**Full Changelog**: https://github.com/LibreHaptics/LibreHaptics/compare/v0.5.5...v0.5.6\r\n"
        )
        cleaned, compare_url = notifier.clean_release_body(
            raw, "https://github.com/LibreHaptics/LibreHaptics/releases/tag/v0.5.6"
        )
        self.assertNotIn("hidden", cleaned)
        self.assertNotIn("\u2014", cleaned)
        self.assertNotIn("Full Changelog", cleaned)
        self.assertIn("### Release Highlights", cleaned)
        self.assertIn("### Fixed", cleaned)
        self.assertEqual(
            compare_url,
            "https://github.com/LibreHaptics/LibreHaptics/compare/v0.5.5...v0.5.6",
        )

    def test_clean_release_body_truncation_and_total_cap(self) -> None:
        long_lines = "\n".join(f"- Change entry number {i} with details." for i in range(250))
        cleaned, _ = notifier.clean_release_body(
            long_lines, "https://github.com/LibreHaptics/test/releases/tag/v1.0.0", max_chars=500
        )
        self.assertLessEqual(len(cleaned), 500)
        self.assertIn("Read full release notes", cleaned)

        repo = {
            "name": "LibreHaptics",
            "html_url": "https://github.com/LibreHaptics/LibreHaptics",
            "owner": {"avatar_url": "https://example.com/avatar.png"},
        }
        release = {
            "id": 999,
            "tag_name": "v1.0.0",
            "name": "v1.0.0",
            "html_url": "https://github.com/LibreHaptics/LibreHaptics/releases/tag/v1.0.0",
            "body": "\n".join("A" * 180 for _ in range(40)),
            "assets": [
                {
                    "name": f"asset-{i}-very-long-platform-archive-name.tar.gz",
                    "browser_download_url": f"https://github.com/LibreHaptics/LibreHaptics/releases/download/v1.0.0/asset-{i}.tar.gz",
                    "size": 1024 * 1024 * (i + 1),
                }
                for i in range(10)
            ],
            "published_at": "2026-12-15T12:00:00Z",
        }
        payload = notifier.build_release_payload("LibreHaptics", repo, release, {})
        self.assertLessEqual(notifier.count_embed_chars(payload["embeds"][0]), 6000)

    def test_downloads_field_checksums_and_overflow(self) -> None:
        assets = [
            {
                "name": f"mod-1.0.0+mc1.{i}.jar",
                "browser_download_url": f"https://example.com/mod-{i}.jar",
                "size": 50000 + i,
            }
            for i in range(8)
        ] + [
            {
                "name": "mod-1.0.0+mc1.0.jar.sha256",
                "browser_download_url": "https://example.com/mod-0.jar.sha256",
                "size": 64,
            },
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": "https://example.com/SHA256SUMS.txt",
                "size": 256,
            },
        ]
        field = notifier.build_downloads_field(assets, "https://example.com/releases/v1.0.0")
        assert field is not None
        self.assertEqual(field["name"], "Downloads (SHA-256 verified)")
        self.assertIn("and 3 more on the [Release page]", field["value"])
        self.assertNotIn("SHA256SUMS.txt", field["value"])
        self.assertLessEqual(len(field["value"]), 1024)

    def test_parse_role_id(self) -> None:
        self.assertEqual(notifier.parse_role_id("123456789012345678"), "123456789012345678")
        self.assertEqual(notifier.parse_role_id("<@&123456789012345678>"), "123456789012345678")
        self.assertEqual(notifier.parse_role_id("invalid-role"), "")
        self.assertEqual(notifier.parse_role_id(""), "")

        repo = {"name": "LibreHaptics", "html_url": "https://github.com/LibreHaptics/LibreHaptics"}
        rel = {"id": 1, "tag_name": "v0.1.0", "name": "v0.1.0", "assets": []}
        with_role = notifier.build_release_payload("LibreHaptics", repo, rel, {}, role_id="123456789012345678")
        self.assertEqual(with_role["content"], "<@&123456789012345678>")
        self.assertEqual(with_role["allowed_mentions"], {"roles": ["123456789012345678"]})

        no_role = notifier.build_release_payload("LibreHaptics", repo, rel, {}, role_id="")
        self.assertNotIn("content", no_role)
        self.assertEqual(no_role["allowed_mentions"], {"parse": []})


class StateMachineAndWebhookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.state_file = Path(self.tmpdir.name) / ".discord_releases_state.json"

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _iso(self, dt: datetime) -> str:
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_cold_start_bootstraps_without_posting(self) -> None:
        now = datetime(2026, 12, 15, 13, 0, 0, tzinfo=timezone.utc)
        repos = [{"name": "LibreHaptics"}, {"name": "mod-Minecraft"}]
        releases_by_repo = {
            "LibreHaptics": [
                {"id": 100, "tag_name": "v0.5.6", "draft": False, "published_at": self._iso(now - timedelta(hours=1))},
                {"id": 101, "tag_name": "v0.5.7", "draft": True, "published_at": self._iso(now - timedelta(minutes=10))},
            ],
            "mod-Minecraft": [
                {"id": 200, "tag_name": "v1.1.2", "draft": False, "published_at": self._iso(now - timedelta(days=2))},
            ],
        }

        with (
            mock.patch.object(notifier, "list_org_repos", return_value=repos),
            mock.patch.object(
                notifier,
                "fetch_repo_releases",
                side_effect=lambda org, name, **kw: [
                    r for r in releases_by_repo.get(name, []) if not r.get("draft")
                ],
            ),
            mock.patch.object(notifier, "post_discord_webhook") as post_mock,
            mock.patch.dict(os.environ, {}, clear=True),
        ):
            rc = notifier.main(["--org", "LibreHaptics", "--state-file", str(self.state_file)])

        self.assertEqual(rc, 0)
        post_mock.assert_not_called()
        saved = json.loads(self.state_file.read_text(encoding="utf-8"))
        self.assertTrue(saved["initialized"])
        self.assertEqual(saved["repos"]["LibreHaptics"]["announcedIds"], ["100"])
        self.assertEqual(saved["repos"]["mod-Minecraft"]["announcedIds"], ["200"])

    def test_initialized_missing_webhook_skips_cleanly(self) -> None:
        initial = {
            "schemaVersion": 1,
            "org": "LibreHaptics",
            "initialized": True,
            "updatedAt": "2026-12-15T12:00:00Z",
            "repos": {"LibreHaptics": {"announcedIds": ["100"], "lastTag": "v0.5.6", "lastPublishedAt": "2026-12-15T12:00:00Z"}},
        }
        self.state_file.write_text(json.dumps(initial), encoding="utf-8")
        with (
            mock.patch.object(notifier, "list_org_repos", return_value=[{"name": "LibreHaptics"}]),
            mock.patch.object(notifier, "post_discord_webhook") as post_mock,
            mock.patch.dict(os.environ, {}, clear=True),
        ):
            rc = notifier.main(["--org", "LibreHaptics", "--state-file", str(self.state_file)])

        self.assertEqual(rc, 0)
        post_mock.assert_not_called()
        self.assertEqual(json.loads(self.state_file.read_text(encoding="utf-8")), initial)

    def test_normal_announces_chronologically_and_respects_age_guards(self) -> None:
        fixed_now = datetime(2026, 12, 15, 14, 0, 0, tzinfo=timezone.utc)
        self.state_file.write_text(
            json.dumps({"schemaVersion": 1, "org": "LibreHaptics", "initialized": True, "repos": {}}),
            encoding="utf-8",
        )
        repos = [
            {"name": "LibreHaptics", "html_url": "https://github.com/LibreHaptics/LibreHaptics"},
            {"name": "pc-CS2", "html_url": "https://github.com/LibreHaptics/pc-CS2"},
        ]
        releases_by_repo = {
            "LibreHaptics": [
                # Too fresh (30s ago) -> deferred, NOT recorded
                {"id": 103, "tag_name": "v0.5.7", "name": "v0.5.7", "published_at": self._iso(fixed_now - timedelta(seconds=30)), "assets": []},
                # Ready (10m ago) -> posted second
                {"id": 102, "tag_name": "v0.5.6", "name": "v0.5.6", "published_at": self._iso(fixed_now - timedelta(minutes=10)), "assets": []},
                # Stale (30d ago) -> marked seen without posting
                {"id": 101, "tag_name": "v0.4.0", "name": "v0.4.0", "published_at": self._iso(fixed_now - timedelta(days=30)), "assets": []},
            ],
            "pc-CS2": [
                # Ready (20m ago) -> posted first
                {"id": 201, "tag_name": "v1.0.0", "name": "v1.0.0", "published_at": self._iso(fixed_now - timedelta(minutes=20)), "assets": []},
            ],
        }

        posted_titles: list[str] = []

        def fake_post(url: str, payload: dict) -> dict:
            posted_titles.append(payload["embeds"][0]["title"])
            return {"id": "msg-1"}

        fake_dt = mock.MagicMock(wraps=datetime)
        fake_dt.now.return_value = fixed_now

        with (
            mock.patch.object(notifier, "datetime", fake_dt),
            mock.patch.object(notifier, "list_org_repos", return_value=repos),
            mock.patch.object(notifier, "fetch_repo_releases", side_effect=lambda org, name, **kw: releases_by_repo[name]),
            mock.patch.object(notifier, "fetch_catalog_index", return_value={}),
            mock.patch.object(notifier, "post_discord_webhook", side_effect=fake_post),
            mock.patch.object(notifier.time, "sleep"),
            mock.patch.dict(os.environ, {"DISCORD_RELEASES_WEBHOOK_URL": "https://discord.com/api/webhooks/1/abc"}, clear=True),
        ):
            rc = notifier.main(["--org", "LibreHaptics", "--state-file", str(self.state_file)])

        self.assertEqual(rc, 0)
        self.assertEqual(posted_titles, ["pc-CS2 v1.0.0", "LibreHaptics Player v0.5.6"])
        saved = json.loads(self.state_file.read_text(encoding="utf-8"))
        self.assertIn("101", saved["repos"]["LibreHaptics"]["announcedIds"])
        self.assertIn("102", saved["repos"]["LibreHaptics"]["announcedIds"])
        self.assertNotIn("103", saved["repos"]["LibreHaptics"]["announcedIds"])
        self.assertEqual(saved["repos"]["pc-CS2"]["announcedIds"], ["201"])

    def test_partial_failure_persists_already_posted_ids(self) -> None:
        fixed_now = datetime(2026, 12, 15, 14, 0, 0, tzinfo=timezone.utc)
        self.state_file.write_text(
            json.dumps({"schemaVersion": 1, "org": "LibreHaptics", "initialized": True, "repos": {}}),
            encoding="utf-8",
        )
        repos = [{"name": "LibreHaptics", "html_url": "https://github.com/LibreHaptics/LibreHaptics"}]
        releases = [
            {"id": 101, "tag_name": "v0.5.5", "name": "v0.5.5", "published_at": self._iso(fixed_now - timedelta(hours=2)), "assets": []},
            {"id": 102, "tag_name": "v0.5.6", "name": "v0.5.6", "published_at": self._iso(fixed_now - timedelta(hours=1)), "assets": []},
        ]
        fake_dt = mock.MagicMock(wraps=datetime)
        fake_dt.now.return_value = fixed_now

        with (
            mock.patch.object(notifier, "datetime", fake_dt),
            mock.patch.object(notifier, "list_org_repos", return_value=repos),
            mock.patch.object(notifier, "fetch_repo_releases", return_value=releases),
            mock.patch.object(notifier, "fetch_catalog_index", return_value={}),
            mock.patch.object(notifier, "post_discord_webhook", side_effect=[{"id": "ok"}, RuntimeError("boom")]),
            mock.patch.object(notifier.time, "sleep"),
            mock.patch.dict(os.environ, {"DISCORD_RELEASES_WEBHOOK_URL": "https://discord.com/api/webhooks/1/abc"}, clear=True),
        ):
            rc = notifier.main(["--org", "LibreHaptics", "--state-file", str(self.state_file)])

        self.assertEqual(rc, 1)
        saved = json.loads(self.state_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["repos"]["LibreHaptics"]["announcedIds"], ["101"])

    def test_announce_latest_includes_prerelease_and_preserves_uninitialized_state(self) -> None:
        self.state_file.write_text(
            json.dumps({"schemaVersion": 1, "org": "LibreHaptics", "initialized": False, "repos": {}}),
            encoding="utf-8",
        )
        repo_meta = {"name": "LibreHaptics", "html_url": "https://github.com/LibreHaptics/LibreHaptics"}
        releases = [
            {"id": 10, "tag_name": "v0.5.6", "name": "v0.5.6", "prerelease": False, "published_at": "2026-12-14T10:00:00Z", "assets": []},
            {"id": 11, "tag_name": "v0.6.0-beta.1", "name": "LibreHaptics Player v0.6.0-beta.1", "prerelease": True, "published_at": "2026-12-15T13:59:50Z", "assets": []},
        ]

        with (
            mock.patch.object(notifier, "github_get_json", return_value=(repo_meta, {})),
            mock.patch.object(notifier, "fetch_repo_releases", return_value=releases),
            mock.patch.object(notifier, "fetch_catalog_index", return_value={}),
            mock.patch.object(notifier, "post_discord_webhook", return_value={"id": "msg"}) as post_mock,
            mock.patch.dict(os.environ, {"DISCORD_RELEASES_WEBHOOK_URL": "https://discord.com/api/webhooks/1/abc"}, clear=True),
        ):
            rc = notifier.main([
                "--org", "LibreHaptics",
                "--mode", "announce_latest",
                "--repo", "LibreHaptics/LibreHaptics",
                "--state-file", str(self.state_file),
            ])

        self.assertEqual(rc, 0)
        posted_payload = post_mock.call_args[0][1]
        self.assertIn("v0.6.0-beta.1", posted_payload["embeds"][0]["title"])
        self.assertEqual(posted_payload["embeds"][0]["color"], notifier.COLOR_PRERELEASE)
        saved = json.loads(self.state_file.read_text(encoding="utf-8"))
        self.assertFalse(saved["initialized"])

    def test_post_discord_webhook_retries_429(self) -> None:
        err_429 = urllib.error.HTTPError(
            url="https://discord.com/api/webhooks/1/abc?wait=true",
            code=429,
            msg="Too Many Requests",
            hdrs={},
            fp=io.BytesIO(b'{"retry_after": 0.25}'),
        )
        ok_resp = _FakeHttpResponse('{"id": "12345"}')

        with (
            mock.patch("urllib.request.urlopen", side_effect=[err_429, ok_resp]) as urlopen_mock,
            mock.patch.object(notifier.time, "sleep") as sleep_mock,
        ):
            res = notifier.post_discord_webhook("https://discord.com/api/webhooks/1/abc", {"embeds": []})

        self.assertEqual(res, {"id": "12345"})
        self.assertEqual(urlopen_mock.call_count, 2)
        sleep_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
