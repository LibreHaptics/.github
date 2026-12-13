#!/usr/bin/env python3
"""Generate GitHub Release notes from git history and prioritized diffs via OpenRouter."""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

EXCLUDED_BASENAMES = {
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "gradlew",
    "gradlew.bat",
    "changelog.md",
    "license",
    ".gitignore",
    ".gitattributes",
}

EXCLUDED_GLOBS = (
    "*.lock",
    "*.min.*",
    "*.map",
    "*.svg",
    "*.png",
    "*.jpg",
    "*.jpeg",
    "*.webp",
    "*.gif",
    "*.ico",
    "*.ttf",
    "*.otf",
    "*.woff*",
    "*.wav",
    "*.ogg",
    "*.mp3",
    "*.apk",
    "*.jar",
    "*.so",
    "*.dll",
    "*.exe",
    "*.bin",
    "*.sln",
    "gradle/wrapper/*",
    "*/gradle/wrapper/*",
    "docs/RELEASE-*.md",
    "LICENSE-*",
    "COPYING*",
)

PRIORITY1_EXTS = {
    ".cs",
    ".cpp",
    ".cc",
    ".c",
    ".h",
    ".hpp",
    ".java",
    ".kt",
    ".py",
    ".axaml",
    ".xaml",
    ".lhfx",
    ".cfg",
    ".csproj",
    ".gradle",
    ".kts",
}

PRIORITY1_BASENAMES = {
    "librehaptics-mod.json",
    "manifest.json",
    "versions.json",
    "qpm.json",
    "cmakelists.txt",
    "androidmanifest.xml",
    "gradle.properties",
}

PRIORITY2_EXTS = {".sh", ".ps1", ".md", ".yml", ".yaml", ".json"}
TEST_DIR_RE = re.compile(r"(^|/)tests?/", re.IGNORECASE)
TEST_FILE_RE = re.compile(r"(^test_.*|.*Tests?\.[^.]+)$")


def run_git(args: list[str], check: bool = False) -> subprocess.CompletedProcess[str]:
    """Run a git command in the current working directory."""
    return subprocess.run(
        ["git", *args],
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=check,
    )


def git_output(args: list[str]) -> str | None:
    """Return stripped stdout of a git command, or None on failure."""
    res = run_git(args)
    if res.returncode != 0:
        return None
    return res.stdout.strip()


def normalize_tag_prefix(version: str) -> str:
    """Ensure a version string carries a leading v prefix."""
    cleaned = version.strip()
    if cleaned.startswith(("v", "V")):
        return cleaned
    return f"v{cleaned}"


def resolve_tag(explicit_tag: str) -> str:
    """Resolve release tag from CLI arg, GitHub env, manifests, or git tags."""
    if explicit_tag.strip():
        return explicit_tag.strip()

    if os.environ.get("GITHUB_REF_TYPE") == "tag":
        ref_name = os.environ.get("GITHUB_REF_NAME", "").strip()
        if ref_name:
            return ref_name

    mod_json = Path("librehaptics-mod.json")
    if mod_json.is_file():
        try:
            ver = str(json.loads(mod_json.read_text(encoding="utf-8")).get("version") or "").strip()
            if ver:
                return normalize_tag_prefix(ver)
        except Exception:
            pass

    gradle_props = Path("gradle.properties")
    if gradle_props.is_file():
        for line in gradle_props.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                key, val = stripped.split("=", 1)
                if key.strip() == "mod_version" and val.strip():
                    return normalize_tag_prefix(val.strip())

    described = git_output(["describe", "--tags", "--abbrev=0", "--exclude=*-test*", "HEAD"])
    return described or "HEAD"


def resolve_git_range(tag: str) -> tuple[str, str, str, bool]:
    """Resolve (target_ref, prev_tag, diff_range, is_initial)."""
    tag_exists = False
    if tag and tag != "HEAD":
        tag_exists = git_output(["rev-parse", "--verify", "--quiet", f"{tag}^{{commit}}"]) is not None

    if tag_exists:
        target_ref = tag
        prev_tag = git_output(["describe", "--tags", "--abbrev=0", "--exclude=*-test*", f"{tag}^"]) or ""
    else:
        target_ref = "HEAD"
        prev_tag = git_output(["describe", "--tags", "--abbrev=0", "--exclude=*-test*", "HEAD"]) or ""
        if prev_tag:
            prev_commit = git_output(["rev-parse", "--verify", "--quiet", f"{prev_tag}^{{commit}}"])
            head_commit = git_output(["rev-parse", "--verify", "--quiet", "HEAD"])
            if prev_commit and head_commit and prev_commit == head_commit:
                prev_tag = (
                    git_output(["describe", "--tags", "--abbrev=0", "--exclude=*-test*", "HEAD^"])
                    or ""
                )

    if prev_tag:
        return target_ref, prev_tag, f"{prev_tag}..{target_ref}", False
    return target_ref, "", target_ref, True


