"""Tells Caddy where to send traffic, always from what the database says is live.

Each app has a small file naming its live container, and Caddy reads it on every request. Switching
versions is one atomic rename. Caddy's config only changes when an app appears or disappears,
because every reload drops a few connections under load, for all apps (see docs/DECISIONS.md).

The admin API is a unix socket on a volume shared only with the worker. Caddy sits on every
app's network, so an admin port there would let any app rewrite the routes.
"""
import os
from pathlib import Path

import httpx

from . import config, engine

_admin = httpx.Client(
    transport=httpx.HTTPTransport(uds="/run/caddy/admin.sock"), base_url="http://localhost", timeout=10
)
ROUTES = Path("/run/caddy/routes")


class RouterError(Exception):
    pass


def container_name(slug: str, deployment: int) -> str:
    return f"{config.INSTANCE}-app-{slug}-{deployment}"


def _proxy(dial: str, **extra) -> dict:
    return {"handler": "reverse_proxy", "upstreams": [{"dial": dial}], **extra}


def _render(slugs: list[str]) -> dict:
    routes = [
        {"match": [{"host": ["slipway.localhost"]}], "terminal": True, "handle": [
            {"handler": "request_body", "max_size": 5_000_000},
            _proxy("api:8000", flush_interval=-1),
        ]},
        *({"match": [{"host": [f"{slug}.localhost"]}], "terminal": True, "handle": [
            # Retries only cover failed connections, which are safe to repeat. Without keep-alive, an
            # open connection to a container is exactly one unfinished request; in_flight relies on it.
            _proxy(f"{{file.{ROUTES}/{slug}}}", load_balancing={"try_duration": "2s"},
                   transport={"protocol": "http", "keep_alive": {"enabled": False}}),
        ]} for slug in slugs),
        {"handle": [{"handler": "static_response", "status_code": 404, "body": "No app at this address\n"}]},
    ]
    return {
        "admin": {"listen": "unix//run/caddy/admin.sock"},
        "apps": {"http": {"grace_period": f"{config.DRAIN_SECONDS}s", "servers": {"main": {
            "listen": [":80"], "automatic_https": {"disable": True}, "routes": routes,
        }}}},
    }


def proxy_container() -> str:
    found = [c for c in engine.list_containers("proxy") if c["State"] == "running"]
    if not found:
        raise RouterError("Caddy is not running")
    return found[0]["Id"]


def attach(slug: str):
    """Put Caddy on the app's network. Needed again whenever Caddy's container is recreated."""
    cid, network = proxy_container(), engine.ensure_network(slug)
    if network not in engine.inspect_container(cid)["NetworkSettings"]["Networks"]:
        engine.connect(network, cid)


def sync(conn):
    """Make Caddy match the database. Call inside a transaction: the lock stops two workers
    from overwriting each other with an older view, and an error here undoes the caller's changes."""
    conn.execute("select pg_advisory_xact_lock(3)")
    live = conn.execute(
        "select d.id, a.slug, a.port from deployments d join apps a on a.id = d.app_id"
        " where d.status = 'live' order by a.slug").fetchall()
    for d in live:
        attach(d["slug"])
    wanted = _render([d["slug"] for d in live])
    try:
        if _admin.get("/config/").json() != wanted:
            r = _admin.post("/load", json=wanted)
            if r.is_error:
                raise RouterError(f"Caddy refused the new routes: {r.text[:300]}")
    except httpx.HTTPError as e:
        raise RouterError(f"cannot reach Caddy: {e}") from e
    # Last, because this is what moves traffic: any error above must leave the old version serving.
    _write_routes({d["slug"]: f"{container_name(d['slug'], d['id'])}:{d['port']}" for d in live})


def _write_routes(routes: dict[str, str]):
    ROUTES.mkdir(exist_ok=True)
    for slug, address in routes.items():
        path = ROUTES / slug
        if not path.exists() or path.read_text() != address:
            new = ROUTES / f".{slug}.new"
            new.write_text(address)
            os.replace(new, path)
    for path in ROUTES.iterdir():
        if path.name not in routes:
            path.unlink()


def in_flight(slug: str, deployment: int) -> int:
    """Requests Caddy is still waiting on from this container: its open TCP connections."""
    info = engine.inspect_container(container_name(slug, deployment))
    if info is None:
        return 0
    ip = info["NetworkSettings"]["Networks"][engine.network_name(slug)]["IPAddress"]
    if not ip:
        return 0  # already stopped
    address = "".join(f"{int(part):02X}" for part in reversed(ip.split(".")))  # the kernel's notation
    _, table = engine.execute(proxy_container(), ["cat", "/proc/net/tcp"])
    rows = [line.split() for line in table.splitlines()[1:]]
    return sum(1 for r in rows if r[2].split(":")[0] == address and r[3] in ("01", "02"))  # established, connecting


def healthy(slug: str, deployment: int, port: int, path: str) -> bool:
    """Ask from inside the Caddy container, along the same path real traffic will take."""
    url = f"http://{container_name(slug, deployment)}:{port}{path}"
    code, _ = engine.execute(proxy_container(), ["wget", "-q", "-O", "/dev/null", "-T", "3", url])
    return code == 0
