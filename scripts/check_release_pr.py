#!/usr/bin/env python3
"""Check release PRs into master and published backfill PRs into develop."""

import base64
import json
import os
import sys
import time
import urllib.error

import release_config
from release_validation import (
    ReleaseError, ReleaseRepository, STABLE_BRANCH, release_pr_kind,
    verify_backfill, verify_candidate, version_key,
)

_CONFIG = release_config.load()
OWNER = _CONFIG.owner
REPO = _CONFIG.repo
BASE_BRANCH = _CONFIG.base_branch
RELEASE_PR_LABEL = _CONFIG.release_pr_label
ALLOWED_CHANGED_FILES = {"package.json", "package-lock.json"}
LABEL_CHECK_RETRIES = 3
LABEL_CHECK_RETRY_DELAY_SECONDS = 5


def get_pr(pr_number: str, token: str) -> dict:
    return ReleaseRepository(token).get(f"pulls/{pr_number}")


def get_changed_files(base_sha: str, head_sha: str, token: str) -> list[dict]:
    comparison = ReleaseRepository(token).get(f"compare/{base_sha}...{head_sha}")
    if comparison["merge_base_commit"]["sha"] != base_sha:
        raise ReleaseError("Versions must be prepared from the recorded develop commit.")
    return comparison["files"]


def get_manifest(filename: str, sha: str, token: str) -> dict:
    data = ReleaseRepository(token).get(f"contents/{filename}?ref={sha}")
    return json.loads(base64.b64decode(data["content"]))


def get_labels_with_retry(pr_number: str, token: str) -> set[str]:
    for attempt in range(1, LABEL_CHECK_RETRIES + 1):
        pr = get_pr(pr_number, token)
        labels = {label["name"] for label in pr.get("labels", [])}
        if RELEASE_PR_LABEL in labels:
            return labels
        if attempt < LABEL_CHECK_RETRIES:
            print(f"'{RELEASE_PR_LABEL}' label not found yet (attempt {attempt}/{LABEL_CHECK_RETRIES}); retrying...")
            time.sleep(LABEL_CHECK_RETRY_DELAY_SECONDS)
    return labels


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


def verify_checkout(repo, pr, checked_out):
    head = pr["head"]["sha"]
    if checked_out == head:
        return
    if not checked_out or checked_out != pr.get("merge_commit_sha"):
        raise ReleaseError("CodeBuild source does not match the current PR head or test merge.")
    parents = repo.commit(checked_out)["parents"]
    if [parent["sha"] for parent in parents] != [pr["base"]["sha"], head]:
        raise ReleaseError("CodeBuild test merge does not match the current PR base and head.")


def main() -> None:
    trigger = os.environ.get("CODEBUILD_WEBHOOK_TRIGGER", "")
    if not trigger.startswith("pr/"):
        print(f"Not a PR trigger (CODEBUILD_WEBHOOK_TRIGGER={trigger}). Skipping release PR check.")
        sys.exit(0)

    pr_number = trigger.removeprefix("pr/")
    token = os.environ["GH_PAT"]
    repo = ReleaseRepository(token)
    try:
        pr = get_pr(pr_number, token)
        kind = release_pr_kind(repo, pr)
        if not kind:
            print(f"PR #{pr_number} is not a release or backfill PR. Skipping release validation.")
            sys.exit(0)
        if RELEASE_PR_LABEL not in get_labels_with_retry(pr_number, token):
            raise ReleaseError(f"PR #{pr_number} is missing the '{RELEASE_PR_LABEL}' label.")

        head = pr["head"]["sha"]
        verify_checkout(repo, pr, os.environ.get("CODEBUILD_RESOLVED_SOURCE_VERSION"))
        if kind == "backfill":
            verify_backfill(repo, head)
        else:
            version = STABLE_BRANCH.fullmatch(pr["head"]["ref"])[1]
            master = repo.branch(repo.config.main_branch)
            previous, baseline, legacy = repo.ready(master, repo.branch(BASE_BRANCH))
            if version_key(version) <= version_key(previous):
                raise ReleaseError("Release version must be newer than the last stable npm version.")
            if any(str(active["number"]) != pr_number for active in repo.open_releases()):
                raise ReleaseError("Another release PR into master is already active.")
            draft = repo.release(version)
            if not draft.get("draft"):
                raise ReleaseError("This candidate's GitHub release is already published.")
            if legacy:
                comparison = f"https://github.com/{repo.config.full_name}/compare/{baseline}...{head}"
                if f"]({comparison})" not in (pr.get("body") or ""):
                    raise ReleaseError("The first release PR must include the full diff from the last npm release.")
            verify_candidate(repo, pr, draft, version, master,
                             lambda source, tip, v: check_only_version_files_changed(source, tip, token, v))
    except (ReleaseError, urllib.error.URLError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        sys.exit(1)
    print(f"{kind.capitalize()} PR check passed.")


if __name__ == "__main__":
    main()
