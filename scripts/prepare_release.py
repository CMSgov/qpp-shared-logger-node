#!/usr/bin/env python3
"""Select a pinned draft and open or reuse its release PR into master."""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

import release_config
from check_release_pr import check_only_version_files_changed
from release_validation import ReleaseError, ReleaseRepository, draft_snapshot, verify_candidate, version_key

_CONFIG = release_config.load()
OWNER = _CONFIG.owner
REPO = _CONFIG.repo
API = "https://api.github.com"
BASE_BRANCH = _CONFIG.base_branch
MAIN_BRANCH = _CONFIG.main_branch
RELEASE_PR_LABEL = _CONFIG.release_pr_label

# Matches tags like "v1.2.3" only (no prerelease/build metadata suffix).
STABLE_TAG_RE = re.compile(r"^v(\d+\.\d+\.\d+)$")
def find_open_prep_pr(release_branch: str, token: str) -> dict | None:
    """Find an open PR from the candidate into master after a creation race."""
    req = urllib.request.Request(
        f"{API}/repos/{OWNER}/{REPO}/pulls?state=open&base={MAIN_BRANCH}&head={OWNER}:{release_branch}",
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
        and STABLE_TAG_RE.fullmatch(r.get("tag_name") or "")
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
    repo = ReleaseRepository(token)
    releases = repo.releases()
    draft = select_eligible_draft(releases)
    version = STABLE_TAG_RE.fullmatch(draft["tag_name"])[1]
    release_branch = f"release/v{version}"
    source, notes = draft_snapshot(draft)
    master = repo.branch(MAIN_BRANCH)
    develop = repo.branch(BASE_BRANCH)
    previous_version, baseline, legacy = repo.ready(master, develop)
    if version_key(version) <= version_key(previous_version):
        raise ReleaseError(f"Draft v{version} must be newer than published v{previous_version}.")
    if not repo.contains(master, source) or not repo.contains(source, develop):
        raise ReleaseError("Draft snapshot must be on develop and contain master; regenerate the draft.")
    active = list(repo.open_releases())
    if len(active) > 1 or any(pr["head"]["ref"] != release_branch for pr in active):
        raise ReleaseError("Another release PR is already active; resolve it before preparing this draft.")
    existing_pr = active[0] if active else None
    if existing_pr:
        verify_candidate(repo, existing_pr, draft, version, master, version_changes(token))
        if RELEASE_PR_LABEL not in {label["name"] for label in existing_pr.get("labels", [])}:
            apply_label_with_retry(existing_pr["number"], token)
        print("REUSE=1")
        print(f"PR_URL={existing_pr['html_url']}")
        print(f"VERSION={version}")
        return

    try:
        head = repo.branch(release_branch)
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        head = ""
    if head:
        payload = preparation_pr_payload(version, source, draft["html_url"], notes, draft["id"])
        verify_candidate(repo, {"head": {"sha": head}, "body": payload["body"]}, draft, version, master, version_changes(token))

    with open("/tmp/draft_body.md", "w") as f:
        f.write(notes)

    print("REUSE=0")
    print(f"VERSION={version}")
    print(f"RELEASE_BRANCH={release_branch}")
    print(f"DEVELOP_SHA={source}")
    print(f"MASTER_SHA={master}")
    print(f"EXISTING_HEAD={head}")
    print(f"DRAFT_ID={draft['id']}")
    print(f"BOOTSTRAP_BASELINE={baseline if legacy else ''}")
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


def preparation_pr_payload(version, develop_sha, draft_url, included_changes, draft_id, comparison=""):
    body = (
        f"Automated version-update PR prepared from draft release "
        f"[v{version}]({draft_url}).\n\n"
        f"**Version:** {version}\n"
        f"**Source commit:** `{develop_sha}`\n\n" + comparison +
        f"### Included changes\n{included_changes}\n\n"
        f"<!-- draft-id: {draft_id} -->\n"
        f"<!-- source-sha: {develop_sha} -->\n"
    )
    return {"title": f"Prepare release v{version}", "head": f"release/v{version}", "base": MAIN_BRANCH, "body": body}


def version_changes(token):
    return lambda base, head, version: check_only_version_files_changed(base, head, token, version)


def cmd_open_pr() -> None:
    token = os.environ["GH_PAT"]
    repo = ReleaseRepository(token)
    with repo.draft_lock(os.environ["DEVELOP_SHA"]):
        open_preparation_pr(repo, token)


def open_preparation_pr(repo, token):
    version = os.environ["VERSION"]
    release_branch = os.environ["RELEASE_BRANCH"]
    draft = repo.release(version)
    master = repo.branch(MAIN_BRANCH)
    if not draft.get("draft") or master != os.environ["MASTER_SHA"]:
        raise ReleaseError("Draft or master changed after selection; rerun preparation.")
    with open("/tmp/draft_body.md") as f:
        notes = f.read()
    head = repo.branch(release_branch)
    if head != os.environ["PREPARED_HEAD"]:
        raise ReleaseError("The remote release branch changed after preparation.")
    baseline = os.environ["BOOTSTRAP_BASELINE"]
    comparison = f"[Full diff from the last npm release](https://github.com/{_CONFIG.full_name}/compare/{baseline}...{head})\n\n" if baseline else ""
    payload = preparation_pr_payload(version, os.environ["DEVELOP_SHA"], draft["html_url"], notes, os.environ["DRAFT_ID"], comparison)
    verify_candidate(repo, {"head": {"sha": head}, "body": payload["body"]}, draft, version, master, version_changes(token))
    if any(active["head"]["ref"] != release_branch for active in repo.open_releases()):
        raise ReleaseError("Another release PR became active during preparation.")

    status, data = _api_request(
        f"/repos/{OWNER}/{REPO}/pulls",
        token,
        method="POST",
        body=payload,
    )
    if status == 422:
        existing = find_open_prep_pr(release_branch, token)
        if existing and repo.same_repo(existing) and existing["head"]["sha"] == head:
            verify_candidate(repo, existing, draft, version, master, version_changes(token))
            status, data = 201, existing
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
    try:
        cmd_select() if sys.argv[1] == "select" else cmd_open_pr()
    except (ReleaseError, urllib.error.URLError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
