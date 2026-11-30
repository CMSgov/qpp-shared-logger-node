import json
import time
from unittest.mock import patch

import pytest

import check_release_pr as crp


def test_constants_come_from_release_config():
    assert (crp.OWNER, crp.REPO, crp.BASE_BRANCH) == (
        "CMSgov", "qpp-shared-logger-node", "develop"
    )


DEVELOP_SHA = "a" * 40


def make_pr(head_ref="release/v1.2.3", base_ref="develop", base_sha=DEVELOP_SHA, labels=("release-pr",)):
    return {
        "head": {"ref": head_ref},
        "base": {"ref": base_ref, "sha": base_sha},
        "labels": [{"name": name} for name in labels],
    }


@pytest.fixture(autouse=True)
def no_sleep():
    with patch.object(time, "sleep"):
        yield


class TestMainSkipsNonReleasePRs:
    def test_skips_non_release_branch(self, monkeypatch):
        monkeypatch.setenv("CODEBUILD_WEBHOOK_TRIGGER", "pr/1")
        monkeypatch.setenv("GH_PAT", "token")
        with patch.object(crp, "get_pr", return_value=make_pr(head_ref="some-feature")):
            with pytest.raises(SystemExit) as exc:
                crp.main()
        assert exc.value.code == 0

    def test_skips_promotion_pr_into_master(self, monkeypatch):
        """A release/vX.Y.Z PR targeting master (the promotion PR) must be
        skipped, not validated as a preparation PR."""
        monkeypatch.setenv("CODEBUILD_WEBHOOK_TRIGGER", "pr/1")
        monkeypatch.setenv("GH_PAT", "token")
        with patch.object(crp, "get_pr", return_value=make_pr(base_ref="master")) as mock_get_pr, \
             patch.object(crp, "get_branch_sha") as mock_branch_sha:
            with pytest.raises(SystemExit) as exc:
                crp.main()
        assert exc.value.code == 0
        mock_branch_sha.assert_not_called()
        mock_get_pr.assert_called_once()

    def test_not_a_pr_trigger_skips(self, monkeypatch):
        monkeypatch.delenv("CODEBUILD_WEBHOOK_TRIGGER", raising=False)
        with pytest.raises(SystemExit) as exc:
            crp.main()
        assert exc.value.code == 0


class TestLabelRetry:
    def test_fails_closed_when_label_never_appears(self, monkeypatch):
        monkeypatch.setenv("CODEBUILD_WEBHOOK_TRIGGER", "pr/1")
        monkeypatch.setenv("GH_PAT", "token")
        pr_without_label = make_pr(labels=())
        with patch.object(crp, "get_pr", return_value=pr_without_label):
            with pytest.raises(SystemExit) as exc:
                crp.main()
        assert exc.value.code == 1

    def test_passes_once_label_appears_after_retry(self):
        pr_without_label = make_pr(labels=())
        pr_with_label = make_pr(labels=("release-pr",))
        with patch.object(crp, "get_pr", side_effect=[pr_without_label, pr_with_label]):
            labels = crp.get_labels_with_retry("1", "token")
        assert crp.RELEASE_PR_LABEL in labels


class TestCheckVersionsMatch:
    def test_matching_versions_pass(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "package.json").write_text(json.dumps({"version": "1.2.3"}))
        (tmp_path / "package-lock.json").write_text(json.dumps({
            "version": "1.2.3",
            "packages": {"": {"version": "1.2.3"}},
        }))

        assert crp.check_versions_match("1.2.3") == []

    def test_mismatched_versions_fail(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "package.json").write_text(json.dumps({"version": "1.2.3"}))
        (tmp_path / "package-lock.json").write_text(json.dumps({
            "version": "9.9.9",
            "packages": {"": {"version": "0.0.1"}},
        }))

        errors = crp.check_versions_match("1.2.3")
        assert len(errors) == 2


