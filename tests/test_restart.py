import pytest

from slipway import engine

from .helpers import get, kill_worker, live, make_app, push, queue, row, running, sql, wait, workers

pytestmark = pytest.mark.disruptive


def test_platform_restart_keeps_apps_up_and_repairs_differences():
    apps = {slug: make_app(slug, {"version.txt": "1"}) for slug in ("m", "n")}
    ids = {slug: live(queue(app))["id"] for slug, app in apps.items()}
    down = [kill_worker(w) for w in workers()]

    # With no worker alive the apps keep serving, even across a restart of Caddy.
    caddy = engine.list_containers("proxy")[0]["Id"]
    engine._call("POST", f"/containers/{caddy}/restart", params={"t": 1})
    wait(lambda: _ok("m") and _ok("n"), 15, what="apps to be served without any worker")

    # Differences while nobody is watching: one container gone, one stopped, one left over, and
    # Caddy off a network as if its container had been recreated.
    engine.remove_app(running("m")[0], grace=0)
    engine._call("POST", f"/containers/{running('n')[0]}/kill")
    engine._call("POST", f"/networks/{engine.network_name('n')}/disconnect", json={"Container": caddy, "Force": True})
    stray = engine.run_app(name=f"{engine.network_name('m')}-999999", image=row(ids["m"])["image"], slug="m",
                           deployment=999999, network=engine.network_name("m"), port=8080, env={})

    for cid in down:
        engine.start(cid)
    wait(lambda: _ok("m") and _ok("n"), 30, what="apps to be repaired")
    wait(lambda: engine.inspect_container(stray) is None, what="the stray container to be removed")
    assert {row(i)["status"] for i in ids.values()} == {"live"}
    push("m", 2)
    live(queue(apps["m"]))
    assert get("m").text.endswith("version 2\n")


def _ok(slug):
    try:
        return get(slug).status_code == 200
    except Exception:
        return False
