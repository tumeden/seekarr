"""Write notes from commits: a draft of the next release, or a dev to main pull request.

Run with --pull-request to print the notes for what dev has that main does not.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = os.environ["GITHUB_REPOSITORY"]
OWNER = REPO.split("/")[0]
# Releases up to v0.7.0 were squashed into main, so git cannot tell that the
# dev commits behind them were already released. This is where dev caught up.
ALREADY_RELEASED = "c52668a16119ed4d9bcfc3ccf95d91754e94994c"
SECTIONS = ("Breaking Changes", "Features", "Fixes", "Performance", "Other Changes", "Internal", "Dependencies")
SECTION_BY_TYPE = {
    "feat": "Features",
    "fix": "Fixes",
    "perf": "Performance",
    "build": "Internal",
    "ci": "Internal",
    "docs": "Internal",
    "refactor": "Internal",
}
HIDDEN_TYPES = {"chore", "release", "style", "test"}
PREFIX = re.compile(r"^(?P<type>[a-z]+)(?:\((?P<scope>[^)]*)\))?(?P<breaking>!)?:\s*(?P<text>.+)$", re.IGNORECASE)
UPDATE = re.compile(
    r"^(?:Bumps|Updates) (?:the requirements on )?\[?`?([^\s`\]]+)`?\]?.*? to v?(\d[\w.]*?)\.?$", re.MULTILINE
)
TITLE_UPDATE = re.compile(r"(?:bump|update) (\S+) .*?to (?:[<>=~]+)?v?(\d[\w.]*)", re.IGNORECASE)


def run(*args: str) -> str:
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, encoding="utf-8").stdout.strip("\r\n")


def api(path: str, *args: str):
    return json.loads(run("gh", "api", path, *args))


def parse_version(tag: str) -> tuple[int, int, int]:
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", tag.strip())
    if not match:
        raise SystemExit(f"{tag!r} is not a version like 0.8.0")
    return int(match[1]), int(match[2]), int(match[3])


def list_commits(base: str, ref: str) -> list[tuple[str, str, str]]:
    log = run(
        "git",
        "log",
        "--reverse",
        "--no-merges",
        "--format=%H%x1f%s%x1f%b%x1e",
        ref,
        f"^{base}",
        f"^{ALREADY_RELEASED}",
    )
    return [tuple(entry.strip("\n").split("\x1f")) for entry in log.split("\x1e") if entry.strip()]


def find_pull_request(sha: str) -> dict | None:
    """The PR that brought a commit in, ignoring the PRs that merge dev into main."""
    for pull in api(f"repos/{REPO}/commits/{sha}/pulls"):
        if pull["merged_at"] and pull["head"]["ref"] != "dev":
            return pull
    return None


def join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def describe(title: str, body: str) -> tuple[str, str] | None:
    """Return the section and text for a change, or None to leave it out."""
    match = PREFIX.match(title)
    if not match:
        # Older commits have no prefix, so go by their first word.
        section = {"add": "Features", "fix": "Fixes"}.get(title.split()[0].lower(), "Other Changes")
        return section, title
    kind, scope = match["type"].lower(), (match["scope"] or "").lower()
    text = match["text"][0].upper() + match["text"][1:]
    if scope.startswith("deps"):
        updates = dict(UPDATE.findall(body)) or dict(TITLE_UPDATE.findall(title))
        return (
            "Dependencies",
            f"Update {join([f'{name} to {version}' for name, version in updates.items()])}" if updates else text,
        )
    if match["breaking"] or "BREAKING CHANGE" in body:
        return "Breaking Changes", text
    if kind in HIDDEN_TYPES:
        return None
    return SECTION_BY_TYPE.get(kind, "Other Changes"), text


def collect_changes(commits: list[tuple[str, str, str]]) -> dict[str, list[str]]:
    changes: dict[str, list[str]] = {section: [] for section in SECTIONS}
    seen: set[int] = set()
    for sha, subject, body in commits:
        pull = find_pull_request(sha)
        title, credit = re.sub(r"\s*\(#\d+\)$", "", subject), ""
        if pull:
            if pull["number"] in seen:
                continue
            seen.add(pull["number"])
            title = pull["title"]
            credit = f" (#{pull['number']})"
            if pull["user"]["type"] != "Bot" and pull["user"]["login"] != OWNER:
                credit += f" by @{pull['user']['login']}"
        change = describe(title, body)
        if change:
            changes[change[0]].append(f"- {change[1].rstrip('.')}{credit}")
    return changes


def format_notes(changes: dict[str, list[str]]) -> str:
    return "\n\n".join(f"## {title}\n" + "\n".join(lines) for title, lines in changes.items() if lines)


def new_contributors(tag: str, last_tag: str, sha: str) -> list[str]:
    fields = {"tag_name": tag, "previous_tag_name": last_tag, "target_commitish": sha}
    args = [part for key, value in fields.items() for part in ("-f", f"{key}={value}")]
    body = api(f"repos/{REPO}/releases/generate-notes", *args)["body"]
    people = re.findall(r"^\* @(\S+) made their first contribution in \S+/pull/(\d+)", body, re.MULTILINE)
    return [
        f"- @{name} made their first contribution in #{number}" for name, number in people if not name.endswith("[bot]")
    ]


def main() -> None:
    if "--pull-request" in sys.argv:
        print(format_notes(collect_changes(list_commits("origin/main", "origin/dev"))))
        return

    last_tag = api(f"repos/{REPO}/releases/latest")["tag_name"]
    preview = not list_commits(last_tag, "origin/main")
    ref = "origin/dev" if preview else "origin/main"
    commits = list_commits(last_tag, ref)
    if not commits:
        raise SystemExit(f"Nothing has changed since {last_tag}.")
    changes = collect_changes(commits)

    major, minor, patch = parse_version(last_tag)
    # Only a breaking change moves the middle number. Type a version to override this.
    suggested = f"{major}.{minor + 1}.0" if changes["Breaking Changes"] else f"{major}.{minor}.{patch + 1}"
    version = parse_version(os.environ.get("VERSION", "").strip() or suggested)
    if version <= (major, minor, patch):
        raise SystemExit(f"The new version must be higher than {last_tag}.")
    tag = "v{}.{}.{}".format(*version)

    sha = run("git", "rev-parse", ref)
    changes["New Contributors"] = new_contributors(tag, last_tag, sha)
    notes = format_notes(changes)
    notes += f"\n\n**Full changelog:** https://github.com/{REPO}/compare/{last_tag}...{tag}\n"

    if preview:
        status = f"**Preview of {tag}. No draft was created**, because these changes are only on `dev`. Merge `dev` into `main`, then run this again."
    else:
        existing = [release for release in api(f"repos/{REPO}/releases?per_page=100") if release["tag_name"] == tag]
        if existing:
            raise SystemExit(f"A release or draft for {tag} already exists: {existing[0]['html_url']}")
        notes_file = Path("release-notes.md")
        notes_file.write_text(notes, encoding="utf-8")
        url = run(
            "gh", "release", "create", tag, "--draft", "--target", sha, "--title", tag, "--notes-file", str(notes_file)
        )
        status = f"**[Draft of {tag}]({url}) is ready.** Edit it if needed, then publish it to build Docker and the Windows app."

    report = f"{status}\n\n---\n\n{notes}"
    print(report)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        Path(summary).write_text(report, encoding="utf-8")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
