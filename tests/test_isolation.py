import pytest

from slipway import config, engine

from .helpers import live, make_app, queue, running, sql, wait


def shell(slug, script):
    return engine.execute(running(slug)[0], ["sh", "-c", script])


def test_app_cannot_reach_the_database_the_admin_api_the_internet_or_another_app():
    for slug in ("i", "j"):
        live(queue(make_app(slug)))
    db = engine._call("GET", "/containers/json", params=engine._filters("db")).json()[0]
    db_ip = [n["IPAddress"] for n in db["NetworkSettings"]["Networks"].values()][0]
    other = engine.inspect_container(running("j")[0])
    other_ip = [n["IPAddress"] for n in other["NetworkSettings"]["Networks"].values()][0]

    # The tool works from in here: the app can reach itself.
    assert shell("i", "nc -z -w 2 127.0.0.1 8080")[0] == 0
    for target in (f"{db_ip} 5432", "db 5432", f"{other_ip} 8080", "caddy 2019", "1.1.1.1 80", "host.docker.internal 5432"):
        assert shell("i", f"nc -z -w 2 {target}")[0] != 0, f"the app reached {target}"


def test_app_runs_without_privileges_and_with_limits():
    live(queue(make_app("k", {"Dockerfile": "FROM python:3.13-alpine\nWORKDIR /app\nVOLUME /data\nCOPY . .\nCMD [\"python\", \"-u\", \"app.py\"]\n"})))
    _, out = shell("k", "id -u; cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/pids.max; grep CapEff /proc/self/status; touch /app/x || echo read-only")
    assert out.splitlines()[0] == "10001", "an image that asks for root must not get it"
    assert str(config.APP_MEMORY) in out and str(config.APP_PIDS) in out
    assert "CapEff:\t0000000000000000" in out and "read-only" in out
    assert [m for m in engine.inspect_container(running("k")[0])["Mounts"] if m["Type"] == "volume"] == []


def test_guard_refuses_anything_without_our_labels():
    """Uses a decoy made here, never a real container from another project."""
    r = engine._call("POST", "/containers/create", params={"name": f"{config.INSTANCE}-decoy"},
                     json={"Image": "caddy:2-alpine", "Cmd": ["sleep", "60"], "Labels": {"decoy": "yes"}})
    cid = r.json()["Id"]
    try:
        engine.start(cid)
        with pytest.raises(engine.NotOurs):
            engine.remove_app(cid)
        with pytest.raises(engine.NotOurs):
            engine.remove_image("caddy:2-alpine")
        assert engine.inspect_container(cid)["State"]["Running"]
    finally:
        engine._call("DELETE", f"/containers/{cid}", params={"force": "true"})


def test_cleanup_leaves_everything_else_alone():
    """Deleting an app removes its container, network and image, and nothing without our label changes."""
    def others():
        everything = engine._call("GET", "/containers/json", params={"all": "true"}).json()
        return {c["Id"]: c["State"] for c in everything if "slipway.managed" not in c["Labels"]}

    before = others()
    app = make_app("l")
    live(queue(app))
    sql("delete from apps where id = %s", app)
    wait(lambda: running("l") == [], what="the container to be removed")
    wait(lambda: engine.network_name("l") not in [n["Name"] for n in engine.list_networks()], what="the network to go")
    wait(lambda: not [t for t in engine.list_image_tags() if "/l:" in t], what="the image to go")
    after = others()
    assert {k: after.get(k) for k in before} == before


def test_networks_do_not_use_up_dockers_own_pools_and_skip_taken_blocks():
    """Two networks forced to the same first choice still both get created."""
    import ipaddress
    import zlib
    blocks = list(ipaddress.ip_network(config.APP_SUBNETS).subnets(new_prefix=28))
    slug = "taken"
    first = str(blocks[zlib.crc32(engine.network_name(slug).encode()) % len(blocks)])
    for name in (slug, "squatter"):  # known apps, so the repair loop leaves these networks alone
        sql("insert into apps (slug, repo_url) values (%s, 'none')", name)
    engine._call("POST", "/networks/create", json={"Name": engine.network_name("squatter"), "Internal": True,
                 "Labels": engine.labels("app-network", app="squatter"), "IPAM": {"Config": [{"Subnet": first}]}})
    try:
        engine._create_network(engine.network_name(slug), slug)
        got = engine._call("GET", f"/networks/{engine.network_name(slug)}").json()["IPAM"]["Config"][0]["Subnet"]
        assert got != first and ipaddress.ip_network(got).subnet_of(ipaddress.ip_network(config.APP_SUBNETS))
    finally:
        engine.remove_network(engine.network_name("squatter"))
        engine.remove_network(engine.network_name(slug))
        sql("delete from apps where slug in (%s, 'squatter')", slug)
