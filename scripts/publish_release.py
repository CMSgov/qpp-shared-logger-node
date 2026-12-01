#!/usr/bin/env python3
"""scripts/publish_release.py

GitHub-API logic for the publish job (Job 2): verifies a merged release
preparation PR before anything is checked out/published, and finalizes the
release (tag + draft publish + promotion PR) after npm publication succeeds.

Subcommands:
  verify           Verify the merged preparation PR is real, targets develop,
                    is actually merged, isn't a fork, contains only a version
                    bump, and is tied to a release with matching contents. Print
                    `KEY=value` lines (VERSION, MERGE_SHA, RELEASE_ID,
                    RELEASE_TAG, RELEASE_ALREADY_PUBLISHED). Fails closed (exit 1) on any
                    ambiguity -- ambiguous input must never be treated as "ok
                    to publish".
  check-npm-state   Check that the existing npm version's gitHead matches the
                    verified merge commit and that no conflicting tag exists.
  finalize-release  Create the vX.Y.Z tag at the exact merge commit and mark
                    the preserved draft release as published. Does not touch
                    npm -- caller must only invoke this after npm publish
                    has already succeeded.
  open-promotion-pr Open (or reuse) the promotion PR release/vX.Y.Z -> master,
                    pinned to the merge commit, with the release-pr label.
                    Caller must have already pushed the branch.

Security notes (see repo review history):
- All identity checks use GitHub's own authoritative PR/release fields
  (merged, merge_commit_sha, base/head repo full_name) -- never PR body text
  or the branch name alone.
- Every ambiguous case fails closed (exit 1), not a silent skip -- this
  script is never invoked for "maybe not a release PR" scenarios the way
  check_release_pr.py is; by the time this runs, the trigger has already
  claimed this is a merged release PR, so verification failure is always a
  hard stop.
- Draft release lookup uses the /releases list (not /releases/tags/{tag}),
  because that endpoint does not return draft releases.

Requires:
- GH_PAT env var (GitHub PAT with contents:write, pull-requests:write)
Uses only the Python standard library (no pip dependencies).
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

from check_release_pr import check_only_version_files_changed
import release_config

_CONFIG = release_config.load()
OWNER = _CONFIG.owner
REPO = _CONFIG.repo
REPO_FULL_NAME = _CONFIG.full_name
API = "https://api.github.com"
BASE_BRANCH = _CONFIG.base_branch
MAIN_BRANCH = _CONFIG.main_branch
RELEASE_PR_LABEL = _CONFIG.release_pr_label

RELEASE_BRANCH_RE = re.compile(r"^release/v(\d+\.\d+\.\d+)$")
INCLUDED_CHANGES_RE = re.compile(r"### Included changes\n(.*?)(?:\n<!--|\Z)", re.DOTALL)


def _request(path: str, token: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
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


def get_pr(pr_number: str, token: str) -> dict:
    status, data = _request(f"/repos/{OWNER}/{REPO}/pulls/{pr_number}", token)
    if status != 200:
        print(f"ERROR: could not fetch PR #{pr_number} (HTTP {status}): {data}", file=sys.stderr)
        sys.exit(1)
    return data


def get_releases(token: str) -> list[dict]:
    status, data = _request(f"/repos/{OWNER}/{REPO}/releases", token)
    if status != 200:
        print(f"ERROR: could not list releases (HTTP {status}): {data}", file=sys.stderr)
        sys.exit(1)
    return data


def get_release_by_tag(tag: str, token: str) -> dict | None:
    """List releases and match tag_name manually -- GitHub's "get release by
    tag name" endpoint does not return draft releases."""
    for release in get_releases(token):
        if release.get("tag_name") == tag:
            return release
    return None


