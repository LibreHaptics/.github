#!/usr/bin/env python3
"""
Organization-wide GitHub Release announcer for Discord Webhooks.

Polls all public repositories in a GitHub organization, detects newly
published releases (including pre-releases), formats rich Discord embeds,
and persists announced release IDs in .discord_releases_state.json.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_STATE_FILE = ROOT_DIR / ".discord_releases_state.json"
DEFAULT_CATALOG_URL = (
    "https://raw.githubusercontent.com/LibreHaptics/LibreHaptics-Catalog/main/catalog.json"
)
USER_AGENT = "LibreHaptics-Release-Notifier/1.0 (+https://github.com/LibreHaptics)"
GITHUB_API_VERSION = "2022-11-28"

COLOR_PLAYER = 0x38BDF8      # Cyan/blue
COLOR_STANDALONE = 0x38BDF8  # Cyan/blue
COLOR_PC = 0x22C55E          # Emerald green
COLOR_BOTH = 0xF97316        # Orange
COLOR_ECOSYSTEM = 0xA855F7   # Purple
COLOR_PRERELEASE = 0xEAB308  # Amber/gold

DISCORD_MAX_EMBEDS_CHARS = 6000
DISCORD_MAX_TITLE_CHARS = 256
DISCORD_MAX_DESC_CHARS = 2200
DISCORD_MAX_FIELD_NAME = 256
DISCORD_MAX_FIELD_VALUE = 1024
MAX_ANNOUNCED_IDS_PER_REPO = 100
DEFAULT_CONSECUTIVE_DELAY = 1.0

SPECIAL_REPOS: dict[str, tuple[str, str, int]] = {
    "librehaptics": ("LibreHaptics Player", "Player", COLOR_PLAYER),
    "librehaptics-packs": ("LibreHaptics Packs", "Effect Packs", COLOR_ECOSYSTEM),
    "librehaptics-catalog": ("LibreHaptics Catalog", "Catalog", COLOR_ECOSYSTEM),
    "librehaptics-modding-docs": ("LibreHaptics Modding Docs", "Docs & SDK", COLOR_ECOSYSTEM),
}

CHECKSUM_FILENAMES = {"sha256sums.txt", "checksums.txt"}
CHECKSUM_SUFFIXES = (".sha256", ".sha512")

NEXT_LINK_RE = re.compile(r'<([^>]+)>\s*;\s*rel="next"')
GITHUB_RELEASE_URL_RE = re.compile(r"^https://github\.com/[^/]+/([^/]+)/releases(?:/|$)")
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
COMPARE_URL_RE = re.compile(r"https://github\.com/[^\s)>]+/compare/[^\s)>]+")
FULL_CHANGELOG_LINE_RE = re.compile(
    r"^\s*\*\*Full Changelog\*\*\s*:\s*https://github\.com/\S+\s*$",
    re.MULTILINE,
)
HEADING_RE = re.compile(r"^(#{1,2})\s+(.+)$", re.MULTILINE)
ROLE_ID_RE = re.compile(r"^(?:<@&)?(\d{15,25})>?$")


def parse_iso_timestamp(value: str | None) -> datetime | None:
    """Parse an ISO-8601 UTC timestamp into a timezone-aware datetime."""
    raw = (value or "").strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_bytes(size: int) -> str:
    """Format a byte count into a human-readable string."""
    if size < 1024:
        return f"{size} B"
    units = ("KB", "MB", "GB", "TB")
    val = float(size)
    for unit in units:
        val /= 1024.0
        if val < 1024.0 or unit == units[-1]:
            return f"{val:.1f} {unit}" if val < 100 else f"{val:.0f} {unit}"
    return f"{size} B"


def clip_text(text: str, limit: int) -> str:
    """Clip plain text to fit within limit characters."""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit == 1:
        return "..."
    return text[: limit - 3].rstrip() + "..."


def clip_lines_to_limit(text: str, limit: int) -> str:
    """Clip multi-line text cleanly along line boundaries."""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    kept: list[str] = []
    used = 0
    for line in text.splitlines():
        extra = len(line) + (1 if kept else 0)
        if used + extra > limit:
            break
        kept.append(line)
        used += extra
    if not kept:
        return clip_text(text, limit)
    return "\n".join(kept).rstrip()


def _retry_delay(headers: Any, attempt: int, base: float = 2.0) -> float:
    if headers is not None:
        retry_after = headers.get("Retry-After")
        if retry_after and str(retry_after).strip().isdigit():
            return min(max(1.0, float(retry_after)), 30.0)
    return min(base * attempt, 30.0)


def github_get_json(url: str, token: str | None = None) -> tuple[Any, dict[str, str]]:
    """Fetch JSON from GitHub REST API with retries for transient failures."""
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
        "User-Agent": USER_AGENT,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    last_exc: Exception | None = None
    for attempt in range(1, 4):
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                body = resp.read().decode("utf-8")
                return (json.loads(body) if body.strip() else None), resp_headers
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code in (429, 500, 502, 503, 504) and attempt < 3:
                delay = _retry_delay(exc.headers, attempt)
                print(
                    f"[warn] GitHub GET {url} returned HTTP {exc.code}; retrying in {delay:.1f}s...",
                    file=sys.stderr,
                )
                time.sleep(delay)
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as exc:
            last_exc = exc
            if attempt < 3:
                delay = _retry_delay(None, attempt)
                print(
                    f"[warn] GitHub GET {url} failed ({exc}); retrying in {delay:.1f}s...",
                    file=sys.stderr,
                )
                time.sleep(delay)
                continue
            raise

    assert last_exc is not None
    raise last_exc


def list_org_repos(
    org: str,
    token: str | None = None,
    exclude: set[str] | None = None,
) -> list[dict[str, Any]]:
    """List all active public repositories in the given GitHub organization."""
    excluded = {name.strip().lower() for name in (exclude or set()) if name.strip()}
    repos: list[dict[str, Any]] = []
    next_url: str | None = f"https://api.github.com/orgs/{org}/repos?type=public&per_page=100"

    while next_url:
        data, resp_headers = github_get_json(next_url, token=token)
        if not isinstance(data, list):
            break
        for repo in data:
            if not isinstance(repo, dict):
                continue
            name = str(repo.get("name") or "").strip()
            if not name:
                continue
            if repo.get("archived") or repo.get("disabled"):
                continue
            if name.lower() in excluded:
                continue
            repos.append(repo)

        link_header = resp_headers.get("link", "")
        match = NEXT_LINK_RE.search(link_header)
        next_url = match.group(1) if match else None

    return sorted(repos, key=lambda r: str(r.get("name") or "").lower())


def fetch_repo_releases(
    org: str,
    repo_name: str,
    token: str | None = None,
    per_page: int = 10,
) -> list[dict[str, Any]]:
    """Fetch recent non-draft releases (including pre-releases) for a repository."""
    url = f"https://api.github.com/repos/{org}/{repo_name}/releases?per_page={per_page}"
    try:
        data, _ = github_get_json(url, token=token)
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 404):
            print(
                f"[warn] Skipping releases for {org}/{repo_name}: HTTP {exc.code}",
                file=sys.stderr,
            )
            return []
        raise

    if not isinstance(data, list):
        return []
    return [r for r in data if isinstance(r, dict) and not r.get("draft")]


def _extract_catalog_repo_name(game: dict[str, Any]) -> str:
    urls: list[str] = []
    if game.get("releaseUrl"):
        urls.append(str(game["releaseUrl"]))
    if game.get("downloadUrl"):
        urls.append(str(game["downloadUrl"]))
    targets = game.get("targets")
    if isinstance(targets, dict):
        for spec in targets.values():
            if not isinstance(spec, dict):
                continue
            if spec.get("releaseUrl"):
                urls.append(str(spec["releaseUrl"]))
            install = spec.get("install")
            if isinstance(install, dict):
                for step in install.get("steps") or []:
                    if isinstance(step, dict) and step.get("downloadUrl"):
                        urls.append(str(step["downloadUrl"]))
            for art in spec.get("artifacts") or []:
                if isinstance(art, dict) and art.get("downloadUrl"):
                    urls.append(str(art["downloadUrl"]))

    for url in urls:
        match = GITHUB_RELEASE_URL_RE.match(url.strip())
        if match:
            return match.group(1).lower()
    return ""


def fetch_catalog_index(catalog_url: str) -> dict[str, dict[str, Any]]:
    """Best-effort fetch of LibreHaptics-Catalog keyed by lowercase repo/id."""
    cleaned = catalog_url.strip()
    if not cleaned:
        return {}
    req = urllib.request.Request(cleaned, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"[warn] Failed to fetch catalog from {cleaned}: {exc}", file=sys.stderr)
        return {}

    index: dict[str, dict[str, Any]] = {}
    for game in payload.get("games") or []:
        if not isinstance(game, dict):
            continue
        game_id = str(game.get("id") or "").strip().lower()
        if game_id:
            index[game_id] = game
        repo_name = _extract_catalog_repo_name(game)
        if repo_name and repo_name not in index:
            index[repo_name] = game
    return index


def _catalog_platforms(game: dict[str, Any]) -> tuple[bool, bool, bool]:
    targets = game.get("targets")
    cats = {str(c).strip().lower() for c in (game.get("categories") or []) if c is not None}

    has_st = False
    has_pcvr = False
    has_pc_flat = False

    if isinstance(targets, dict):
        has_st = targets.get("standalone") is not None
        has_pcvr = targets.get("pcvr") is not None
        has_pc_flat = targets.get("pc") is not None
        for spec in targets.values():
            if not isinstance(spec, dict):
                continue
            scope = str(spec.get("targetScope") or "").strip().lower()
            if scope == "standalone":
                has_st = True
            elif scope == "pcvr":
                has_pcvr = True
            elif scope in ("pc", "pc-flat"):
                has_pc_flat = True

    if "standalone" in cats or "quest" in cats:
        has_st = True
    if "pcvr" in cats:
        has_pcvr = True
    if "pc" in cats or "pc-flat" in cats:
        has_pc_flat = True

    return has_st, has_pcvr, has_pc_flat


def classify_repo(
    repo: dict[str, Any],
    catalog_index: dict[str, dict[str, Any]],
    is_prerelease: bool = False,
) -> dict[str, Any]:
    """Determine display name, platform badge, and embed color for a repository."""
    repo_name = str(repo.get("name") or "").strip()
    lower = repo_name.lower()
    topics = {str(t).strip().lower() for t in (repo.get("topics") or []) if t is not None}

    if lower in SPECIAL_REPOS:
        display_name, badge, color = SPECIAL_REPOS[lower]
    elif lower in catalog_index:
        game = catalog_index[lower]
        display_name = " ".join(str(game.get("name") or repo_name).split())
        has_st, has_pcvr, has_pc_flat = _catalog_platforms(game)
        if has_st and (has_pcvr or has_pc_flat):
            if has_pcvr and not has_pc_flat:
                badge = "Quest + PCVR"
            elif has_pc_flat and not has_pcvr:
                badge = "Quest + PC"
            else:
                badge = "Quest + PCVR + PC"
            color = COLOR_BOTH
        elif has_pcvr and has_pc_flat:
            badge = "PCVR + PC"
            color = COLOR_PC
        elif has_pcvr:
            badge = "PCVR"
            color = COLOR_PC
        elif has_pc_flat:
            badge = "PC"
            color = COLOR_PC
        else:
            badge = "Standalone Quest"
            color = COLOR_STANDALONE
    else:
        display_name = repo_name
        has_st = "standalone" in topics or lower.startswith("standalone-")
        has_pcvr = "pcvr" in topics or lower.startswith("pcvr-")
        has_pc_flat = "pc" in topics or "pc-flat" in topics or lower.startswith("pc-")

        if has_st and (has_pcvr or has_pc_flat):
            badge = "Quest + PCVR" if has_pcvr else "Quest + PC"
            color = COLOR_BOTH
        elif has_st:
            badge = "Standalone Quest"
            color = COLOR_STANDALONE
        elif has_pcvr:
            badge = "PCVR"
            color = COLOR_PC
        elif has_pc_flat:
            badge = "PC"
            color = COLOR_PC
        elif lower.startswith("mod-") or "librehaptics-mod" in topics:
            badge = "Game Mod"
            color = COLOR_BOTH
        else:
            badge = "Ecosystem"
            color = COLOR_ECOSYSTEM

    if is_prerelease:
        color = COLOR_PRERELEASE
        badge = f"Pre-release • {badge}"

    return {
        "display_name": display_name,
        "badge": badge,
        "color": color,
    }


def format_release_title(
    display_name: str,
    release_name: str,
    tag_name: str,
    is_prerelease: bool,
) -> str:
    """Build a concise release title without redundant version duplication."""
    rel = " ".join((release_name or "").split())
    tag = (tag_name or "").strip()
    ver = tag.lstrip("vV")

    if not rel or rel.lower() == tag.lower() or (ver and rel.lower() == ver.lower()):
        title = f"{display_name} {tag}".strip()
    elif ver and ver.lower() in rel.lower():
        title = rel
    elif tag:
        title = f"{rel} ({tag})"
    else:
        title = rel

    if is_prerelease:
        lower_title = title.lower()
        if not any(tok in lower_title for tok in ("beta", "alpha", "rc", "pre-release", "prerelease")):
            title = f"{title} (Pre-release)"

    return clip_text(title, DISCORD_MAX_TITLE_CHARS)


def clean_release_body(
    raw_body: str | None,
    html_url: str,
    max_chars: int = DISCORD_MAX_DESC_CHARS,
) -> tuple[str, str]:
    """Sanitize release notes Markdown for Discord and extract compare URL."""
    text = (raw_body or "").replace("\r\n", "\n").replace("\r", "\n")
    text = HTML_COMMENT_RE.sub("", text)
    text = text.replace("\u2014", "-").replace("\u2013", "-")

    compare_url = ""
    compare_match = COMPARE_URL_RE.search(text)
    if compare_match:
        compare_url = compare_match.group(0).rstrip(".,;)")

    text = FULL_CHANGELOG_LINE_RE.sub("", text)
    text = HEADING_RE.sub(r"### \2", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    if not text:
        return "New release published on GitHub.", compare_url

    if len(text) <= max_chars:
        return text, compare_url

    suffix = f"\n\n... *[Read full release notes]({html_url})*" if html_url else "\n\n..."
    budget = max(120, max_chars - len(suffix))
    clipped = clip_lines_to_limit(text, budget)
    return f"{clipped}{suffix}", compare_url


def is_checksum_asset(name: str) -> bool:
    """Return True for companion checksum files that should not clutter download links."""
    lower = name.strip().lower()
    return lower in CHECKSUM_FILENAMES or lower.endswith(CHECKSUM_SUFFIXES)


def build_downloads_field(
    assets: list[dict[str, Any]],
    html_url: str,
) -> dict[str, Any] | None:
    """Format downloadable release assets into a Discord embed field."""
    downloadables: list[dict[str, Any]] = []
    has_checksums = False

    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "").strip()
        url = str(asset.get("browser_download_url") or "").strip()
        if not name or not url:
            continue
        if is_checksum_asset(name):
            has_checksums = True
            continue
        size = int(asset.get("size") or 0)
        downloadables.append({"name": name, "url": url, "size": size})

    if not downloadables:
        return None

    def render_lines(items: list[dict[str, Any]], overflow_count: int) -> str:
        lines = [f"• [{item['name']}]({item['url']}) (`{format_bytes(item['size'])}`)" for item in items]
        if overflow_count > 0:
            if html_url:
                lines.append(
                    f"• ... and {overflow_count} more on the [Release page]({html_url})"
                )
            else:
                lines.append(f"• ... and {overflow_count} more")
        return "\n".join(lines)

    max_shown = 6 if len(downloadables) <= 6 else 5
    for count in range(min(max_shown, len(downloadables)), 0, -1):
        overflow = len(downloadables) - count
        rendered = render_lines(downloadables[:count], overflow)
        if len(rendered) <= DISCORD_MAX_FIELD_VALUE:
            field_name = "Downloads (SHA-256 verified)" if has_checksums else "Downloads"
            return {"name": field_name, "value": rendered, "inline": False}

    fallback = (
        f"[View {len(downloadables)} release files]({html_url})"
        if html_url
        else f"{len(downloadables)} release files attached"
    )
    field_name = "Downloads (SHA-256 verified)" if has_checksums else "Downloads"
    return {"name": field_name, "value": clip_text(fallback, DISCORD_MAX_FIELD_VALUE), "inline": False}


def parse_role_id(raw_role: str | None) -> str:
    """Extract a numeric Discord role snowflake ID from raw ID or <@&ID>."""
    cleaned = (raw_role or "").strip()
    if not cleaned:
        return ""
    match = ROLE_ID_RE.match(cleaned)
    return match.group(1) if match else ""


def count_embed_chars(embed: dict[str, Any]) -> int:
    """Calculate Discord's character count across all text fields of an embed."""
    total = len(str(embed.get("title") or ""))
    total += len(str(embed.get("description") or ""))
    footer = embed.get("footer")
    if isinstance(footer, dict):
        total += len(str(footer.get("text") or ""))
    author = embed.get("author")
    if isinstance(author, dict):
        total += len(str(author.get("name") or ""))
    for field in embed.get("fields") or []:
        if isinstance(field, dict):
            total += len(str(field.get("name") or ""))
            total += len(str(field.get("value") or ""))
    return total


