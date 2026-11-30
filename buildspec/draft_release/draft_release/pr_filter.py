"""PR filtering and release selection utilities."""
from datetime import datetime, timezone
import re
from typing import Any

from .semver_utils import semver_coerce

# PRs carrying this label are release machinery (version-bump PRs opened by
# the prepare-release job), not product changes -- exclude them from both
# version-bump resolution and changelog generation.
RELEASE_PR_LABEL = "release-pr"

# Head branch naming used by the prepare-release job, e.g. "release/v1.2.3".
RELEASE_BRANCH_RE = re.compile(r"^release/v(\d+\.\d+\.\d+)$")


class PRFilter:
    """Filters PRs and releases based on criteria."""

    def get_merged_prs_since(
        self,
        prs: list[dict],
        since: datetime
    ) -> list[dict]:
        """Get PRs merged after a given datetime, excluding release-pr PRs."""
        merged = []
        for pr in prs:
            merged_at = pr.get("merged_at")
            if merged_at is None:
                continue

            if any(label.get("name") == RELEASE_PR_LABEL for label in pr.get("labels", [])):
                continue

            merged_dt = datetime.fromisoformat(merged_at.replace("Z", "+00:00"))
            if merged_dt > since:
                merged.append(pr)

        return merged

    def find_highest_release(self, releases: list[dict]) -> dict | None:
        """Find the highest semver release, excluding drafts and prereleases."""
        published: list[tuple[tuple[int, int, int], dict]] = []

        for r in releases:
            if r.get("draft") or r.get("prerelease"):
                continue

            v = semver_coerce(r.get("tag_name", ""))
            if v:
                published.append((v, r))

        if not published:
            return None

        published.sort(key=lambda x: x[0])
        return published[-1][1]

    def filter_drafts(self, releases: list[dict]) -> list[dict]:
        """Get all draft releases."""
        return [r for r in releases if r.get("draft")]

    def get_versions_under_review(
        self,
        open_prs: list[dict],
        closed_prs: list[dict],
        published_versions: set[str],
    ) -> set[str]:
        """Get the set of versions (e.g. "1.2.3") whose draft must be preserved.

        A draft is preserved while:
        - an open release-pr PR for release/vX.Y.Z exists (still under review), or
        - a *merged* release-pr PR for that branch exists but no published
          (non-draft) release with that version exists yet (merged but not
          yet consumed by the publisher -- this is the window where the
          draft job's own merge-triggered run would otherwise race the
          publisher and delete the draft out from under it).
        """
        versions = set()

        for pr in open_prs:
            if not any(label.get("name") == RELEASE_PR_LABEL for label in pr.get("labels", [])):
                continue
            match = RELEASE_BRANCH_RE.match(pr.get("head", {}).get("ref", ""))
            if match:
                versions.add(match.group(1))

        for pr in closed_prs:
            if pr.get("merged_at") is None:
                continue
            if not any(label.get("name") == RELEASE_PR_LABEL for label in pr.get("labels", [])):
                continue
            match = RELEASE_BRANCH_RE.match(pr.get("head", {}).get("ref", ""))
            if match and match.group(1) not in published_versions:
                versions.add(match.group(1))

        return versions
