"""The job queue: PostgreSQL rows, claimed with SKIP LOCKED and held by a lease."""
import threading
import time

import psycopg

from . import config, crypto, db

ACTIVE = "('building', 'checking')"


class LostLease(Exception):
    """Another worker owns this job now. Stop, and change nothing."""


def enqueue(conn, app_id: int, *, kind="deploy", trigger="button", sha=None, message=None, image=None,
            source_id=None, env=None) -> int:
    """Add a job, replacing any that is still waiting for the same app. Never touches a running one."""
    with conn.transaction():
        app = conn.execute("select id, env from apps where id = %s for update", (app_id,)).fetchone()
        if app is None:
            raise LookupError("no such app")
        conn.execute(
            "update deployments set status = 'superseded', finished_at = now()"
            " where app_id = %s and status = 'queued'", (app_id,))
        return conn.execute(
            "insert into deployments (app_id, kind, trigger, commit_sha, commit_message, image, source_id, env)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s) returning id",
            (app_id, kind, trigger, sha, message, image, source_id,
             psycopg.types.json.Jsonb(app["env"] if env is None else env)),
        ).fetchone()["id"]


def rollback(conn, app_id: int, target_id: int) -> int:
    """Queue a switch to an earlier version, with the image and variables it ran with."""
    with conn.transaction():
        conn.execute("select 1 from apps where id = %s for update", (app_id,))
        t = conn.execute(
            "select * from deployments where id = %s and app_id = %s and status = 'retired' and image is not null",
            (target_id, app_id)).fetchone()
        if t is None:
            raise LookupError("that version is not kept any more")
        return enqueue(conn, app_id, kind="rollback", trigger="rollback", sha=t["commit_sha"],
                       message=t["commit_message"], image=t["image"], source_id=t["id"], env=t["env"])


def claim(conn, worker_id: str) -> "Job | None":
    """Take the next job: first any whose worker stopped renewing, then the oldest waiting one."""
    conn.execute(
        f"update deployments set status = 'failed', finished_at = now(),"
        f" error = 'gave up: the worker died ' || attempt || ' times during this deploy'"
        f" where status in {ACTIVE} and lease_until < now() and attempt >= %s", (config.MAX_ATTEMPTS,))
    try:
        row = conn.execute(
            f"""
            with next as (
                select d.id from deployments d
                where (d.status in {ACTIVE} and d.lease_until < now())
                   or (d.status = 'queued' and not exists (
                        select 1 from deployments a where a.app_id = d.app_id and a.status in {ACTIVE}))
                order by d.status = 'queued', d.id
                for update skip locked limit 1
            )
            update deployments d
            set status = 'building', worker_id = %s, attempt = d.attempt + 1,
                started_at = coalesce(d.started_at, now()), lease_until = now() + %s * interval '1 second'
            from next, apps a where d.id = next.id and a.id = d.app_id
            returning d.*, a.slug, a.repo_url, a.branch, a.port, a.health_path
            """, (worker_id, config.LEASE_SECONDS)).fetchone()
    except psycopg.errors.UniqueViolation:
        return None  # another worker started this app first; the index caught it
    return Job(conn, row) if row else None


class Job:
    """A claimed deployment. Every write checks that this worker still owns it."""

    def __init__(self, conn, row: dict):
        self.conn, self.row = conn, row
        self.id, self.slug = row["id"], row["slug"]
        self.cancel = threading.Event()  # set when the lease is lost or the worker is stopping
        self.stopping = False
        # Longest first, so a secret that contains a shorter one is hidden whole.
        # Values under 4 characters are not hidden: replacing every "1" would wreck the log.
        self._secrets = sorted({part for value in crypto.unseal(row["env"]).values()
                                for part in value.splitlines() if len(part) >= 4}, key=len, reverse=True)
        self._done = threading.Event()
        self._logged = conn.execute(
            "select coalesce(sum(octet_length(line)), 0) as n from log_lines where deployment_id = %s", (self.id,)
        ).fetchone()["n"]
        self._owner = (self.id, row["worker_id"], row["attempt"])
        threading.Thread(target=self._heartbeat, daemon=True).start()

    _OWNED = f"id = %s and worker_id = %s and attempt = %s and status in {ACTIVE}"

    def _heartbeat(self):
        """Renew the lease from its own connection. If renewal is impossible, assume the job is lost."""
        conn, renewed = None, time.monotonic()
        while not self._done.wait(config.LEASE_SECONDS / 5):
            try:
                conn = conn or db.connect()
                n = conn.execute(
                    f"update deployments set lease_until = now() + %s * interval '1 second' where {self._OWNED}",
                    (config.LEASE_SECONDS, *self._owner)).rowcount
                if n == 0:
                    break
                renewed = time.monotonic()
            except psycopg.Error:
                conn = None
                if time.monotonic() - renewed > config.LEASE_SECONDS * 0.8:
                    break
        if conn:
            conn.close()
        if not self._done.is_set():
            self.cancel.set()

    def update(self, **fields):
        """Write to the job, or raise LostLease if it is no longer ours. Values of 'now' become now()."""
        sets = ", ".join(f"{k} = now()" if v == "now" else f"{k} = %({k})s" for k, v in fields.items())
        owned = "id = %(_id)s and worker_id = %(_worker)s and attempt = %(_attempt)s"
        params = {**fields, "_id": self._owner[0], "_worker": self._owner[1], "_attempt": self._owner[2]}
        n = self.conn.execute(
            f"update deployments set {sets} where {owned} and status in {ACTIVE}", params).rowcount
        if n == 0:
            raise LostLease(f"deployment {self.id}")
        self.row.update({k: v for k, v in fields.items() if v != "now"})

    def lock(self):
        """Inside a transaction: hold the row so nobody can take the job over until we commit."""
        if not self.conn.execute(f"select 1 from deployments where {self._OWNED} for update", self._owner).fetchone():
            raise LostLease(f"deployment {self.id}")

    def redact(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, "[hidden]")
        return text

    def log(self, line: str, stream: str = "system"):
        if self._logged > config.LOG_LIMIT_BYTES and stream != "system":
            return
        line = self.redact(line.replace("\x00", ""))[:2000]
        size = len(line.encode())
        if self._logged <= config.LOG_LIMIT_BYTES < self._logged + size:
            line, stream = "Log limit reached. Further output is not kept.", "system"
        self._logged += size
        self.conn.execute(
            "insert into log_lines (deployment_id, stream, line) values (%s, %s, %s)", (self.id, stream, line))

    def fail(self, reason: str):
        self.log(f"Failed: {reason}")
        self.update(status="failed", error=self.redact(reason)[:500], finished_at="now")

    def release(self):
        """Hand the job back right away instead of making others wait for the lease to run out."""
        self.conn.execute(f"update deployments set lease_until = now() where {self._OWNED}", self._owner)

    def close(self):
        self._done.set()
