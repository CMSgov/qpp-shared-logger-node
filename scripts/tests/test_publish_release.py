from unittest.mock import mock_open, patch

import pytest

import publish_release as pub


def test_constants_come_from_release_config():
    assert (pub.OWNER, pub.REPO, pub.REPO_FULL_NAME, pub.BASE_BRANCH, pub.MAIN_BRANCH) == (
        "CMSgov", "qpp-shared-logger-node", "CMSgov/qpp-shared-logger-node", "develop", "master"
    )


def test_publisher_rejects_legacy_develop_release_pr():
    with patch.object(pub, "get_release_by_tag", return_value=make_draft_release()):
        errors, _, _ = pub.verify_merged_pr(make_pr(base_ref="develop"), "1", "token")
    assert any("expected 'master'" in error for error in errors)


def test_open_backfill_pr_targets_develop(monkeypatch):
    monkeypatch.setenv("GH_PAT", "test-token")
    monkeypatch.setenv("VERSION", "2.2.14")
    monkeypatch.setenv("MERGE_SHA", "b" * 40)
    monkeypatch.setenv("PR_NUMBER", "107")
    pr = make_pr(base_ref="develop", head_ref="master")
    pr["head"]["sha"] = "b" * 40
    pr.update({"html_url": "u", "number": 5})

    with (
        patch.object(pub, "find_open_backfill_pr", return_value=None),
        patch.object(pub, "apply_label_with_retry"),
        patch.object(pub.ReleaseRepository, "release", return_value={"draft": False}),
        patch.object(pub.ReleaseRepository, "tag", return_value="b" * 40),
        patch.object(pub.ReleaseRepository, "npm", return_value={"gitHead": "b" * 40}),
        patch.object(pub.ReleaseRepository, "contains", return_value=False),
        patch.object(pub.ReleaseRepository, "branch", return_value="b" * 40),
        patch.object(pub, "verify_backfill"),
        patch.object(pub, "_request", return_value=(201, pr)) as request,
        patch.object(pub, "open", mock_open(), create=True),
    ):
        pub.cmd_open_backfill_pr()

    body = request.call_args.kwargs["body"]
    assert body["base"] == "develop"
    assert body["head"] == "master"


def test_reusing_backfill_repairs_missing_label(monkeypatch):
    monkeypatch.setenv("GH_PAT", "token")
    monkeypatch.setenv("VERSION", "2.2.14")
    monkeypatch.setenv("MERGE_SHA", "b" * 40)
    pr = make_pr(base_ref="develop", head_ref="master", labels=())
    pr["head"]["sha"] = "b" * 40
    pr.update({"html_url": "u", "number": 5})
    with (
        patch.object(pub, "find_open_backfill_pr", return_value=pr),
        patch.object(pub.ReleaseRepository, "release", return_value={"draft": False}),
        patch.object(pub.ReleaseRepository, "tag", return_value="b" * 40),
        patch.object(pub.ReleaseRepository, "npm", return_value={"gitHead": "b" * 40}),
        patch.object(pub.ReleaseRepository, "contains", return_value=False),
        patch.object(pub.ReleaseRepository, "branch", return_value="b" * 40),
        patch.object(pub, "verify_backfill"),
        patch.object(pub, "_request", return_value=(200, [{"name": "release-pr"}])) as request,
        patch.object(pub, "open", mock_open(), create=True),
    ):
        pub.cmd_open_backfill_pr()
    request.assert_called_once_with(
        "/repos/CMSgov/qpp-shared-logger-node/issues/5/labels", "token",
        method="POST", body={"labels": ["release-pr"]},
    )


MERGE_SHA = "c" * 40


def make_pr(
    merged=True,
    base_ref="master",
    head_ref="release/v1.2.3",
    base_repo="CMSgov/qpp-shared-logger-node",
    head_repo="CMSgov/qpp-shared-logger-node",
    labels=("release-pr",),
    merge_commit_sha=MERGE_SHA,
    body=None,
):
    if body is None:
        body = "### Included changes\n- did a thing\n\n<!-- draft-id: 99 -->\n<!-- source-sha: " + ("a" * 40) + " -->\n"
    return {
        "merged": merged,
        "commits": 1,
        "merge_commit_sha": merge_commit_sha,
        "base": {"ref": base_ref, "repo": {"full_name": base_repo}, "sha": "d" * 40},
        "head": {"ref": head_ref, "repo": {"full_name": head_repo}, "sha": "b" * 40},
        "labels": [{"name": name} for name in labels],
        "body": body,
    }


def make_draft_release(body="- did a thing"):
    return {"id": 99, "tag_name": "v1.2.3", "draft": True, "target_commitish": "develop",
            "body": body + "\n\n<!-- source-sha: " + ("a" * 40) + " -->"}


def test_verify_rejects_non_version_changes_in_candidate(monkeypatch, capsys):
    monkeypatch.setenv("GH_PAT", "token")
    monkeypatch.setenv("PR_NUMBER", "1")
    parent = "a" * 40
    with (
        patch.object(pub, "get_pr", return_value=make_pr()),
        patch.object(pub, "get_release_by_tag", return_value=make_draft_release()),
        patch.object(pub.ReleaseRepository, "branch", return_value=MERGE_SHA),
        patch.object(pub.ReleaseRepository, "contains", return_value=True),
        patch.object(pub.ReleaseRepository, "commit", side_effect=lambda sha: {
            "parents": [{"sha": "d" * 40}, {"sha": "b" * 40}] if sha == MERGE_SHA else [{"sha": parent}]
        }),
        patch.object(pub, "check_only_version_files_changed", return_value=["unexpected manifest change"]) as check,
        pytest.raises(SystemExit) as exc,
    ):
        pub.cmd_verify()
    assert exc.value.code == 1
    check.assert_called_once_with(parent, "b" * 40, "token", "1.2.3")
    assert "unexpected manifest change" in capsys.readouterr().err


