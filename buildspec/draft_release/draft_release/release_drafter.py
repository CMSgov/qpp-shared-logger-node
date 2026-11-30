"""Main orchestrator for release drafting."""
from datetime import datetime, timezone
from pathlib import Path
import re

from .changelog_builder import ChangelogBuilder
from .config_loader import ConfigLoader
from .github_client import GitHubClient
from .pr_filter import PRFilter
from .semver_utils import semver_coerce, semver_format, semver_inc
from .version_resolver import VersionResolver


STABLE_TAG_RE = re.compile(r"v(\d+\.\d+\.\d+)")


class ReleaseDrafterError(Exception):
    """Raised when release drafting fails."""
    pass


class ReleaseDrafter:
    """Orchestrates the creation of draft releases."""

    def __init__(
        self,
        token: str,
        config_path: str | Path | None = None,
        branch: str = "develop",
        owner: str = "CMSgov",
        repo: str = "qpp-shared-logger-node"
    ):
        if not token:
            raise ReleaseDrafterError("GitHub token is required")

        self.token = token
        self.config_path = Path(config_path) if config_path is not None else Path(__file__).parent.parent / "config.yml"
        self.branch = branch
        self.owner = owner
        self.repo = repo

    def run(self, debug: bool = False) -> str:
        """Execute the full release drafting workflow."""
        self._debug = debug
        if debug:
            print(f"[DEBUG] Owner: {self.owner}")
            print(f"[DEBUG] Repo: {self.repo}")
            print(f"[DEBUG] Branch: {self.branch}")
            print(f"[DEBUG] Token: {self.token[:10]}...{self.token[-4:]}")

        client = GitHubClient(self.token, self.owner, self.repo, debug=debug)
        config = self._load_config()
        pr_filter = PRFilter()

        if debug:
            print(f"[DEBUG] Fetching releases...")
        releases = client.get_releases()
        if debug:
            print(f"[DEBUG] Found {len(releases)} releases")

        if debug:
            print(f"[DEBUG] Fetching closed PRs for branch '{self.branch}'...")
        closed_prs = client.get_closed_prs(self.branch)
        if debug:
            print(f"[DEBUG] Found {len(closed_prs)} closed PRs")

        if debug:
            print(f"[DEBUG] Fetching open PRs for branch '{self.branch}'...")
        open_prs = client.get_open_prs(self.branch)
        if debug:
            print(f"[DEBUG] Found {len(open_prs)} open PRs")

        preserved_drafts = self._delete_draft_releases(client, pr_filter, releases, open_prs, closed_prs)
        if len(preserved_drafts) > 1:
            raise ReleaseDrafterError("Multiple drafts are awaiting review or publication; resolve them before drafting again.")
        if preserved_drafts:
            return preserved_drafts[0]["html_url"]

        last_release = pr_filter.find_highest_release(releases)
        since = self._get_since_datetime(last_release)
        merged_prs = pr_filter.get_merged_prs_since(closed_prs, since)

        next_version = self._resolve_next_version(config.version_resolver, last_release, merged_prs)

        changelog = self._build_changelog(config, merged_prs)

        release_url = self._create_release(client, next_version, changelog)

        return release_url

    def _load_config(self):
        """Load release-drafter configuration."""
        loader = ConfigLoader(self.config_path)
        return loader.load()

    def _delete_draft_releases(
        self,
        client: GitHubClient,
        pr_filter: PRFilter,
        releases: list[dict],
        open_prs: list[dict],
        closed_prs: list[dict]
    ) -> list[dict]:
        """Delete stale stable drafts for this branch and return the drafts still in use."""
        published_versions = {
            semver_format(v)
            for r in releases
            if not r.get("draft")
            for v in [semver_coerce(r.get("tag_name", ""))]
            if v
        }
        versions_under_review = pr_filter.get_versions_under_review(open_prs, closed_prs, published_versions)
        drafts = pr_filter.filter_drafts(releases)
        preserved = []
        for draft in drafts:
            match = STABLE_TAG_RE.fullmatch(draft.get("tag_name") or "")
            if not match or draft.get("prerelease") or draft.get("target_commitish") != self.branch:
                continue
            version_str = match.group(1)
            if version_str in versions_under_review:
                print(
                    f"Preserving draft release (id={draft['id']}, name={draft['name']}): "
                    "under active review or awaiting publication via a preparation PR."
                )
                preserved.append(draft)
                continue
            print(f"Deleting old draft release (id={draft['id']}, name={draft['name']})...")
            client.delete_release(draft['id'])
        return preserved

    def _get_since_datetime(self, last_release: dict | None) -> datetime:
        """Get datetime since last release."""
        if last_release:
            created_at = last_release.get("created_at", "")
            return datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        return datetime.min.replace(tzinfo=timezone.utc)

    def _resolve_next_version(
        self,
        version_resolver_config: dict,
        last_release: dict | None,
        merged_prs: list[dict]
    ) -> str:
        """Determine the next version based on PRs and last release."""
        resolver = VersionResolver(version_resolver_config)
        bump = resolver.resolve_from_prs(merged_prs)

        base_version = semver_coerce(last_release.get("tag_name", "")) if last_release else (0, 0, 0)
        if base_version is None:
            base_version = (0, 0, 0)

        next_version = semver_inc(base_version, bump)
        next_version_str = semver_format(next_version)

        print(f"Version bump: {bump} ({semver_format(base_version)} → {next_version_str})")

        return next_version_str

    def _build_changelog(self, config, merged_prs: list[dict]) -> str:
        """Build changelog from merged PRs."""
        builder = ChangelogBuilder(config.categories, config.change_template)
        return builder.build(merged_prs)

    def _create_release(
        self,
        client: GitHubClient,
        version: str,
        changelog: str
    ) -> str:
        """Create a new draft release."""
        tag_name = f"v{version}"

        print("Creating new draft release...")
        result = client.create_release(
            tag_name=tag_name,
            target_commitish=self.branch,
            name=tag_name,
            body=changelog,
            draft=True,
            prerelease=False
        )

        print(f"Done: {result['html_url']}")
        return result['html_url']
