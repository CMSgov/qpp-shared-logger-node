"""Tests for changelog_builder module."""

import pytest

from ..changelog_builder import ChangeRenderer, ChangelogBuilder


class TestChangeRenderer:
    """Tests for ChangeRenderer class."""

    def test_render_pr_basic(self):
        """Test rendering a PR with basic placeholders."""
        template = "- $TITLE @$AUTHOR (#$NUMBER)"
        renderer = ChangeRenderer(template)

        pr = {
            "title": "Add new feature",
            "user": {"login": "johndoe"},
            "number": 123,
            "labels": []
        }

        result = renderer.render(pr)
        assert result == "- Add new feature @johndoe (#123)"

    def test_render_pr_with_special_chars(self):
        """Test rendering a PR with special characters in title."""
        template = "- $TITLE @$AUTHOR (#$NUMBER)"
        renderer = ChangeRenderer(template)

        pr = {
            "title": "Fix: Handle edge case with 'quotes' and \"double quotes\"",
            "user": {"login": "jane_doe"},
            "number": 456,
            "labels": []
        }

        result = renderer.render(pr)
        assert result == "- Fix: Handle edge case with 'quotes' and \"double quotes\" @jane_doe (#456)"


class TestChangelogBuilder:
    """Tests for ChangelogBuilder class."""

    def test_build_with_categories(self):
        """Test building changelog with categorized PRs."""
        categories = [
            {"title": "Features", "labels": ["enhancement", "feature"]},
            {"title": "Bug Fixes", "labels": ["bug", "fix"]},
        ]
        template = "- $TITLE @$AUTHOR (#$NUMBER)"
        builder = ChangelogBuilder(categories, template)

        prs = [
            {
                "title": "Add login feature",
                "user": {"login": "alice"},
                "number": 1,
                "labels": [{"name": "enhancement"}]
            },
            {
                "title": "Fix memory leak",
                "user": {"login": "bob"},
                "number": 2,
                "labels": [{"name": "bug"}]
            },
        ]

        result = builder.build(prs)

        assert "## Features" in result
        assert "- Add login feature @alice (#1)" in result
        assert "## Bug Fixes" in result
        assert "- Fix memory leak @bob (#2)" in result

    def test_build_with_uncategorized(self):
        """Test building changelog with uncategorized PRs."""
        categories = [
            {"title": "Features", "labels": ["enhancement"]},
        ]
        template = "- $TITLE @$AUTHOR (#$NUMBER)"
        builder = ChangelogBuilder(categories, template)

        prs = [
            {
                "title": "Add login feature",
                "user": {"login": "alice"},
                "number": 1,
                "labels": [{"name": "enhancement"}]
            },
            {
                "title": "Update README",
                "user": {"login": "charlie"},
                "number": 3,
                "labels": [{"name": "docs"}]
            },
        ]

        result = builder.build(prs)

        assert "## Features" in result
        assert "- Add login feature @alice (#1)" in result
        assert "## Other Changes" in result
        assert "- Update README @charlie (#3)" in result

    def test_build_empty_prs(self):
        """Test building changelog with empty PR list."""
        categories = [
            {"title": "Features", "labels": ["enhancement"]},
        ]
        template = "- $TITLE @$AUTHOR (#$NUMBER)"
        builder = ChangelogBuilder(categories, template)

        result = builder.build([])

        assert result == "* No changes"

    def test_build_no_matching_categories(self):
        """Test building changelog when no PRs match any category."""
        categories = [
            {"title": "Features", "labels": ["enhancement"]},
        ]
        template = "- $TITLE @$AUTHOR (#$NUMBER)"
        builder = ChangelogBuilder(categories, template)

        prs = [
            {
                "title": "Update docs",
                "user": {"login": "alice"},
                "number": 1,
                "labels": [{"name": "docs"}]
            },
        ]

        result = builder.build(prs)

        assert result == "## Other Changes\n- Update docs @alice (#1)"

    def test_build_pr_in_multiple_categories(self):
        """Test that PRs can appear in multiple categories."""
        categories = [
            {"title": "Features", "labels": ["enhancement"]},
            {"title": "Internal", "labels": ["refactor", "internal"]},
        ]
        template = "- $TITLE @$AUTHOR (#$NUMBER)"
        builder = ChangelogBuilder(categories, template)

        prs = [
            {
                "title": "Refactor and enhance auth",
                "user": {"login": "alice"},
                "number": 1,
                "labels": [{"name": "enhancement"}, {"name": "refactor"}]
            },
        ]

        result = builder.build(prs)

        # PR should appear in both categories
        assert result.count("- Refactor and enhance auth @alice (#1)") == 2
        assert "## Features" in result
        assert "## Internal" in result