def test_publisher_verifies_feature_release_with_exact_master_merge_tree(monkeypatch, capsys):
    monkeypatch.setenv("GH_PAT", "token")
    monkeypatch.setenv("PR_NUMBER", "1")
    pr = make_pr()
    pr["commits"] = 8
    head = pr["head"]["sha"]
    base = pr["base"]["sha"]
    pr["base"]["sha"] = "e" * 40  # GitHub's PR base can lag the actual merge parent.
    candidate = {"parents": [{"sha": "a" * 40}], "tree": {"sha": "reviewed-tree"}}
    merge = {"parents": [{"sha": base}, {"sha": head}], "tree": {"sha": "reviewed-tree"}}
    monkeypatch.setattr(pub, "get_pr", lambda number, token: pr)
    monkeypatch.setattr(pub, "get_release_by_tag", lambda tag, token: make_draft_release())
    monkeypatch.setattr(pub.ReleaseRepository, "branch", lambda self, branch: MERGE_SHA)
    monkeypatch.setattr(pub.ReleaseRepository, "contains", lambda self, ancestor, tip: True)
    monkeypatch.setattr(pub.ReleaseRepository, "commit", lambda self, sha: {head: candidate, MERGE_SHA: merge}[sha])
    monkeypatch.setattr(pub, "check_only_version_files_changed", lambda source, tip, token, version: [])
    pub.cmd_verify()
    output = capsys.readouterr().out
    assert f"MERGE_SHA={MERGE_SHA}" in output
    assert f"BASE_SHA={base}" in output

    merge["tree"]["sha"] = "different-tree"
    with pytest.raises(SystemExit) as exc:
        pub.cmd_verify()
    assert exc.value.code == 1
    assert "merge tree differs" in capsys.readouterr().err


def test_first_publish_refuses_superseded_master(monkeypatch):
    monkeypatch.setenv("GH_PAT", "token")
    monkeypatch.setenv("VERSION", "2.2.14")
    monkeypatch.setenv("MERGE_SHA", MERGE_SHA)
    monkeypatch.setattr(pub.ReleaseRepository, "branch", lambda self, branch: "d" * 40)
    with pytest.raises(pub.ReleaseError, match="Master advanced"):
        pub.cmd_verify_npm_publish()


def test_published_commit_already_in_develop_needs_no_backfill(monkeypatch, capsys):
    monkeypatch.setenv("GH_PAT", "token")
    monkeypatch.setenv("VERSION", "2.2.14")
    monkeypatch.setenv("MERGE_SHA", MERGE_SHA)
    monkeypatch.setattr(pub.ReleaseRepository, "release", lambda self, version: {"draft": False})
    monkeypatch.setattr(pub.ReleaseRepository, "tag", lambda self, version: MERGE_SHA)
    monkeypatch.setattr(pub.ReleaseRepository, "npm", lambda self, version: {"gitHead": MERGE_SHA})
    monkeypatch.setattr(pub.ReleaseRepository, "branch", lambda self, branch: "d" * 40)
    monkeypatch.setattr(pub.ReleaseRepository, "contains", lambda self, ancestor, tip: True)
    with patch.object(pub, "open", mock_open(), create=True), patch.object(pub, "_request") as request:
        pub.cmd_open_backfill_pr()
    request.assert_not_called()
    assert "already in develop" in capsys.readouterr().out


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
        pr = make_pr(base_ref="develop")
        with patch.object(pub, "get_release_by_tag", return_value=make_draft_release()):
            errors, _, _ = pub.verify_merged_pr(pr, "1", "token")
        assert any("targets 'develop'" in e for e in errors)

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
        assert any("sourced from develop" in e for e in errors)

    def test_included_changes_mismatch_fails(self):
        pr = make_pr()
        with patch.object(pub, "get_release_by_tag", return_value=make_draft_release(body="- a totally different change")):
            errors, _, _ = pub.verify_merged_pr(pr, "1", "token")
        assert any("do not match the GitHub release" in e for e in errors)

    def test_missing_included_changes_section_fails(self):
        pr = make_pr(body="no changes section here")
        with patch.object(pub, "get_release_by_tag", return_value=make_draft_release()):
            errors, _, _ = pub.verify_merged_pr(pr, "1", "token")
        assert any("do not match the GitHub release" in e for e in errors)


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
        monkeypatch.setenv("PR_NUMBER", "1")

        with patch.object(pub.ReleaseRepository, "npm", return_value={"version": version, "gitHead": MERGE_SHA}), \
             patch.object(pub.ReleaseRepository, "release", return_value=release), \
             patch.object(pub, "get_pr", return_value=pr), \
             patch.object(pub, "create_tag_ref") as mock_create_tag, \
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


class TestFindOpenBackfillPr:
    def test_returns_first_match(self):
        with patch.object(pub, "_request", return_value=(200, [{"html_url": "url1"}, {"html_url": "url2"}])):
            result = pub.find_open_backfill_pr("token")
        assert result == {"html_url": "url1"}

    def test_returns_none_when_empty(self):
        with patch.object(pub, "_request", return_value=(200, [])):
            result = pub.find_open_backfill_pr("token")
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
