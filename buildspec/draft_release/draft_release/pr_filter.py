"""Select develop PRs first included in the candidate snapshot."""

from release_validation import STABLE_BRANCH


class PRFilter:
    def get_snapshot_prs(self, prs, unshipped_commits, main_branch, repo):
        return [
            pr for pr in prs
            if pr.get("merged_at") and pr.get("merge_commit_sha") in unshipped_commits
            and not (
                (pr["head"].get("repo") or {}).get("full_name") == repo
                and (pr["head"]["ref"] == main_branch or STABLE_BRANCH.fullmatch(pr["head"]["ref"]))
            )
        ]
