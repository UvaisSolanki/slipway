import threading
import time

import httpx

from slipway import config, db, engine, jobs, sample

conn = None


def sql(query, *args):
    global conn
    conn = conn or db.connect()
    cur = conn.execute(query, args)
    return cur.fetchall() if cur.description else cur.rowcount


def wait(check, timeout=60, every=0.2, what="condition"):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if result := check():
            return result
        time.sleep(every)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}")


def make_app(slug, files=None, message="first version", **fields) -> int:
    """Each test uses its own app, so leftovers cannot leak between tests."""
    url, _ = sample.push(slug, message, files)
    columns = {"slug": slug, "repo_url": url, **fields}
    return sql(f"insert into apps ({', '.join(columns)}) values ({', '.join(['%s'] * len(columns))}) returning id",
               *columns.values())[0]["id"]


def push(slug, version, **files):
    return sample.push(slug, f"version {version}", {"version.txt": str(version), **files.get("files", {})})[1]


def queue(app, **kw) -> int:
    sql("select 1")
    return jobs.enqueue(conn, app, **kw)


def row(deployment) -> dict:
    return sql("select * from deployments where id = %s", deployment)[0]


def finished(deployment, timeout=60) -> dict:
    def check():
        r = row(deployment)
        return r if r["status"] not in ("queued", "building", "checking") else None
    return wait(check, timeout, what=f"deployment {deployment} to finish")


def live(deployment, timeout=60) -> dict:
    r = finished(deployment, timeout)
    assert r["status"] == "live", (r["status"], r["error"], log(deployment)[-15:])
    return r


def log(deployment) -> list[str]:
    return [r["line"] for r in sql("select line from log_lines where deployment_id = %s order by id", deployment)]


def running(slug) -> list[str]:
    return sorted(c["Names"][0].lstrip("/") for c in engine.list_containers("app")
                  if c["Labels"]["slipway.app"] == slug and c["State"] == "running")


def workers() -> dict[str, str]:
    """Container id by hostname, which is how worker ids start."""
    return {c["Id"][:12]: c["Id"] for c in engine.list_containers("worker") if c["State"] == "running"}


def kill_worker(worker_id: str) -> str:
    """SIGKILL, as a crash would. Only ever a worker of this test instance."""
    cid = workers()[worker_id[:12]]
    engine._require_ours(engine.inspect_container(cid)["Config"]["Labels"], "worker", cid)
    engine._call("POST", f"/containers/{cid}/kill")
    return cid


def slow_build(seconds=8):
    """A Dockerfile whose build takes a while. The token keeps Docker's cache from skipping it."""
    return {"Dockerfile": f"FROM python:3.13-alpine\nWORKDIR /app\nRUN echo {time.time()} && sleep {seconds}\n"
                          "COPY app.py version.txt ./\nUSER 10001\nCMD [\"python\", \"-u\", \"app.py\"]\n"}


def get(slug, path="/", **kw) -> httpx.Response:
    return httpx.get(f"http://caddy{path}", headers={"Host": f"{slug}.localhost"}, timeout=30, **kw)


class Traffic:
    """Constant requests in the background. `bad` holds anything that was not a 200."""

    def __init__(self, slug, threads=4):
        self.slug, self.ok, self.bad, self.versions = slug, 0, [], []
        self._stop = threading.Event()
        self._threads = [threading.Thread(target=self._loop) for _ in range(threads)]

    def _loop(self):
        while not self._stop.is_set():
            try:
                r = get(self.slug)
                if r.status_code == 200:
                    self.ok += 1
                    self.versions.append(r.text.split()[-1])
                else:
                    self.bad.append(r.status_code)
            except httpx.HTTPError as e:
                self.bad.append(repr(e))
            time.sleep(0.01)

    def __enter__(self):
        for t in self._threads:
            t.start()
        return self

    def __exit__(self, *_):
        self._stop.set()
        for t in self._threads:
            t.join()
