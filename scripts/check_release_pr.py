#!/usr/bin/env python3
"""scripts/check_release_pr.py

Validates a release-preparation PR (`release/vX.Y.Z` into `develop`):
- The branch is really labeled `release-pr` (fail closed if the label hasn't
  landed yet rather than silently skipping -- a branch named release/vX.Y.Z
  that lacks the label is treated as a defect, not an ordinary PR).
- package.json and both package-lock.json version entries match the branch's
  version, and no other files were touched.
- A draft release for that version exists, is still a draft, and targets
  `develop` (ties the PR to a real, reviewed draft rather than trusting the
  branch name alone).
- `develop` hasn't advanced since this PR was last synced (uses GitHub's own
  `pr.base.sha`, not a user-editable marker in the PR body).

Not a release PR (branch doesn't match release/vX.Y.Z, or base isn't
`develop`) -> no-op. This also correctly skips the later promotion PR into
`master`, which reuses the same branch name/label but targets a different base.

Requires:
- GH_PAT env var (GitHub PAT with pull-requests:read scope)
- CODEBUILD_WEBHOOK_TRIGGER env var (e.g., "pr/123")
Assumes the PR's head commit is already checked out locally (as CodeBuild
does for a PR-triggered build), so package.json/package-lock.json are read
from disk rather than fetched from the API.
Uses only the Python standard library (no pip dependencies).
"""
import base64
import json
import os
import re
import sys
import time
import urllib.request

import release_config

_CONFIG = release_config.load()
OWNER = _CONFIG.owner
REPO = _CONFIG.repo
API = "https://api.github.com"
BASE_BRANCH = _CONFIG.base_branch
RELEASE_PR_LABEL = _CONFIG.release_pr_label
ALLOWED_CHANGED_FILES = {"package.json", "package-lock.json"}

RELEASE_BRANCH_RE = re.compile(r"^release/v(\d+\.\d+\.\d+)$")
# Matches the "Included changes" section prepare_release.py writes into the PR body.
INCLUDED_CHANGES_RE = re.compile(r"### Included changes\n(.*?)(?:\n<!--|\Z)", re.DOTALL)

LABEL_CHECK_RETRIES = 3
LABEL_CHECK_RETRY_DELAY_SECONDS = 5