def build_release_payload(
    org: str,
    repo: dict[str, Any],
    release: dict[str, Any],
    catalog_index: dict[str, dict[str, Any]],
    role_id: str = "",
) -> dict[str, Any]:
    """Construct the Discord webhook JSON payload for a GitHub Release."""
    repo_name = str(repo.get("name") or "").strip()
    repo_url = str(repo.get("html_url") or f"https://github.com/{org}/{repo_name}").strip()
    owner_avatar = str((repo.get("owner") or {}).get("avatar_url") or "").strip()
    tag_name = str(release.get("tag_name") or "").strip()
    release_name = str(release.get("name") or "").strip()
    html_url = str(release.get("html_url") or f"{repo_url}/releases/tag/{tag_name}").strip()
    is_prerelease = bool(release.get("prerelease"))

    meta = classify_repo(repo, catalog_index, is_prerelease=is_prerelease)
    title = format_release_title(meta["display_name"], release_name, tag_name, is_prerelease)
    description, compare_url = clean_release_body(release.get("body"), html_url)

    fields: list[dict[str, Any]] = []
    downloads_field = build_downloads_field(release.get("assets") or [], html_url)
    if downloads_field is not None:
        fields.append(downloads_field)

    link_parts = [f"[Release Page]({html_url})", f"[Repository]({repo_url})"]
    if compare_url:
        link_parts.append(f"[Compare]({compare_url})")
    fields.append(
        {
            "name": "Links",
            "value": clip_text("  •  ".join(link_parts), DISCORD_MAX_FIELD_VALUE),
            "inline": False,
        }
    )

    footer_parts = [f"{org}/{repo_name}"]
    if tag_name:
        footer_parts.append(tag_name)
    if is_prerelease:
        footer_parts.append("Pre-release")

    author_obj: dict[str, Any] = {
        "name": clip_text(f"{org}  •  {meta['badge']}", 256),
        "url": repo_url,
    }
    if owner_avatar:
        author_obj["icon_url"] = owner_avatar

    embed: dict[str, Any] = {
        "author": author_obj,
        "title": title,
        "url": html_url,
        "color": meta["color"],
        "description": description,
        "fields": fields,
        "footer": {"text": clip_text("  •  ".join(footer_parts), 2048)},
    }
    timestamp = str(release.get("published_at") or release.get("created_at") or "").strip()
    if timestamp:
        embed["timestamp"] = timestamp

    over = count_embed_chars(embed) - DISCORD_MAX_EMBEDS_CHARS
    if over > 0:
        target_len = max(80, len(embed["description"]) - over - 40)
        embed["description"], _ = clean_release_body(
            release.get("body"), html_url, max_chars=target_len
        )
        if count_embed_chars(embed) > DISCORD_MAX_EMBEDS_CHARS:
            embed["description"] = clip_text(
                embed["description"],
                max(32, len(embed["description"]) - (count_embed_chars(embed) - DISCORD_MAX_EMBEDS_CHARS)),
            )

    payload: dict[str, Any] = {
        "username": "LibreHaptics Releases",
        "embeds": [embed],
    }
    if owner_avatar:
        payload["avatar_url"] = owner_avatar

    parsed_role = parse_role_id(role_id)
    if parsed_role:
        payload["content"] = f"<@&{parsed_role}>"
        payload["allowed_mentions"] = {"roles": [parsed_role]}
    else:
        payload["allowed_mentions"] = {"parse": []}

    return payload


