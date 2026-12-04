"""Read and validate the immutable inputs shared by the stable release jobs."""

import json
import re
from contextlib import contextmanager
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

import release_config


STABLE_BRANCH = re.compile(r"release/v(\d+\.\d+\.\d+)")
STABLE_VERSION = re.compile(r"\d+\.\d+\.\d+")
SHA = re.compile(r"[0-9a-f]{40}")
SOURCE_MARKER = re.compile(r"\n\n<!-- source-sha: ([0-9a-f]{40}) -->\s*\Z")
PR_NOTES = re.compile(r"^### Included changes\n(.*?)\n\n<!-- draft-id: (\d+) -->\n<!-- source-sha: ([0-9a-f]{40}) -->\s*\Z", re.M | re.S)
LEGACY_VERSION = "2.2.13"
LEGACY_NPM_SHA = "4baac12a9e1c762c7749666fc21d4279b942db40"
LEGACY_TAG_SHA = "cde240b452a60aeaf27425cf729e4357b7eeecac"
LEGACY_MASTER_SHA = "7db6c4416a2e3c67d8945f5ff9ae190ed0e180a3"
DRAFT_LOCK_REF = "refs/heads/automation/stable-release-draft-lock"
NPM_PACKAGE = "@cmsgov/qpp-shared-logger-node"


class ReleaseError(ValueError):
    """The release cannot safely proceed with the observed state."""


class ReleasePending(ReleaseError):
    """A release is waiting for publication or a backfill."""


def draft_snapshot(draft: dict) -> tuple[str, str]:
    body = draft.get("body") or ""
    marker = SOURCE_MARKER.search(body)
    if not marker:
        raise ReleaseError("Draft has no pinned develop snapshot; regenerate the draft.")
    return marker.group(1), body[: marker.start()].strip()


def checked_draft_source(pr: dict, draft: dict, develop: str) -> str:
    if draft.get("prerelease") or draft.get("target_commitish") != develop:
        raise ReleaseError(f"Expected a stable GitHub draft sourced from {develop}.")
    source, notes = draft_snapshot(draft)
    match = PR_NOTES.search(pr.get("body") or "")
    if not match or (match[1].strip(), match[2], match[3]) != (notes, str(draft["id"]), source):
        raise ReleaseError("PR draft ID, source SHA, or included changes do not match the GitHub release.")
    return source


def verify_candidate(repo, pr, draft, version, base, version_changes):
    source = checked_draft_source(pr, draft, repo.config.base_branch)
    if not repo.contains(source, repo.branch(repo.config.base_branch)):
        raise ReleaseError("The pinned snapshot is not in develop history.")
    if not repo.contains(base, source):
        raise ReleaseError("The pinned snapshot does not contain master; recut and review the release.")
    head = pr["head"]["sha"]
    commit = repo.commit(head)
    errors = candidate_errors(source, head, version, commit, version_changes)
    if errors:
        raise ReleaseError(" ".join(errors))
    return commit


def release_pr_kind(repo, pr):
    head = pr.get("head", {}).get("ref", "")
    base = pr.get("base", {}).get("ref", "")
    if STABLE_BRANCH.fullmatch(head):
        if not repo.same_repo(pr) or base != repo.config.main_branch:
            raise ReleaseError("A stable release branch must be a same-repo PR into master.")
        return "release"
    if head == repo.config.main_branch and base == repo.config.base_branch and repo.same_repo(pr):
        return "backfill"
    return None


def verify_backfill(repo, sha):
    version, published, legacy = repo.published_baseline()
    if legacy or published != sha or repo.branch(repo.config.main_branch) != sha:
        raise ReleaseError("Backfill must use master at the exact finalized npm release commit.")
    return version


def candidate_errors(source, head, version, commit, version_changes):
    if [parent["sha"] for parent in commit["parents"]] != [source]:
        return ["Release head must be exactly one commit on the pinned develop snapshot."]
    return version_changes(source, head, version)


def merge_errors(base, head, candidate, merge):
    errors = []
    if [parent["sha"] for parent in merge["parents"]] != [base, head]:
        errors.append("Release must be merged with a GitHub merge commit (master and PR head parents).")
    if merge["tree"]["sha"] != candidate["tree"]["sha"]:
        errors.append("The merge tree differs from the verified release candidate.")
    return errors


def baseline_sha(version: str, npm_sha: str, tag_sha: str) -> str:
    if not SHA.fullmatch(npm_sha or "") or not SHA.fullmatch(tag_sha or ""):
        raise ReleaseError("Cannot determine a valid npm gitHead and Git tag commit.")
    if npm_sha == tag_sha or (version, npm_sha, tag_sha) == (LEGACY_VERSION, LEGACY_NPM_SHA, LEGACY_TAG_SHA):
        return npm_sha
    raise ReleaseError(f"npm gitHead does not match the Git tag for v{version}.")


def version_key(version: str) -> tuple[int, ...]:
    if not STABLE_VERSION.fullmatch(version):
        raise ReleaseError(f"Expected a stable version, got {version!r}.")
    return tuple(map(int, version.split(".")))


def matching_release(releases: list[dict], version: str) -> dict:
    matches = [release for release in releases if release.get("tag_name") == f"v{version}"]
    if len(matches) != 1 or matches[0].get("prerelease"):
        raise ReleaseError(f"Expected exactly one stable GitHub release for v{version}.")
    return matches[0]


