"""Fetch a commit and build its image, streaming output line by line."""
import os
import signal
import subprocess
import threading
from pathlib import Path
from typing import Callable

from . import config, engine

Log = Callable[[str], None]


class BuildError(Exception):
    pass


def _run(cmd: list[str], log: Log, cwd: Path, timeout: int, cancel: threading.Event):
    # Repo-controlled code runs near these tools, so they get a bare environment: no platform secrets.
    env = {
        "PATH": os.environ["PATH"], "HOME": "/tmp", "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "https:file", "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "*",
    }
    proc = subprocess.Popen(
        cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace", start_new_session=True,
    )
    done = threading.Event()
    timed_out = threading.Event()

    def watchdog():
        waited = 0.0
        while not done.wait(0.5):
            waited += 0.5
            if waited >= timeout:
                timed_out.set()
            if timed_out.is_set() or cancel.is_set():
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                return

    threading.Thread(target=watchdog, daemon=True).start()
    try:
        for line in proc.stdout:
            log(line.rstrip())
        code = proc.wait()
    finally:
        done.set()
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
    if cancel.is_set():
        raise BuildError("cancelled")
    if timed_out.is_set():
        raise BuildError(f"timed out after {timeout}s")
    if code:
        raise BuildError(f"`{' '.join(cmd[:2])}` failed with exit code {code}")


def checkout(repo: str, ref: str, dest: Path, log: Log, cancel: threading.Event) -> tuple[str, str]:
    """Shallow-fetch one branch or commit. Returns (sha, first line of the commit message)."""
    if not config.repo_allowed(repo):
        raise BuildError(f"{repo} is not on the allowlist")
    log(f"Fetching {ref[:12]} from {repo}")
    quiet: Log = lambda line: log(line) if line.startswith(("fatal", "error")) else None
    for cmd in (
        ["git", "init", "-q", "."],
        ["git", "fetch", "-q", "--depth", "1", "--no-tags", "--", repo, ref],
        ["git", "checkout", "-q", "FETCH_HEAD"],
    ):
        _run(cmd, quiet, dest, 120, cancel)
    out: list[str] = []
    _run(["git", "log", "-1", "--format=%H%n%s"], out.append, dest, 10, cancel)
    return out[0], (out[1] if len(out) > 1 else "")[:200]


def build(src: Path, tag: str, slug: str, deployment: int, log: Log, cancel: threading.Event):
    dockerfile = src / "Dockerfile"
    if dockerfile.is_symlink() or not dockerfile.is_file():
        raise BuildError("the repo has no Dockerfile at its root")
    cmd = ["docker", "build", "--progress=plain", "--provenance=false", "-t", tag, "-f", "Dockerfile"]
    for key, value in engine.labels("app-image", app=slug, deployment=deployment).items():
        cmd += ["--label", f"{key}={value}"]
    _run([*cmd, "."], log, src, config.BUILD_TIMEOUT, cancel)
