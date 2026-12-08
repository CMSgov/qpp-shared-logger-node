from unittest.mock import patch

import pytest

import prepare_release as pr


def test_prepare_opens_release_against_master():
    payload = pr.preparation_pr_payload("2.2.14", "a" * 40, "https://example.test/draft", "Notes", 7)
    assert payload["base"] == "master"
    assert payload["head"] == "release/v2.2.14"
    assert "<!-- draft-id: 7 -->" in payload["body"]


def test_constants_come_from_release_config():
    assert (pr.OWNER, pr.REPO, pr.BASE_BRANCH, pr.RELEASE_PR_LABEL) == (
        "CMSgov", "qpp-shared-logger-node", "develop", "release-pr"
    )


def test_select_eligible_draft_picks_single_develop_draft():
    releases = [
        {"draft": True, "target_commitish": "develop", "tag_name": "v2.2.14"},
        {"draft": False, "target_commitish": "develop", "tag_name": "v2.2.13"},
        {"draft": True, "target_commitish": "master", "tag_name": "v9.9.9"},
    ]
    assert pr.select_eligible_draft(releases)["tag_name"] == "v2.2.14"


def test_select_eligible_draft_rejects_ambiguous():
    releases = [
        {"draft": True, "target_commitish": "develop", "tag_name": "v2.2.14"},
        {"draft": True, "target_commitish": "develop", "tag_name": "v2.2.15"},
    ]
    with pytest.raises(SystemExit) as exc:
        pr.select_eligible_draft(releases)
    assert exc.value.code == 1


def test_select_eligible_draft_rejects_none():
    with pytest.raises(SystemExit) as exc:
        pr.select_eligible_draft([])
    assert exc.value.code == 1


def test_reusing_preparation_repairs_missing_label(monkeypatch, capsys):
    monkeypatch.setenv("GH_PAT", "token")
    sha = "a" * 40
    draft = {"id": 7, "draft": True, "target_commitish": "develop", "tag_name": "v2.2.14", "body": f"Notes\n\n<!-- source-sha: {sha} -->"}
    payload = pr.preparation_pr_payload("2.2.14", sha, "url", "Notes", 7)
    existing = {"number": 5, "head": {"ref": "release/v2.2.14", "sha": "b" * 40}, "body": payload["body"], "html_url": "url", "labels": []}
    with (
        patch.object(pr.ReleaseRepository, "releases", return_value=[draft]),
        patch.object(pr.ReleaseRepository, "branch", return_value=sha),
        patch.object(pr.ReleaseRepository, "ready", return_value=("2.2.13", sha, False)),
        patch.object(pr.ReleaseRepository, "open_releases", return_value=[existing]),
        patch.object(pr.ReleaseRepository, "commit", return_value={"parents": [{"sha": sha}]}),
        patch.object(pr, "check_only_version_files_changed", return_value=[]),
        patch.object(pr, "_api_request", return_value=(200, [{"name": "release-pr"}])) as request,
    ):
        pr.cmd_select()
    request.assert_called_once_with(
        "/repos/CMSgov/qpp-shared-logger-node/issues/5/labels", "token",
        method="POST", body={"labels": ["release-pr"]},
    )
    assert capsys.readouterr().out.startswith("REUSE=1\n")
