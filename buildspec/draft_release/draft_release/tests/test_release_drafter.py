from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch
import pytest
import tempfile
import os

from ..release_drafter import ReleaseDrafter, ReleaseDrafterError
from ..github_client import GitHubClient
from ..config_loader import ConfigLoader
from ..pr_filter import PRFilter
from ..version_resolver import VersionResolver
from ..changelog_builder import ChangelogBuilder


@pytest.fixture
def temp_config_file():
    with tempfile.NamedTemporaryFile(mode='w', suffix='.yml', delete=False) as f:
        f.write("""
categories:
  - title: 'Features'
    labels:
      - 'feature'
change-template: '- $TITLE @$AUTHOR (#$NUMBER)'
version-resolver:
  major:
    labels:
      - 'version:major'
  minor:
    labels:
      - 'version:minor'
  patch:
    labels:
      - 'version:patch'
  default: patch
""")
        temp_path = f.name
    yield temp_path
    os.unlink(temp_path)


class TestReleaseDrafter:
    def test_default_repo_is_logger(self):
        drafter = ReleaseDrafter(token="t")
        assert (drafter.owner, drafter.repo, drafter.branch) == (
            "CMSgov", "qpp-shared-logger-node", "develop"
        )

    def test_run_success(self, temp_config_file):
        with patch.object(GitHubClient, '__init__', return_value=None), \
             patch.object(GitHubClient, 'get_releases', return_value=[]), \
             patch.object(GitHubClient, 'get_closed_prs', return_value=[]), \
             patch.object(GitHubClient, 'get_open_prs', return_value=[]), \
             patch.object(GitHubClient, 'create_release', return_value={"html_url": "https://github.com/..."}), \
             patch.object(GitHubClient, 'delete_release') as mock_delete, \
             patch.object(ConfigLoader, '__init__', return_value=None), \
             patch.object(ConfigLoader, 'load') as mock_load:

            mock_config = Mock()
            mock_config.categories = []
            mock_config.change_template = "- $TITLE"
            mock_config.version_resolver = {"default": "patch"}
            mock_load.return_value = mock_config

            drafter = ReleaseDrafter(
                token="test-token",
                config_path=temp_config_file,
                branch="develop"
            )
            result = drafter.run()

            assert result == "https://github.com/..."
            mock_delete.assert_not_called()

    def test_init_requires_token(self):
        with pytest.raises(ReleaseDrafterError, match="GitHub token is required"):
            ReleaseDrafter(token="")

    def test_init_stores_config(self):
        drafter = ReleaseDrafter(
            token="test-token",
            config_path="custom/config.yml",
            branch="main",
            owner="test-owner",
            repo="test-repo"
        )

        assert drafter.token == "test-token"
        assert str(drafter.config_path) == "custom/config.yml"
        assert drafter.branch == "main"
        assert drafter.owner == "test-owner"
        assert drafter.repo == "test-repo"

    def test_delete_drafts_called(self, temp_config_file):
        with patch.object(GitHubClient, '__init__', return_value=None), \
             patch.object(GitHubClient, 'get_releases', return_value=[
                 {"id": 50, "draft": True, "name": "Old Draft", "tag_name": "v1.2.3", "target_commitish": "develop"}
             ]), \
             patch.object(GitHubClient, 'get_closed_prs', return_value=[]), \
             patch.object(GitHubClient, 'get_open_prs', return_value=[]), \
             patch.object(GitHubClient, 'create_release', return_value={"html_url": "https://github.com/..."}), \
             patch.object(GitHubClient, 'delete_release') as mock_delete, \
             patch.object(ConfigLoader, '__init__', return_value=None), \
             patch.object(ConfigLoader, 'load') as mock_load, \
             patch.object(PRFilter, '__init__', return_value=None), \
             patch.object(PRFilter, 'find_highest_release', return_value=None), \
             patch.object(PRFilter, 'get_merged_prs_since', return_value=[]), \
             patch.object(PRFilter, 'get_versions_under_review', return_value=set()):

            mock_config = Mock()
            mock_config.categories = []
            mock_config.change_template = "- $TITLE"
            mock_config.version_resolver = {"default": "patch"}
            mock_load.return_value = mock_config

            drafter = ReleaseDrafter(token="test-token")
            drafter.run()

            mock_delete.assert_called_once_with(50)

    def test_preserves_draft_under_review(self, temp_config_file):
        with patch.object(GitHubClient, '__init__', return_value=None), \
             patch.object(GitHubClient, 'get_releases', return_value=[
                 {"id": 50, "tag_name": "v1.2.3", "draft": True, "name": "v1.2.3", "target_commitish": "develop", "html_url": "existing"},
                 {"id": 51, "tag_name": "v9.9.9", "draft": True, "name": "v9.9.9", "target_commitish": "develop"},
                 {"id": 52, "tag_name": "v8.8.8", "draft": True, "name": "v8.8.8", "target_commitish": "master"},
                 {"id": 53, "tag_name": "v1.2.4-beta.0", "draft": True, "name": "Beta", "target_commitish": "develop", "prerelease": True},
             ]), \
             patch.object(GitHubClient, 'get_closed_prs', return_value=[]), \
             patch.object(GitHubClient, 'get_open_prs', return_value=[
                 {"head": {"ref": "release/v1.2.3"}, "labels": [{"name": "release-pr"}]},
             ]), \
             patch.object(GitHubClient, 'create_release', return_value={"html_url": "https://github.com/..."}) as mock_create, \
             patch.object(GitHubClient, 'delete_release') as mock_delete, \
             patch.object(ConfigLoader, '__init__', return_value=None), \
             patch.object(ConfigLoader, 'load') as mock_load:

            mock_config = Mock()
            mock_config.categories = []
            mock_config.change_template = "- $TITLE"
            mock_config.version_resolver = {"default": "patch"}
            mock_load.return_value = mock_config

            drafter = ReleaseDrafter(token="test-token")
            assert drafter.run() == "existing"
            mock_create.assert_not_called()
            mock_delete.assert_called_once_with(51)

    def test_preserves_draft_after_prep_pr_merges_but_not_yet_published(self, temp_config_file):
        """Regression test: the merge that triggers this run is the release-pr
        PR itself landing in develop. At that moment the PR is already closed
        (not open), so the draft must stay protected until the publisher has
        actually created the real v1.2.3 release -- otherwise this run races
        the publisher and deletes the draft it needs."""
        with patch.object(GitHubClient, '__init__', return_value=None), \
             patch.object(GitHubClient, 'get_releases', return_value=[
                 {"id": 50, "tag_name": "v1.2.3", "draft": True, "name": "v1.2.3", "target_commitish": "develop", "html_url": "existing"},
             ]), \
             patch.object(GitHubClient, 'get_closed_prs', return_value=[
                 {
                     "merged_at": "2024-01-01T00:00:00Z",
                     "head": {"ref": "release/v1.2.3"},
                     "labels": [{"name": "release-pr"}],
                 },
             ]), \
             patch.object(GitHubClient, 'get_open_prs', return_value=[]), \
             patch.object(GitHubClient, 'create_release', return_value={"html_url": "https://github.com/..."}), \
             patch.object(GitHubClient, 'delete_release') as mock_delete, \
             patch.object(ConfigLoader, '__init__', return_value=None), \
             patch.object(ConfigLoader, 'load') as mock_load:

            mock_config = Mock()
            mock_config.categories = []
            mock_config.change_template = "- $TITLE"
            mock_config.version_resolver = {"default": "patch"}
            mock_load.return_value = mock_config

            drafter = ReleaseDrafter(token="test-token")
            drafter.run()

            mock_delete.assert_not_called()

    def test_deletes_draft_once_version_is_published(self, temp_config_file):
        """Once a real (non-draft) v1.2.3 release exists, the merged-PR
        protection no longer applies and a stale same-version draft can be
        cleaned up normally."""
        with patch.object(GitHubClient, '__init__', return_value=None), \
             patch.object(GitHubClient, 'get_releases', return_value=[
                 {"id": 50, "tag_name": "v1.2.3", "draft": True, "name": "v1.2.3", "target_commitish": "develop"},
                 {"id": 60, "tag_name": "v1.2.3", "draft": False, "prerelease": False, "name": "v1.2.3", "created_at": "2024-01-02T00:00:00Z"},
             ]), \
             patch.object(GitHubClient, 'get_closed_prs', return_value=[
                 {
                     "merged_at": "2024-01-01T00:00:00Z",
                     "head": {"ref": "release/v1.2.3"},
                     "labels": [{"name": "release-pr"}],
                 },
             ]), \
             patch.object(GitHubClient, 'get_open_prs', return_value=[]), \
             patch.object(GitHubClient, 'create_release', return_value={"html_url": "https://github.com/..."}), \
             patch.object(GitHubClient, 'delete_release') as mock_delete, \
             patch.object(ConfigLoader, '__init__', return_value=None), \
             patch.object(ConfigLoader, 'load') as mock_load:

            mock_config = Mock()
            mock_config.categories = []
            mock_config.change_template = "- $TITLE"
            mock_config.version_resolver = {"default": "patch"}
            mock_load.return_value = mock_config

            drafter = ReleaseDrafter(token="test-token")
            drafter.run()

            mock_delete.assert_called_once_with(50)

    def test_does_not_duplicate_preserved_draft_for_same_resolved_version(self, temp_config_file):
        """Regression test: when a merged-but-unpublished release-pr PR's
        version is preserved (not deleted) AND the resolver recomputes that
        same version as next_version (because the real release hasn't
        published yet), run() must not create a second duplicate draft for
        that version."""
        with patch.object(GitHubClient, '__init__', return_value=None), \
             patch.object(GitHubClient, 'get_releases', return_value=[
                 {"id": 100, "tag_name": "v1.0.1", "draft": False, "prerelease": False, "created_at": "2024-01-01T00:00:00Z"},
                 {"id": 50, "tag_name": "v1.1.0", "draft": True, "name": "v1.1.0", "target_commitish": "develop", "html_url": "https://github.com/CMSgov/qpp-shared-logger-node/releases/tag/untagged-existing"},
             ]), \
             patch.object(GitHubClient, 'get_closed_prs', return_value=[
                 {
                     "merged_at": "2024-01-02T00:00:00Z",
                     "head": {"ref": "release/v1.1.0"},
                     "labels": [{"name": "release-pr"}],
                 },
             ]), \
             patch.object(GitHubClient, 'get_open_prs', return_value=[]), \
             patch.object(GitHubClient, 'create_release') as mock_create, \
             patch.object(GitHubClient, 'delete_release') as mock_delete, \
             patch.object(ConfigLoader, '__init__', return_value=None), \
             patch.object(ConfigLoader, 'load') as mock_load:

            mock_config = Mock()
            mock_config.categories = []
            mock_config.change_template = "- $TITLE"
            mock_config.version_resolver = {"default": "minor"}
            mock_load.return_value = mock_config

            drafter = ReleaseDrafter(token="test-token")
            result = drafter.run()

            mock_delete.assert_not_called()
            mock_create.assert_not_called()
            assert result == "https://github.com/CMSgov/qpp-shared-logger-node/releases/tag/untagged-existing"

    def test_version_resolution_with_last_release(self, temp_config_file):
        with patch.object(GitHubClient, '__init__', return_value=None), \
             patch.object(GitHubClient, 'get_releases', return_value=[
                 {"id": 100, "tag_name": "v1.2.3", "draft": False, "prerelease": False, "created_at": "2024-01-01T00:00:00Z"}
             ]), \
             patch.object(GitHubClient, 'get_closed_prs', return_value=[]), \
             patch.object(GitHubClient, 'get_open_prs', return_value=[]), \
             patch.object(GitHubClient, 'create_release', return_value={"html_url": "https://github.com/..."}) as mock_create, \
             patch.object(GitHubClient, 'delete_release'), \
             patch.object(ConfigLoader, '__init__', return_value=None), \
             patch.object(ConfigLoader, 'load') as mock_load, \
             patch.object(PRFilter, '__init__', return_value=None), \
             patch.object(PRFilter, 'find_highest_release', return_value={
                 "tag_name": "v1.2.3",
                 "created_at": "2024-01-01T00:00:00Z"
             }), \
             patch.object(PRFilter, 'get_merged_prs_since', return_value=[]), \
             patch.object(PRFilter, 'get_versions_under_review', return_value=set()), \
             patch.object(PRFilter, 'filter_drafts', return_value=[]), \
             patch.object(VersionResolver, '__init__', return_value=None), \
             patch.object(VersionResolver, 'resolve_from_prs', return_value="minor"), \
             patch.object(ChangelogBuilder, '__init__', return_value=None), \
             patch.object(ChangelogBuilder, 'build', return_value="* No changes"):

            mock_config = Mock()
            mock_config.categories = []
            mock_config.change_template = "- $TITLE"
            mock_config.version_resolver = {"default": "patch"}
            mock_load.return_value = mock_config

            drafter = ReleaseDrafter(token="test-token")
            drafter.run()

            call_kwargs = mock_create.call_args[1]
            assert call_kwargs["tag_name"] == "v1.3.0"

    def test_version_resolution_without_last_release(self, temp_config_file):
        with patch.object(GitHubClient, '__init__', return_value=None), \
             patch.object(GitHubClient, 'get_releases', return_value=[]), \
             patch.object(GitHubClient, 'get_closed_prs', return_value=[]), \
             patch.object(GitHubClient, 'get_open_prs', return_value=[]), \
             patch.object(GitHubClient, 'create_release', return_value={"html_url": "https://github.com/..."}) as mock_create, \
             patch.object(GitHubClient, 'delete_release'), \
             patch.object(ConfigLoader, '__init__', return_value=None), \
             patch.object(ConfigLoader, 'load') as mock_load, \
             patch.object(PRFilter, '__init__', return_value=None), \
             patch.object(PRFilter, 'find_highest_release', return_value=None), \
             patch.object(PRFilter, 'get_merged_prs_since', return_value=[]), \
             patch.object(PRFilter, 'get_versions_under_review', return_value=set()), \
             patch.object(PRFilter, 'filter_drafts', return_value=[]), \
             patch.object(VersionResolver, '__init__', return_value=None), \
             patch.object(VersionResolver, 'resolve_from_prs', return_value="minor"), \
             patch.object(ChangelogBuilder, '__init__', return_value=None), \
             patch.object(ChangelogBuilder, 'build', return_value="* No changes"):

            mock_config = Mock()
            mock_config.categories = []
            mock_config.change_template = "- $TITLE"
            mock_config.version_resolver = {"default": "patch"}
            mock_load.return_value = mock_config

            drafter = ReleaseDrafter(token="test-token")
            drafter.run()

            call_kwargs = mock_create.call_args[1]
            assert call_kwargs["tag_name"] == "v0.1.0"