def _get(path: str, token: str) -> dict | list:
    req = urllib.request.Request(
        f"{API}{path}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())


def get_pr(pr_number: str, token: str) -> dict:
    return _get(f"/repos/{OWNER}/{REPO}/pulls/{pr_number}", token)


def get_changed_files(base_sha: str, head_sha: str, token: str) -> list[dict]:
    comparison = _get(f"/repos/{OWNER}/{REPO}/compare/{base_sha}...{head_sha}", token)
    if comparison["merge_base_commit"]["sha"] != base_sha:
        raise ValueError("Versions must be prepared from the recorded base commit")
    return comparison["files"]


def get_manifest(filename: str, sha: str, token: str) -> dict:
    data = _get(f"/repos/{OWNER}/{REPO}/contents/{filename}?ref={sha}", token)
    return json.loads(base64.b64decode(data["content"]))


def get_branch_sha(branch: str, token: str) -> str:
    return _get(f"/repos/{OWNER}/{REPO}/git/ref/heads/{branch}", token)["object"]["sha"]


def get_release_by_tag(tag: str, token: str) -> dict | None:
    """Find a release by tag_name, including drafts.

    GitHub's "get release by tag" endpoint does not return draft releases
    (a draft has no real git tag yet), so we list releases and match
    tag_name ourselves instead.
    """
    releases = _get(f"/repos/{OWNER}/{REPO}/releases", token)
    for release in releases:
        if release.get("tag_name") == tag:
            return release
    return None


def get_labels_with_retry(pr_number: str, token: str) -> set[str]:
    """Re-fetch the PR a few times to ride out the label-application race."""
    label_names: set[str] = set()
    for attempt in range(1, LABEL_CHECK_RETRIES + 1):
        pr = get_pr(pr_number, token)
        label_names = {label["name"] for label in pr.get("labels", [])}
        if RELEASE_PR_LABEL in label_names:
            return label_names
        if attempt < LABEL_CHECK_RETRIES:
            print(f"'{RELEASE_PR_LABEL}' label not found yet (attempt {attempt}/{LABEL_CHECK_RETRIES}); retrying...")
            time.sleep(LABEL_CHECK_RETRY_DELAY_SECONDS)
    return label_names


def check_versions_match(expected_version: str) -> list[str]:
    """Return a list of error strings; empty if package files match."""
    errors = []

    with open("package.json") as f:
        pkg_version = json.load(f).get("version")
    if pkg_version != expected_version:
        errors.append(f"package.json version is '{pkg_version}', expected '{expected_version}'.")

    with open("package-lock.json") as f:
        lock = json.load(f)
    lock_version = lock.get("version")
    if lock_version != expected_version:
        errors.append(f"package-lock.json top-level version is '{lock_version}', expected '{expected_version}'.")
    root_pkg_version = lock.get("packages", {}).get("", {}).get("version")
    if root_pkg_version != expected_version:
        errors.append(f"package-lock.json packages[\"\"].version is '{root_pkg_version}', expected '{expected_version}'.")

    return errors


def check_only_version_files_changed(base_sha: str, head_sha: str, token: str, version: str) -> list[str]:
    """Compare immutable commit snapshots, allowing only the three root version fields."""
    files = get_changed_files(base_sha, head_sha, token)
    filenames = {file["filename"] for file in files}
    if filenames != ALLOWED_CHANGED_FILES or any(file["status"] != "modified" for file in files):
        return [f"Only package.json and package-lock.json may be modified; found: {', '.join(sorted(filenames))}."]

    errors = []
    for filename in sorted(ALLOWED_CHANGED_FILES):
        expected = get_manifest(filename, base_sha, token)
        expected["version"] = version
        if filename == "package-lock.json":
            expected["packages"][""]["version"] = version
        actual = get_manifest(filename, head_sha, token)
        if json.dumps(actual, sort_keys=True) != json.dumps(expected, sort_keys=True):
            errors.append(f"'{filename}' does not match the base with only its root version fields set to {version}.")
    return errors


def check_release_identity(version: str, token: str) -> tuple[list[str], dict | None]:
    """Tie this PR to a real, still-open draft release for this version."""
    tag = f"v{version}"
    release = get_release_by_tag(tag, token)

    if release is None:
        return [f"No release found for tag '{tag}'; this branch doesn't correspond to a known draft release."], None
    if not release.get("draft"):
        return [f"Release '{tag}' is already published; this preparation PR is stale and must be restarted."], release
    if release.get("target_commitish") != BASE_BRANCH:
        return [f"Release '{tag}' targets '{release.get('target_commitish')}', expected '{BASE_BRANCH}'."], release

    return [], release


def check_included_changes_match(pr: dict, release: dict) -> list[str]:
    """Require the PR's recorded 'Included changes' to match the draft's
    actual notes, so the PR can't claim a different set of changes than the
    draft it's supposed to represent."""
    match = INCLUDED_CHANGES_RE.search(pr.get("body") or "")
    if not match:
        return ["PR description is missing an 'Included changes' section; cannot verify it matches the draft release notes."]

    pr_changes = match.group(1).strip()
    draft_changes = (release.get("body") or "").strip()
    if pr_changes != draft_changes:
        return ["PR's 'Included changes' section does not match the draft release's notes; the PR may be stale or tampered with."]

    return []


def check_source_commit_fresh(pr: dict, token: str) -> list[str]:
    """Use GitHub's own recorded base SHA (not a user-editable PR body marker)."""
    base_sha = pr.get("base", {}).get("sha")
    develop_sha = get_branch_sha(BASE_BRANCH, token)

    if not base_sha:
        return ["Could not determine the PR's recorded base commit."]
    if base_sha != develop_sha:
        return [
            f"'{BASE_BRANCH}' has advanced since this PR was last synced (recorded base {base_sha}, "
            f"now at {develop_sha}). Close this PR and restart preparation from the updated draft."
        ]
    return []


def main() -> None:
    trigger = os.environ.get("CODEBUILD_WEBHOOK_TRIGGER", "")
    if not trigger.startswith("pr/"):
        print(f"Not a PR trigger (CODEBUILD_WEBHOOK_TRIGGER={trigger}). Skipping release PR check.")
        sys.exit(0)

    pr_number = trigger.removeprefix("pr/")
    token = os.environ["GH_PAT"]

    pr = get_pr(pr_number, token)
    head_ref = pr.get("head", {}).get("ref", "")
    base_ref = pr.get("base", {}).get("ref", "")

    match = RELEASE_BRANCH_RE.match(head_ref)
    if not match or base_ref != BASE_BRANCH:
        print(f"PR #{pr_number} ('{head_ref}' -> '{base_ref}') is not a release preparation PR. Skipping release PR check.")
        sys.exit(0)

    version = match.group(1)

    label_names = get_labels_with_retry(pr_number, token)
    if RELEASE_PR_LABEL not in label_names:
        print(
            f"ERROR: PR #{pr_number} is on branch '{head_ref}' (a release branch) but is missing the "
            f"'{RELEASE_PR_LABEL}' label after {LABEL_CHECK_RETRIES} attempts. This is likely misconfigured.",
            file=sys.stderr,
        )
        sys.exit(1)

    print(f"Validating release preparation PR #{pr_number} for version {version}...")

    errors = check_versions_match(version)
    errors += check_source_commit_fresh(pr, token)
    if pr.get("commits") != 1:
        errors.append("A release preparation PR must have exactly one version-update commit.")
    elif not errors:
        errors += check_only_version_files_changed(pr["base"]["sha"], pr["head"]["sha"], token, version)

    identity_errors, release = check_release_identity(version, token)
    errors += identity_errors
    if release is not None and not identity_errors:
        errors += check_included_changes_match(pr, release)

    if errors:
        print(f"ERROR: release preparation PR #{pr_number} failed validation:")
        for error in errors:
            print(f"  - {error}")
        sys.exit(1)

    print("Release preparation PR check passed.")


if __name__ == "__main__":
    main()
