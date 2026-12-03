from io import BytesIO
from urllib.error import HTTPError

import pytest

import release_validation as release


def test_candidate_has_exactly_one_version_commit():
    source = "a" * 40
    head = "b" * 40
    version_changes = lambda base, tip, version: []
    assert release.candidate_errors(source, head, "2.2.14", {"parents": [{"sha": source}]}, version_changes) == []
    assert release.candidate_errors(source, head, "2.2.14", {"parents": [{"sha": "c" * 40}]}, version_changes)


def test_merge_contains_exact_candidate_tree_and_keeps_history():
    candidate = {"tree": {"sha": "candidate-tree"}}
    merge = {"parents": [{"sha": "base"}, {"sha": "head"}], "tree": {"sha": "candidate-tree"}}
    assert release.merge_errors("base", "head", candidate, merge) == []
    assert release.merge_errors("base", "head", candidate, {**merge, "parents": merge["parents"][:1]})
    assert release.merge_errors("base", "head", candidate, {**merge, "tree": {"sha": "different"}})


def test_npm_and_tag_must_agree_except_for_approved_legacy_pair():
    assert release.baseline_sha("2.2.14", "b" * 40, "b" * 40) == "b" * 40
    with pytest.raises(release.ReleaseError, match="does not match"):
        release.baseline_sha("2.2.14", "a" * 40, "b" * 40)
    assert release.baseline_sha(
        "2.2.13", "4baac12a9e1c762c7749666fc21d4279b942db40", "cde240b452a60aeaf27425cf729e4357b7eeecac"
    ) == "4baac12a9e1c762c7749666fc21d4279b942db40"


def test_draft_metadata_round_trip_keeps_notes_separate():
    source = "a" * 40
    assert release.draft_snapshot({"body": f"Notes\n\n<!-- source-sha: {source} -->\n"}) == (source, "Notes")
    with pytest.raises(release.ReleaseError, match="snapshot"):
        release.draft_snapshot({"body": "Notes"})


def test_prepare_is_blocked_until_master_is_published_and_backfilled(monkeypatch):
    repo = release.ReleaseRepository("token")
    published = "a" * 40
    monkeypatch.setattr(repo, "published_baseline", lambda: ("2.2.14", published, False))
    monkeypatch.setattr(repo, "contains", lambda ancestor, head: ancestor == head)
    with pytest.raises(release.ReleasePending, match="prior publication"):
        repo.ready("b" * 40, "c" * 40)
    with pytest.raises(release.ReleasePending, match="backfill"):
        repo.ready(published, "c" * 40)
    assert repo.ready(published, published) == ("2.2.14", published, False)


def test_forged_pr_source_or_draft_id_is_rejected():
    source = "a" * 40
    draft = {"id": 9, "target_commitish": "develop", "body": f"Notes\n\n<!-- source-sha: {source} -->"}
    body = f"### Included changes\nNotes\n\n<!-- draft-id: 9 -->\n<!-- source-sha: {source} -->"
    assert release.checked_draft_source({"body": body}, draft, "develop") == source
    for edited in (body.replace(source, "b" * 40), body.replace("draft-id: 9", "draft-id: 8")):
        with pytest.raises(release.ReleaseError, match="do not match"):
            release.checked_draft_source({"body": edited}, draft, "develop")


def test_draft_lock_excludes_another_job_and_cleans_up_on_error(monkeypatch):
    repo = release.ReleaseRepository("token")
    refs = {}

    def request(path, method, body=None):
        if method == "POST":
            if body["ref"] in refs:
                raise HTTPError(path, 422, "already exists", None, None)
            refs[body["ref"]] = body["sha"]
        elif method == "DELETE":
            del refs[path.removeprefix("git/")]

    monkeypatch.setattr(repo, "request", request, raising=False)
    with pytest.raises(RuntimeError, match="test job failed"):
        with repo.draft_lock("a" * 40):
            with pytest.raises(release.ReleaseError, match="lock"):
                with repo.draft_lock("b" * 40):
                    pytest.fail("overlapping release job acquired the draft lock")
            raise RuntimeError("test job failed")
    assert not refs


@pytest.mark.parametrize("status,body,absent", [
    (404, b'"version not found: 2.2.14"', True),
    (404, b'{"error":"Not found"}', False),
    (503, b'"version not found: 2.2.14"', False),
])
def test_npm_version_absence_requires_exact_public_registry_response(monkeypatch, status, body, absent):
    repo = release.ReleaseRepository("token")

    def npm(version):
        raise HTTPError("https://registry.npmjs.org/", status, "failed", None, BytesIO(body))

    monkeypatch.setattr(repo, "npm", npm)
    if absent:
        assert repo.npm_version("2.2.14") is None
    else:
        with pytest.raises(HTTPError):
            repo.npm_version("2.2.14")


def test_npm_empty_success_is_not_absence(monkeypatch):
    repo = release.ReleaseRepository("token")
    monkeypatch.setattr(repo, "npm", lambda version: {})
    with pytest.raises(release.ReleaseError, match="returned invalid metadata"):
        repo.npm_version("2.2.14")


def test_baseline_rejects_a_newer_published_github_release_than_npm_latest(monkeypatch):
    repo = release.ReleaseRepository("token")
    sha = "a" * 40
    monkeypatch.setattr(repo, "npm", lambda: {"version": "2.2.14", "gitHead": sha})
    monkeypatch.setattr(repo, "tag", lambda version: sha)
    current = {"tag_name": "v2.2.14", "draft": False, "prerelease": False}
    beta = {"tag_name": "v3.0.0-beta.0", "draft": False, "prerelease": True}
    monkeypatch.setattr(repo, "releases", lambda: [current, beta])
    assert repo.published_baseline() == ("2.2.14", sha, False)

    monkeypatch.setattr(repo, "releases", lambda: [current, {**current, "tag_name": "v2.2.15"}])
    with pytest.raises(release.ReleaseError, match="GitHub has a newer published stable release"):
        repo.published_baseline()
