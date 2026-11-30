# CodeBuild Release Pipeline for `@cmsgov/qpp-shared-logger-node` — Design

- **Ticket:** [QPPA-12360](https://jira.cms.gov/browse/QPPA-12360) (Shared Logger Draft Release), expanded to the full release pipeline
- **Reference implementation:** `CMSgov/qpp-data-types` @ `origin/develop` (`buildspec/`, `scripts/`, `docs/RELEASE_PROCESS.md`)
- **Base branch:** stacked on `cicd-buildspec` (unmerged PR-build buildspec); delivered as one PR

## Goal

Replace the GitHub Actions release workflows (`draft-release.yml`, `publish-artifacts.yml`) with the proven qpp-data-types CodeBuild release pipeline, so `@cmsgov/qpp-shared-logger-node` is drafted, prepared, verified and published to npm from CodeBuild.

## Success criteria

1. A push to `develop` creates/updates exactly one draft GitHub release `vX.Y.Z` targeting `develop`, with the version resolved from `version:*` labels and notes grouped by `notes:*` labels.
2. Running `qpp-shared-logger-node-prepare-release` opens a `release/vX.Y.Z` → `develop` PR labeled `release-pr` that changes only the package version.
3. The PR build fails PRs missing `notes:*`/`version:*` labels (unless labeled `release-pr`) and fails release-preparation PRs whose contents don't match their draft.
4. Merging the preparation PR triggers `qpp-shared-logger-node-publish`, which publishes to npm with `--access public`, tags `vX.Y.Z` at the merge commit, publishes the draft release, and opens a `release/vX.Y.Z` → `master` promotion PR.
5. `qpp-shared-logger-node-publish-beta` publishes `BETA_VERSION` under the `beta` dist-tag without committing or pushing anything.
6. No job pushes directly to `develop` or `master`.
7. All copied Python tooling has passing tests, run in the PR build.

## Out of scope

- Deleting the GitHub Actions workflow files and `.github/release-drafter.yml` (follow-up ticket; they are only *disabled* at cutover).
- `repository_dispatch` to downstream repos (notifications are Slack only).
- Extracting the tooling into a shared repo/package.
- Changing the logger's library code, PR-build quality gates, or SonarQube setup.

## Branching model

Adopt data-types' two-branch model, with `master` in the role of data-types' `main`:

- `develop` (new, default branch): integration branch; feature PRs target it and carry one `notes:*` and one `version:*` label.
- `master`: released code; only updated by reviewed promotion PRs.
- `release/vX.Y.Z`: created by the pipeline only (preparation PR into `develop`, then promotion PR into `master`).

## Release flow

```
merge labeled feature PRs -> develop
  -> draft-release (auto, push to develop): draft vX.Y.Z targeting develop
developer runs prepare-release (manual)
  -> opens release/vX.Y.Z -> develop PR (label release-pr), version bump only
  -> PR build validates it (check_release_pr.py)
developer merges the preparation PR   <- this authorizes publication
  -> publish (auto, PR merged): verify -> npm publish --access public
     -> tag vX.Y.Z at merge commit -> publish draft -> promotion PR -> master
developer merges the promotion PR
```

First release: no releases target `develop` yet; the draft tool bases the next version on the highest published release (`v2.2.13`), so the first draft is `v2.2.14` or higher per labels.

## CodeBuild jobs

| Project | Buildspec | Trigger | Secrets |
|---|---|---|---|
| `qpp-shared-logger-node-draft-release` | `buildspec/buildspec-draft-release.yml` | Webhook `PUSH`, `HEAD_REF` `^refs/heads/develop$` | `GH_PAT` |
| `qpp-shared-logger-node-prepare-release` | `buildspec/buildspec-prepare-release.yml` | Manual | `GH_PAT` |
| existing PR build | `buildspec/qpp_shared_logger_pr_build.yaml` | PR created/updated (as configured on `cicd-buildspec`) | `REPO_PAT` (same secret as `GH_PAT`) |
| `qpp-shared-logger-node-publish` | `buildspec/buildspec-publish.yml` | Webhook `PULL_REQUEST_MERGED`, `BASE_REF` `^refs/heads/develop$`, `HEAD_REF` `^refs/heads/release/v\d+\.\d+\.\d+$`; manual re-run with `PR_NUMBER` | `GH_PAT`, `NPM_TOKEN` |
| `qpp-shared-logger-node-publish-beta` | `buildspec/buildspec-publish-beta.yml` | Manual, `BETA_VERSION` env var | `NPM_TOKEN` |

Secrets:

- `GH_PAT`: Secrets Manager `arn:aws:secretsmanager:us-east-1:863249929524:secret:qpp/qppa/github/token/automation-bhLO2e:GITHUB_TOKEN` (same automation token as data-types and the PR build).
- `NPM_TOKEN`: SSM Parameter Store `/qpp-shared-logger-node/npm-token`, written to `~/.npmrc` (never the tracked `.npmrc`).

Runtimes: Node.js 22 (matches `.nvmrc` `v22.14`), Python 3.12.

## Components

### Repo configuration: `scripts/release_config.py` (new)

Stdlib-only module with one function, `load()`, returning a frozen dataclass/named tuple of:

| Field | Env var | Default |
|---|---|---|
| `owner` | `GITHUB_OWNER` | `CMSgov` |
| `repo` | `GITHUB_REPO` | `qpp-shared-logger-node` |
| `base_branch` | `RELEASE_BASE_BRANCH` | `develop` |
| `main_branch` | `RELEASE_MAIN_BRANCH` | `master` |
| `release_pr_label` | `RELEASE_PR_LABEL` | `release-pr` |

All `scripts/*.py` release tools use it instead of hardcoded `OWNER`/`REPO`/`BASE_BRANCH`/`MAIN_BRANCH`/`RELEASE_PR_LABEL` constants. Defaults are the logger's values, so buildspecs and local runs need no extra configuration; env vars allow overrides (e.g. testing against a fork).

### Draft release tool: `buildspec/draft_release/`

Copied from data-types `origin/develop` (includes the duplicate-preserved-draft fix): package, tests, `config.yml`, `pyproject.toml`, `uv.lock`, `README.md`.

Changes:

- `ReleaseDrafter` defaults: `repo="qpp-shared-logger-node"` (owner `CMSgov`, branch `develop` unchanged).
- `__main__.py` reads `GITHUB_OWNER`, `GITHUB_REPO`, `RELEASE_BASE_BRANCH` from the environment (same names/defaults as `release_config`) and passes them to `ReleaseDrafter`. The package does not import `scripts/release_config.py` (separate uv project); it duplicates the three env lookups.
- `pyproject.toml`/`README.md` descriptions name the logger.
- `config.yml` unchanged (same `notes:*`/`version:*` labels).

### PR checks: `scripts/check_pr_labels.py`, `scripts/check_release_pr.py`

Copied from data-types; constants replaced by `release_config.load()`. `check_pr_labels.py` drops `notes:benchmark-update` from `NOTES_LABELS` (data-types specific). Behaviour otherwise unchanged:

- Label check: every PR needs ≥1 `notes:*` and ≥1 `version:*` label; `release-pr` bypasses; non-PR triggers skip.
- Release-PR check: for `release/vX.Y.Z` → `develop` PRs only, verifies label, manifest versions, only `package.json`/`package-lock.json` changed, matching draft exists and targets `develop`, included changes match the draft notes, `develop` has not advanced. Promotion PRs into `master` are a no-op.

### Prepare: `scripts/prepare_release.py`, `buildspec/buildspec-prepare-release.yml`

Copied from data-types `origin/develop` (with the POSIX `.` instead of `source` fix). Script constants replaced by `release_config.load()`; buildspec repo URLs point at `CMSgov/qpp-shared-logger-node`. Behaviour unchanged: selects exactly one eligible draft, reuses an unchanged open preparation PR, otherwise branches from `develop` HEAD, bumps `package.json` and both `package-lock.json` version fields, pushes `release/vX.Y.Z`, opens the PR and applies `release-pr` with retry.

### Publish: `scripts/publish_release.py`, `buildspec/buildspec-publish.yml`

Copied from data-types `origin/develop`. Script constants replaced by `release_config.load()` (promotion PR targets `master`). Buildspec changes:

- Repo URLs → `CMSgov/qpp-shared-logger-node`.
- `npm publish --access public`.
- `repository_dispatch` to `qpp-submissions-api` removed.
- Slack message (only if `SLACK_WEBHOOK_URL` is set) names `qpp-shared-logger-node`; channel `p-qppsf-api` kept.

Unchanged safeguards: preflight auth + push-permission probe; PR number from `PR_NUMBER` or `CODEBUILD_WEBHOOK_TRIGGER`; fail-closed `verify`; checkout of the exact merge commit; `package.json` version re-check; npm existence check with resume-if-same-commit via `check-npm-state`, stop on conflict or ambiguous registry response; `/tmp/build_succeeded` marker gating `post_build`; tag + draft publish only after npm success; promotion PR pinned to the merge commit with `release-pr` label.

Deliberate deviation: `npm ci` moves from `install` to `build`, right after `git checkout "$MERGE_SHA"`, so dependencies and the compiled output come from the verified merge commit even on a manual re-run whose source version differs. `npm ci` runs the `prepare` script (`snyk-protect` + `tsc`) and `npm publish` runs `prepublishOnly` (clean + `tsc`), so the compiled `build/` output is produced without extra buildspec steps.

### Beta: `buildspec/buildspec-publish-beta.yml`

Based on data-types, but **never commits or pushes**:

1. `pre_build`: write `NPM_TOKEN` to `~/.npmrc`; require `BETA_VERSION` and validate it as `X.Y.Z-<prerelease>` (regex `^[0-9]+\.[0-9]+\.[0-9]+-[0-9A-Za-z.-]+$`); fail if it already exists on npm.
2. `build`: fetch and check out `origin/develop`; `npm ci`; set the version in the working tree only (`npm version "$BETA_VERSION" --no-git-tag-version`); `npm publish --tag beta --access public`.
3. `post_build`: optional Slack notification.

### PR build: `buildspec/qpp_shared_logger_pr_build.yaml` (from `cicd-buildspec`)

Add to the existing buildspec:

- `install`: `runtime-versions.python: 3.12`, `pip install uv` (Node 24 kept as-is for the PR build).
- `pre_build` (new phase, before lint/test): `GH_PAT=$REPO_PAT python3 scripts/check_pr_labels.py`, `GH_PAT=$REPO_PAT python3 scripts/check_release_pr.py`.
- `build`: run release-tooling tests — `uv run --with pytest --with pyyaml pytest scripts/tests` and `(cd buildspec/draft_release && uv sync --frozen --extra dev && uv run pytest)`.

Existing lint, unit test, coverage, SonarQube and status-reporting steps are unchanged.

### Dependabot: `.github/dependabot.yml`

Add `target-branch: "develop"` and `labels: ["notes:dependencies", "version:patch"]` so Dependabot PRs target `develop` and pass the label check.

### Package contents and ignores

The package has no `files` allowlist, so `.npmignore` governs the public tarball. Add `buildspec`, `scripts` and `docs` to `.npmignore` so release tooling never ships to npm. Add Python artifacts (`__pycache__/`, `.venv/`, `.pytest_cache/`, `*.egg-info/`) to `.gitignore`.

### Documentation

- `docs/RELEASE_PROCESS.md`: data-types runbook adapted (logger names, `master`, public access, beta without commit, cutover section, prerequisites).
- `README.md`: short "Releasing" section linking to the runbook; `.github/CONTRIBUTING.md` note that PRs target `develop` and need `notes:*`/`version:*` labels.

## Error handling

All failure modes from the data-types runbook carry over (missing/ambiguous draft, stale preparation PR, failed `verify`, existing/ambiguous npm version, failed build phase, promotion PR conflicts), with the same recovery steps documented in `docs/RELEASE_PROCESS.md`. Beta adds: invalid or already-published `BETA_VERSION` fails in `pre_build` before anything is published.

## Testing

- Unit: copied data-types tests (`buildspec/draft_release/draft_release/tests`, `scripts/tests/test_check_release_pr.py`, `scripts/tests/test_publish_release.py`) updated for logger names/branches; new tests for `release_config` defaults and env overrides and for `check_pr_labels` label set.
- Static: `scripts/tests/test_buildspecs.py` YAML-parses each buildspec (`yaml.safe_load`) and asserts the expected repo URL, `--access public` on every `npm publish`, and no `qpp-data-types` references. PyYAML is a test-only dependency; the scripts themselves stay stdlib-only.
- CI: release-tooling tests run in the PR build (`uv run --with pytest --with pyyaml pytest scripts/tests`).
- End-to-end (manual, after prerequisites): run publish-beta with `2.2.14-beta.0` to prove npm auth/public access; then run the full draft → prepare → merge → publish flow for the first real release.

## Prerequisites and cutover (manual, outside this PR)

1. Merge/land `cicd-buildspec` together with this PR (stacked).
2. Create `develop` from `master`; set it as the default branch; rulesets on `develop` and `master` requiring PRs and the PR-build status check.
3. Create labels: `notes:feature`, `notes:enhancement`, `notes:bug-fix`, `notes:chore`, `notes:dependencies`, `version:patch`, `version:minor`, `version:major`, `release-pr`.
4. Store an npm automation token with publish rights to `@cmsgov/qpp-shared-logger-node` in SSM `/qpp-shared-logger-node/npm-token`.
5. Confirm the `GH_PAT` service account has write access to `CMSgov/qpp-shared-logger-node`.
6. Create the four CodeBuild projects in the table above with the listed triggers and IAM access to both secrets.
7. Cutover: `gh workflow disable draft-release.yml -R CMSgov/qpp-shared-logger-node` and `gh workflow disable publish-artifacts.yml -R CMSgov/qpp-shared-logger-node` before the first CodeBuild release (otherwise `release/**` pushes and draft publication re-trigger the old workflows).
