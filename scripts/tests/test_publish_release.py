from unittest.mock import mock_open, patch

import pytest

import publish_release as pub


def test_constants_come_from_release_config():
    assert (pub.OWNER, pub.REPO, pub.REPO_FULL_NAME, pub.BASE_BRANCH, pub.MAIN_BRANCH) == (
        "CMSgov", "qpp-shared-logger-node", "CMSgov/qpp-shared-logger-node", "develop", "master"
    )


def test_open_promotion_pr_targets_master(monkeypatch):
    monkeypatch.setenv("GH_PAT", "test-token")
    monkeypatch.setenv("VERSION", "2.2.14")
    monkeypatch.setenv("MERGE_SHA", "b" * 40)

    with (
        patch.object(pub, "find_open_promotion_pr", return_value=None),
        patch.object(pub, "apply_label_with_retry"),
        patch.object(pub, "_request", return_value=(201, {"html_url": "u", "number": 5})) as request,
        patch.object(pub, "open", mock_open(), create=True),
    ):
        pub.cmd_open_promotion_pr()

    body = request.call_args.kwargs["body"]
    assert body["base"] == "master"
    assert body["head"] == "release/v2.2.14"


def test_reusing_promotion_repairs_missing_label(monkeypatch):
    monkeypatch.setenv("GH_PAT", "token")
    monkeypatch.setenv("VERSION", "2.2.14")
    monkeypatch.setenv("MERGE_SHA", "b" * 40)
    with (
        patch.object(pub, "find_open_promotion_pr", return_value={"number": 5, "html_url": "url", "labels": []}),
        patch.object(pub, "_request", return_value=(200, [{"name": "release-pr"}])) as request,
        patch.object(pub, "open", mock_open(), create=True),
    ):
        pub.cmd_open_promotion_pr()
    request.assert_called_once_with(
        "/repos/CMSgov/qpp-shared-logger-node/issues/5/labels", "token",
        method="POST", body={"labels": ["release-pr"]},
    )


MERGE_SHA = "c" * 40


def make_pr(
    merged=True,
    base_ref="develop",
    head_ref="release/v1.2.3",
    base_repo="CMSgov/qpp-shared-logger-node",
    head_repo="CMSgov/qpp-shared-logger-node",
    labels=("release-pr",),
    merge_commit_sha=MERGE_SHA,
    body=None,
):
    if body is None:
        body = "### Included changes\n- did a thing\n\n<!-- source-sha: " + ("a" * 40) + " -->\n"
    return {
        "merged": merged,
        "commits": 1,
        "merge_commit_sha": merge_commit_sha,
        "base": {"ref": base_ref, "repo": {"full_name": base_repo}},
        "head": {"ref": head_ref, "repo": {"full_name": head_repo}},
        "labels": [{"name": name} for name in labels],
        "body": body,
    }


def make_draft_release(body="- did a thing"):
    return {"id": 99, "tag_name": "v1.2.3", "draft": True, "target_commitish": "develop", "body": body}


def test_verify_rejects_non_version_changes_at_merge_commit(monkeypatch, capsys):
    monkeypatch.setenv("GH_PAT", "token")
    monkeypatch.setenv("PR_NUMBER", "1")
    parent = "a" * 40
    with (
        patch.object(pub, "get_pr", return_value=make_pr()),
        patch.object(pub, "get_release_by_tag", return_value=make_draft_release()),
        patch.object(pub, "_request", return_value=(200, {"parents": [{"sha": parent}]})),
        patch.object(pub, "check_only_version_files_changed", return_value=["unexpected manifest change"]) as check,
        pytest.raises(SystemExit) as exc,
    ):
        pub.cmd_verify()
    assert exc.value.code == 1
    check.assert_called_once_with(parent, MERGE_SHA, "token", "1.2.3")
    assert "unexpected manifest change" in capsys.readouterr().err


@pytest.fixture(autouse=True)
def no_sleep():
    with patch("time.sleep"):
        yield


