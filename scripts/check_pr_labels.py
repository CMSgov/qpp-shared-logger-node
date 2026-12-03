#!/usr/bin/env python3
"""scripts/check_pr_labels.py
Checks that a PR has the required notes:* and version:* labels.
Requires:
- GH_PAT env var (GitHub PAT with pull-requests:read scope)
- CODEBUILD_WEBHOOK_TRIGGER env var (e.g., "pr/123")
Uses only the Python standard library (no pip dependencies).
"""
import json
import os
import sys
import time
import urllib.request

import release_config
from release_validation import ReleaseError, ReleaseRepository, release_pr_kind

_CONFIG = release_config.load()
OWNER = _CONFIG.owner
REPO = _CONFIG.repo
RELEASE_PR_LABEL = _CONFIG.release_pr_label
API = "https://api.github.com"

# Bounded retry for labels applied shortly after PR creation (e.g. the
# automated 'release-pr' label), to avoid a false-negative failure.
LABEL_CHECK_RETRIES = 3
LABEL_CHECK_RETRY_DELAY_SECONDS = 5

# Labels that bypass the notes:*/version:* requirement (e.g., automated release PRs).
BYPASS_LABELS = {RELEASE_PR_LABEL}

NOTES_LABELS = {
    "notes:feature",
    "notes:enhancement",
    "notes:bug-fix",
    "notes:chore",
    "notes:dependencies",
}

VERSION_LABELS = {
    "version:patch",
    "version:minor",
    "version:major",
}


def get_pr_labels(pr_number: str, token: str) -> list[str]:
    """Fetch label names for a given PR from the GitHub API."""
    url = f"{API}/repos/{OWNER}/{REPO}/pulls/{pr_number}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(req) as resp:
        data = json.loads(resp.read())
    return [label["name"] for label in data.get("labels", [])]


def main() -> None:
    trigger = os.environ.get("CODEBUILD_WEBHOOK_TRIGGER", "")
    # Extract PR number from CodeBuild webhook trigger (format: "pr/123")
    if not trigger.startswith("pr/"):
        print(
            f"Not a PR trigger (CODEBUILD_WEBHOOK_TRIGGER={trigger}). "
            "Skipping label check."
        )
        sys.exit(0)

    pr_number = trigger.removeprefix("pr/")
    token = os.environ["GH_PAT"]

    print(f"Checking labels on PR #{pr_number}...")

    label_set: set[str] = set()
    for attempt in range(1, LABEL_CHECK_RETRIES + 1):
        label_set = set(get_pr_labels(pr_number, token))
        print(f"PR labels (attempt {attempt}/{LABEL_CHECK_RETRIES}): {sorted(label_set)}")

        if label_set & BYPASS_LABELS:
            repo = ReleaseRepository(token)
            try:
                if release_pr_kind(repo, repo.get(f"pulls/{pr_number}")):
                    print(f"Label check bypassed for the release or backfill PR ({RELEASE_PR_LABEL}).")
                    sys.exit(0)
            except ReleaseError as error:
                print(f"ERROR: {error}", file=sys.stderr)
                sys.exit(1)

        if (label_set & NOTES_LABELS) and (label_set & VERSION_LABELS):
            break

        if attempt < LABEL_CHECK_RETRIES:
            print("Required labels not found yet; retrying shortly...")
            time.sleep(LABEL_CHECK_RETRY_DELAY_SECONDS)

    errors: list[str] = []
    if not label_set & NOTES_LABELS:
        errors.append(
            "ERROR: PR must have at least one label for release notes: "
            + ", ".join(sorted(NOTES_LABELS))
        )
    if not label_set & VERSION_LABELS:
        errors.append(
            "ERROR: PR must have at least one label for version bumping: "
            + ", ".join(sorted(VERSION_LABELS))
        )

    if errors:
        for error in errors:
            print(error)
        sys.exit(1)

    print("Label check passed.")


if __name__ == "__main__":
    main()
