#!/usr/bin/env python3
"""scripts/prepare_release.py

Selects the current eligible draft GitHub release and opens (or reuses) a
version-update PR into `develop`.

Subcommands:
  select    Pick the eligible draft release, decide whether an existing PR
            can be reused, and print `KEY=value` lines for the caller.
  open-pr   Open the preparation PR (branch must already be pushed) and apply
            the `release-pr` label, retrying briefly if it doesn't stick.

Requires:
- GH_PAT env var (GitHub PAT or `gh auth token`, needs repo read/write access)
Uses only the Python standard library (no pip dependencies).
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

import release_config

_CONFIG = release_config.load()
OWNER = _CONFIG.owner
REPO = _CONFIG.repo
API = "https://api.github.com"
BASE_BRANCH = _CONFIG.base_branch
RELEASE_PR_LABEL = _CONFIG.release_pr_label

# Matches tags like "v1.2.3" only (no prerelease/build metadata suffix).
STABLE_TAG_RE = re.compile(r"^v(\d+\.\d+\.\d+)$")
# Embedded in the PR body to record which develop commit it was prepared from.
SOURCE_SHA_MARKER = re.compile(r"<!--\s*source-sha:\s*([0-9a-f]{40})\s*-->")


def get_releases(token: str) -> list[dict]:
    """Fetch all releases from the GitHub API."""
    req = urllib.request.Request(
        f"{API}/repos/{OWNER}/{REPO}/releases",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())


def get_branch_sha(branch: str, token: str) -> str:
    """Resolve the current HEAD commit SHA of a branch."""
    req = urllib.request.Request(
        f"{API}/repos/{OWNER}/{REPO}/git/ref/heads/{branch}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())["object"]["sha"]


def find_open_prep_pr(release_branch: str, token: str) -> dict | None:
    """Find an open PR from release_branch into develop, if one exists."""
    req = urllib.request.Request(
        f"{API}/repos/{OWNER}/{REPO}/pulls?state=open&base={BASE_BRANCH}&head={OWNER}:{release_branch}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req) as resp:
        results = json.loads(resp.read())
    return results[0] if results else None


def select_eligible_draft(releases: list[dict]) -> dict:
    """Pick the one draft release eligible for preparation, or fail clearly."""
    eligible = [
        r for r in releases
        if r.get("draft")
        and not r.get("prerelease")
        and r.get("target_commitish") == BASE_BRANCH
        and STABLE_TAG_RE.match(r.get("tag_name", ""))
    ]

    if not eligible:
        print(
            "ERROR: No eligible draft release found. Expected exactly one "
            f"draft release targeting '{BASE_BRANCH}' with a stable vX.Y.Z tag.",
            file=sys.stderr,
        )
        sys.exit(1)

    if len(eligible) > 1:
        names = ", ".join(r.get("tag_name", "?") for r in eligible)
        print(
            f"ERROR: Found {len(eligible)} eligible draft releases ({names}); "
            "expected exactly one. Resolve the ambiguity before preparing a release.",
            file=sys.stderr,
        )
        sys.exit(1)

    return eligible[0]


def cmd_select() -> None:
    token = os.environ["GH_PAT"]
    releases = get_releases(token)
    draft = select_eligible_draft(releases)
    version = STABLE_TAG_RE.match(draft["tag_name"]).group(1)
    release_branch = f"release/v{version}"
    develop_sha = get_branch_sha(BASE_BRANCH, token)

    existing_pr = find_open_prep_pr(release_branch, token)
    if existing_pr:
        match = SOURCE_SHA_MARKER.search(existing_pr.get("body") or "")
        recorded_sha = match.group(1) if match else None
        if recorded_sha == develop_sha:
            if RELEASE_PR_LABEL not in {label["name"] for label in existing_pr.get("labels", [])}:
                apply_label_with_retry(existing_pr["number"], token)
            print("REUSE=1")
            print(f"PR_URL={existing_pr['html_url']}")
            print(f"VERSION={version}")
            return
        print(
            f"ERROR: {existing_pr['html_url']} was prepared from {recorded_sha}, "
            f"but '{BASE_BRANCH}' has since advanced to {develop_sha}. "
            "Cancel the release, close the existing preparation PR, and restart "
            "preparation from the updated draft.",
            file=sys.stderr,
        )
        sys.exit(1)

    with open("/tmp/draft_body.md", "w") as f:
        f.write(draft.get("body") or "")

    print("REUSE=0")
    print(f"VERSION={version}")
    print(f"RELEASE_BRANCH={release_branch}")
    print(f"DEVELOP_SHA={develop_sha}")
    print(f"DRAFT_TAG={draft['tag_name']}")
    print(f"DRAFT_URL={draft['html_url']}")


def _api_request(path: str, token: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
    url = path if path.startswith("http") else f"{API}{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return e.code, {"message": raw.decode(errors="replace")}


def apply_label_with_retry(pr_number: int, token: str, retries: int = 5, delay_seconds: int = 5) -> None:
    for attempt in range(1, retries + 1):
        status, data = _api_request(
            f"/repos/{OWNER}/{REPO}/issues/{pr_number}/labels",
            token,
            method="POST",
            body={"labels": [RELEASE_PR_LABEL]},
        )
        if status == 200 and RELEASE_PR_LABEL in {label["name"] for label in data}:
            print(f"Applied '{RELEASE_PR_LABEL}' label to PR #{pr_number}.", file=sys.stderr)
            return
        print(f"WARNING: attempt {attempt}/{retries} to apply '{RELEASE_PR_LABEL}' label failed (HTTP {status}); retrying...", file=sys.stderr)
        if attempt < retries:
            time.sleep(delay_seconds)

    print(f"ERROR: failed to apply '{RELEASE_PR_LABEL}' label to PR #{pr_number} after {retries} attempts.", file=sys.stderr)
    sys.exit(1)


def cmd_open_pr() -> None:
    token = os.environ["GH_PAT"]
    version = os.environ["VERSION"]
    release_branch = os.environ["RELEASE_BRANCH"]
    develop_sha = os.environ["DEVELOP_SHA"]
    draft_tag = os.environ["DRAFT_TAG"]
    draft_url = os.environ["DRAFT_URL"]

    with open("/tmp/draft_body.md") as f:
        included_changes = f.read().strip() or "_No changes recorded on the draft release._"

    body = (
        f"Automated version-update PR prepared from draft release "
        f"[{draft_tag}]({draft_url}).\n\n"
        f"**Version:** {version}\n"
        f"**Source commit:** `{develop_sha}`\n\n"
        f"### Included changes\n{included_changes}\n\n"
        f"<!-- source-sha: {develop_sha} -->\n"
    )

    status, data = _api_request(
        f"/repos/{OWNER}/{REPO}/pulls",
        token,
        method="POST",
        body={"title": f"Prepare release v{version}", "head": release_branch, "base": BASE_BRANCH, "body": body},
    )
    if status != 201 or not data.get("html_url"):
        print(f"ERROR: failed to open preparation PR (HTTP {status}): {data}", file=sys.stderr)
        sys.exit(1)

    print(f"Opened preparation PR: {data['html_url']}")
    with open("/tmp/prepare_release_pr_url", "w") as f:
        f.write(data["html_url"])

    apply_label_with_retry(data["number"], token)


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in ("select", "open-pr"):
        print("Usage: prepare_release.py {select|open-pr}", file=sys.stderr)
        sys.exit(2)
    cmd_select() if sys.argv[1] == "select" else cmd_open_pr()


if __name__ == "__main__":
    main()