def cap_lines(text: str, max_lines: int) -> str:
    """Cap text to at most max_lines lines."""
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text.strip()
    omitted = len(lines) - max_lines
    kept = "\n".join(lines[:max_lines])
    return f"{kept}\n[... omitted {omitted} additional lines ...]"


def collect_commits_and_stat(target_ref: str, diff_range: str, is_initial: bool) -> tuple[str, str]:
    """Collect commit list and diff stat summary."""
    log_range = target_ref if is_initial else diff_range
    commits = git_output(["log", "--no-merges", "--pretty=format:- %s (%h)", "-n", "80", log_range]) or ""
    if not commits:
        commits = git_output(["log", "--pretty=format:- %s (%h)", "-n", "80", log_range]) or ""

    if is_initial:
        empty_tree = git_output(["hash-object", "-t", "tree", "/dev/null"]) or ""
        stat = git_output(["diff", "--stat", empty_tree, target_ref]) or "" if empty_tree else ""
    else:
        stat = git_output(["diff", "--stat", diff_range]) or ""

    return commits, cap_lines(stat, 120) if stat else ""


def git_show_capped(ref: str, path: str, max_bytes: int) -> str:
    """Read a tracked file at ref via git show, truncated to max_bytes."""
    res = run_git(["show", f"{ref}:{path}"])
    if res.returncode != 0 or not res.stdout.strip():
        return ""
    raw = res.stdout.strip().encode("utf-8", errors="replace")
    if len(raw) <= max_bytes:
        return raw.decode("utf-8", errors="replace")
    truncated = raw[:max_bytes].decode("utf-8", errors="replace")
    return f"{truncated}\n[... truncated {path} after {max_bytes} bytes ...]"


def collect_initial_context(target_ref: str) -> str:
    """Gather manifest and README context for an initial release."""
    sections: list[str] = []
    manifest = git_show_capped(target_ref, "librehaptics-mod.json", 8000)
    if manifest:
        sections.append(f"--- librehaptics-mod.json ---\n{manifest}")

    readme_budget = 20000
    for readme_name in ("README_LIBREHAPTICS.md", "README.md"):
        if readme_budget <= 0:
            break
        content = git_show_capped(target_ref, readme_name, readme_budget)
        if content:
            sections.append(f"--- {readme_name} ---\n{content}")
            readme_budget -= len(content.encode("utf-8", errors="replace"))

    return "\n\n".join(sections)


def is_excluded_path(path: str) -> bool:
    """Return True if path matches noise, binary, or boilerplate exclusions."""
    norm = path.replace("\\", "/").lstrip("./")
    base = norm.rsplit("/", 1)[-1].lower()
    if base in EXCLUDED_BASENAMES:
        return True
    if base.startswith(("license-", "copying")):
        return True
    for pattern in EXCLUDED_GLOBS:
        if fnmatch.fnmatch(norm, pattern) or fnmatch.fnmatch(base, pattern):
            return True
    return False


def file_priority(path: str) -> tuple[int, str]:
    """Return sort key prioritizing core code and manifests over tests and scripts."""
    norm = path.replace("\\", "/")
    base = norm.rsplit("/", 1)[-1]
    base_lower = base.lower()
    ext = Path(base_lower).suffix

    if TEST_DIR_RE.search(norm) or TEST_FILE_RE.match(base):
        return (3, norm)
    if ext in PRIORITY1_EXTS or base_lower in PRIORITY1_BASENAMES:
        return (1, norm)
    if ext in PRIORITY2_EXTS:
        return (2, norm)
    return (4, norm)


def parse_numstat_paths(diff_range: str) -> list[str]:
    """Return non-binary, non-excluded changed file paths in diff_range."""
    res = subprocess.run(
        ["git", "diff", "--numstat", "-z", diff_range],
        capture_output=True,
        check=False,
    )
    if res.returncode != 0 or not res.stdout:
        return []

    tokens = res.stdout.split(b"\x00")
    paths: list[str] = []
    idx = 0
    while idx < len(tokens):
        entry = tokens[idx]
        idx += 1
        if not entry:
            continue
        parts = entry.split(b"\t", 2)
        if len(parts) != 3:
            continue
        added_b, deleted_b, path_b = parts
        if not path_b:
            # Rename record in -z format: empty field followed by old\0new\0.
            if idx + 1 >= len(tokens):
                break
            _old_path = tokens[idx]
            path_b = tokens[idx + 1]
            idx += 2
        if added_b == b"-" and deleted_b == b"-":
            continue
        path = path_b.decode("utf-8", errors="replace")
        if not is_excluded_path(path):
            paths.append(path)
    return paths


