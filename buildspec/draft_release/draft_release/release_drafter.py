"""Draft releases for changes present in develop but absent from npm."""

from dataclasses import replace
from pathlib import Path
import re

import release_config
from release_validation import ReleaseError, ReleasePending, ReleaseRepository, STABLE_BRANCH, draft_snapshot

from .changelog_builder import ChangelogBuilder
from .config_loader import ConfigLoader
from .github_client import GitHubClient
from .pr_filter import PRFilter
from .semver_utils import semver_coerce, semver_format, semver_inc
from .version_resolver import VersionResolver

STABLE_TAG_RE = re.compile(r"v\d+\.\d+\.\d+")


class ReleaseDrafterError(Exception):
    """The drafter cannot reconcile the current release state."""


class ReleaseDrafter:
    def __init__(self, token, config_path=None, branch="develop", owner="CMSgov", repo="qpp-shared-logger-node"):
        if not token:
            raise ReleaseDrafterError("GitHub token is required")
        self.token = token
        self.config_path = Path(config_path) if config_path is not None else Path(__file__).parent.parent / "config.yml"
        self.branch = branch
        self.owner = owner
        self.repo = repo

    def _eligible_draft(self, release):
        return (release.get("draft") and not release.get("prerelease")
                and release.get("target_commitish") == self.branch
                and STABLE_TAG_RE.fullmatch(release.get("tag_name") or ""))

    def run(self, debug=False):
        config = ConfigLoader(self.config_path).load()
        repo_config = replace(release_config.load(), owner=self.owner, repo=self.repo, base_branch=self.branch)
        repo = ReleaseRepository(self.token, repo_config)
        master = repo_config.main_branch
        active = list(repo.open_releases())
        if active:
            if len(active) != 1:
                raise ReleaseDrafterError("Multiple release PRs are active; resolve them before drafting again.")
            version = STABLE_BRANCH.fullmatch(active[0]["head"]["ref"])[1]
            draft = repo.release(version)
            if not self._eligible_draft(draft):
                raise ReleaseDrafterError("The active release PR has no eligible draft.")
            print(f"Preserving draft v{version} while its release PR is open.")
            return draft["html_url"]

        source = repo.branch(self.branch)
        master_sha = repo.branch(master)
        try:
            previous, baseline, _ = repo.ready(master_sha, source)
        except ReleasePending as error:
            print(f"Draft deferred: {error}")
            return None

        unshipped = repo.unshipped_commits(baseline, source)
        develop_prs = repo.paginate("pulls", state="closed", base=self.branch)
        merged_prs = PRFilter().get_snapshot_prs(develop_prs, unshipped, master, repo_config.full_name)
        if not merged_prs:
            print("No unshipped develop PRs; no new draft.")
            return None

        bump = VersionResolver(config.version_resolver).resolve_from_prs(merged_prs)
        tag = "v" + semver_format(semver_inc(semver_coerce(previous), bump))
        notes = ChangelogBuilder(config.categories, config.change_template).build(merged_prs).strip()
        with repo.draft_lock(source):
            if list(repo.open_releases()) or repo.branch(master) != master_sha or repo.branch(self.branch) != source:
                print("Release inputs changed during drafting; retry to use current state.")
                return None
            drafts = [release for release in repo.releases() if self._eligible_draft(release)]
            if len(drafts) == 1 and drafts[0]["tag_name"] == tag:
                try:
                    if draft_snapshot(drafts[0]) == (source, notes):
                        return drafts[0]["html_url"]
                except ReleaseError:
                    pass  # Legacy drafts do not have a source marker.
            client = GitHubClient(self.token, self.owner, self.repo, debug=debug)
            for draft in drafts:
                client.delete_release(draft["id"])
            result = client.create_release(tag_name=tag, target_commitish=self.branch, name=tag,
                                           body=f"{notes}\n\n<!-- source-sha: {source} -->\n", draft=True, prerelease=False)
        return result["html_url"]
