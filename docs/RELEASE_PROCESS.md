# Release Process Runbook

`develop` is the integration branch. A stable release is reviewed as `release/vX.Y.Z` → `master`, then backfilled with a separate `master` → `develop` PR after publication. **Merging the release PR stages the package; a developer with package write access must approve it on npmjs with 2FA to publish it.** CodeBuild opens PRs; maintainers merge them.

## CodeBuild projects

| Project | Buildspec | Trigger |
|---|---|---|
| `qpp-shared-logger-node-draft-release` | `buildspec/buildspec-draft-release.yml` | `PUSH`, `HEAD_REF`: `^refs/heads/develop$`; manual refresh also supported |
| `qpp-shared-logger-node-prepare-release` | `buildspec/buildspec-prepare-release.yml` | Manual, no overrides |
| Existing PR build | `buildspec/buildspec-type-coverage.yml` | PR creation and updates into `develop` and `master` |
| `qpp-shared-logger-node-publish` | `buildspec/buildspec-publish.yml` | `PULL_REQUEST_MERGED`, `BASE_REF`: `^refs/heads/master$`, `HEAD_REF`: `^refs/heads/release/v[0-9]+[.][0-9]+[.][0-9]+$`; manual retry with `PR_NUMBER` |
| `qpp-shared-logger-node-publish-beta` | `buildspec/buildspec-publish-beta.yml` | Manual with `BETA_VERSION` |

Draft, prepare, and publish read `GH_PAT` from Secrets Manager; the PR job passes the same credential as `REPO_PAT`. The publish jobs use the shared SSM parameter `/global/npm_token`; confirm that it can stage `@cmsgov/qpp-shared-logger-node` non-interactively before enabling the jobs. Staging does not require the token to bypass 2FA. Other jobs use the same token for private installs, so rotate it with those in mind. The build writes the token to the build user's `~/.npmrc`. `SLACK_WEBHOOK_URL` enables stable publication and beta staging notifications to `p-qppsf-api` as `releaseNotify`.

## Review labels

Ordinary PRs target `develop`. Apply one release notes label (`notes:feature`, `notes:enhancement`, `notes:bug-fix`, `notes:chore`, or `notes:dependencies`) and one version label (`version:patch`, `version:minor`, or `version:major`). Dependabot version updates receive `notes:dependencies` and `version:patch` automatically; label security-update PRs manually if needed.

CodeBuild applies `release-pr` to release and backfill PRs. These PRs have release-specific validation and run the ordinary build and quality checks. An unrelated PR cannot use this label to bypass the notes/version requirements.

## Stable release

1. **Draft.** The draft job pins a `develop` commit and builds notes from changes in that snapshot that are not in the last published npm commit. It keeps an active release PR's draft intact and waits through publication and backfill. A `develop` push that only backfills a release does not create an empty draft. The draft's target is `develop` because that is the source of the changes.
2. **Prepare.** Confirm the draft and run prepare-release without overrides. It cuts `release/vX.Y.Z` from the pinned commit, changes only the three root manifest version fields, and opens a release PR into `master`. Review the PR diff, version and release notes. The required CodeBuild PR check must show release validation succeeded. A later `develop` push does not update the candidate.
3. **Merge and stage.** A maintainer uses **Create a merge commit**. CodeBuild verifies the merge parents, candidate tree, and version, then stages the package from that exact merge SHA with the `latest` dist-tag. The job logs the staged package ID and original PR number; the package is not yet public.
4. **Approve on npmjs and finalize.** A developer with package write access finds the staged package on npmjs and checks that its ID, package, version, and `latest` tag match the build before approving it with 2FA. Then rerun the publish job with the original `PR_NUMBER`. It verifies the public version and `latest` `gitHead` against the merge SHA, tags that commit, and finalizes the existing GitHub draft. Compare the published npm version's `gitHead` with `git rev-parse vX.Y.Z^{commit}` and the release PR's merge SHA to confirm what shipped.
5. **Backfill.** The publish job opens or reuses a labeled `master` → `develop` PR for the published SHA. A maintainer reviews it and uses **Create a merge commit**. This brings the published version and its ancestry into `develop` without discarding newer work. The next prepare run blocks until the published `master` commit is an ancestor of `develop`.

## Recovery