def collect_prioritized_diff(diff_range: str, max_diff_bytes: int, max_file_lines: int) -> str:
    """Collect per-file diffs ordered by priority within max_diff_bytes."""
    paths = sorted(parse_numstat_paths(diff_range), key=file_priority)
    if not paths:
        return ""

    chunks: list[str] = []
    used_bytes = 0
    for idx, path in enumerate(paths):
        raw_diff = git_output(["diff", "--unified=2", diff_range, "--", path]) or ""
        if not raw_diff:
            continue
        lines = raw_diff.splitlines()
        if len(lines) > max_file_lines:
            raw_diff = "\n".join(lines[:max_file_lines]) + (
                f"\n[... truncated file diff after {max_file_lines} lines ...]"
            )
        chunk = raw_diff + "\n"
        chunk_bytes = len(chunk.encode("utf-8", errors="replace"))
        if used_bytes + chunk_bytes > max_diff_bytes:
            remaining = len(paths) - idx
            chunks.append(
                f"\n[... omitted {remaining} remaining lower-priority files; see CHANGED FILES above ...]"
            )
            break
        chunks.append(chunk)
        used_bytes += chunk_bytes

    return "\n".join(chunks).strip()


def build_prompt(
    repo: str,
    tag: str,
    diff_range: str,
    is_initial: bool,
    commits: str,
    stat: str,
    body_context: str,
) -> str:
    """Build the release-notes prompt for OpenRouter."""
    repo_label = repo or "LibreHaptics"
    tag_label = tag or diff_range
    if is_initial:
        sections_spec = (
            "  ### Highlights\n"
            "  ### Supported Features\n"
            "  ### Notes"
        )
        release_note = f"This is the initial release ({tag_label})."
        context_header = "=== INITIAL PROJECT CONTEXT ==="
    else:
        sections_spec = (
            "  ### Breaking Changes\n"
            "  ### Added\n"
            "  ### Changed\n"
            "  ### Fixed"
        )
        release_note = f"Incremental release range: {diff_range}."
        context_header = "=== PRIORITIZED CODE DIFF ==="

    return (
        f"You are a release engineer writing GitHub Release notes for {repo_label} "
        f"version {tag_label}.\n"
        f"{release_note}\n\n"
        "Rules:\n"
        "- Base every bullet strictly on the commits, changed files, and context below. "
        "Do not invent features.\n"
        "- Group items into Markdown sections (include ONLY non-empty sections):\n"
        f"{sections_spec}\n"
        "- Write concise, plain English focused on VR and PC players or end users "
        "(explain player-facing impact, skip internal CI or test-only churn unless it affects "
        "packaging or requirements).\n"
        "- Do not use long dashes (em-dash or en-dash); use colons, commas, or standard hyphens -.\n"
        "- Output ONLY the Markdown changelog body, with no intro, outro, or surrounding code fences.\n\n"
        f"=== COMMITS ===\n{commits or '(no commit messages available)'}\n\n"
        f"=== CHANGED FILES ===\n{stat or '(no file stat available)'}\n\n"
        f"{context_header}\n{body_context or '(no additional diff context)'}\n"
    )


def _build_candidate_models(model: str, fallback_models: list[str] | None) -> list[str]:
    """Return ordered, deduplicated list of candidate models to try."""
    candidates: list[str] = []
    for raw in [model, *(fallback_models or [])]:
        cleaned = raw.strip()
        if cleaned and cleaned not in candidates:
            candidates.append(cleaned)
    return candidates


