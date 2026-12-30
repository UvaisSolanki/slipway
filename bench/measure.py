"""Measure a running platform. Use ./test.sh measure, which starts a separate instance with production settings."""
import http.client
import json
import statistics
import threading
import time
from pathlib import Path

from slipway import config, engine, jobs
from tests import helpers
from tests.helpers import get, kill_worker, live, log, make_app, push, queue, row, slow_build, wait

DEPLOYS, RECOVERIES, ROLLBACKS = 20, 3, 10


class Load:
    """Half the clients open a connection per request, half keep theirs open. Nothing is retried."""

    def __init__(self, slug, clients=12):
        self.slug, self.failed, self.times, self.stop = slug, [], [], False
        self.threads = [threading.Thread(target=self.client, args=(i % 2 == 0,)) for i in range(clients)]

    def client(self, keep):
        conn = None
        while not self.stop:
            began = time.monotonic()
            try:
                conn = conn or http.client.HTTPConnection("caddy", 80, timeout=10)
                conn.request("GET", "/", headers={"Host": f"{self.slug}.localhost"})
                r = conn.getresponse()
                r.read()
                if r.status != 200:
                    self.failed.append(f"status {r.status}")
            except (OSError, http.client.HTTPException) as e:
                self.failed.append(type(e).__name__)
                conn = None
            self.times.append(time.monotonic() - began)
            if conn and (not keep or r.will_close):
                conn.close()
                conn = None
            time.sleep(0.02)

    def __enter__(self):
        self.began = time.monotonic()
        [t.start() for t in self.threads]
        return self

    def __exit__(self, *_):
        self.stop = True
        [t.join() for t in self.threads]
        self.seconds = time.monotonic() - self.began


def spread(values):
    return {"median": round(statistics.median(values), 2), "min": round(min(values), 2), "max": round(max(values), 2)}


def latency(load):
    ms = sorted(t * 1000 for t in load.times)
    return {"p50": round(ms[len(ms) // 2], 1), "p99": round(ms[int(len(ms) * .99)], 1), "max": round(ms[-1], 1)}


def deploys_under_traffic():
    app = make_app("a", {"version.txt": "0"})
    live(queue(app))
    with Load("a") as quiet:
        time.sleep(10)
    took = []
    with Load("a") as load:
        for v in range(1, DEPLOYS + 1):
            push("a", v)
            d = live(queue(app))
            took.append((d["live_at"] - d["created_at"]).total_seconds())
        time.sleep(3)
    return {"deploys": DEPLOYS, "requests": len(load.times), "requests_per_second": round(len(load.times) / load.seconds),
            "failed": len(load.failed), "failures": sorted(set(load.failed)), "deploy_seconds": spread(took),
            "latency_ms": latency(load), "latency_ms_without_deploys": latency(quiet)}


def recovery():
    picked, total = {}, {}

    def one(slug):
        app = make_app(slug, slow_build(8))
        d = queue(app)
        return d

    ids = [one(s) for s in "bcd"[:RECOVERIES]]
    killed = {}
    for d in ids:
        first = wait(lambda: any("sleep" in line for line in log(d)) and row(d)["worker_id"])
        cid = kill_worker(first)
        killed[d] = (time.monotonic(), first, cid)
    while len(total) < len(ids):
        for d in ids:
            r = row(d)
            if d not in picked and r["worker_id"] != killed[d][1]:
                picked[d] = time.monotonic() - killed[d][0]
            if d not in total and r["status"] == "live":
                total[d] = time.monotonic() - killed[d][0]
            assert r["status"] != "failed", r["error"]
        time.sleep(0.05)
    for _, _, cid in killed.values():
        engine.start(cid)
    return {"runs": len(ids), "lease_seconds": config.LEASE_SECONDS, "build_seconds": 8,
            "kill_to_picked_up": spread(picked.values()), "kill_to_live": spread(total.values())}


def rollback():
    app = make_app("e", {"version.txt": "1"})
    live(queue(app))
    push("e", 2)
    live(queue(app))
    current, took = 2, []
    for _ in range(ROLLBACKS):
        target = helpers.sql("select max(id) as id from deployments where app_id = %s and status = 'retired'", app)[0]["id"]
        other = 3 - current
        began = time.monotonic()
        d = jobs.rollback(helpers.conn, app, target)
        wait(lambda: get("e").text.endswith(f"version {other}\n"), every=0.02)
        took.append(time.monotonic() - began)
        live(d)
        current = other
    return {"runs": ROLLBACKS, "request_to_old_version_answering": spread(took)}


if __name__ == "__main__":
    results = {"measured_on": time.strftime("%Y-%m-%d")}
    for step in (deploys_under_traffic, recovery, rollback):
        results[step.__name__] = step()
        print(json.dumps({step.__name__: results[step.__name__]}), flush=True)
    Path("/srv/docs/measurements.json").write_text(json.dumps(results, indent=2) + "\n")