| Symptom | Recovery |
|---|---|
| Draft missing, stale, or ambiguous | Inspect open release PRs first. With no active release, rerun draft-release and inspect the resulting pinned source. If canceling a release, close its PR without merging and coordinate cleanup of any abandoned release branch before preparing again. |
| Branch pushed but PR creation failed | Rerun prepare. It can reuse the branch only when its immutable contents match the current pinned draft. Inspect any mismatch before replacing or deleting a branch. |
| Draft lock is busy | Wait for draft and prepare builds to finish, then rerun the blocked job. Both jobs use the GitHub ref `automation/stable-release-draft-lock` to serialize draft replacement and release PR creation. If a canceled build leaves the ref behind, confirm both jobs are stopped and have a maintainer remove only that stale automation ref. |
| `master` advances before the release PR merges | Stop and reconcile `master` with the published baseline. If a new draft and cut are required, close the stale release PR without merging and review the new one. |
| Staging failed or the stage status is unclear | Check npmjs for the version before retrying. If the matching stage exists, inspect and approve it instead of staging it again. A staged version already reserves the npm version. If there is no stage and the version is not public, retry with the original `PR_NUMBER` for stable or `BETA_VERSION` for beta. |
| npm approval completed but finalization failed | Retry the publish job with the original `PR_NUMBER`. The job resumes only when the public version's `gitHead` is the verified merge SHA and the Git tag is absent or points to that SHA. Investigate uncertain registry responses, missing metadata, and mismatching tags before proceeding. |
| Release finalized but backfill creation or labeling failed | Retry the same `PR_NUMBER`; it skips staging and resumes backfill. If `develop` already contains the commit, the job reports backfill complete. |
| Backfill conflicts or was squash-merged | Keep the published `master` ref and tag intact. Coordinate a reviewed integration into `develop` that preserves the published commit as an ancestor (for conflicts, integrate and resolve on a temporary branch, then merge through a reviewed PR). Verify ancestry before the next release. |

## Beta

Start the beta project manually with a prerelease version such as `2.2.14-beta.0`. It builds from `develop` and stages the package with the `beta` dist-tag, without committing or pushing. A developer verifies the staged ID, version, and tag, then approves it on npmjs with 2FA. Once approved, verify that `npm view @cmsgov/qpp-shared-logger-node@beta version` resolves to the intended prerelease. No CodeBuild retry is needed for beta.

## Cutover to master-targeted releases

1. Coordinate a release window. Keep the legacy publish workflows and old CodeBuild publish webhook disabled. Pause the old draft webhook and drain in-flight jobs before refreshing the draft with revised tooling. Treat [#107](https://github.com/CMSgov/qpp-shared-logger-node/pull/107) as a legacy smoke-test PR: close it without merging when authorized. If the refreshed draft still uses `v2.2.14`, verify and obtain authorization to remove the obsolete `release/v2.2.14` branch before preparing that version; the old commit does not match the new pinned snapshot. Do not retarget the old PR.
2. Land the revised tooling on `develop`, refresh the draft with the revised draft job, and confirm the actual CodeBuild source revision and buildspec for every project. The PR buildspec on `develop` is `buildspec/buildspec-type-coverage.yml`; confirm that the console uses it. Manual publish retries must use a revision containing the revised publish tooling.
3. Protect `master` and `develop` with reviewed PRs and the CodeBuild status check. Restrict release changes to `master`; use an ancestry-preserving merge commit for releases and backfills. Verify the branch rules allow a backfill from a `master` that lacks newer develop work (a strict up-to-date rule on `develop` can block it). Allow the automation account to create and remove the reserved draft lock ref. Ensure the automation author has an appropriate CodeBuild comment-approval role and confirm the required CodeBuild check appears for both PR types. Limit each stable release project to one concurrent build; wait for the in-flight build before retrying.
4. First release only: npm `2.2.13` recorded commit `4baac12a9e1c762c7749666fc21d4279b942db40`; the GitHub `v2.2.13` tag points to `cde240b452a60aeaf27425cf729e4357b7eeecac`, and the approved legacy `master` baseline is `7db6c4416a2e3c67d8945f5ff9ae190ed0e180a3`. Recheck those values. The first release PR must include and reviewers must inspect the full npm-commit-to-candidate comparison, because the PR's `master` diff omits changes already on `master` but not in npm. Keep the existing refs intact. An unexpected baseline requires reconciliation before cutover. After the first release and its recovery window, remove the legacy exception from `scripts/release_validation.py`.
5. Before enabling the new publish webhook, smoke-test preparation and the actual required PR check with staging disabled. Re-enable the revised `develop`-push draft webhook. Enable only the `master`-targeted merged-release publish filter above and confirm the old `develop` publish filter is gone. Merge a release PR only with separate authorization to stage it. Verify the npm stage, have a developer approve it on npmjs, and rerun with the original `PR_NUMBER`. Verify npm `latest` and `gitHead`, tag, GitHub release, exactly one backfill PR, and the next-release gate. After the backfill merge, verify the published SHA is in `develop` and confirm the next draft keeps unshipped changes and excludes backfill.