def call_openrouter(
    api_url: str,
    api_key: str,
    repo: str,
    model: str,
    prompt: str,
    max_tokens: int,
    timeout: int,
    retry_base_delay: int,
    fallback_models: list[str] | None = None,
) -> tuple[str, str]:
    """Call OpenRouter chat completions with retries/fallback and return (content, used_model)."""
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": f"https://github.com/{repo or 'LibreHaptics'}",
        "X-Title": "LibreHaptics AI Changelog",
    }

    candidates = _build_candidate_models(model, fallback_models)
    last_err: Exception | None = None

    for model_idx, candidate_model in enumerate(candidates):
        max_attempts_per_model = 3 if candidate_model == "openrouter/free" else 2
        reasoning_cfg: dict[str, object] | None = {"effort": "low"}
        attempt_max_tokens = max_tokens

        for attempt in range(1, max_attempts_per_model + 1):
            payload: dict[str, object] = {
                "model": candidate_model,
                "temperature": 0.2,
                "max_tokens": attempt_max_tokens,
                "messages": [{"role": "user", "content": prompt}],
            }
            if reasoning_cfg is not None:
                payload["reasoning"] = reasoning_cfg
            encoded = json.dumps(payload).encode("utf-8")

            req = urllib.request.Request(api_url, data=encoded, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                if isinstance(data, dict) and "error" in data:
                    raise RuntimeError(f"OpenRouter API error: {data['error']}")
                choices = data.get("choices") or []
                first_choice = choices[0] if choices else {}
                msg = first_choice.get("message") or {}
                content = str(msg.get("content") or "").strip()
                if not content:
                    finish_reason = str(first_choice.get("finish_reason") or "")
                    if finish_reason == "length" or msg.get("reasoning"):
                        reasoning_cfg = {"effort": "none"}
                        attempt_max_tokens = max(attempt_max_tokens, 6144)
                    raise RuntimeError(f"Empty content returned by model: {json.dumps(data)}")
                return content, str(data.get("model") or candidate_model)
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")
                if exc.code == 400 and "reasoning" in body.lower() and reasoning_cfg is not None:
                    reasoning_cfg = None
                    last_err = RuntimeError(f"HTTP 400 (reasoning unsupported): {body}")
                    if attempt < max_attempts_per_model:
                        print(
                            f"[{candidate_model}] Attempt {attempt}/{max_attempts_per_model} "
                            "rejected reasoning parameter; retrying without reasoning...",
                            file=sys.stderr,
                        )
                        time.sleep(1)
                        continue
                    break
                if exc.code == 404:
                    hint = (
                        " (Hint: for :free models, check https://openrouter.ai/settings/privacy "
                        "to allow free endpoint data policies)"
                    )
                else:
                    hint = ""
                last_err = RuntimeError(f"HTTP {exc.code}: {body}{hint}")
                retryable = exc.code in (429, 500, 502, 503, 504)
                if attempt < max_attempts_per_model and retryable:
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    if retry_after and retry_after.isdigit():
                        delay = max(1, min(30, int(retry_after)))
                    else:
                        delay = retry_base_delay * attempt
                    print(
                        f"[{candidate_model}] Attempt {attempt}/{max_attempts_per_model} failed "
                        f"(HTTP {exc.code}); retrying in {delay}s...",
                        file=sys.stderr,
                    )
                    if delay > 0:
                        time.sleep(delay)
                else:
                    break
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, RuntimeError) as exc:
                last_err = exc
                if attempt < max_attempts_per_model:
                    delay = 2 if "Empty content returned by model" in str(exc) else retry_base_delay * attempt
                    print(
                        f"[{candidate_model}] Attempt {attempt}/{max_attempts_per_model} failed "
                        f"({type(exc).__name__}): {exc}; retrying in {delay}s...",
                        file=sys.stderr,
                    )
                    if delay > 0:
                        time.sleep(delay)
                else:
                    break

        if model_idx + 1 < len(candidates):
            print(
                f"Model '{candidate_model}' failed ({last_err}); falling back to '{candidates[model_idx + 1]}'...",
                file=sys.stderr,
            )

    raise RuntimeError(f"OpenRouter call failed: {last_err}")


def sanitize_output(raw: str, repo: str, prev_tag: str, tag: str) -> str:
    """Normalize fences, dashes, and append Full Changelog link when applicable."""
    text = raw.strip()
    fence_match = re.match(r"^```[a-zA-Z0-9_-]*\s*\n(.*?)\n```\s*$", text, re.DOTALL)
    if fence_match:
        text = fence_match.group(1).strip()

    for dash in ("\u2014", "\u2013"):
        text = text.replace(f" {dash} ", " - ").replace(dash, "-")

    if len(text) < 20 or not any(
        line.lstrip().startswith(("- ", "* ", "#")) for line in text.splitlines()
    ):
        raise ValueError("Generated changelog did not contain valid Markdown headings or bullets")

    if prev_tag and tag and tag != "HEAD" and repo and "compare/" not in text:
        text += f"\n\n**Full Changelog**: https://github.com/{repo}/compare/{prev_tag}...{tag}"

    return text.rstrip() + "\n"


