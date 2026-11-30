# Release Process Runbook

This runbook covers stable and beta releases of `@cmsgov/qpp-shared-logger-node`.
`develop` is the integration branch. `master` is updated through reviewed promotion PRs.
**Merging the preparation PR authorizes npm publication.** Approval alone does not publish.

## CodeBuild projects

| Project | Buildspec | Trigger | Secrets |
|---|---|---|---|
| `qpp-shared-logger-node-draft-release` | `buildspec/buildspec-draft-release.yml` | `PUSH`, `HEAD_REF`: `^refs/heads/develop$` | `GH_PAT` |
| `qpp-shared-logger-node-prepare-release` | `buildspec/buildspec-prepare-release.yml` | Manual | `GH_PAT` |
| Existing PR build | `buildspec/qpp_shared_logger_pr_build.yaml` | PR creation and updates, including promotion PRs into `master` | `REPO_PAT` (same secret as `GH_PAT`) |
| `qpp-shared-logger-node-publish` | `buildspec/buildspec-publish.yml` | `PULL_REQUEST_MERGED`, `BASE_REF`: `^refs/heads/develop$`, `HEAD_REF`: `^refs/heads/release/v\d+\.\d+\.\d+$`; manual retry with `PR_NUMBER` | `GH_PAT`, `NPM_TOKEN` |
| `qpp-shared-logger-node-publish-beta` | `buildspec/buildspec-publish-beta.yml` | Manual with `BETA_VERSION` | `NPM_TOKEN` |

`GH_PAT` is the GitHub automation token in Secrets Manager at
`arn:aws:secretsmanager:us-east-1:863249929524:secret:qpp/qppa/github/token/automation-bhLO2e:GITHUB_TOKEN`.
`NPM_TOKEN` is read from SSM `/qpp-shared-logger-node/npm-token` and written to the build user's `~/.npmrc`.
Set `SLACK_WEBHOOK_URL` on the publish projects to send success notifications to `p-qppsf-api` as `releaseNotify`.

## PR labels

Feature and dependency PRs target `develop`. Apply one label from each group:

- Release notes: `notes:feature`, `notes:enhancement`, `notes:bug-fix`, `notes:chore`, or `notes:dependencies`.
- Version bump: `version:patch`, `version:minor`, or `version:major`.

Dependabot version-update PRs get `notes:dependencies` and `version:patch` automatically. GitHub does not apply the config's branch-specific labels to security-update PRs, so a maintainer must label those before the check can pass.

The pipeline labels preparation and promotion PRs `release-pr`, which bypasses the notes and version label check.
Preparation PRs still have to pass the release-specific check. Promotion PRs into `master` skip that check.

## Starting and reviewing a stable release

1. Confirm exactly one eligible GitHub draft exists: a draft targeting `develop` with a stable `vX.Y.Z` tag. The draft job updates it on pushes to `develop` and preserves it while its preparation PR is active or awaiting publication.
2. Manually start `qpp-shared-logger-node-prepare-release` with no overrides. It creates `release/vX.Y.Z`, bumps `package.json` and `package-lock.json`, and opens a PR into `develop` with the `release-pr` label. If the source commit is unchanged, it reuses the open preparation PR.
3. Review the version, included changes, release notes, and required checks. The release-specific PR check verifies that the single preparation commit changes only the three root version fields, that the draft and notes match, and that `develop` has not advanced.
4. Merge the preparation PR. CodeBuild verifies it is a merged, same-repository release PR with the correct branch, label, and matching release notes. Before installing dependencies or publishing, it checks that the exact merge commit contains only the version bump.
5. After checking npm registry state, the job publishes with `--access public`, tags `vX.Y.Z` at the merge commit, publishes the GitHub draft, and opens a labeled promotion PR from the same commit into `master`.
6. Review and merge the promotion PR after its required checks pass.

The npm package, git tag, and GitHub release correspond to the same verified merge commit. No job pushes directly to `develop` or `master`.

## Recovering from failures

| Symptom | Recovery |
|---|---|
| Missing or ambiguous draft | Resolve the drafts in GitHub and rerun the prepare job. |
| `develop` advanced during review | Close the stale preparation PR without merging it, rerun the draft job to pick up the newer changes, then rerun the prepare job and have the new PR reviewed. |
| Publish job fails at `verify` | Investigate why verification failed. Fix the issue (for example, a missing label) and rerun with `PR_NUMBER=<n>`. |
| npm version already exists | A rerun can resume if npm's `gitHead` is the verified merge commit and the Git tag is either absent or points to that same commit. If the commits do not match or npm metadata is missing, investigate before taking further action. |
| Uncertain npm registry response | Rerun with the same `PR_NUMBER` once the registry issue clears. |
| Publish build phase fails | The success marker prevents tagging, GitHub release publication, and promotion. Fix the failure and rerun with the same `PR_NUMBER`. If npm already accepted the package, follow the existing-version guidance above. |
| GitHub release published but promotion failed | Rerun with the same `PR_NUMBER`. If the Git tag and npm version both match the merge commit, the job skips publication and resumes promotion. |
| Promotion PR has conflicts or failing checks | Investigate and resolve them on the promotion PR branch. Keep the published tag at the verified merge commit. |

## Publishing a beta

Manually start `qpp-shared-logger-node-publish-beta` with `BETA_VERSION` set to a prerelease version such as `2.2.14-beta.0`. The job checks out `origin/develop`, rejects an invalid or already published version, and publishes to public npm under the `beta` dist-tag. The version changes only in the build workspace; the job never creates a commit or pushes anything.

```bash
npm install @cmsgov/qpp-shared-logger-node@beta
```

## Prerequisites and cutover

1. Land `cicd-buildspec` together with the stacked release-pipeline PR.
2. Create `develop` from `master` and make it the default branch. Configure rulesets on both branches to require PRs and the PR-build status check.
3. Create all nine labels listed under [PR labels](#pr-labels).
4. Store an npm automation token with publish rights to `@cmsgov/qpp-shared-logger-node` in SSM `/qpp-shared-logger-node/npm-token`.
5. Confirm the `GH_PAT` service account has write access to `CMSgov/qpp-shared-logger-node`.
6. Create the four release CodeBuild projects using the buildspecs and triggers above. Grant each project IAM access to the secrets it uses.
7. Disable both legacy workflows before the first CodeBuild release. Otherwise release branch pushes and draft publication retrigger the old jobs:

   ```bash
   gh workflow disable draft-release.yml -R CMSgov/qpp-shared-logger-node
   gh workflow disable publish-artifacts.yml -R CMSgov/qpp-shared-logger-node
   ```
