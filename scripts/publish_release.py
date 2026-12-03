#!/usr/bin/env python3
"""Verify a master release merge, finalize it after npm, and backfill develop."""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

from check_release_pr import check_only_version_files_changed
import release_config
from release_validation import (
    ReleaseError, ReleaseRepository, SHA, STABLE_BRANCH, checked_draft_source,
    merge_errors, verify_backfill, verify_candidate, version_key,
)

_CONFIG = release_config.load()
OWNER = _CONFIG.owner
REPO = _CONFIG.repo
REPO_FULL_NAME = _CONFIG.full_name
API = "https://api.github.com"
BASE_BRANCH = _CONFIG.base_branch
MAIN_BRANCH = _CONFIG.main_branch
RELEASE_PR_LABEL = _CONFIG.release_pr_label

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
    return ReleaseRepository(token).releases()


def get_release_by_tag(tag: str, token: str) -> dict | None:
    """List releases and match tag_name manually -- GitHub's "get release by
    tag name" endpoint does not return draft releases."""
    matches = [release for release in get_releases(token) if release.get("tag_name") == tag]
    if len(matches) > 1:
        raise ReleaseError(f"Multiple GitHub releases match {tag}.")
    return matches[0] if matches else None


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
    if base_ref != MAIN_BRANCH:
        errors.append(f"PR #{pr_number} targets '{base_ref}', expected '{MAIN_BRANCH}'.")

    base_repo = pr.get("base", {}).get("repo", {}).get("full_name", "")
    head_repo = pr.get("head", {}).get("repo", {}).get("full_name", "")
    if base_repo != REPO_FULL_NAME or head_repo != REPO_FULL_NAME:
        errors.append(
            f"PR #{pr_number} is not a same-repo PR (base repo='{base_repo}', head repo='{head_repo}'); "
            f"forked/cross-repo PRs are not trusted for publication."
        )

    head_ref = pr.get("head", {}).get("ref", "")
    match = STABLE_BRANCH.fullmatch(head_ref)
    if not match:
        errors.append(f"PR #{pr_number} head branch '{head_ref}' does not match 'release/vX.Y.Z'.")
        return errors, None, None
    version = match.group(1)

    merge_commit_sha = pr.get("merge_commit_sha")
    if not SHA.fullmatch(merge_commit_sha or ""):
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
    try:
        checked_draft_source(pr, release, BASE_BRANCH)
    except ReleaseError as error:
        errors.append(str(error))

    return errors, version, release