def write_github_outputs(generated: bool, notes_file: str, diff_range: str) -> None:
    """Write step outputs to GITHUB_OUTPUT when available."""
    gh_output = os.environ.get("GITHUB_OUTPUT", "").strip()
    if not gh_output:
        return
    with open(gh_output, "a", encoding="utf-8") as f:
        f.write(f"generated={'true' if generated else 'false'}\n")
        f.write(f"notes_file={notes_file}\n")
        f.write(f"range={diff_range}\n")


def write_step_summary(tag: str, content: str) -> None:
    """Append generated release notes preview to GITHUB_STEP_SUMMARY."""
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_path:
        return
    with open(summary_path, "a", encoding="utf-8") as f:
        f.write(f"## AI Release Notes Preview ({tag})\n\n{content}\n")


def soft_fail(message: str, diff_range: str, strict: bool) -> int:
    """Emit a GitHub Actions warning and return 0 (or 1 when strict)."""
    print(f"::warning::{message}", file=sys.stderr)
    write_github_outputs(False, "", diff_range)
    return 1 if strict else 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate AI Release Notes via OpenRouter.")
    parser.add_argument("--tag", default="", help="Target release tag (e.g. v1.2.0)")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""), help="owner/repo")
    parser.add_argument("--model", default="google/gemma-4-26b-a4b-it:free", help="OpenRouter model")
    parser.add_argument(
        "--fallback-models",
        default="openrouter/free",
        help="Comma-separated fallback OpenRouter models (empty to disable)",
    )
    parser.add_argument("--output", default="RELEASE_NOTES.md", help="Output Markdown path")
    parser.add_argument(
        "--api-url",
        default="https://openrouter.ai/api/v1/chat/completions",
        help="OpenRouter chat completions URL",
    )
    parser.add_argument("--max-diff-bytes", type=int, default=100000, help="Max diff payload bytes")
    parser.add_argument("--max-file-lines", type=int, default=150, help="Max diff lines per file")
    parser.add_argument("--max-tokens", type=int, default=4096, help="Max completion tokens")
    parser.add_argument("--timeout", type=int, default=120, help="HTTP request timeout seconds")
    parser.add_argument("--retry-base-delay", type=int, default=10, help="Base retry backoff seconds")
    parser.add_argument("--dry-run", action="store_true", help="Print prompt stats and preview only")
    parser.add_argument("--strict", action="store_true", help="Exit 1 on failure instead of soft-fail")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    tag = resolve_tag(args.tag)
    target_ref, prev_tag, diff_range, is_initial = resolve_git_range(tag)

    commits, stat = collect_commits_and_stat(target_ref, diff_range, is_initial)
    if is_initial:
        body_context = collect_initial_context(target_ref)
    else:
        body_context = collect_prioritized_diff(diff_range, args.max_diff_bytes, args.max_file_lines)

    prompt = build_prompt(args.repo, tag, diff_range, is_initial, commits, stat, body_context)

    if args.dry_run:
        print(f"Repository : {args.repo or '<unset>'}")
        print(f"Tag        : {tag}")
        print(f"Target ref : {target_ref}")
        print(f"Prev tag   : {prev_tag or '<none>'}")
        print(f"Range      : {diff_range} ({'initial' if is_initial else 'incremental'})")
        print(f"Prompt len : {len(prompt.encode('utf-8'))} bytes ({len(prompt)} chars)")
        print("--- PROMPT PREVIEW ---")
        print(prompt)
        write_github_outputs(False, "", diff_range)
        return 0

    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        return soft_fail(
            "OPENROUTER_API_KEY is not set; skipping AI changelog generation (falling back to GitHub release notes).",
            diff_range,
            args.strict,
        )

    fallback_models = [m.strip() for m in args.fallback_models.split(",") if m.strip()]
    try:
        raw_content, used_model = call_openrouter(
            api_url=args.api_url,
            api_key=api_key,
            repo=args.repo,
            model=args.model,
            prompt=prompt,
            max_tokens=args.max_tokens,
            timeout=args.timeout,
            retry_base_delay=args.retry_base_delay,
            fallback_models=fallback_models,
        )
        notes = sanitize_output(raw_content, args.repo, prev_tag, tag)
    except Exception as exc:
        return soft_fail(
            f"AI changelog generation failed ({exc}); falling back to GitHub release notes.",
            diff_range,
            args.strict,
        )

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(notes, encoding="utf-8")

    write_step_summary(tag, notes)
    write_github_outputs(True, str(out_path), diff_range)
    print(f"Generated AI release notes with '{used_model}' at {out_path} (range: {diff_range}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
