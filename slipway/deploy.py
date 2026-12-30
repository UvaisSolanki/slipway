"""One deployment, start to finish. Safe to run again from the top after a crash."""
import tempfile
import time
from pathlib import Path

from . import build, config, crypto, engine, router
from .jobs import Job
from .router import container_name


class DeployError(Exception):
    pass


def execute(job: Job) -> dict | None:
    """Build, check and switch. Returns the deployment that was live before, if any."""
    if job.row["attempt"] > 1:
        job.log(f"Picked up after a worker stopped (attempt {job.row['attempt']})")
        # The last worker may have died between switching Caddy and saving that it did. Point
        # Caddy back at what the database says is live before removing anything.
        with job.conn.transaction():
            router.sync(job.conn)
    _image(job)
    start_app(job.row, replace=True)
    job.log(f"Started {container_name(job.slug, job.id)}")
    _check(job)
    return _switch(job)


def _image(job: Job):
    image = job.row["image"]
    if image and engine.check_image(image, job.slug):
        if job.row["kind"] == "rollback":
            job.log(f"Using the kept image from deployment {job.row['source_id']}, no build needed")
        job.update(status="checking")
        return
    if job.row["kind"] == "rollback":
        raise DeployError("the image for that version is no longer kept")
    tag = f"{config.INSTANCE}/{job.slug}:{job.id}"
    with tempfile.TemporaryDirectory() as tmp:
        ref = job.row["commit_sha"] or job.row["branch"]
        sha, message = build.checkout(job.row["repo_url"], ref, Path(tmp), job.log, job.cancel)
        job.update(commit_sha=sha, commit_message=message)
        build.build(Path(tmp), tag, job.slug, job.id, lambda line: job.log(line, "build"), job.cancel)
    job.update(image=tag, built_at="now", status="checking")


def start_app(row: dict, replace: bool = False):
    name = container_name(row["slug"], row["id"])
    if replace:
        engine.remove_app(name, grace=0)  # left by an attempt that died here
    router.attach(row["slug"])
    engine.run_app(name=name, image=row["image"], slug=row["slug"], deployment=row["id"],
                   network=engine.network_name(row["slug"]), port=row["port"],
                   env=crypto.unseal(row["env"]))


def _check(job: Job):
    """Two passes in a row, so one lucky answer during startup is not enough."""
    name, port, path = container_name(job.slug, job.id), job.row["port"], job.row["health_path"]
    job.log(f"Checking {path} on port {port}")
    deadline, passes = time.monotonic() + config.HEALTH_TIMEOUT, 0
    while passes < 2:
        if job.cancel.is_set():
            raise DeployError("cancelled")
        state = engine.inspect_container(name)
        if state is None or state["RestartCount"] or not state["State"]["Running"]:
            _app_output(job, name)
            raise DeployError("the app exited while starting")
        if time.monotonic() > deadline:
            _app_output(job, name)
            raise DeployError(f"{path} did not answer with success within {config.HEALTH_TIMEOUT:.0f}s")
        passes = passes + 1 if router.healthy(job.slug, job.id, port, path) else 0
        time.sleep(0.25)
    job.log("Healthy")


def _app_output(job: Job, name: str):
    for line in engine.tail(name):
        job.log(line, "app")


def _switch(job: Job) -> dict | None:
    """Move traffic. The database and Caddy change together, or neither does."""
    with job.conn.transaction():
        job.conn.execute("select pg_advisory_xact_lock(3)")
        job.lock()
        old = job.conn.execute(
            "update deployments set status = 'retired', finished_at = now()"
            " where app_id = %s and status = 'live' returning id", (job.row["app_id"],)).fetchone()
        job.update(status="live", live_at="now")
        job.log("Live. Traffic now goes to this version")
        router.sync(job.conn)
    return old


def retire(job: Job, old: dict | None):
    """After the switch: let the old version finish its requests, stop it, and drop old images."""
    if old:
        time.sleep(1)  # a request that read the old address just before the switch may not have connected yet
        deadline = time.monotonic() + config.DRAIN_SECONDS
        while (n := router.in_flight(job.slug, old["id"])) and time.monotonic() < deadline:
            time.sleep(0.2)
        job.log(f"Old version still had {n} open requests after {config.DRAIN_SECONDS}s; stopping it" if n
                else "Old version finished its requests; stopping it")
        engine.remove_app(container_name(job.slug, old["id"]))
    trim_images(job.conn, job.row["app_id"])


def trim_images(conn, app_id: int):
    """Keep the newest images that reached live, and forget the rest."""
    with conn.transaction():
        conn.execute("select 1 from apps where id = %s for update", (app_id,))  # no rollback can be queued meanwhile
        extra = [r["image"] for r in conn.execute(
            "select image from (select image from deployments where app_id = %s and image is not null"
            " and live_at is not null group by image order by max(id) desc offset %s) older"
            # A rollback that is waiting or running needs its image, however old it is.
            " where image not in (select image from deployments where app_id = %s and image is not null"
            " and status in ('queued', 'building', 'checking'))",
            (app_id, config.KEEP_IMAGES, app_id))]
        conn.execute("update deployments set image = null where app_id = %s and image = any(%s)", (app_id, extra))
    for image in extra:
        engine.remove_image(image)


def discard(job: Job):
    """Remove what a failed attempt created. The version that was already live is never involved."""
    engine.remove_app(container_name(job.slug, job.id), grace=0)
    job.conn.execute("update deployments set image = null where id = %s and status = 'failed'", (job.id,))
    if job.row["kind"] == "deploy":
        engine.remove_image(f"{config.INSTANCE}/{job.slug}:{job.id}")
