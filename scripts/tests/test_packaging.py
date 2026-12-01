import json
from pathlib import Path
import subprocess


def test_npm_pack_excludes_release_tooling():
    result = subprocess.run(
        ["npm", "pack", "--dry-run", "--json", "--ignore-scripts", "--foreground-scripts=false"],
        cwd=Path(__file__).resolve().parents[2],
        check=True, capture_output=True, text=True,
    )
    paths = [entry["path"] for entry in json.loads(result.stdout)[0]["files"]]
    assert "package.json" in paths
    assert not [path for path in paths if path.startswith(("buildspec/", "scripts/", "docs/"))]
