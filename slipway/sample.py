"""A local git repo to deploy from, so the whole platform can be tried without GitHub."""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

REPOS = Path(os.environ.get("SLIPWAY_REPOS_DIR", "/repos"))
SAMPLE = Path(__file__).parent.parent / "samples" / "hello"


def _git(*args: str, cwd: Path) -> str:
    env = {**os.environ, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "*"}
    who = ["-c", "user.name=Sample", "-c", "user.email=sample@localhost"]
    return subprocess.run(
        ["git", *who, *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


def push(name: str, message: str, files: dict[str, str] | None = None) -> tuple[str, str]:
    """Commit the sample app plus `files` to /repos/<name>.git on main. Returns (repo url, sha)."""
    bare = REPOS / f"{name}.git"
    if not bare.exists():
        bare.mkdir(parents=True)
        _git("init", "-q", "--bare", "-b", "main", ".", cwd=bare)
        _git("config", "uploadpack.allowAnySHA1InWant", "true", cwd=bare)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        _git("clone", "-q", str(bare), ".", cwd=work)
        _git("checkout", "-q", "-B", "main", cwd=work)
        shutil.copytree(SAMPLE, work, dirs_exist_ok=True)
        for path, content in (files or {}).items():
            (work / path).write_text(content)
        _git("add", "-A", cwd=work)
        _git("commit", "-q", "--allow-empty", "-m", message, cwd=work)
        _git("push", "-q", "origin", "main", cwd=work)
        return f"file://{bare}", _git("rev-parse", "HEAD", cwd=work)
