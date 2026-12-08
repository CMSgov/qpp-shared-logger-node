from unittest.mock import patch

import pytest

import check_pr_labels as cpl


def test_constants_come_from_release_config():
    assert (cpl.OWNER, cpl.REPO) == ("CMSgov", "qpp-shared-logger-node")
    assert cpl.BYPASS_LABELS == {"release-pr"}


def test_notes_labels_match_draft_config():
    assert cpl.NOTES_LABELS == {
        "notes:feature", "notes:enhancement", "notes:bug-fix", "notes:chore", "notes:dependencies"
    }


@pytest.fixture
def pr_trigger(monkeypatch):
    monkeypatch.setenv("CODEBUILD_WEBHOOK_TRIGGER", "pr/123")
    monkeypatch.setenv("GH_PAT", "test-token")


def test_passes_with_notes_and_version_labels(pr_trigger):
    with patch.object(cpl, "get_pr_labels", return_value=["notes:chore", "version:patch"]):
        cpl.main()


def test_fails_without_version_label(pr_trigger):
    with patch.object(cpl, "get_pr_labels", return_value=["notes:chore"]), patch.object(cpl.time, "sleep"):
        with pytest.raises(SystemExit) as exc:
            cpl.main()
    assert exc.value.code == 1


def test_release_pr_label_bypasses(pr_trigger):
    repo = {"full_name": "CMSgov/qpp-shared-logger-node"}
    pr = {"head": {"ref": "release/v2.2.14", "repo": repo}, "base": {"ref": "master", "repo": repo}}
    with patch.object(cpl, "get_pr_labels", return_value=["release-pr"]), patch.object(cpl.ReleaseRepository, "get", return_value=pr):
        with pytest.raises(SystemExit) as exc:
            cpl.main()
    assert exc.value.code == 0


def test_unrelated_pr_cannot_skip_notes_with_release_label(pr_trigger):
    pr = {"head": {"ref": "feature"}, "base": {"ref": "develop"}}
    with patch.object(cpl, "get_pr_labels", return_value=["release-pr"]), patch.object(cpl.ReleaseRepository, "get", return_value=pr), patch.object(cpl.time, "sleep"):
        with pytest.raises(SystemExit) as exc:
            cpl.main()
    assert exc.value.code == 1


def test_non_pr_trigger_skips(monkeypatch):
    monkeypatch.delenv("CODEBUILD_WEBHOOK_TRIGGER", raising=False)
    monkeypatch.delenv("GH_PAT", raising=False)
    with pytest.raises(SystemExit) as exc:
        cpl.main()
    assert exc.value.code == 0
