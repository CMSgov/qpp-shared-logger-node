# Draft Release Script

Automated release drafting for qpp-shared-logger-node using the GitHub API.

## Overview

This script replicates release-drafter behavior by:
- Fetching merged PRs since the last release
- Determining version bump from PR labels
- Generating categorized changelog
- Creating draft GitHub releases

## Project Structure

```
buildspec/draft_release/
├── pyproject.toml          # Project metadata and tool config
├── uv.lock                 # Locked dependencies
├── config.yml              # Release drafter configuration
├── README.md
└── draft_release/          # Python package
    ├── __init__.py
    ├── __main__.py         # CLI entry point
    ├── semver_utils.py     # Semver parsing and manipulation
    ├── github_client.py    # GitHub API client with error handling
    ├── config_loader.py    # YAML configuration loading
    ├── version_resolver.py # Determines version bump from PR labels
    ├── changelog_builder.py# Generates changelog from PRs
    ├── pr_filter.py        # Filters PRs by merge date
    ├── release_drafter.py  # Main orchestrator
    └── tests/
        └── test_*.py
```

## Prerequisites

- [uv](https://docs.astral.sh/uv/) - Modern Python package manager
- GitHub personal access token with `contents:write` and `pull-requests:read` permissions

## Installation

### 1. Install uv

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

See: https://docs.astral.sh/uv/getting-started/installation/

### 2. Install dependencies

```bash
cd buildspec/draft_release
uv sync
```

## Usage

```bash
cd buildspec/draft_release
export GITHUB_TOKEN=your_github_token_here
export PYTHONPATH="$(cd ../../scripts && pwd)"
uv run python -m draft_release
```

With debug output:

```bash
uv run python -m draft_release --debug
```

## Environment Variables

- `GITHUB_TOKEN` or `GH_PAT`: GitHub personal access token with:
  - `contents:write` permission
  - `pull-requests:read` permission

- `GITHUB_OWNER`: GitHub repository owner (default: `CMSgov`).
- `GITHUB_REPO`: GitHub repository name (default: `qpp-shared-logger-node`).
- `RELEASE_BASE_BRANCH`: branch targeted by draft releases (default: `develop`).
- `RELEASE_MAIN_BRANCH`: stable release branch checked against npm (default: `master`).
- `PYTHONPATH`: the logger repository's `scripts/` directory, which provides the shared release validation. The CodeBuild buildspec sets it automatically.

## Configuration

Edit `config.yml` to customize:

```yaml
# Categories for organizing release notes
categories:
  - title: '🚀 Features'
    labels:
      - 'notes:feature'
      - 'notes:enhancement'
  - title: '🐛 Bug Fixes'
    labels:
      - 'notes:bug-fix'

# Template for each changelog entry
change-template: '- $TITLE @$AUTHOR (#$NUMBER)'

# Version bump rules
version-resolver:
  major:
    labels:
      - 'version:major'
  minor:
    labels:
      - 'version:minor'
  patch:
    labels:
      - 'version:patch'
  default: patch
```

## How It Works

1. Preserve the active release PR's draft. If publication or backfill is pending, defer drafting.
2. Verify the last stable version against npm and GitHub, and pin the current `develop` commit.
3. Use commit ancestry to find merged `develop` PRs in that snapshot that have not shipped. Exclude release and backfill PRs.
4. Resolve the bump from labels, build the changelog, and create or reuse an unpublished draft with the pinned SHA. With no unshipped changes, create no draft.

## PR Labels

### Version Labels (determine bump type):
- `version:major` - Breaking changes (x.0.0)
- `version:minor` - New features (0.x.0)
- `version:patch` - Bug fixes (0.0.x)

### Category Labels (organize changelog):
- `notes:feature` - New features
- `notes:enhancement` - Improvements
- `notes:bug-fix` - Bug fixes
- `notes:chore` - Maintenance
- `notes:dependencies` - Dependency updates

## Testing

```bash
cd buildspec/draft_release
uv run --extra dev pytest
```

Run a specific test file:

```bash
uv run --extra dev pytest draft_release/tests/test_semver.py -v
```

## API Usage

```python
from draft_release import ReleaseDrafter

drafter = ReleaseDrafter(
    token="your_token",
    config_path="path/to/config.yml",
    branch="develop",
    owner="CMSgov",
    repo="qpp-shared-logger-node"
)

release_url = drafter.run()
print(f"Created: {release_url}")
```

## Error Handling

The script raises `ReleaseDrafterError` for:
- Missing GitHub token
- Configuration file errors
- API authentication failures

Individual modules raise specific exceptions:
- `GitHubError` - API request failures
- `ConfigError` - Configuration loading errors
- `ValueError` - Invalid semver operations