def post_discord_webhook(webhook_url: str, payload: dict[str, Any]) -> dict[str, Any]:
    """POST a payload to a Discord Webhook, handling rate limits (429) and transient errors."""
    base_url = webhook_url.split("?", 1)[0].rstrip("/")
    post_url = f"{base_url}?wait=true"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    last_exc: Exception | None = None
    for attempt in range(1, 5):
        req = urllib.request.Request(
            post_url,
            data=data,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                body = resp.read().decode("utf-8")
                return json.loads(body) if body.strip() else {}
        except urllib.error.HTTPError as exc:
            last_exc = exc
            err_body = exc.read().decode("utf-8", errors="replace")
            if exc.code == 429 and attempt < 4:
                retry_after = 2.0
                try:
                    parsed = json.loads(err_body)
                    if isinstance(parsed, dict) and parsed.get("retry_after") is not None:
                        retry_after = float(parsed["retry_after"])
                except Exception:
                    hdr = exc.headers.get("Retry-After") if exc.headers else None
                    if hdr:
                        try:
                            retry_after = float(hdr)
                        except ValueError:
                            pass
                sleep_for = min(max(0.5, retry_after + 0.5), 30.0)
                print(
                    f"[warn] Discord rate limit (HTTP 429); waiting {sleep_for:.1f}s...",
                    file=sys.stderr,
                )
                time.sleep(sleep_for)
                continue
            if exc.code in (500, 502, 503, 504) and attempt < 3:
                sleep_for = 2.0 * attempt
                print(
                    f"[warn] Discord HTTP {exc.code}; retrying in {sleep_for:.1f}s...",
                    file=sys.stderr,
                )
                time.sleep(sleep_for)
                continue
            raise RuntimeError(f"Discord POST failed (HTTP {exc.code}): {err_body}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            last_exc = exc
            if attempt < 3:
                sleep_for = 2.0 * attempt
                print(
                    f"[warn] Discord POST error ({exc}); retrying in {sleep_for:.1f}s...",
                    file=sys.stderr,
                )
                time.sleep(sleep_for)
                continue
            raise RuntimeError(f"Discord POST failed: {exc}") from exc

    raise RuntimeError(f"Discord POST failed after retries: {last_exc}")


def load_state(path: Path, org: str) -> dict[str, Any]:
    """Load persisted release state or return a fresh uninitialized structure."""
    default: dict[str, Any] = {
        "schemaVersion": 1,
        "org": org,
        "initialized": False,
        "updatedAt": "",
        "repos": {},
    }
    if not path.exists():
        return default
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[warn] Failed to parse state file {path}: {exc}", file=sys.stderr)
        return default
    if not isinstance(loaded, dict):
        return default
    if not isinstance(loaded.get("repos"), dict):
        loaded["repos"] = {}
    loaded.setdefault("schemaVersion", 1)
    loaded.setdefault("org", org)
    loaded.setdefault("initialized", False)
    loaded.setdefault("updatedAt", "")
    return loaded


def save_state(path: Path, state: dict[str, Any], now: datetime) -> None:
    """Persist state deterministically with sorted repository keys."""
    repos = state.get("repos") or {}
    normalized_repos: dict[str, Any] = {}
    for repo_name in sorted(repos.keys(), key=str.lower):
        entry = repos[repo_name]
        if not isinstance(entry, dict):
            continue
        ids = [str(i) for i in (entry.get("announcedIds") or [])]
        if len(ids) > MAX_ANNOUNCED_IDS_PER_REPO:
            ids = ids[-MAX_ANNOUNCED_IDS_PER_REPO:]
        normalized_repos[repo_name] = {
            "announcedIds": ids,
            "lastTag": str(entry.get("lastTag") or ""),
            "lastPublishedAt": str(entry.get("lastPublishedAt") or ""),
        }

    out = {
        "schemaVersion": 1,
        "org": str(state.get("org") or "LibreHaptics"),
        "initialized": bool(state.get("initialized")),
        "updatedAt": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repos": normalized_repos,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def record_release_in_state(state: dict[str, Any], repo_name: str, release: dict[str, Any]) -> None:
    """Record a release ID and metadata in the in-memory state object."""
    repos = state.setdefault("repos", {})
    entry = repos.setdefault(
        repo_name,
        {"announcedIds": [], "lastTag": "", "lastPublishedAt": ""},
    )
    rel_id = str(release.get("id") or "")
    ids: list[str] = [str(i) for i in (entry.get("announcedIds") or [])]
    if rel_id and rel_id not in ids:
        ids.append(rel_id)
    if len(ids) > MAX_ANNOUNCED_IDS_PER_REPO:
        ids = ids[-MAX_ANNOUNCED_IDS_PER_REPO:]
    entry["announcedIds"] = ids

    pub_str = str(release.get("published_at") or release.get("created_at") or "").strip()
    tag_str = str(release.get("tag_name") or "").strip()
    cur_pub = parse_iso_timestamp(entry.get("lastPublishedAt"))
    new_pub = parse_iso_timestamp(pub_str)
    if not entry.get("lastTag") or (new_pub and (cur_pub is None or new_pub >= cur_pub)):
        entry["lastTag"] = tag_str
        entry["lastPublishedAt"] = pub_str


def release_sort_key(release: dict[str, Any]) -> tuple[datetime, int]:
    """Chronological ascending key (oldest first)."""
    dt = (
        parse_iso_timestamp(release.get("published_at"))
        or parse_iso_timestamp(release.get("created_at"))
        or datetime.fromtimestamp(0, tz=timezone.utc)
    )
    return dt, int(release.get("id") or 0)


def write_step_summary(lines: list[str]) -> None:
    """Append Markdown lines to GITHUB_STEP_SUMMARY if configured."""
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_path:
        return
    try:
        with open(summary_path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception as exc:
        print(f"[warn] Failed writing GITHUB_STEP_SUMMARY: {exc}", file=sys.stderr)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Watch a GitHub organization and announce new releases to Discord."
    )
    parser.add_argument(
        "--org",
        default=(os.environ.get("DISCORD_RELEASES_ORG") or "LibreHaptics"),
        help="GitHub organization name (default: LibreHaptics).",
    )
    parser.add_argument(
        "--mode",
        choices=["normal", "bootstrap", "announce_latest", "dry_run"],
        default="normal",
        help="Execution mode (default: normal).",
    )
    parser.add_argument(
        "--repo",
        default="",
        help="Target repository name for announce_latest or targeted dry_run.",
    )
    parser.add_argument(
        "--state-file",
        type=Path,
        default=DEFAULT_STATE_FILE,
        help="Path to JSON state file.",
    )
    parser.add_argument(
        "--catalog-url",
        default=DEFAULT_CATALOG_URL,
        help="URL to LibreHaptics-Catalog JSON (empty to disable).",
    )
    parser.add_argument(
        "--exclude",
        default="",
        help="Comma-separated repository names to ignore.",
    )
    parser.add_argument(
        "--min-age-seconds",
        type=int,
        default=120,
        help="Minimum age before announcing a release so asset uploads finish (default: 120).",
    )
    parser.add_argument(
        "--max-age-days",
        type=int,
        default=14,
        help="Mark unseen releases older than this as seen without posting (default: 14).",
    )
    parser.add_argument(
        "--per-repo-releases",
        type=int,
        default=10,
        help="Number of recent releases to inspect per repository (default: 10).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Alias for --mode dry_run.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    mode = "dry_run" if args.dry_run else args.mode
    org = args.org.strip()
    target_repo = args.repo.strip()
    if "/" in target_repo:
        target_repo = target_repo.split("/", 1)[1].strip()

    token = (os.environ.get("GITHUB_TOKEN") or "").strip() or None
    webhook_url = (os.environ.get("DISCORD_RELEASES_WEBHOOK_URL") or "").strip()
    role_id = parse_role_id(os.environ.get("DISCORD_RELEASES_ROLE_ID"))

    env_excludes = (os.environ.get("DISCORD_RELEASES_EXCLUDE_REPOS") or "").split(",")
    cli_excludes = (args.exclude or "").split(",")
    exclude_set = {item.strip().lower() for item in (*env_excludes, *cli_excludes) if item.strip()}

    now = datetime.now(timezone.utc)
    state = load_state(args.state_file, org)
    state_initialized = bool(state.get("initialized"))

    if mode == "announce_latest":
        if not target_repo:
            print("[error] --repo is required when --mode announce_latest is used.", file=sys.stderr)
            return 2
        if not webhook_url:
            print("[error] DISCORD_RELEASES_WEBHOOK_URL is not set.", file=sys.stderr)
            return 1

        repo_url = f"https://api.github.com/repos/{org}/{target_repo}"
        repo_meta, _ = github_get_json(repo_url, token=token)
        if not isinstance(repo_meta, dict):
            print(f"[error] Repository {org}/{target_repo} not found.", file=sys.stderr)
            return 1

        releases = fetch_repo_releases(org, target_repo, token=token, per_page=args.per_repo_releases)
        if not releases:
            print(f"No published releases found for {org}/{target_repo}.")
            write_step_summary(
                [f"### Discord Releases ({mode})", f"- No published releases found for `{org}/{target_repo}`."]
            )
            return 0

        latest = max(releases, key=release_sort_key)
        catalog_index = fetch_catalog_index(args.catalog_url)
        payload = build_release_payload(org, repo_meta, latest, catalog_index, role_id=role_id)
        post_discord_webhook(webhook_url, payload)
        print(f"Announced latest release {org}/{target_repo} {latest.get('tag_name')} to Discord.")

        if state_initialized:
            record_release_in_state(state, target_repo, latest)
            save_state(args.state_file, state, now)

        write_step_summary(
            [
                "### Discord Releases (announce_latest)",
                f"- Announced `{org}/{target_repo}` `{latest.get('tag_name')}`.",
            ]
        )
        return 0

    if mode == "dry_run" and target_repo:
        repo_url = f"https://api.github.com/repos/{org}/{target_repo}"
        repo_meta, _ = github_get_json(repo_url, token=token)
        if not isinstance(repo_meta, dict):
            print(f"[error] Repository {org}/{target_repo} not found.", file=sys.stderr)
            return 1
        releases = fetch_repo_releases(org, target_repo, token=token, per_page=args.per_repo_releases)
        if not releases:
            print(f"No published releases found for {org}/{target_repo}.")
            return 0
        latest = max(releases, key=release_sort_key)
        catalog_index = fetch_catalog_index(args.catalog_url)
        payload = build_release_payload(org, repo_meta, latest, catalog_index, role_id=role_id)
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    repos = list_org_repos(org, token=token, exclude=exclude_set)
    print(f"Discovered {len(repos)} active public repositories in {org}.")

    if mode == "bootstrap" or (mode == "normal" and not state_initialized):
        total_recorded = 0
        state["org"] = org
        state["initialized"] = True
        for repo in repos:
            repo_name = str(repo["name"])
            releases = fetch_repo_releases(org, repo_name, token=token, per_page=args.per_repo_releases)
            for rel in sorted(releases, key=release_sort_key):
                record_release_in_state(state, repo_name, rel)
                total_recorded += 1
        save_state(args.state_file, state, now)
        print(
            f"Bootstrapped release state across {len(repos)} repositories "
            f"({total_recorded} existing releases recorded; 0 Discord messages sent)."
        )
        write_step_summary(
            [
                "### Discord Releases (bootstrap)",
                f"- Scanned `{len(repos)}` active repositories in `{org}`.",
                f"- Recorded `{total_recorded}` existing releases without sending notifications.",
            ]
        )
        return 0

    if mode == "dry_run" and not state_initialized:
        catalog_index = fetch_catalog_index(args.catalog_url)
        preview_items: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for repo in repos:
            releases = fetch_repo_releases(org, str(repo["name"]), token=token, per_page=args.per_repo_releases)
            if releases:
                latest = max(releases, key=release_sort_key)
                preview_items.append((repo, latest))
        preview_items.sort(key=lambda item: release_sort_key(item[1]), reverse=True)
        previews = [
            build_release_payload(org, repo, rel, catalog_index, role_id=role_id)
            for repo, rel in preview_items[:3]
        ]
        print(
            json.dumps(
                {
                    "note": "State is not initialized yet; first live run will bootstrap without posting.",
                    "previewCount": len(previews),
                    "previews": previews,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    if mode == "normal" and not webhook_url:
        print("DISCORD_RELEASES_WEBHOOK_URL is not set - skipping Discord release check.")
        write_step_summary(
            ["### Discord Releases", "- Skipped: `DISCORD_RELEASES_WEBHOOK_URL` secret is not configured."]
        )
        return 0

    catalog_index = fetch_catalog_index(args.catalog_url)
    pending: list[tuple[dict[str, Any], dict[str, Any]]] = []
    stale_marked = 0
    too_fresh_skipped = 0
    latest_candidates: list[tuple[dict[str, Any], dict[str, Any]]] = []

    for repo in repos:
        repo_name = str(repo["name"])
        releases = fetch_repo_releases(org, repo_name, token=token, per_page=args.per_repo_releases)
        if not releases:
            continue

        if mode == "dry_run":
            latest_candidates.append((repo, max(releases, key=release_sort_key)))

        repo_state = (state.get("repos") or {}).get(repo_name) or {}
        seen_ids = {str(i) for i in (repo_state.get("announcedIds") or [])}

        for rel in releases:
            rel_id = str(rel.get("id") or "")
            if not rel_id or rel_id in seen_ids:
                continue
            pub_dt = parse_iso_timestamp(rel.get("published_at") or rel.get("created_at"))
            if pub_dt is not None:
                age_seconds = (now - pub_dt).total_seconds()
                if age_seconds > args.max_age_days * 86400:
                    if mode != "dry_run":
                        record_release_in_state(state, repo_name, rel)
                    stale_marked += 1
                    continue
                if age_seconds < args.min_age_seconds:
                    too_fresh_skipped += 1
                    continue
            pending.append((repo, rel))

    pending.sort(key=lambda item: release_sort_key(item[1]))

    if mode == "dry_run":
        if pending:
            payloads = [
                build_release_payload(org, repo, rel, catalog_index, role_id=role_id)
                for repo, rel in pending
            ]
            print(
                json.dumps(
                    {
                        "pendingCount": len(payloads),
                        "tooFreshSkipped": too_fresh_skipped,
                        "staleCount": stale_marked,
                        "payloads": payloads,
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
        else:
            latest_candidates.sort(key=lambda item: release_sort_key(item[1]), reverse=True)
            previews = [
                build_release_payload(org, repo, rel, catalog_index, role_id=role_id)
                for repo, rel in latest_candidates[:3]
            ]
            print(
                json.dumps(
                    {
                        "pendingCount": 0,
                        "tooFreshSkipped": too_fresh_skipped,
                        "staleCount": stale_marked,
                        "note": "No pending releases; showing latest 3 org releases as preview.",
                        "previews": previews,
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
        return 0

    if stale_marked > 0:
        save_state(args.state_file, state, now)

    announced: list[str] = []
    failed_exc: Exception | None = None
    for idx, (repo, rel) in enumerate(pending):
        repo_name = str(repo["name"])
        tag_name = str(rel.get("tag_name") or "")
        payload = build_release_payload(org, repo, rel, catalog_index, role_id=role_id)
        try:
            post_discord_webhook(webhook_url, payload)
        except Exception as exc:
            failed_exc = exc
            print(f"[error] Failed announcing {org}/{repo_name} {tag_name}: {exc}", file=sys.stderr)
            break

        record_release_in_state(state, repo_name, rel)
        save_state(args.state_file, state, now)
        announced.append(f"{org}/{repo_name} {tag_name}")
        print(f"Announced {org}/{repo_name} {tag_name}")

        if idx + 1 < len(pending):
            time.sleep(DEFAULT_CONSECUTIVE_DELAY)

    summary_lines = [
        "### Discord Releases",
        f"- Scanned `{len(repos)}` active repositories in `{org}`.",
        f"- Announced `{len(announced)}` release(s).",
    ]
    if announced:
        summary_lines.extend(f"  - `{item}`" for item in announced)
    if stale_marked:
        summary_lines.append(f"- Marked `{stale_marked}` older release(s) as seen without posting.")
    if too_fresh_skipped:
        summary_lines.append(
            f"- Deferred `{too_fresh_skipped}` very recent release(s) (< {args.min_age_seconds}s) for next run."
        )
    if failed_exc is not None:
        summary_lines.append(f"- Error: `{failed_exc}`")
    write_step_summary(summary_lines)

    if failed_exc is not None:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