class TestVerifyMergedPr:
    def test_valid_pr_passes(self):
        pr = make_pr()
        with patch.object(pub, "get_release_by_tag", return_value=make_draft_release()):
            errors, version, release = pub.verify_merged_pr(pr, "1", "token")
        assert errors == []
        assert version == "1.2.3"
        assert release["id"] == 99

    def test_unmerged_pr_fails(self):
        pr = make_pr(merged=False)
        with patch.object(pub, "get_release_by_tag", return_value=make_draft_release()):
            errors, _, _ = pub.verify_merged_pr(pr, "1", "token")
        assert any("not merged" in e for e in errors)

    def test_wrong_base_fails(self):
        pr = make_pr(base_ref="master")
        with patch.object(pub, "get_release_by_tag", return_value=make_draft_release()):
            errors, _, _ = pub.verify_merged_pr(pr, "1", "token")
        assert any("targets 'master'" in e for e in errors)

    def test_fork_base_repo_fails(self):
        pr = make_pr(base_repo="someone-else/qpp-shared-logger-node")
        with patch.object(pub, "get_release_by_tag", return_value=make_draft_release()):
            errors, _, _ = pub.verify_merged_pr(pr, "1", "token")
        assert any("not a same-repo PR" in e for e in errors)

    def test_fork_head_repo_fails(self):
        pr = make_pr(head_repo="someone-else/qpp-shared-logger-node")
        with patch.object(pub, "get_release_by_tag", return_value=make_draft_release()):
            errors, _, _ = pub.verify_merged_pr(pr, "1", "token")
        assert any("not a same-repo PR" in e for e in errors)

    def test_non_release_branch_fails(self):
        pr = make_pr(head_ref="some-other-branch")
        errors, version, release = pub.verify_merged_pr(pr, "1", "token")
        assert any("does not match" in e for e in errors)
        assert version is None
        assert release is None

    def test_missing_merge_commit_sha_fails(self):
        pr = make_pr(merge_commit_sha=None)
        with patch.object(pub, "get_release_by_tag", return_value=make_draft_release()):
            errors, _, _ = pub.verify_merged_pr(pr, "1", "token")
        assert any("no recorded merge_commit_sha" in e for e in errors)

    def test_missing_label_fails(self):
        pr = make_pr(labels=())
        errors, _, _ = pub.verify_merged_pr(pr, "1", "token")
        assert any("missing the 'release-pr' label" in e for e in errors)

    def test_missing_draft_release_fails(self):
        pr = make_pr()
        with patch.object(pub, "get_release_by_tag", return_value=None):
            errors, _, _ = pub.verify_merged_pr(pr, "1", "token")
        assert any("No release found" in e for e in errors)

    def test_already_published_release_fails(self):
        pr = make_pr()
        release = make_draft_release()
        release["draft"] = False
        with (
            patch.object(pub, "get_release_by_tag", return_value=release),
            patch.object(pub, "_request", return_value=(200, {"object": {"sha": "d" * 40}})),
        ):
            errors, _, _ = pub.verify_merged_pr(pr, "1", "token")
        assert any("already published" in e for e in errors)

    def test_published_release_with_matching_tag_can_resume_promotion(self):
        release = {**make_draft_release(), "draft": False}
        with (
            patch.object(pub, "get_release_by_tag", return_value=release),
            patch.object(pub, "_request", return_value=(200, {"object": {"sha": MERGE_SHA}})),
        ):
            errors, _, _ = pub.verify_merged_pr(make_pr(), "1", "token")
        assert errors == []

    def test_wrong_target_commitish_fails(self):
        pr = make_pr()
        release = make_draft_release()
        release["target_commitish"] = "master"
        with patch.object(pub, "get_release_by_tag", return_value=release):
            errors, _, _ = pub.verify_merged_pr(pr, "1", "token")
        assert any("expected 'develop'" in e for e in errors)

    def test_included_changes_mismatch_fails(self):
        pr = make_pr()
        with patch.object(pub, "get_release_by_tag", return_value=make_draft_release(body="- a totally different change")):
            errors, _, _ = pub.verify_merged_pr(pr, "1", "token")
        assert any("does not match the draft release's notes" in e for e in errors)

    def test_missing_included_changes_section_fails(self):
        pr = make_pr(body="no changes section here")
        with patch.object(pub, "get_release_by_tag", return_value=make_draft_release()):
            errors, _, _ = pub.verify_merged_pr(pr, "1", "token")
        assert any("missing an 'Included changes' section" in e for e in errors)


