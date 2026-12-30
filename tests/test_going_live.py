import threading
import time

import pytest

from slipway import engine, jobs

from .helpers import Traffic, finished, get, live, log, make_app, push, queue, row, running, wait
from . import helpers

BROKEN = {"app.py": "import sys; print('boom: cannot start'); sys.exit(1)\n"}
UNHEALTHY = {"app.py": """
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_error(500)
print('running but not healthy', flush=True)
HTTPServer(('', 8080), H).serve_forever()
"""}


@pytest.mark.disruptive  # adding an app reloads Caddy, so other tests must not run alongside
def test_switch_drops_no_requests_and_slow_request_finishes_on_old_version():
    app = make_app("e", {"version.txt": "1"})
    live(queue(app))
    slow = {}
    with Traffic("e") as t:
        thread = threading.Thread(target=lambda: slow.update(r=get("e", "/slow?s=12")))
        thread.start()
        time.sleep(0.5)
        push("e", 2)
        live(queue(app))
        assert get("e").text.endswith("version 2\n")
        thread.join()
    assert slow["r"].status_code == 200 and slow["r"].text.endswith("version 1\n")
    assert t.bad == [] and t.ok > 50
    assert {"1", "2"} <= set(t.versions)
    wait(lambda: len(running("e")) == 1, what="the old version to stop")


@pytest.mark.disruptive
@pytest.mark.parametrize("slug,files,reason", [("f", BROKEN, "exited"), ("g", UNHEALTHY, "did not answer")])
def test_failed_version_never_touches_the_old_one(slug, files, reason):
    app = make_app(slug, {"version.txt": "1"})
    first = live(queue(app))
    before = running(slug)
    started = engine.inspect_container(before[0])["State"]["StartedAt"]
    push(slug, 2, files=files)
    with Traffic(slug) as t:
        d = queue(app)
        r = finished(d)
    assert r["status"] == "failed" and reason in r["error"]
    assert t.bad == [] and set(t.versions) == {"1"}
    wait(lambda: running(slug) == before, what="the failed container to be removed")
    assert engine.inspect_container(before[0])["State"]["StartedAt"] == started
    assert row(first["id"])["status"] == "live"
    assert any("boom" in line or "not healthy" in line for line in log(d)), "the app's own output should be in the log"


def test_rollback_reuses_the_image_and_only_three_are_kept():
    app = make_app("h", {"version.txt": "1"})
    ids = [live(queue(app))["id"]]
    for v in (2, 3, 4):
        push("h", v)
        ids.append(live(queue(app))["id"])
    wait(lambda: row(ids[0])["image"] is None, what="the oldest image to be dropped")
    mine = lambda: sorted(t for t in engine.list_image_tags() if "/h:" in t)
    wait(lambda: len(mine()) == 3, what="three kept images")
    with pytest.raises(LookupError):
        jobs.rollback(helpers.conn, app, ids[0])
    back = live(jobs.rollback(helpers.conn, app, ids[1]))
    assert get("h").text.endswith("version 2\n")
    assert back["built_at"] is None and back["image"] == row(ids[1])["image"]
    assert len(mine()) == 3
