from unittest.mock import patch

import pytest

import check_release_pr as check
from release_validation import ReleaseError


REPO = {"full_name": "CMSgov/qpp-shared-logger-node"}
SOURCE = "a" * 40
HEAD = "b" * 40
MASTER = "c" * 40
DEVELOP = "d" * 40


@pytest.fixture
def trigger(monkeypatch):
    monkeypatch.setenv("CODEBUILD_WEBHOOK_TRIGGER", "pr/1")
    monkeypatch.setenv("GH_PAT", "token")
    monkeypatch.setenv("CODEBUILD_RESOLVED_SOURCE_VERSION", HEAD)
    monkeypatch.setattr(check.time, "sleep", lambda seconds: None)


def make_pr(head="release/v2.2.14", base="master", head_repo=REPO, labels=("release-pr",)):
    return {
        "number": 1,
        "head": {"ref": head, "sha": HEAD, "repo": head_repo},
        "base": {"ref": base, "sha": MASTER, "repo": REPO},
        "labels": [{"name": label} for label in labels],
        "body": f"### Included changes\nNotes\n\n<!-- draft-id: 7 -->\n<!-- source-sha: {SOURCE} -->\n",
    }


@pytest.mark.parametrize("pr", [make_pr(base="develop"), make_pr(head_repo={"full_name": "fork/logger"}), make_pr(labels=())])
def test_wrong_target_fork_or_missing_release_label_is_rejected(trigger, monkeypatch, pr):
    monkeypatch.setattr(check, "get_pr", lambda number, token: pr)
    with pytest.raises(SystemExit) as exc:
        check.main()
    assert exc.value.code == 1


def test_ordinary_pr_skips_release_validation(trigger, monkeypatch):
    monkeypatch.setattr(check, "get_pr", lambda number, token: make_pr(head="feature", base="develop"))
    with pytest.raises(SystemExit) as exc:
        check.main()
    assert exc.value.code == 0


def test_label_can_arrive_after_pr_creation():
    with patch.object(check, "get_pr", side_effect=[make_pr(labels=()), make_pr()]), patch.object(check.time, "sleep"):
        assert check.get_labels_with_retry("1", "token") == {"release-pr"}


def test_release_check_accepts_pinned_candidate_after_develop_advances(trigger, monkeypatch, capsys):
    pr = make_pr()
    draft = {"id": 7, "draft": True, "target_commitish": "develop", "body": f"Notes\n\n<!-- source-sha: {SOURCE} -->"}
    monkeypatch.setattr(check, "get_pr", lambda number, token: pr)
    monkeypatch.setattr(check.ReleaseRepository, "branch", lambda self, branch: {"master": MASTER, "develop": DEVELOP}[branch])
    monkeypatch.setattr(check.ReleaseRepository, "ready", lambda self, master, develop: ("2.2.13", MASTER, False))
    monkeypatch.setattr(check.ReleaseRepository, "contains", lambda self, ancestor, head: (ancestor, head) in {(SOURCE, DEVELOP), (MASTER, SOURCE)})
    monkeypatch.setattr(check.ReleaseRepository, "open_releases", lambda self: [pr])
    monkeypatch.setattr(check.ReleaseRepository, "release", lambda self, version: draft)
    monkeypatch.setattr(check.ReleaseRepository, "commit", lambda self, sha: {"parents": [{"sha": SOURCE}]})
    monkeypatch.setattr(check, "check_only_version_files_changed", lambda source, head, token, version: [])
    check.main()
    assert "Release PR check passed" in capsys.readouterr().out


def test_backfill_check_requires_published_master(trigger, monkeypatch, capsys):
    monkeypatch.setattr(check, "get_pr", lambda number, token: make_pr(head="master", base="develop"))
    monkeypatch.setattr(check.ReleaseRepository, "branch", lambda self, branch: HEAD)
    monkeypatch.setattr(check.ReleaseRepository, "published_baseline", lambda self: ("2.2.14", HEAD, False))
    check.main()
    assert "Backfill PR check passed" in capsys.readouterr().out

    monkeypatch.setattr(check.ReleaseRepository, "published_baseline", lambda self: ("2.2.13", MASTER, False))
    with pytest.raises(SystemExit) as exc:
        check.main()
    assert exc.value.code == 1


def test_stale_checkout_cannot_pass_required_check():
    with pytest.raises(ReleaseError, match="current PR head"):
        check.verify_checkout(check.ReleaseRepository("token"), make_pr(), DEVELOP)


@pytest.mark.parametrize("extra_change", [False, True])
def test_only_root_version_fields_may_change(monkeypatch, extra_change):
    files = [{"filename": name, "status": "modified"} for name in ("package.json", "package-lock.json")]

    def manifest(filename, sha, token):
        version = {SOURCE: "2.2.13", HEAD: "2.2.14"}[sha]
        if filename == "package.json":
            return {"name": "logger", "version": version}
        dependency = "9.9.9" if extra_change and sha == HEAD else "1.0.0"
        return {"version": version, "packages": {"": {"version": version}, "node_modules/dep": {"version": dependency}}}

    monkeypatch.setattr(check, "get_changed_files", lambda base, head, token: files)
    monkeypatch.setattr(check, "get_manifest", manifest)
    errors = check.check_only_version_files_changed(SOURCE, HEAD, "token", "2.2.14")
    assert any("package-lock.json" in error for error in errors) if extra_change else not errors


def test_unexpected_file_fails(monkeypatch):
    monkeypatch.setattr(check, "get_changed_files", lambda base, head, token: [{"filename": "src/index.ts", "status": "modified"}])
    errors = check.check_only_version_files_changed(SOURCE, HEAD, "token", "2.2.14")
    assert any("src/index.ts" in error for error in errors)