def verify_merged_pr(pr: dict, pr_number: str, token: str) -> tuple[list[str], str | None, dict | None]:
    """Return (errors, version, release). Fails closed on any ambiguity.

    Labels are read directly from the already-fetched PR object (no retry):
    by the time a PR is merged, the label race that matters right after PR
    creation is long settled -- check_release_pr.py already verified it
    before merge was even allowed.
    """
    errors: list[str] = []

    if pr.get("merged") is not True:
        errors.append(f"PR #{pr_number} is not merged (merged={pr.get('merged')}).")

    base_ref = pr.get("base", {}).get("ref", "")
    if base_ref != BASE_BRANCH:
        errors.append(f"PR #{pr_number} targets '{base_ref}', expected '{BASE_BRANCH}'.")

    base_repo = pr.get("base", {}).get("repo", {}).get("full_name", "")
    head_repo = pr.get("head", {}).get("repo", {}).get("full_name", "")
    if base_repo != REPO_FULL_NAME or head_repo != REPO_FULL_NAME:
        errors.append(
            f"PR #{pr_number} is not a same-repo PR (base repo='{base_repo}', head repo='{head_repo}'); "
            f"forked/cross-repo PRs are not trusted for publication."
        )

    head_ref = pr.get("head", {}).get("ref", "")
    match = RELEASE_BRANCH_RE.match(head_ref)
    if not match:
        errors.append(f"PR #{pr_number} head branch '{head_ref}' does not match 'release/vX.Y.Z'.")
        return errors, None, None
    version = match.group(1)

    merge_commit_sha = pr.get("merge_commit_sha")
    if not merge_commit_sha:
        errors.append(f"PR #{pr_number} has no recorded merge_commit_sha.")

    label_names = {label.get("name") for label in pr.get("labels", [])}
    if RELEASE_PR_LABEL not in label_names:
        errors.append(f"PR #{pr_number} is missing the '{RELEASE_PR_LABEL}' label.")

    if errors:
        return errors, version, None

    tag = f"v{version}"
    release = get_release_by_tag(tag, token)
    if release is None:
        errors.append(f"No release found for tag '{tag}'; this PR doesn't correspond to a known draft release.")
        return errors, version, None
    if not release.get("draft"):
        status, data = _request(f"/repos/{OWNER}/{REPO}/git/refs/tags/{tag}", token)
        if status != 200 or data.get("object", {}).get("sha") != merge_commit_sha:
            errors.append(f"Release '{tag}' is already published without a tag at the verified merge commit.")
    if release.get("target_commitish") != BASE_BRANCH:
        errors.append(f"Release '{tag}' targets '{release.get('target_commitish')}', expected '{BASE_BRANCH}'.")

    pr_changes_match = INCLUDED_CHANGES_RE.search(pr.get("body") or "")
    if not pr_changes_match:
        errors.append("PR description is missing an 'Included changes' section; cannot verify reviewed contents.")
    else:
        pr_changes = pr_changes_match.group(1).strip()
        draft_changes = (release.get("body") or "").strip()
        if pr_changes != draft_changes:
            errors.append("PR's 'Included changes' section does not match the draft release's notes.")

    return errors, version, release


