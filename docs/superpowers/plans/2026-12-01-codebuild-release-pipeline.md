# CodeBuild Release Pipeline Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Port the qpp-data-types CodeBuild release pipeline (draft → prepare → PR checks → publish, plus beta) to `@cmsgov/qpp-shared-logger-node`.

**Architecture:** Vendor the data-types Python tooling (`buildspec/draft_release/` uv project and stdlib-only `scripts/*.py`) into this repo, replacing hardcoded repo/branch constants with a small env-overridable config module whose defaults are the logger's values. Add four buildspecs (draft-release, prepare-release, publish, publish-beta) adapted for a public package and a `develop` → `master` model, and extend the existing PR-build buildspec with label/release-PR checks and tooling tests.

**Tech Stack:** AWS CodeBuild buildspec 0.2, bash, Python 3.12 (stdlib scripts; `uv` + PyYAML for the draft tool), pytest, Node.js 22 / npm.

**Spec:** `docs/superpowers/specs/2026-11-30-codebuild-release-pipeline-design.md`

## Global Constraints

- Branch: work on `QPPA-12360-codebuild-release` (stacked on `origin/cicd-buildspec`); one PR.
- Copy source: `CMSgov/qpp-data-types` at `origin/develop`, local clone `/Users/nicholas.gates/Code/data-types`. Run `git -C /Users/nicholas.gates/Code/data-types fetch origin` before copying; copy with `git -C /Users/nicholas.gates/Code/data-types archive origin/develop <paths> | tar -x -C /Users/nicholas.gates/Code/logger` (never copy `__pycache__`).
- Repo: `CMSgov/qpp-shared-logger-node`; base branch `develop`; main branch `master`; release PR label `release-pr`.
- Config env vars / defaults: `GITHUB_OWNER`=`CMSgov`, `GITHUB_REPO`=`qpp-shared-logger-node`, `RELEASE_BASE_BRANCH`=`develop`, `RELEASE_MAIN_BRANCH`=`master`, `RELEASE_PR_LABEL`=`release-pr`.
- `GH_PAT` secret: `arn:aws:secretsmanager:us-east-1:863249929524:secret:qpp/qppa/github/token/automation-bhLO2e:GITHUB_TOKEN`.
- `NPM_TOKEN`: SSM parameter `/qpp-shared-logger-node/npm-token`, appended to `~/.npmrc` only (never the tracked `.npmrc`).
- Release buildspecs use `nodejs: 22` and `python: 3.12`; PR build keeps `nodejs: 24`.
- Every `npm publish` uses `--access public`.
- No job pushes to `develop` or `master`. Beta never commits or pushes.
- No `repository_dispatch`; Slack only when `SLACK_WEBHOOK_URL` is set, channel `p-qppsf-api`, username `releaseNotify`.
- `scripts/*.py` stay Python-stdlib-only; PyYAML is test-only for `scripts/tests`.
- Scripts keep their existing module-level constant names (`OWNER`, `REPO`, `BASE_BRANCH`, `MAIN_BRANCH`, `RELEASE_PR_LABEL`), now assigned from `release_config.load()`, so copied function bodies and `patch.object` tests stay unchanged.
- No `qpp-data-types`, `qpp-submissions-api`, or `--access restricted` may remain anywhere in `buildspec/` or `scripts/`. No `"main"` branch literal may remain in `scripts/` or the top-level `buildspec/*.yml|yaml` files (the copied draft tool's generic `target_commitish="main"` default and its unit-test fixtures stay as-is).

## Review Focus

- Promotion PR (`release/vX.Y.Z` → `master`) hitting the PR build must be skipped by `check_release_pr.py`, not failed as a bad preparation PR → `test_skips_promotion_pr_into_master` (Task 3).
- Public tarball must not ship release tooling (`buildspec/`, `scripts/`, `docs/`) → `test_npm_pack_excludes_release_tooling` (Task 1).
- `BETA_VERSION` without a pre-release suffix (e.g. `2.2.14`) must be rejected before anything publishes → `test_beta_version_validation` (Task 6).
- PR build passes the secret under the name the scripts read (`GH_PAT`, from `REPO_PAT`) → `test_pr_build_runs_release_checks_with_gh_pat` (Task 7).
- Dependabot PRs must target `develop` and carry labels that pass the label check → `test_dependabot_targets_develop_with_release_labels` (Task 7).

---

### Task 1: Release config module and repo hygiene

**Files:**
- Create: `scripts/release_config.py`
- Create: `scripts/tests/conftest.py` (copy from data-types `scripts/tests/conftest.py` verbatim — adds `scripts/` to `sys.path`)
- Create: `scripts/tests/test_release_config.py`
- Create: `scripts/tests/test_packaging.py`
- Modify: `.gitignore`, `.npmignore`

**Interfaces:**
- Produces: `release_config.ReleaseConfig` — frozen dataclass with fields `owner: str`, `repo: str`, `base_branch: str`, `main_branch: str`, `release_pr_label: str`, and property `full_name -> str` (`f"{owner}/{repo}"`).
- Produces: `release_config.load(environ: Mapping[str, str] | None = None) -> ReleaseConfig` (`None` → `os.environ`; empty-string env values count as unset).

- [x] **Step 1: Write failing tests** in `scripts/tests/test_release_config.py`:

```python
import release_config

def test_defaults_are_logger_values():
    cfg = release_config.load({})
    assert (cfg.owner, cfg.repo, cfg.base_branch, cfg.main_branch, cfg.release_pr_label) == (
        "CMSgov", "qpp-shared-logger-node", "develop", "master", "release-pr")
    assert cfg.full_name == "CMSgov/qpp-shared-logger-node"

def test_env_overrides():
    cfg = release_config.load({"GITHUB_OWNER": "me", "GITHUB_REPO": "fork",
        "RELEASE_BASE_BRANCH": "dev", "RELEASE_MAIN_BRANCH": "trunk", "RELEASE_PR_LABEL": "rel"})
    assert (cfg.owner, cfg.repo, cfg.base_branch, cfg.main_branch, cfg.release_pr_label) == (
        "me", "fork", "dev", "trunk", "rel")

def test_empty_env_value_uses_default():
    assert release_config.load({"GITHUB_REPO": ""}).repo == "qpp-shared-logger-node"

def test_reads_os_environ_by_default(monkeypatch):
    monkeypatch.setenv("GITHUB_REPO", "from-env")
    assert release_config.load().repo == "from-env"
```

And `scripts/tests/test_packaging.py`:

```python
def test_npm_pack_excludes_release_tooling():
    # run `npm pack --dry-run --json --ignore-scripts` at repo root (subprocess, cwd=repo root)
    # parse JSON; paths = [f["path"] for f in result[0]["files"]]
    # assert "package.json" in paths
    # assert no path starts with "buildspec/", "scripts/", or "docs/"
```

- [x] **Step 2: Run to verify failure**

Run: `uv run --with pytest --with pyyaml pytest scripts/tests -v`
Expected: `test_release_config.py` fails with `ModuleNotFoundError: release_config`; `test_npm_pack_excludes_release_tooling` fails listing `docs/...` / `buildspec/...` paths.

- [x] **Step 3: Implement `scripts/release_config.py`** — stdlib only (`dataclasses`, `os`), module docstring naming the env vars and defaults from Global Constraints.

- [x] **Step 4: Update ignores** — append `buildspec`, `scripts`, `docs` to `.npmignore`; append `__pycache__/`, `.venv/`, `.pytest_cache/`, `*.egg-info/` to `.gitignore`.

- [x] **Step 5: Run tests**

Run: `uv run --with pytest --with pyyaml pytest scripts/tests -v`
Expected: all PASS.

- [x] **Step 6: Commit**

```bash
git add scripts/release_config.py scripts/tests .gitignore .npmignore
git commit -m "feat: QPPA-12360 add release config module and keep tooling out of npm package"
```

---

### Task 2: Draft release tool and buildspec

**Files:**
- Create (copy from data-types): `buildspec/draft_release/` — `README.md`, `config.yml`, `pyproject.toml`, `uv.lock`, `draft_release/*.py`, `draft_release/tests/*.py`
- Modify: `buildspec/draft_release/draft_release/release_drafter.py` (constructor default `repo`)
- Modify: `buildspec/draft_release/draft_release/__main__.py` (`main()`)
- Modify: `buildspec/draft_release/pyproject.toml` (`description` only), `buildspec/draft_release/README.md`
- Create: `buildspec/draft_release/draft_release/tests/test_main.py`
- Create (copy from data-types): `buildspec/buildspec-draft-release.yml`
- Create: `scripts/tests/test_buildspecs.py`

**Interfaces:**
- Consumes: env var names/defaults from Global Constraints (the draft tool does not import `scripts/release_config.py`).
- Produces: `scripts/tests/test_buildspecs.py` helpers used by Tasks 4–7: `load_buildspec(name: str) -> dict` (reads `buildspec/<name>` with `yaml.safe_load`) and `all_commands(spec: dict) -> str` (joins every phase's `commands` into one string).

- [x] **Step 1: Copy** `buildspec/draft_release` and `buildspec/buildspec-draft-release.yml` from data-types `origin/develop` (see Global Constraints).

- [x] **Step 2: Write failing tests.**

`draft_release/tests/test_main.py`:

```python
def test_main_passes_env_repo_settings_to_drafter(monkeypatch):
    # monkeypatch env: GITHUB_TOKEN="t", GITHUB_OWNER="o", GITHUB_REPO="r", RELEASE_BASE_BRANCH="b"
    # patch draft_release.__main__.ReleaseDrafter; mock instance .run returns "url"
    # assert main() == 0
    # assert ReleaseDrafter called with token="t", owner="o", repo="r", branch="b"

def test_main_defaults_to_logger_repo(monkeypatch):
    # only GITHUB_TOKEN set (delenv the other three)
    # assert ReleaseDrafter called with owner="CMSgov", repo="qpp-shared-logger-node", branch="develop"
```

In `test_release_drafter.py` add:

```python
def test_default_repo_is_logger(self):
    drafter = ReleaseDrafter(token="t")
    assert (drafter.owner, drafter.repo, drafter.branch) == ("CMSgov", "qpp-shared-logger-node", "develop")
```

`scripts/tests/test_buildspecs.py` (with the helpers above):

```python
def test_no_data_types_references():
    # for every *.yml/*.yaml in buildspec/ (top level): text has no "qpp-data-types",
    # "qpp-submissions-api", "--access restricted"

def test_draft_release_buildspec():
    spec = load_buildspec("buildspec-draft-release.yml")
    assert spec["env"]["secrets-manager"]["GH_PAT"] == GH_PAT_ARN  # constant from Global Constraints
    assert spec["phases"]["install"]["runtime-versions"]["python"] == 3.12
    assert "uv run python -m draft_release" in all_commands(spec)
```

- [x] **Step 3: Run to verify failure**

Run: `cd buildspec/draft_release && uv sync --frozen --extra dev && uv run pytest -v`
Expected: `test_main.py` and `test_default_repo_is_logger` FAIL (repo is `qpp-data-types`, env ignored). `uv run --with pytest --with pyyaml pytest scripts/tests -v` → buildspec tests PASS already (the draft buildspec has no repo-specific values); they guard against regressions.

- [x] **Step 4: Implement**
  - `release_drafter.py`: default `repo="qpp-shared-logger-node"`.
  - `__main__.py` `main()`: build `ReleaseDrafter(token=token, owner=os.environ.get("GITHUB_OWNER") or "CMSgov", repo=os.environ.get("GITHUB_REPO") or "qpp-shared-logger-node", branch=os.environ.get("RELEASE_BASE_BRANCH") or "develop")`.
  - `pyproject.toml`: `description = "Release drafting script for qpp-shared-logger-node"` (do not change `name`/`version`, so `uv.lock` stays valid).
  - `README.md`: replace `qpp-data-types` with `qpp-shared-logger-node`; document the three env vars.
  - `buildspec-draft-release.yml`: should need no edits; confirm it contains no repo-specific values.

- [x] **Step 5: Run tests**

Run: `cd buildspec/draft_release && uv lock --check && uv run pytest -v` then `uv run --with pytest --with pyyaml pytest scripts/tests -v`
Expected: all PASS; `uv lock --check` exits 0.

- [x] **Step 6: Commit**

```bash
git add buildspec/draft_release buildspec/buildspec-draft-release.yml scripts/tests/test_buildspecs.py
git commit -m "feat: QPPA-12360 add CodeBuild draft release job"
```

---

### Task 3: PR label and release-PR checks

**Files:**
- Create (copy from data-types, then modify): `scripts/check_pr_labels.py`, `scripts/check_release_pr.py`, `scripts/tests/test_check_release_pr.py`
- Create: `scripts/tests/test_check_pr_labels.py`

**Interfaces:**
- Consumes: `release_config.load()` (Task 1).
- Produces: CLI `python3 scripts/check_pr_labels.py` and `python3 scripts/check_release_pr.py` — read `GH_PAT`, `CODEBUILD_WEBHOOK_TRIGGER`; exit 0 pass/skip, 1 fail. Used by Task 7.

- [x] **Step 1: Copy** the three files from data-types `origin/develop`.

- [x] **Step 2: Write/adjust failing tests.**
  - In `test_check_release_pr.py`: rename `test_skips_promotion_pr_into_main` → `test_skips_promotion_pr_into_master` using `make_pr(base_ref="master")`; replace every other `"main"` with `"master"`.
  - New `test_check_pr_labels.py`:

```python
import check_pr_labels as cpl

def test_constants_come_from_release_config():
    assert (cpl.OWNER, cpl.REPO) == ("CMSgov", "qpp-shared-logger-node")
    assert cpl.BYPASS_LABELS == {"release-pr"}

def test_notes_labels_match_draft_config():
    assert cpl.NOTES_LABELS == {"notes:feature", "notes:enhancement", "notes:bug-fix",
                                "notes:chore", "notes:dependencies"}

def test_passes_with_notes_and_version_labels(monkeypatch): ...  # get_pr_labels -> ["notes:chore","version:patch"]; main() returns without SystemExit(1)
def test_fails_without_version_label(monkeypatch): ...           # ["notes:chore"]; SystemExit code 1 (patch time.sleep)
def test_release_pr_label_bypasses(monkeypatch): ...             # ["release-pr"]; SystemExit code 0
def test_non_pr_trigger_skips(monkeypatch): ...                  # CODEBUILD_WEBHOOK_TRIGGER unset; SystemExit code 0
```

  - Add to `test_check_release_pr.py`: `assert (crp.OWNER, crp.REPO, crp.BASE_BRANCH) == ("CMSgov", "qpp-shared-logger-node", "develop")`.

- [x] **Step 3: Run to verify failure**

Run: `uv run --with pytest --with pyyaml pytest scripts/tests/test_check_pr_labels.py scripts/tests/test_check_release_pr.py -v`
Expected: constant tests FAIL (`qpp-data-types`), `test_notes_labels_match_draft_config` FAILS (`notes:benchmark-update`).

- [x] **Step 4: Implement** — in both scripts: `import release_config`, `_CONFIG = release_config.load()`, then `OWNER = _CONFIG.owner`, `REPO = _CONFIG.repo`, `BASE_BRANCH = _CONFIG.base_branch` (check_release_pr), `RELEASE_PR_LABEL = _CONFIG.release_pr_label`; `BYPASS_LABELS = {_CONFIG.release_pr_label}`; remove `notes:benchmark-update`; update docstrings mentioning `main` → `master`. Scripts are invoked as `python3 scripts/<x>.py`, so `scripts/` is on `sys.path` and the import resolves.

- [x] **Step 5: Run tests**

Run: `uv run --with pytest --with pyyaml pytest scripts/tests -v`
Expected: all PASS.

- [x] **Step 6: Commit**

```bash
git add scripts/check_pr_labels.py scripts/check_release_pr.py scripts/tests
git commit -m "feat: QPPA-12360 add PR label and release PR checks"
```

---

### Task 4: Prepare-release job

**Files:**
- Create (copy, then modify): `scripts/prepare_release.py`, `buildspec/buildspec-prepare-release.yml`
- Create: `scripts/tests/test_prepare_release.py`
- Modify: `scripts/tests/test_buildspecs.py`

**Interfaces:**
- Consumes: `release_config.load()` (Task 1); `load_buildspec`, `all_commands` (Task 2).
- Produces: CLI `python3 scripts/prepare_release.py {select|open-pr}` (behaviour unchanged from data-types).

- [x] **Step 1: Copy** both files from data-types `origin/develop` (this version already uses `.` instead of `source`).

- [x] **Step 2: Write failing tests.** `test_prepare_release.py`:

```python
import prepare_release as pr

def test_constants_come_from_release_config():
    assert (pr.OWNER, pr.REPO, pr.BASE_BRANCH, pr.RELEASE_PR_LABEL) == (
        "CMSgov", "qpp-shared-logger-node", "develop", "release-pr")

def test_select_eligible_draft_picks_single_develop_draft():
    # releases: one draft targeting "develop" tag "v2.2.14"; one published "v2.2.13"; one draft targeting "master" "v9.9.9"
    # assert select_eligible_draft(releases)["tag_name"] == "v2.2.14"

def test_select_eligible_draft_rejects_ambiguous():
    # two develop drafts -> pytest.raises(SystemExit) code 1

def test_select_eligible_draft_rejects_none():
    # no drafts -> SystemExit code 1
```

Add to `test_buildspecs.py`:

```python
def test_prepare_release_buildspec():
    cmds = all_commands(load_buildspec("buildspec-prepare-release.yml"))
    assert "github.com/CMSgov/qpp-shared-logger-node.git" in cmds
    assert "repos/CMSgov/qpp-shared-logger-node" in cmds
    assert "source " not in cmds
    assert "python3 scripts/prepare_release.py select" in cmds
```

- [x] **Step 3: Run to verify failure**

Run: `uv run --with pytest --with pyyaml pytest scripts/tests -v`
Expected: constant test and `test_prepare_release_buildspec` FAIL on `qpp-data-types`.

- [x] **Step 4: Implement** — constants from `release_config` as in Task 3; buildspec: replace both `qpp-data-types` URLs with `qpp-shared-logger-node`; update header comment (`buildspec-publish.yml` reference stays).

- [x] **Step 5: Run tests** — same command; expected all PASS.

- [x] **Step 6: Commit**

```bash
git add scripts/prepare_release.py scripts/tests buildspec/buildspec-prepare-release.yml
git commit -m "feat: QPPA-12360 add CodeBuild prepare-release job"
```

---

### Task 5: Publish job

**Files:**
- Create (copy, then modify): `scripts/publish_release.py`, `scripts/tests/test_publish_release.py`, `buildspec/buildspec-publish.yml`
- Modify: `scripts/tests/test_buildspecs.py`

**Interfaces:**
- Consumes: `release_config.load()`; `load_buildspec`, `all_commands`.
- Produces: CLI `python3 scripts/publish_release.py {verify|check-npm-state|finalize-release|open-promotion-pr}` (unchanged behaviour; promotion PR base = `master`).

- [x] **Step 1: Copy** the three files from data-types `origin/develop`.

- [x] **Step 2: Write/adjust failing tests.**
  - `test_publish_release.py`: `make_pr` defaults `base_repo`/`head_repo` → `"CMSgov/qpp-shared-logger-node"`; fork cases → `"someone-else/qpp-shared-logger-node"`; every `"main"` → `"master"`. Add:

```python
def test_constants_come_from_release_config():
    assert (pub.OWNER, pub.REPO, pub.REPO_FULL_NAME, pub.BASE_BRANCH, pub.MAIN_BRANCH) == (
        "CMSgov", "qpp-shared-logger-node", "CMSgov/qpp-shared-logger-node", "develop", "master")

def test_open_promotion_pr_targets_master(monkeypatch, tmp_path):
    # env GH_PAT, VERSION="2.2.14", MERGE_SHA="b"*40; chdir tmp_path not needed (writes /tmp/promotion_pr_url)
    # patch find_open_promotion_pr -> None, apply_label_with_retry -> None,
    # _request -> (201, {"html_url": "u", "number": 5})
    # cmd_open_promotion_pr(); assert _request.call_args.kwargs["body"]["base"] == "master"
    #   and body["head"] == "release/v2.2.14"
```

  - `test_buildspecs.py`:

```python
def test_publish_buildspec():
    spec = load_buildspec("buildspec-publish.yml")
    cmds = all_commands(spec)
    assert spec["env"]["parameter-store"]["NPM_TOKEN"] == "/qpp-shared-logger-node/npm-token"
    assert spec["phases"]["install"]["runtime-versions"]["nodejs"] == 22
    assert "npm ci" not in " ".join(spec["phases"]["install"].get("commands", []))
    assert cmds.index('git checkout "$MERGE_SHA"') < cmds.index("npm ci")
    assert "npm publish --access public" in cmds
    assert "dispatches" not in cmds
    assert ">> ~/.npmrc" in cmds
    assert "/tmp/build_succeeded" in cmds
```

- [x] **Step 3: Run to verify failure**

Run: `uv run --with pytest --with pyyaml pytest scripts/tests -v`
Expected: constant, promotion-PR, fork-repo, and publish-buildspec tests FAIL.

- [x] **Step 4: Implement**
  - `publish_release.py`: constants from `release_config` (`REPO_FULL_NAME = _CONFIG.full_name`, `MAIN_BRANCH = _CONFIG.main_branch`); docstrings `main` → `master`.
  - `buildspec-publish.yml`: repo URLs → logger; remove `npm ci` (and the "Installing dependencies" echo) from `install`; in `build`, run `npm ci` immediately after `git checkout "$MERGE_SHA"`; `npm publish --access public`; delete the `repository_dispatch` curl block and its echo; Slack text: `` `qpp-shared-logger-node` v${VERSION} published to npm. Promotion PR to master opened: ${PROMOTION_PR_URL} ``; header comment `main` → `master`.

- [x] **Step 5: Run tests** — same command; expected all PASS.

- [x] **Step 6: Commit**

```bash
git add scripts/publish_release.py scripts/tests buildspec/buildspec-publish.yml
git commit -m "feat: QPPA-12360 add CodeBuild publish job"
```

---

### Task 6: Publish-beta job

**Files:**
- Create: `buildspec/buildspec-publish-beta.yml` (based on data-types, rewritten per spec)
- Modify: `scripts/tests/test_buildspecs.py`

**Interfaces:**
- Consumes: `load_buildspec`, `all_commands`.
- Produces: buildspec whose `pre_build.commands` contains exactly one command string that validates `BETA_VERSION` and references nothing but `BETA_VERSION` and shell builtins/`grep` (so a test can run it in isolation).

- [x] **Step 1: Write failing tests** in `test_buildspecs.py`:

```python
@pytest.mark.parametrize("version,ok", [
    ("2.2.14-beta.0", True), ("3.0.0-rc.1", True),
    ("2.2.14", False), ("", False), ("v2.2.14-beta.0", False), ("2.2-beta.0", False)])
def test_beta_version_validation(version, ok):
    spec = load_buildspec("buildspec-publish-beta.yml")
    [cmd] = [c for c in spec["phases"]["pre_build"]["commands"] if "BETA_VERSION" in c and "grep -Eq" in c]
    result = subprocess.run(["bash", "-c", cmd], env={"BETA_VERSION": version, "PATH": os.environ["PATH"]})
    assert (result.returncode == 0) is ok

def test_publish_beta_buildspec():
    spec = load_buildspec("buildspec-publish-beta.yml")
    cmds = all_commands(spec)
    assert spec["env"]["parameter-store"]["NPM_TOKEN"] == "/qpp-shared-logger-node/npm-token"
    assert "npm publish --tag beta --access public" in cmds
    assert 'npm version "$BETA_VERSION" --no-git-tag-version' in cmds
    assert "git push" not in cmds and "git commit" not in cmds
    assert ">> ~/.npmrc" in cmds and "> .npmrc" not in cmds
    assert cmds.index("git checkout") < cmds.index("npm ci")
```

- [x] **Step 2: Run to verify failure**

Run: `uv run --with pytest --with pyyaml pytest scripts/tests/test_buildspecs.py -v`
Expected: FAIL — file not found.

- [x] **Step 3: Write `buildspec/buildspec-publish-beta.yml`**
  - `env`: `NPM_TOKEN` (SSM path above) only — no `GH_PAT`; the repo is public and this job never pushes.
  - `install`: `runtime-versions: nodejs: 22`; no commands.
  - `pre_build`: append `//registry.npmjs.org/:_authToken=${NPM_TOKEN}` to `~/.npmrc`; validation command — fail with a message unless `printf '%s' "$BETA_VERSION" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+-[0-9A-Za-z.-]+$'`.
  - `build`: `git fetch origin develop`, `git checkout -B develop origin/develop`, `npm ci`; fail if `npm view "$(jq -r .name package.json)@${BETA_VERSION}" version` prints a version; `npm version "$BETA_VERSION" --no-git-tag-version`; `npm publish --tag beta --access public`.
  - `post_build`: Slack (if `SLACK_WEBHOOK_URL`): `` `qpp-shared-logger-node` has a new beta version available for testing: ${BETA_VERSION} ``.

- [x] **Step 4: Run tests** — same command; expected all PASS.

- [x] **Step 5: Commit**

```bash
git add buildspec/buildspec-publish-beta.yml scripts/tests/test_buildspecs.py
git commit -m "feat: QPPA-12360 add CodeBuild publish-beta job"
```

---

### Task 7: PR build integration and Dependabot

**Files:**
- Modify: `buildspec/qpp_shared_logger_pr_build.yaml`
- Modify: `.github/dependabot.yml`
- Modify: `scripts/tests/test_buildspecs.py`

**Interfaces:**
- Consumes: CLIs from Task 3; test suites from Tasks 1–6.

- [x] **Step 1: Write failing tests** in `test_buildspecs.py`:

```python
def test_pr_build_runs_release_checks_with_gh_pat():
    spec = load_buildspec("qpp_shared_logger_pr_build.yaml")
    pre = " ".join(spec["phases"]["pre_build"]["commands"])
    assert "GH_PAT=$REPO_PAT python3 scripts/check_pr_labels.py" in pre
    assert "GH_PAT=$REPO_PAT python3 scripts/check_release_pr.py" in pre
    rv = spec["phases"]["install"]["runtime-versions"]
    assert rv["nodejs"] == 24 and rv["python"] == 3.12

def test_pr_build_runs_release_tooling_tests():
    spec = load_buildspec("qpp_shared_logger_pr_build.yaml")
    build = " ".join(spec["phases"]["build"]["commands"])
    assert "uv run --with pytest --with pyyaml pytest scripts/tests" in build
    assert "cd buildspec/draft_release && uv sync --frozen --extra dev && uv run pytest" in build

def test_dependabot_targets_develop_with_release_labels():
    cfg = yaml.safe_load(Path(".github/dependabot.yml").read_text())  # path relative to repo root
    [npm] = cfg["updates"]
    assert npm["target-branch"] == "develop"
    assert set(npm["labels"]) == {"notes:dependencies", "version:patch"}
```

- [x] **Step 2: Run to verify failure**

Run: `uv run --with pytest --with pyyaml pytest scripts/tests/test_buildspecs.py -v`
Expected: the three new tests FAIL (no `pre_build`, no python runtime, no dependabot fields).

- [x] **Step 3: Implement**
  - PR build `install`: add `python: 3.12` to `runtime-versions`; add command `pip install uv`.
  - New `pre_build` phase (between `install` and `build`): the two `GH_PAT=$REPO_PAT python3 scripts/...` commands with echo lines.
  - `build`: first commands run the two test suites, the draft-tool one in a subshell `(cd buildspec/draft_release && uv sync --frozen --extra dev && uv run pytest)` so later commands keep the repo root as cwd. Leave every existing command unchanged.
  - `dependabot.yml`: add `target-branch: "develop"` and `labels: ["notes:dependencies", "version:patch"]` to the npm entry.

- [x] **Step 4: Run tests and validate YAML**

Run: `uv run --with pytest --with pyyaml pytest scripts/tests -v`
Expected: all PASS.

- [x] **Step 5: Commit**

```bash
git add buildspec/qpp_shared_logger_pr_build.yaml .github/dependabot.yml scripts/tests/test_buildspecs.py
git commit -m "feat: QPPA-12360 run release checks and tooling tests in PR build"
```

---

### Task 8: Documentation and final verification

**Files:**
- Create: `docs/RELEASE_PROCESS.md`
- Modify: `README.md` (replace the `## Release Process` section, currently lines 161–175)
- Modify: `.github/CONTRIBUTING.md` (`### Submitting a Pull Request (PR)` section)

- [x] **Step 1: Write `docs/RELEASE_PROCESS.md`** — adapt data-types `origin/develop:docs/RELEASE_PROCESS.md`: package `@cmsgov/qpp-shared-logger-node`; job names `qpp-shared-logger-node-{draft-release,prepare-release,publish,publish-beta}`; `main` → `master`; public access; drop `repository_dispatch`; add a "Publishing a beta" section (`BETA_VERSION`, no commit/push, `npm install @cmsgov/qpp-shared-logger-node@beta`); add "Prerequisites and cutover" copied from the spec's final section (all 7 items, including both `gh workflow disable` commands); add "PR labels" (the five `notes:*`, three `version:*`, `release-pr` bypass).

- [x] **Step 2: Update README** — replace the GitHub-Actions release steps with 3–5 lines: releases run through CodeBuild from `develop`; PRs need `notes:*` + `version:*` labels; link `docs/RELEASE_PROCESS.md`.

- [x] **Step 3: Update CONTRIBUTING** — in "Submitting a Pull Request": PRs target `develop`; add one `notes:*` and one `version:*` label (list them).

- [x] **Step 4: Full verification**

Run each; expected result in brackets:
- `uv run --with pytest --with pyyaml pytest scripts/tests -v` [all PASS]
- `cd buildspec/draft_release && uv sync --frozen --extra dev && uv run pytest` [all PASS]
- `grep -rnE 'qpp-data-types|qpp-submissions-api|access restricted' buildspec scripts --exclude-dir=__pycache__ --exclude-dir=.venv` [no output]
- `grep -nE '"main"|\bmain\b branch' scripts/*.py scripts/tests/*.py buildspec/*.yml buildspec/*.yaml` [no output]
- `npm pack --dry-run --ignore-scripts 2>&1 | grep -E 'buildspec|scripts/|docs/'` [no output]
- `npm run lint && npm test` [pass — library untouched]
- `git status --short` [clean after commit; no `__pycache__`/`.venv`]

- [x] **Step 5: Commit**

```bash
git add docs/RELEASE_PROCESS.md README.md .github/CONTRIBUTING.md
git commit -m "docs: QPPA-12360 document CodeBuild release process"
```
