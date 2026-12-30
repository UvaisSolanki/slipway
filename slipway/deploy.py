"""One deployment, start to finish. Safe to run again from the top after a crash."""
import tempfile
import time
from pathlib import Path

from . import build, config, engine
from .jobs import Job


class DeployError(Exception):
    pass


def container_name(slug: str, deployment: int) -> str:
    return f"{config.INSTANCE}-app-{slug}-{deployment}"


def execute(job: Job):
    if job.row["attempt"] > 1:
        job.log(f"Picked up after a worker stopped (attempt {job.row['attempt']})")
    _image(job)
    _start(job)
    job.update(status="live", live_at="now")
    job.log("Live")


def _image(job: Job):
    image = job.row["image"]
    if image and engine.check_image(image, job.slug):
        return  # an earlier attempt already finished the build
    tag = f"{config.INSTANCE}/{job.slug}:{job.id}"
    out = lambda line: job.log(line, "build")
    with tempfile.TemporaryDirectory() as tmp:
        ref = job.row["commit_sha"] or job.row["branch"]
        sha, message = build.checkout(job.row["repo_url"], ref, Path(tmp), job.log, job.cancel)
        job.update(commit_sha=sha, commit_message=message)
        build.build(Path(tmp), tag, job.slug, job.id, out, job.cancel)
    job.update(image=tag, built_at="now")


def _start(job: Job) -> str:
    job.update(status="checking")
    name = container_name(job.slug, job.id)
    engine.remove_app(name, grace=0)  # left by an attempt that died here
    cid = engine.run_app(name=name, image=job.row["image"], slug=job.slug, deployment=job.id,
                         network=engine.ensure_network(job.slug), port=job.row["port"], env={})
    job.log(f"Started {name}")
    time.sleep(1)
    if not engine.inspect_container(cid)["State"]["Running"]:
        raise DeployError("the app exited right after starting")
    return cid


def discard(job: Job):
    """Remove what a failed attempt created. The version that was already live is never involved."""
    engine.remove_app(container_name(job.slug, job.id), grace=0)
    if job.row["kind"] == "deploy":
        engine.remove_image(f"{config.INSTANCE}/{job.slug}:{job.id}")
        job.conn.execute("update deployments set image = null where id = %s and status = 'failed'", (job.id,))