class TestQPPA12114AcceptanceCriteria:
    """QPPA-12114: explicit regression coverage for the workflow-validation ACs."""

    def test_ac1_unrelated_pr_cannot_trigger_publication(self):
        """An ordinary, unrelated PR (not a release branch, not merged, no
        release-pr label) must never be treated as publishable."""
        unrelated_pr = make_pr(
            merged=False,
            head_ref="fix/some-unrelated-bug",
            labels=("notes:bug-fix", "version:patch"),
        )
        errors, version, release = pub.verify_merged_pr(unrelated_pr, "42", "token")
        assert errors
        assert version is None
        assert release is None

    def test_ac1_unmerged_release_pr_cannot_trigger_publication(self):
        """A real release PR that merely has an open/approved-but-unmerged
        state must not authorize publication."""
        pr = make_pr(merged=False)
        with patch.object(pub, "get_release_by_tag", return_value=make_draft_release()):
            errors, _, _ = pub.verify_merged_pr(pr, "1", "token")
        assert any("not merged" in e for e in errors)

    def test_ac2_verify_and_finalize_use_the_same_merge_commit(self, tmp_path, monkeypatch):
        """The commit resolved by `verify` (MERGE_SHA) is exactly the commit
        used to create the tag in `finalize-release` -- the npm package, tag,
        and GitHub release all correspond to the one verified merge commit."""
        pr = make_pr(merge_commit_sha=MERGE_SHA)
        with patch.object(pub, "get_release_by_tag", return_value=make_draft_release()):
            errors, version, release = pub.verify_merged_pr(pr, "1", "token")
        assert errors == []

        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("GH_PAT", "token")
        monkeypatch.setenv("VERSION", version)
        monkeypatch.setenv("MERGE_SHA", pr["merge_commit_sha"])
        monkeypatch.setenv("RELEASE_ID", str(release["id"]))
        monkeypatch.setenv("RELEASE_TAG", f"v{version}")

        with patch.object(pub, "create_tag_ref") as mock_create_tag, \
             patch.object(pub, "publish_draft_release") as mock_publish:
            pub.cmd_finalize_release()

        mock_create_tag.assert_called_once_with(f"v{version}", MERGE_SHA, "token")
        mock_publish.assert_called_once_with(str(release["id"]), "token")


class TestGetReleaseByTag:
    def test_matches_by_tag_name_including_drafts(self):
        releases = [
            {"tag_name": "v1.0.0", "draft": False},
            {"tag_name": "v1.2.3", "draft": True},
        ]
        with patch.object(pub, "get_releases", return_value=releases):
            result = pub.get_release_by_tag("v1.2.3", "token")
        assert result["draft"] is True

    def test_returns_none_when_not_found(self):
        with patch.object(pub, "get_releases", return_value=[]):
            result = pub.get_release_by_tag("v9.9.9", "token")
        assert result is None


class TestFindOpenPromotionPr:
    def test_returns_first_match(self):
        with patch.object(pub, "_request", return_value=(200, [{"html_url": "url1"}, {"html_url": "url2"}])):
            result = pub.find_open_promotion_pr("release/v1.2.3", "token")
        assert result == {"html_url": "url1"}

    def test_returns_none_when_empty(self):
        with patch.object(pub, "_request", return_value=(200, [])):
            result = pub.find_open_promotion_pr("release/v1.2.3", "token")
        assert result is None


class TestCheckNpmPublishState:
    def test_matching_npm_commit_can_resume_before_tag_exists(self):
        with patch.object(pub, "_request", return_value=(404, {})):
            assert pub.check_npm_publish_state("v1.2.3", MERGE_SHA, "token", MERGE_SHA) == "resume"

    def test_tag_matching_merge_sha_means_resume(self):
        with patch.object(pub, "_request", return_value=(200, {"object": {"sha": MERGE_SHA}})):
            assert pub.check_npm_publish_state("v1.2.3", MERGE_SHA, "token", MERGE_SHA) == "resume"

    def test_tag_pointing_elsewhere_means_conflict(self):
        with patch.object(pub, "_request", return_value=(200, {"object": {"sha": "d" * 40}})):
            assert pub.check_npm_publish_state("v1.2.3", MERGE_SHA, "token", MERGE_SHA) == "conflict"

    @pytest.mark.parametrize("npm_head", ["", "d" * 40])
    def test_matching_tag_cannot_override_missing_or_different_npm_commit(self, npm_head):
        with patch.object(pub, "_request", return_value=(200, {"object": {"sha": MERGE_SHA}})):
            assert pub.check_npm_publish_state("v1.2.3", MERGE_SHA, "token", npm_head) == "conflict"


class TestCreateTagRefIdempotency:
    def test_creates_new_tag(self):
        with patch.object(pub, "_request", return_value=(201, {})) as mock_request:
            pub.create_tag_ref("v1.2.3", MERGE_SHA, "token")
        mock_request.assert_called_once()

    def test_resumes_when_existing_tag_matches(self):
        responses = [
            (422, {"message": "Reference already exists"}),
            (200, {"object": {"sha": MERGE_SHA}}),
        ]
        with patch.object(pub, "_request", side_effect=responses):
            pub.create_tag_ref("v1.2.3", MERGE_SHA, "token")  # should not raise/exit

    def test_fails_when_existing_tag_points_elsewhere(self):
        responses = [
            (422, {"message": "Reference already exists"}),
            (200, {"object": {"sha": "d" * 40}}),
        ]
        with patch.object(pub, "_request", side_effect=responses), pytest.raises(SystemExit) as exc:
            pub.create_tag_ref("v1.2.3", MERGE_SHA, "token")
        assert exc.value.code == 1
