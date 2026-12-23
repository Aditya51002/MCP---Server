import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).parent.parent


def test_every_github_action_is_pinned_to_a_full_commit_sha():
    uses = [l.split("uses:")[1].split("#")[0].strip() for f in (ROOT / ".github" / "workflows").glob("*.yml")
            for l in f.read_text().splitlines() if "uses:" in l]
    assert uses and all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u) for u in uses), uses


def test_ci_installs_from_the_hash_checked_lock_file_which_covers_the_direct_dependencies():
    wf = (ROOT / ".github" / "workflows" / "test.yml").read_text()
    assert "pip install --require-hashes -r requirements.lock" in wf
    lock = (ROOT / "requirements.lock").read_text()
    pinned = re.findall(r"^([A-Za-z0-9_.-]+)==", lock, re.M)
    assert len(pinned) > 20 and lock.count("--hash=sha256:") >= len(pinned)  # every package carries a hash
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    direct = [re.split(r"[\[<>=!~ ]", d)[0].lower().replace("_", "-") for d in project["dependencies"] + project["optional-dependencies"]["dev"]]
    assert all(d in {p.lower().replace("_", "-") for p in pinned} for d in direct), direct
