def test_defaults_are_logger_values():
    import release_config

    cfg = release_config.load({})
    assert (cfg.owner, cfg.repo, cfg.base_branch, cfg.main_branch, cfg.release_pr_label) == (
        "CMSgov", "qpp-shared-logger-node", "develop", "master", "release-pr"
    )
    assert cfg.full_name == "CMSgov/qpp-shared-logger-node"


def test_env_overrides():
    import release_config

    cfg = release_config.load({
        "GITHUB_OWNER": "me", "GITHUB_REPO": "fork", "RELEASE_BASE_BRANCH": "dev",
        "RELEASE_MAIN_BRANCH": "trunk", "RELEASE_PR_LABEL": "rel",
    })
    assert (cfg.owner, cfg.repo, cfg.base_branch, cfg.main_branch, cfg.release_pr_label) == (
        "me", "fork", "dev", "trunk", "rel"
    )


def test_empty_env_value_uses_default():
    import release_config

    assert release_config.load({"GITHUB_REPO": ""}).repo == "qpp-shared-logger-node"


def test_reads_os_environ_by_default(monkeypatch):
    import release_config

    monkeypatch.setenv("GITHUB_REPO", "from-env")
    assert release_config.load().repo == "from-env"
