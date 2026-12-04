from contextlib import nullcontext
from unittest.mock import patch

import pytest

from release_validation import ReleasePending
from ..github_client import GitHubClient
from ..release_drafter import ReleaseDrafter, ReleaseDrafterError


SOURCE = "a" * 40
MASTER = "b" * 40
DRAFT = {"id": 99, "draft": True, "target_commitish": "develop", "tag_name": "v2.2.14", "html_url": "existing-draft"}


@pytest.fixture
def repo():
    with patch("draft_release.release_drafter.ReleaseRepository", autospec=True) as repository:
        client = repository.return_value
        client.branch.side_effect = {"develop": SOURCE, "master": MASTER}.__getitem__
        client.ready.return_value = ("2.2.13", MASTER, False)
        client.open_releases.return_value = []
        client.releases.return_value = []
        client.paginate.return_value = []
        client.draft_lock.side_effect = lambda sha: nullcontext()
        yield client


def test_default_repo_is_logger():
    drafter = ReleaseDrafter(token="token")
    assert (drafter.owner, drafter.repo, drafter.branch) == ("CMSgov", "qpp-shared-logger-node", "develop")


def test_api_token_is_required():
    with pytest.raises(ReleaseDrafterError, match="GitHub token is required"):
        ReleaseDrafter(token="")


def test_open_release_preserves_draft_even_before_label_is_applied(repo):
    repo.open_releases.return_value = [{"head": {"ref": "release/v2.2.14"}, "labels": []}]
    repo.release.return_value = DRAFT
    assert ReleaseDrafter(token="token").run() == "existing-draft"


@pytest.mark.parametrize("reason", ["awaiting publication", "merge the backfill"])
def test_waits_for_publication_or_backfill_without_changing_drafts(repo, reason, capsys):
    repo.ready.side_effect = ReleasePending(reason)
    with patch.object(GitHubClient, "delete_release") as delete, patch.object(GitHubClient, "create_release") as create:
        assert ReleaseDrafter(token="token").run() is None
    assert reason in capsys.readouterr().out
    delete.assert_not_called()
    create.assert_not_called()


def test_draft_replaces_legacy_draft_with_pinned_unpublished_notes(repo):
    repo.releases.return_value = [DRAFT]
    repo.unshipped_commits.return_value = {"unshipped", "backfill"}
    repo.paginate.return_value = [
        {"number": 100, "title": "Already shipped", "merged_at": "2026-12-01T10:00:00Z", "merge_commit_sha": "shipped", "head": {"ref": "feature"}},
        {"number": 101, "title": "Next feature", "user": {"login": "author"}, "merged_at": "2026-12-01T11:00:00Z", "merge_commit_sha": "unshipped", "head": {"ref": "feature"}, "labels": [{"name": "version:minor"}]},
        {"number": 102, "title": "Backfill", "merged_at": "2026-12-02T08:00:00Z", "merge_commit_sha": "backfill", "head": {"ref": "master", "repo": {"full_name": "CMSgov/qpp-shared-logger-node"}}},
    ]
    with patch.object(GitHubClient, "delete_release") as delete, patch.object(GitHubClient, "create_release", return_value={"html_url": "new-draft"}) as create:
        assert ReleaseDrafter(token="token").run() == "new-draft"
    delete.assert_called_once_with(99)
    draft = create.call_args.kwargs
    assert draft["tag_name"] == "v2.3.0"
    assert draft["target_commitish"] == "develop"
    assert "Next feature @author (#101)" in draft["body"]
    assert "Already shipped" not in draft["body"] and "Backfill" not in draft["body"]
    assert draft["body"].endswith(f"<!-- source-sha: {SOURCE} -->\n")


def test_backfill_alone_creates_no_draft(repo):
    repo.unshipped_commits.return_value = {"sync"}
    repo.paginate.return_value = [{"merged_at": "2026-12-01T00:00:00Z", "merge_commit_sha": "sync",
                                  "head": {"ref": "master", "repo": {"full_name": "CMSgov/qpp-shared-logger-node"}}}]
    with patch.object(GitHubClient, "create_release") as create:
        assert ReleaseDrafter(token="token").run() is None
    create.assert_not_called()


def test_refresh_does_not_replace_draft_when_prepare_wins_lock_first(repo):
    repo.unshipped_commits.return_value = {"feature"}
    repo.paginate.return_value = [{"number": 1, "title": "Feature", "user": {"login": "author"},
                                  "merged_at": "2026-12-01T10:00:00Z", "merge_commit_sha": "feature",
                                  "head": {"ref": "feature"}, "labels": []}]
    repo.open_releases.side_effect = [[], [{"head": {"ref": "release/v2.2.14"}}]]
    with patch.object(GitHubClient, "delete_release") as delete, patch.object(GitHubClient, "create_release") as create:
        assert ReleaseDrafter(token="token").run() is None
    delete.assert_not_called()
    create.assert_not_called()