class ReleaseRepository:
    def __init__(self, token: str, config: release_config.ReleaseConfig | None = None):
        self.token = token
        self.config = config or release_config.load()

    def get(self, path: str):
        return self.request(path, "GET")

    def request(self, path: str, method: str, body: dict | None = None):
        request = Request(
            f"https://api.github.com/repos/{self.config.full_name}/{path}",
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                     "Content-Type": "application/json"},
            method=method,
        )
        with urlopen(request, timeout=30) as response:
            return None if response.status == 204 else json.load(response)

    @contextmanager
    def draft_lock(self, sha: str):
        """GitHub's create-if-absent ref serializes draft replacement and PR creation."""
        try:
            self.request("git/refs", "POST", {"ref": DRAFT_LOCK_REF, "sha": sha})
        except HTTPError as error:
            if error.code not in (409, 422):
                raise
            raise ReleaseError("Cannot acquire the stable release draft lock; wait for draft/prepare jobs before retrying.") from error
        try:
            yield
        finally:
            self.request(f"git/{DRAFT_LOCK_REF}", "DELETE")

    def paginate(self, path: str, **filters):
        for page in range(1, 10001):
            query = urlencode({**filters, "per_page": 100, "page": page})
            items = self.get(f"{path}?{query}")
            yield from items
            if len(items) < 100:
                return
        raise ReleaseError(f"Unable to finish paginating {path}.")

    def branch(self, name: str) -> str:
        return self.get(f"git/ref/heads/{quote(name)}")["object"]["sha"]

    def commit(self, sha: str) -> dict:
        return self.get(f"git/commits/{sha}")

    def contains(self, ancestor: str, head: str) -> bool:
        if ancestor == head:
            return True
        comparison = self.get(f"compare/{ancestor}...{head}?per_page=1")
        return comparison["merge_base_commit"]["sha"] == ancestor

    def unshipped_commits(self, baseline: str, source: str) -> set[str]:
        if baseline == source:
            return set()
        commits = set()
        for page in range(1, 10001):
            comparison = self.get(f"compare/{baseline}...{source}?per_page=100&page={page}")
            if comparison["merge_base_commit"]["sha"] != baseline:
                raise ReleaseError("Published baseline is not in the draft snapshot's history.")
            commits.update(commit["sha"] for commit in comparison["commits"])
            if len(commits) == comparison["total_commits"]:
                return commits
            if len(comparison["commits"]) < 100:
                break
        raise ReleaseError("Cannot enumerate the complete unpublished commit range.")

    def tag(self, version: str) -> str:
        target = self.get(f"git/ref/tags/v{version}")["object"]
        for _ in range(10):
            if target["type"] == "commit":
                return target["sha"]
            if target["type"] != "tag":
                break
            target = self.get(f"git/tags/{target['sha']}")["object"]
        raise ReleaseError(f"Tag v{version} does not resolve to a commit.")

    def same_repo(self, pr: dict) -> bool:
        return all((pr.get(side, {}).get("repo") or {}).get("full_name") == self.config.full_name for side in ("head", "base"))

    def releases(self) -> list[dict]:
        return list(self.paginate("releases"))

    def release(self, version: str) -> dict:
        return matching_release(self.releases(), version)

    def open_releases(self):
        for pr in self.paginate("pulls", state="open", base=self.config.main_branch):
            if self.same_repo(pr) and STABLE_BRANCH.fullmatch(pr["head"]["ref"]):
                yield pr

    def npm(self, version: str = "latest") -> dict:
        package = quote(NPM_PACKAGE, safe="")
        with urlopen(f"https://registry.npmjs.org/{package}/{quote(version, safe='')}", timeout=30) as response:
            return json.load(response)

    def npm_version(self, version: str) -> dict | None:
        try:
            data = self.npm(version)
        except HTTPError as error:
            if error.code == 404:
                try:
                    result = json.load(error)
                except ValueError:
                    raise ReleaseError("npm returned an unrecognized version-not-found response.") from error
                if result == f"version not found: {version}":
                    return None
            raise
        if not isinstance(data, dict) or data.get("name") != NPM_PACKAGE or data.get("version") != version:
            raise ReleaseError(f"npm returned invalid metadata for v{version}.")
        return data

    def published_baseline(self) -> tuple[str, str, bool]:
        npm = self.npm()
        version = npm["version"]
        npm_version_key = version_key(version)
        releases = self.releases()
        release = matching_release(releases, version)
        if release["draft"]:
            raise ReleasePending(f"npm v{version} is awaiting GitHub release finalization.")
        for item in releases:
            tag = item.get("tag_name") or ""
            if item.get("draft") or item.get("prerelease") or not tag.startswith("v"):
                continue
            if STABLE_VERSION.fullmatch(tag[1:]) and version_key(tag[1:]) > npm_version_key:
                raise ReleaseError(f"GitHub has a newer published stable release ({tag}) than npm latest (v{version}).")
        tag_sha = self.tag(version)
        npm_sha = npm.get("gitHead")
        if self.config.full_name != "CMSgov/qpp-shared-logger-node" and npm_sha != tag_sha:
            raise ReleaseError("npm gitHead does not match the Git tag.")
        sha = baseline_sha(version, npm_sha, tag_sha)
        return version, sha, sha != tag_sha

    def ready(self, master: str, develop: str) -> tuple[str, str, bool]:
        version, baseline, legacy = self.published_baseline()
        expected_master = LEGACY_MASTER_SHA if legacy else baseline
        if master != expected_master or not self.contains(baseline, master):
            raise ReleasePending("Master is ahead of the published baseline; finish or recover the prior publication.")
        if not self.contains(master, develop):
            raise ReleasePending("Develop does not contain the published master commit; merge the backfill first.")
        return version, baseline, legacy