def cmd_verify() -> None:
    token = os.environ["GH_PAT"]
    pr_number = os.environ["PR_NUMBER"]

    pr = get_pr(pr_number, token)
    errors, version, release = verify_merged_pr(pr, pr_number, token)
    if not errors:
        merge_sha = pr["merge_commit_sha"]
        status, commit = _request(f"/repos/{OWNER}/{REPO}/git/commits/{merge_sha}", token)
        parents = commit.get("parents", []) if status == 200 else []
        if pr.get("commits") != 1 or not parents:
            errors.append("Cannot verify the single release preparation commit against its merge base.")
        else:
            errors += check_only_version_files_changed(parents[0]["sha"], merge_sha, token, version)

    if errors:
        print(f"ERROR: PR #{pr_number} failed publication verification:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        sys.exit(1)

    print(f"Verified merged preparation PR #{pr_number} for version {version}.", file=sys.stderr)
    print(f"VERSION={version}")
    print(f"MERGE_SHA={pr['merge_commit_sha']}")
    print(f"RELEASE_ID={release['id']}")
    print(f"RELEASE_TAG=v{version}")
    print(f"RELEASE_ALREADY_PUBLISHED={0 if release.get('draft') else 1}")


def create_tag_ref(tag: str, sha: str, token: str) -> None:
    status, data = _request(
        f"/repos/{OWNER}/{REPO}/git/refs",
        token,
        method="POST",
        body={"ref": f"refs/tags/{tag}", "sha": sha},
    )
    if status == 201:
        print(f"Created tag '{tag}' at {sha}.")
        return
    if status == 422 and "already exists" in str(data.get("message", "")).lower():
        # Resuming after a partial failure (e.g. npm publish succeeded but a
        # later step failed): tolerate a pre-existing tag only if it already
        # points at this exact commit.
        existing_status, existing_data = _request(f"/repos/{OWNER}/{REPO}/git/refs/tags/{tag}", token)
        existing_sha = existing_data.get("object", {}).get("sha") if existing_status == 200 else None
        if existing_sha == sha:
            print(f"Tag '{tag}' already exists at {sha}; resuming.")
            return
        print(f"ERROR: tag '{tag}' already exists but points at {existing_sha}, not the expected {sha}.", file=sys.stderr)
        sys.exit(1)
    print(f"ERROR: failed to create tag '{tag}' at {sha} (HTTP {status}): {data}", file=sys.stderr)
    sys.exit(1)


def publish_draft_release(release_id: str, token: str) -> None:
    status, data = _request(
        f"/repos/{OWNER}/{REPO}/releases/{release_id}",
        token,
        method="PATCH",
        body={"draft": False},
    )
    if status != 200:
        print(f"ERROR: failed to publish release id={release_id} (HTTP {status}): {data}", file=sys.stderr)
        sys.exit(1)
    print(f"Published GitHub release: {data.get('html_url')}")


def check_npm_publish_state(tag: str, merge_sha: str, token: str, npm_head: str) -> str:
    """Resume only if the existing npm version matches and no Git tag conflicts."""
    if npm_head != merge_sha:
        return "conflict"
    status, data = _request(f"/repos/{OWNER}/{REPO}/git/refs/tags/{tag}", token)
    if status == 404 or (status == 200 and data.get("object", {}).get("sha") == merge_sha):
        return "resume"
    return "conflict"


def cmd_check_npm_state() -> None:
    token = os.environ["GH_PAT"]
    tag = os.environ["RELEASE_TAG"]
    merge_sha = os.environ["MERGE_SHA"]
    print(check_npm_publish_state(tag, merge_sha, token, os.environ["NPM_GIT_HEAD"]))


def cmd_finalize_release() -> None:
    token = os.environ["GH_PAT"]
    version = os.environ["VERSION"]
    merge_sha = os.environ["MERGE_SHA"]
    release_id = os.environ["RELEASE_ID"]
    tag = os.environ["RELEASE_TAG"]

    create_tag_ref(tag, merge_sha, token)
    publish_draft_release(release_id, token)
    print(f"Finalized release v{version} at {merge_sha}.")


def apply_label_with_retry(pr_number: int, token: str, retries: int = 5, delay_seconds: int = 5) -> None:
    for attempt in range(1, retries + 1):
        status, data = _request(
            f"/repos/{OWNER}/{REPO}/issues/{pr_number}/labels",
            token,
            method="POST",
            body={"labels": [RELEASE_PR_LABEL]},
        )
        if status == 200 and RELEASE_PR_LABEL in {label["name"] for label in data}:
            print(f"Applied '{RELEASE_PR_LABEL}' label to PR #{pr_number}.")
            return
        print(f"WARNING: attempt {attempt}/{retries} to apply '{RELEASE_PR_LABEL}' label failed (HTTP {status}); retrying...")
        if attempt < retries:
            time.sleep(delay_seconds)
    print(f"ERROR: failed to apply '{RELEASE_PR_LABEL}' label to PR #{pr_number} after {retries} attempts.", file=sys.stderr)
    sys.exit(1)


def find_open_promotion_pr(release_branch: str, token: str) -> dict | None:
    status, data = _request(
        f"/repos/{OWNER}/{REPO}/pulls?state=open&base={MAIN_BRANCH}&head={OWNER}:{release_branch}",
        token,
    )
    if status != 200:
        print(f"ERROR: could not list promotion PRs (HTTP {status}): {data}", file=sys.stderr)
        sys.exit(1)
    return data[0] if data else None


def cmd_open_promotion_pr() -> None:
    token = os.environ["GH_PAT"]
    version = os.environ["VERSION"]
    merge_sha = os.environ["MERGE_SHA"]
    release_branch = f"release/v{version}"

    existing = find_open_promotion_pr(release_branch, token)
    if existing:
        if RELEASE_PR_LABEL not in {label["name"] for label in existing.get("labels", [])}:
            apply_label_with_retry(existing["number"], token)
        print(f"Reusing existing promotion PR: {existing['html_url']}")
        with open("/tmp/promotion_pr_url", "w") as f:
            f.write(existing["html_url"])
        return

    status, data = _request(
        f"/repos/{OWNER}/{REPO}/pulls",
        token,
        method="POST",
        body={
            "title": f"Release v{version}",
            "head": release_branch,
            "base": MAIN_BRANCH,
            "body": (
                f"Automated promotion PR for v{version}, pinned to the published "
                f"commit `{merge_sha}`. Please review and merge once required checks pass."
            ),
        },
    )
    if status != 201 or not data.get("html_url"):
        print(f"ERROR: failed to open promotion PR (HTTP {status}): {data}", file=sys.stderr)
        sys.exit(1)

    print(f"Opened promotion PR: {data['html_url']}")
    with open("/tmp/promotion_pr_url", "w") as f:
        f.write(data["html_url"])

    apply_label_with_retry(data["number"], token)


def main() -> None:
    commands = {
        "verify": cmd_verify,
        "check-npm-state": cmd_check_npm_state,
        "finalize-release": cmd_finalize_release,
        "open-promotion-pr": cmd_open_promotion_pr,
    }
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        print("Usage: publish_release.py {verify|check-npm-state|finalize-release|open-promotion-pr}", file=sys.stderr)
        sys.exit(2)

    commands[sys.argv[1]]()


if __name__ == "__main__":
    main()
