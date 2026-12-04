import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
GH_PAT_ARN = "arn:aws:secretsmanager:us-east-1:863249929524:secret:qpp/qppa/github/token/automation-bhLO2e:GITHUB_TOKEN"
NPM_TOKEN_PARAMETER = "/global/npm_token"  # Shared SSM parameter for both publish jobs.


def load_buildspec(name: str) -> dict:
    return yaml.safe_load((ROOT / "buildspec" / name).read_text())


def all_commands(spec: dict) -> str:
    return "\n".join(command for phase in spec["phases"].values() for command in phase.get("commands", []))


def test_no_data_types_references():
    forbidden = ("qpp-" + "data-types", "qpp-" + "submissions-api", "--access " + "restricted")
    for path in (ROOT / "buildspec").glob("*.y*ml"):
        text = path.read_text()
        assert not [value for value in forbidden if value in text], path.name


def test_draft_release_buildspec():
    spec = load_buildspec("buildspec-draft-release.yml")
    assert spec["env"]["secrets-manager"]["GH_PAT"] == GH_PAT_ARN
    assert spec["phases"]["install"]["runtime-versions"]["python"] == 3.12
    assert "uv run python -m draft_release" in all_commands(spec)


def test_prepare_release_buildspec():
    cmds = all_commands(load_buildspec("buildspec-prepare-release.yml"))
    assert "github.com/CMSgov/qpp-shared-logger-node.git" in cmds
    assert "repos/CMSgov/qpp-shared-logger-node" in cmds
    assert not re.search(r"(?:^|&&)\s*source\s", cmds, re.MULTILINE)
    assert "python3 scripts/prepare_release.py select" in cmds


def test_publish_buildspec():
    spec = load_buildspec("buildspec-publish.yml")
    cmds = all_commands(spec)
    assert spec["env"]["parameter-store"]["NPM_TOKEN"] == NPM_TOKEN_PARAMETER
    assert spec["phases"]["install"]["runtime-versions"]["nodejs"] == 22
    assert "npm ci" not in " ".join(spec["phases"]["install"].get("commands", []))
    assert cmds.index('git checkout "$MERGE_SHA"') < cmds.index("npm ci")
    assert "npm stage publish --access public --tag latest" in cmds
    assert "npm install --global npm@11.17.0" in cmds
    assert "dispatches" not in cmds
    assert ">> ~/.npmrc" in cmds
    assert "/tmp/build_succeeded" in cmds
    assert "git fetch origin master" in cmds
    assert "open-backfill-pr" in cmds and "git push" not in cmds