class TestCheckOnlyVersionFilesChanged:
    @pytest.fixture
    def files(self):
        return [{"filename": name, "status": "modified"} for name in ("package.json", "package-lock.json")]

    def test_unexpected_file_fails(self, files):
        files.append({"filename": "src/index.ts", "status": "modified"})
        with patch.object(crp, "get_changed_files", return_value=files):
            errors = crp.check_only_version_files_changed("base", "head", "token", "1.2.3")
        assert any("src/index.ts" in error for error in errors)

    @pytest.mark.parametrize("extra_change", [False, True])
    def test_only_root_version_fields_may_change(self, files, extra_change):
        def manifest(filename, sha, token):
            version = {"base": "1.2.2", "head": "1.2.3"}[sha]
            if filename == "package.json":
                return {"name": "logger", "version": version}
            dependency_version = "9.9.9" if extra_change and sha == "head" else "1.0.0"
            return {"version": version, "packages": {"": {"version": version}, "node_modules/dep": {"version": dependency_version}}}

        with (
            patch.object(crp, "get_changed_files", return_value=files),
            patch.object(crp, "get_manifest", side_effect=manifest),
        ):
            errors = crp.check_only_version_files_changed("base", "head", "token", "1.2.3")
        if extra_change:
            assert any("package-lock.json" in error for error in errors)
        else:
            assert errors == []


class TestCheckReleaseIdentity:
    def test_missing_release_fails(self):
        with patch.object(crp, "get_release_by_tag", return_value=None):
            errors, release = crp.check_release_identity("1.2.3", "token")
        assert any("No release found" in e for e in errors)
        assert release is None

    def test_already_published_fails(self):
        with patch.object(crp, "get_release_by_tag", return_value={"draft": False, "target_commitish": "develop"}):
            errors, release = crp.check_release_identity("1.2.3", "token")
        assert any("already published" in e for e in errors)
        assert release is not None

    def test_wrong_target_branch_fails(self):
        with patch.object(crp, "get_release_by_tag", return_value={"draft": True, "target_commitish": "master"}):
            errors, release = crp.check_release_identity("1.2.3", "token")
        assert any("expected 'develop'" in e for e in errors)

    def test_valid_draft_passes(self):
        with patch.object(crp, "get_release_by_tag", return_value={"draft": True, "target_commitish": "develop"}):
            errors, release = crp.check_release_identity("1.2.3", "token")
        assert errors == []
        assert release == {"draft": True, "target_commitish": "develop"}


class TestCheckIncludedChangesMatch:
    def _pr_with_body(self, changes_section: str) -> dict:
        pr = make_pr()
        pr["body"] = (
            "Automated version-update PR.\n\n"
            "**Version:** 1.2.3\n\n"
            f"### Included changes\n{changes_section}\n\n"
            "<!-- source-sha: " + DEVELOP_SHA + " -->\n"
        )
        return pr

    def test_matching_changes_pass(self):
        pr = self._pr_with_body("- QPPA-1 did a thing (#1)")
        release = {"body": "- QPPA-1 did a thing (#1)"}
        assert crp.check_included_changes_match(pr, release) == []

    def test_mismatched_changes_fail(self):
        pr = self._pr_with_body("- QPPA-1 did a thing (#1)")
        release = {"body": "- QPPA-2 did a different thing (#2)"}
        errors = crp.check_included_changes_match(pr, release)
        assert any("does not match" in e for e in errors)

    def test_missing_section_fails(self):
        pr = make_pr()
        pr["body"] = "No included changes section here."
        release = {"body": "- QPPA-1 did a thing (#1)"}
        errors = crp.check_included_changes_match(pr, release)
        assert any("missing an 'Included changes' section" in e for e in errors)


class TestCheckSourceCommitFresh:
    def test_matching_base_sha_passes(self):
        pr = make_pr(base_sha=DEVELOP_SHA)
        with patch.object(crp, "get_branch_sha", return_value=DEVELOP_SHA):
            errors = crp.check_source_commit_fresh(pr, "token")
        assert errors == []

    def test_advanced_develop_fails(self):
        pr = make_pr(base_sha=DEVELOP_SHA)
        with patch.object(crp, "get_branch_sha", return_value="b" * 40):
            errors = crp.check_source_commit_fresh(pr, "token")
        assert any("has advanced" in e for e in errors)
