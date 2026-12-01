"""Tests for PR filter module."""
from datetime import datetime, timezone
import pytest
from ..pr_filter import PRFilter


class TestPRFilter:
    def test_get_merged_prs_since(self):
        since = datetime(2024, 1, 15, tzinfo=timezone.utc)

        prs = [
            {"number": 1, "merged_at": "2024-01-10T10:00:00Z"},  # Before since
            {"number": 2, "merged_at": "2024-01-16T10:00:00Z"},  # After since
            {"number": 3, "merged_at": "2024-01-20T10:00:00Z"},  # After since
        ]

        filter_obj = PRFilter()
        result = filter_obj.get_merged_prs_since(prs, since)

        assert len(result) == 2
        assert result[0]["number"] == 2
        assert result[1]["number"] == 3

    def test_get_merged_prs_excludes_unmerged(self):
        since = datetime(2024, 1, 1, tzinfo=timezone.utc)

        prs = [
            {"number": 1, "merged_at": None},  # Not merged
            {"number": 2, "merged_at": "2024-01-15T10:00:00Z"},  # Merged
        ]

        filter_obj = PRFilter()
        result = filter_obj.get_merged_prs_since(prs, since)

        assert len(result) == 1
        assert result[0]["number"] == 2

    def test_get_merged_prs_empty_list(self):
        since = datetime(2024, 1, 1, tzinfo=timezone.utc)

        filter_obj = PRFilter()
        result = filter_obj.get_merged_prs_since([], since)

        assert result == []

    def test_get_merged_prs_excludes_release_pr_label(self):
        since = datetime(2024, 1, 1, tzinfo=timezone.utc)

        prs = [
            {
                "number": 1,
                "merged_at": "2024-01-15T10:00:00Z",
                "labels": [{"name": "release-pr"}],
            },
            {
                "number": 2,
                "merged_at": "2024-01-16T10:00:00Z",
                "labels": [{"name": "notes:feature"}],
            },
        ]

        filter_obj = PRFilter()
        result = filter_obj.get_merged_prs_since(prs, since)

        assert len(result) == 1
        assert result[0]["number"] == 2

    def test_get_merged_prs_exact_timestamp(self):
        """PRs merged exactly at 'since' time should be excluded."""
        since = datetime(2024, 1, 15, 10, 0, 0, tzinfo=timezone.utc)

        prs = [
            {"number": 1, "merged_at": "2024-01-15T10:00:00Z"},  # Same as since
            {"number": 2, "merged_at": "2024-01-15T10:00:01Z"},  # 1 second after
        ]

        filter_obj = PRFilter()
        result = filter_obj.get_merged_prs_since(prs, since)

        assert len(result) == 1
        assert result[0]["number"] == 2

    def test_find_highest_release(self):
        releases = [
            {"tag_name": "v1.0.0", "draft": False, "prerelease": False, "created_at": "2024-01-01"},
            {"tag_name": "v2.0.0", "draft": False, "prerelease": False, "created_at": "2024-02-01"},
            {"tag_name": "v0.9.0", "draft": False, "prerelease": False, "created_at": "2024-03-01"},
        ]

        filter_obj = PRFilter()
        result = filter_obj.find_highest_release(releases)

        assert result["tag_name"] == "v2.0.0"

    def test_get_versions_under_review(self):
        open_prs = [
            {
                "head": {"ref": "release/v1.2.3"},
                "labels": [{"name": "release-pr"}],
            },
            {
                "head": {"ref": "some-feature-branch"},
                "labels": [{"name": "notes:feature"}],
            },
        ]

        filter_obj = PRFilter()
        result = filter_obj.get_versions_under_review(open_prs, [], set())

        assert result == {"1.2.3"}

    def test_get_versions_under_review_ignores_non_release_pr_label(self):
        open_prs = [
            {"head": {"ref": "release/v1.2.3"}, "labels": []},
        ]

        filter_obj = PRFilter()
        result = filter_obj.get_versions_under_review(open_prs, [], set())

        assert result == set()

    def test_get_versions_under_review_empty(self):
        filter_obj = PRFilter()
        assert filter_obj.get_versions_under_review([], [], set()) == set()

    def test_get_versions_under_review_protects_merged_pr_not_yet_published(self):
        """A merged release-pr PR for 1.2.3 protects the draft until a
        published (non-draft) v1.2.3 release exists."""
        closed_prs = [
            {
                "merged_at": "2024-01-01T00:00:00Z",
                "head": {"ref": "release/v1.2.3"},
                "labels": [{"name": "release-pr"}],
            },
        ]

        filter_obj = PRFilter()
        result = filter_obj.get_versions_under_review([], closed_prs, set())

        assert result == {"1.2.3"}

    def test_get_versions_under_review_releases_once_published(self):
        closed_prs = [
            {
                "merged_at": "2024-01-01T00:00:00Z",
                "head": {"ref": "release/v1.2.3"},
                "labels": [{"name": "release-pr"}],
            },
        ]

        filter_obj = PRFilter()
        result = filter_obj.get_versions_under_review([], closed_prs, {"1.2.3"})

        assert result == set()

    def test_get_versions_under_review_ignores_unmerged_closed_pr(self):
        closed_prs = [
            {
                "merged_at": None,
                "head": {"ref": "release/v1.2.3"},
                "labels": [{"name": "release-pr"}],
            },
        ]

        filter_obj = PRFilter()
        result = filter_obj.get_versions_under_review([], closed_prs, set())

        assert result == set()

    def test_find_highest_release_excludes_drafts(self):
        releases = [
            {"tag_name": "v1.0.0", "draft": False, "prerelease": False},
            {"tag_name": "v2.0.0", "draft": True, "prerelease": False},
        ]

        filter_obj = PRFilter()
        result = filter_obj.find_highest_release(releases)

        assert result["tag_name"] == "v1.0.0"

    def test_find_highest_release_excludes_prereleases(self):
        releases = [
            {"tag_name": "v1.0.0", "draft": False, "prerelease": False},
            {"tag_name": "v2.0.0", "draft": False, "prerelease": True},
        ]

        filter_obj = PRFilter()
        result = filter_obj.find_highest_release(releases)

        assert result["tag_name"] == "v1.0.0"

    def test_find_highest_release_none_valid(self):
        releases = [
            {"tag_name": "v1.0.0", "draft": True, "prerelease": False},
        ]

        filter_obj = PRFilter()
        result = filter_obj.find_highest_release(releases)

        assert result is None

    def test_find_highest_release_empty(self):
        filter_obj = PRFilter()
        result = filter_obj.find_highest_release([])

        assert result is None

    def test_filter_drafts(self):
        releases = [
            {"id": 1, "draft": True, "name": "Draft 1"},
            {"id": 2, "draft": False, "name": "Release 1"},
            {"id": 3, "draft": True, "name": "Draft 2"},
        ]

        filter_obj = PRFilter()
        result = filter_obj.filter_drafts(releases)

        assert len(result) == 2
        assert all(r["draft"] for r in result)