@pytest.mark.parametrize("phase", ["build", "post_build"])
def test_publish_passes_verified_values_to_python(phase, tmp_path):
    verified = {
        "VERSION": "2.2.14", "MERGE_SHA": "b" * 40, "RELEASE_ID": "9",
        "BASE_SHA": "a" * 40, "RELEASE_TAG": "v2.2.14", "RELEASE_ALREADY_PUBLISHED": "0",
    }
    (tmp_path / "publish_release.env").write_text(
        "".join(f"{key}={value}\n" for key, value in verified.items())
    )
    (tmp_path / "build_succeeded").touch()
    (tmp_path / "backfill_pr_url").write_text("https://example.com/backfill")
    spec = load_buildspec("buildspec-publish.yml")
    [command] = spec["phases"][phase]["commands"]
    # Stub external operations while requiring a real child process to see the verified values.
    stubs = """
git() { :; }
npm() {
    return 43 # An existing verified npm version must not be staged again.
}
jq() { if [ "$2" = .version ]; then echo 2.2.14; else echo @cmsgov/qpp-shared-logger-node; fi; }
python3() {
    sh -c 'test "$VERSION" = 2.2.14 && test "$MERGE_SHA" = "$EXPECTED_SHA" &&
        test "$RELEASE_ID" = 9 && test "$RELEASE_TAG" = v2.2.14 &&
        test "$RELEASE_ALREADY_PUBLISHED" = 0' || return 42
    if [ "$2" = check-npm-state ]; then
        echo resume
    fi
}
"""
    result = subprocess.run(
        ["sh", "-c", stubs + command.replace("/tmp/", "./")], cwd=tmp_path,
        env={"PATH": os.environ["PATH"], "EXPECTED_SHA": verified["MERGE_SHA"]},
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("state,stage_status,expected_ok,should_finalize", [
    ("publish", 0, True, False),
    ("publish", 1, False, False),
    ("resume", 0, True, True),
    ("", 0, False, False),
    ("unknown", 0, False, False),
])
def test_publish_shell_gates_finalization_on_public_registry_state(
    tmp_path, state, stage_status, expected_ok, should_finalize,
):
    (tmp_path / "publish_release.env").write_text(
        "VERSION=2.2.14\nMERGE_SHA=" + "b" * 40 + "\nRELEASE_ALREADY_PUBLISHED=0\n"
    )
    phases = load_buildspec("buildspec-publish.yml")["phases"]
    stubs = """
git() { :; }
npm() {
    case "$1 $2" in
        'stage publish') touch stage_attempted; return "$STAGE_STATUS" ;;
        'ci ') : ;;
        *) return 43 ;;
    esac
}
jq() { if [ "$2" = .version ]; then echo 2.2.14; else echo @cmsgov/qpp-shared-logger-node; fi; }
python3() {
    case "$2" in
        check-npm-state) printf '%s' "$REGISTRY_STATE" ;;
        finalize-release) touch finalized ;;
        open-backfill-pr) echo 'https://example.com/backfill' > backfill_pr_url ;;
    esac
}
"""
    for phase in ("build", "post_build"):
        [command] = phases[phase]["commands"]
        result = subprocess.run(
            ["sh", "-c", stubs + command.replace("/tmp/", "./")], cwd=tmp_path,
            env={"PATH": os.environ["PATH"], "REGISTRY_STATE": state, "STAGE_STATUS": str(stage_status)},
            capture_output=True, text=True,
        )
        assert (result.returncode == 0) is expected_ok, result.stdout + result.stderr
    assert (tmp_path / "stage_attempted").exists() is (state == "publish")
    assert (tmp_path / "finalized").exists() is should_finalize
    assert (tmp_path / "backfill_pr_url").exists() is should_finalize


@pytest.mark.parametrize("shell", ["sh", pytest.param("dash", marks=pytest.mark.skipif(
    not shutil.which("dash"), reason="dash is not installed",
))])
@pytest.mark.parametrize("version,ok", [
    ("2.2.14-beta.0", True), ("3.0.0-rc.1", True),
    ("2.2.14", False), ("", False), ("v2.2.14-beta.0", False), ("2.2-beta.0", False),
    ("2.2.14-beta.0\n2.2.14", False),
])
def test_beta_version_validation(version, ok, shell):
    spec = load_buildspec("buildspec-publish-beta.yml")
    [command] = [
        command for command in spec["phases"]["pre_build"]["commands"]
        if "BETA_VERSION" in command and "grep -Eq" in command
    ]
    result = subprocess.run([shell, "-c", command], env={"BETA_VERSION": version, "PATH": os.environ["PATH"]})
    assert (result.returncode == 0) is ok


def test_publish_beta_buildspec():
    spec = load_buildspec("buildspec-publish-beta.yml")
    cmds = all_commands(spec)
    assert spec["env"] == {"parameter-store": {"NPM_TOKEN": NPM_TOKEN_PARAMETER}}
    assert "npm stage publish --tag beta --access public" in cmds
    assert "npm install --global npm@11.17.0" in cmds
    assert "available for testing" not in cmds
    assert 'npm version "$BETA_VERSION" --no-git-tag-version' in cmds
    assert "git push" not in cmds and "git commit" not in cmds
    assert ">> ~/.npmrc" in cmds and "> .npmrc" not in cmds
    assert cmds.index("git checkout") < cmds.index("npm view") < cmds.index("npm ci")


def test_pr_build_runs_release_checks_with_gh_pat():
    spec = load_buildspec("buildspec-type-coverage.yml")
    pre = " ".join(spec["phases"]["pre_build"]["commands"])
    assert "GH_PAT=$REPO_PAT python3 scripts/check_pr_labels.py" in pre
    assert "GH_PAT=$REPO_PAT python3 scripts/check_release_pr.py" in pre
    runtimes = spec["phases"]["install"]["runtime-versions"]
    assert runtimes["nodejs"] == 24 and runtimes["python"] == 3.12


def test_pr_build_runs_release_tooling_tests():
    spec = load_buildspec("buildspec-type-coverage.yml")
    build = " ".join(spec["phases"]["build"]["commands"])
    assert "uv run --with pytest --with pyyaml pytest scripts/tests" in build
    assert "(cd buildspec/draft_release && uv sync --frozen --extra dev && uv run pytest)" in build


def test_dependabot_targets_develop_with_release_labels():
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())
    [npm] = config["updates"]
    assert npm["target-branch"] == "develop"
    assert set(npm["labels"]) == {"notes:dependencies", "version:patch"}