def cmd_verify() -> None:
    token = os.environ["GH_PAT"]
    pr_number = os.environ["PR_NUMBER"]
    if not re.fullmatch(r"[1-9][0-9]*", pr_number):
        raise ReleaseError("PR_NUMBER must be a GitHub pull request number.")

    pr = get_pr(pr_number, token)
    errors, version, release = verify_merged_pr(pr, pr_number, token)
    if not errors:
        merge_sha = pr["merge_commit_sha"]
        repo = ReleaseRepository(token)
        try:
            if not repo.contains(merge_sha, repo.branch(MAIN_BRANCH)):
                raise ReleaseError("The verified merge is not in master history.")
            merge = repo.commit(merge_sha)
            parents = merge["parents"]
            if len(parents) != 2 or parents[1]["sha"] != pr["head"]["sha"]:
                raise ReleaseError("Release must be merged with a GitHub merge commit (master and PR head parents).")
            # GitHub's PR base SHA can predate the actual first parent of the merge.
            base = parents[0]["sha"]
            candidate = verify_candidate(repo, pr, release, version, base,
                                         lambda source, head, v: check_only_version_files_changed(source, head, token, v))
            errors.extend(merge_errors(base, pr["head"]["sha"], candidate, merge))
        except ReleaseError as error:
            errors.append(str(error))

    if errors:
        print(f"ERROR: PR #{pr_number} failed publication verification:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        sys.exit(1)

    print(f"Verified merged preparation PR #{pr_number} for version {version}.", file=sys.stderr)
    print(f"VERSION={version}")
    print(f"MERGE_SHA={pr['merge_commit_sha']}")
    print(f"BASE_SHA={base}")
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
    metadata = ReleaseRepository(token).npm_version(os.environ["VERSION"])
    if metadata is None:
        print("publish")
    elif check_npm_publish_state(tag, merge_sha, token, metadata.get("gitHead")) == "resume":
        print("resume")
    else:
        raise ReleaseError(f"Existing npm version {tag} or its Git tag does not match {merge_sha}.")


def cmd_verify_npm_publish() -> None:
    repo = ReleaseRepository(os.environ["GH_PAT"])
    version = os.environ["VERSION"]
    merge_sha = os.environ["MERGE_SHA"]
    if repo.branch(MAIN_BRANCH) != merge_sha:
        raise ReleaseError("Master advanced after this merge; refusing a first npm publication.")
    previous, _, _ = repo.ready(os.environ["BASE_SHA"], repo.branch(BASE_BRANCH))
    if version_key(version) <= version_key(previous):
        raise ReleaseError("A stable publish must advance npm latest.")
    release = repo.release(version)
    pr = get_pr(os.environ["PR_NUMBER"], repo.token)
    if not release.get("draft") or str(release["id"]) != os.environ["RELEASE_ID"] or pr.get("merge_commit_sha") != merge_sha:
        raise ReleaseError("The draft or release PR changed since verification; refusing to publish.")
    checked_draft_source(pr, release, BASE_BRANCH)
    try:
        tag_sha = repo.tag(version)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return
        raise
    raise ReleaseError(f"Tag v{version} already exists at {tag_sha}, but npm lacks this version.")


def cmd_finalize_release() -> None:
    token = os.environ["GH_PAT"]
    version = os.environ["VERSION"]
    merge_sha = os.environ["MERGE_SHA"]
    release_id = os.environ["RELEASE_ID"]
    tag = os.environ["RELEASE_TAG"]

    repo = ReleaseRepository(token)
    latest = repo.npm()
    if latest.get("version") != version or latest.get("gitHead") != merge_sha:
        raise ReleaseError(f"npm latest has not confirmed v{version} at {merge_sha}; retry this PR.")
    release = repo.release(version)
    if str(release["id"]) != release_id:
        raise ReleaseError("The GitHub draft changed since verification; cannot finalize.")
    pr = get_pr(os.environ["PR_NUMBER"], token)
    if pr.get("merge_commit_sha") != merge_sha:
        raise ReleaseError("The PR merge SHA differs from the npm commit; cannot finalize.")
    checked_draft_source(pr, release, BASE_BRANCH)

    create_tag_ref(tag, merge_sha, token)
    if release.get("draft"):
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


def find_open_backfill_pr(token: str) -> dict | None:
    status, data = _request(
        f"/repos/{OWNER}/{REPO}/pulls?state=open&base={BASE_BRANCH}&head={OWNER}:{MAIN_BRANCH}",
        token,
    )
    if status != 200:
        print(f"ERROR: could not list backfill PRs (HTTP {status}): {data}", file=sys.stderr)
        sys.exit(1)
    return data[0] if data else None


def cmd_open_backfill_pr() -> None:
    token = os.environ["GH_PAT"]
    version = os.environ["VERSION"]
    merge_sha = os.environ["MERGE_SHA"]
    repo = ReleaseRepository(token)
    release = repo.release(version)
    if release.get("draft") or repo.tag(version) != merge_sha or repo.npm(version).get("gitHead") != merge_sha:
        raise ReleaseError("Backfill requires the finalized GitHub release and matching npm commit.")
    if repo.contains(merge_sha, repo.branch(BASE_BRANCH)):
        with open("/tmp/backfill_pr_url", "w") as f:
            f.write("already complete")
        print("Published commit is already in develop; no backfill required.")
        return
    verify_backfill(repo, merge_sha)
    pr = find_open_backfill_pr(token)
    if not pr:
        status, pr = _request(
            f"/repos/{OWNER}/{REPO}/pulls", token, method="POST",
            body={
                "title": f"Backfill release v{version} into {BASE_BRANCH}",
                "head": MAIN_BRANCH,
                "base": BASE_BRANCH,
                "body": (f"Sync the published v{version} commit `{merge_sha}` into {BASE_BRANCH}.\n\n"
                         f"Release PR: https://github.com/{REPO_FULL_NAME}/pull/{os.environ['PR_NUMBER']}\n\n"
                         "Use a merge commit to preserve ancestry."),
            },
        )
        if status == 422:
            pr = find_open_backfill_pr(token)
        elif status != 201:
            raise ReleaseError(f"Failed to open backfill PR (HTTP {status}): {pr}")
    if not pr or not repo.same_repo(pr) or pr["head"]["sha"] != merge_sha or repo.branch(MAIN_BRANCH) != merge_sha:
        raise ReleaseError("Backfill PR head does not match the published master commit.")
    if RELEASE_PR_LABEL not in {label["name"] for label in pr.get("labels", [])}:
        apply_label_with_retry(pr["number"], token)
    print(f"Backfill PR: {pr['html_url']}")
    with open("/tmp/backfill_pr_url", "w") as f:
        f.write(pr["html_url"])


def main() -> None:
    commands = {
        "verify": cmd_verify,
        "check-npm-state": cmd_check_npm_state,
        "verify-npm-publish": cmd_verify_npm_publish,
        "finalize-release": cmd_finalize_release,
        "open-backfill-pr": cmd_open_backfill_pr,
    }
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        print(f"Usage: publish_release.py {{{'|'.join(commands)}}}", file=sys.stderr)
        sys.exit(2)

    try:
        commands[sys.argv[1]]()
    except (ReleaseError, urllib.error.URLError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
