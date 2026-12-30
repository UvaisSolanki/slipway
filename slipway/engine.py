"""Small Docker Engine API client. Only the worker can use it: only the worker has the socket.

Everything created here is labelled, and nothing is stopped or deleted unless it
carries this instance's labels. There is no prune call anywhere, on purpose.
"""
import ipaddress
import json
import zlib

import httpx

from . import config

_http = httpx.Client(
    transport=httpx.HTTPTransport(uds="/var/run/docker.sock"), base_url="http://docker/v1.44", timeout=60
)


class DockerError(Exception):
    pass


class NotOurs(DockerError):
    """Refused to touch something Slipway did not create."""


def labels(role: str, **extra) -> dict[str, str]:
    return {
        "slipway.managed": "true",
        "slipway.instance": config.INSTANCE,
        "slipway.role": role,
        **{f"slipway.{k}": str(v) for k, v in extra.items()},
    }


def _call(method: str, path: str, ok: tuple[int, ...] = (), **kw) -> httpx.Response:
    r = _http.request(method, path, **kw)
    if r.is_success or r.status_code in ok:
        return r
    try:
        message = r.json()["message"]
    except (ValueError, KeyError):
        message = r.text
    raise DockerError(f"{method} {path.split('?')[0]}: {r.status_code} {message}")


def _require_ours(found: dict | None, role: str, what: str):
    found = found or {}
    if any(found.get(k) != v for k, v in labels(role).items()):
        raise NotOurs(f"{what} does not carry this instance's '{role}' labels; leaving it alone")


def _filters(role: str) -> dict:
    return {"filters": json.dumps({"label": [f"{k}={v}" for k, v in labels(role).items()]})}


# --- containers ---------------------------------------------------------------

def inspect_container(ref: str) -> dict | None:
    r = _call("GET", f"/containers/{ref}/json", ok=(404,))
    return None if r.status_code == 404 else r.json()


def list_containers(role: str) -> list[dict]:
    return _call("GET", "/containers/json", params={"all": "true", **_filters(role)}).json()


def run_app(*, name: str, image: str, slug: str, deployment: int, network: str, port: int, env: dict[str, str]) -> str:
    """Create and start an app container with every restriction applied. Returns its id."""
    image_config = inspect_image(image)["Config"]
    user = image_config.get("User") or ""
    if user.split(":")[0] in ("", "0", "root"):
        user = "10001:10001"
    # An image's VOLUME lines would create anonymous, unlabelled volumes. Use tmpfs instead.
    tmpfs = {path: "size=64m" for path in ["/tmp", *(image_config.get("Volumes") or {})]}
    body = {
        "Image": image,
        "User": user,
        "Env": [f"{k}={v}" for k, v in {**env, "PORT": str(port)}.items()],
        "Labels": labels("app", app=slug, deployment=deployment),
        "HostConfig": {
            "NetworkMode": network,
            "Memory": config.APP_MEMORY,
            "MemorySwap": config.APP_MEMORY,  # equal to Memory means no swap
            "NanoCpus": int(config.APP_CPUS * 1e9),
            "PidsLimit": config.APP_PIDS,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "ReadonlyRootfs": True,
            "Tmpfs": tmpfs,
            "RestartPolicy": {"Name": "unless-stopped"},
            "LogConfig": {"Type": "json-file", "Config": {"max-size": "5m", "max-file": "2"}},
        },
    }
    cid = _call("POST", "/containers/create", params={"name": name}, json=body).json()["Id"]
    start(cid)
    return cid


def start(cid: str):
    _call("POST", f"/containers/{cid}/start")


def remove_app(ref: str, grace: int = 10) -> bool:
    """Stop (SIGTERM, then SIGKILL after `grace`) and delete one of our app containers."""
    info = inspect_container(ref)
    if info is None:
        return False
    _require_ours(info["Config"]["Labels"], "app", ref)
    # From here use the id, so a name reused in between can never point at something else.
    _call("POST", f"/containers/{info['Id']}/stop", params={"t": grace}, ok=(304, 404), timeout=grace + 30)
    _call("DELETE", f"/containers/{info['Id']}", params={"force": "true", "v": "true"}, ok=(404, 409))
    return True


def _demux(raw: bytes) -> str:
    """Docker multiplexes stdout and stderr as [stream, 0, 0, 0, length(4)] + payload."""
    out, i = [], 0
    while i + 8 <= len(raw):
        size = int.from_bytes(raw[i + 4 : i + 8], "big")
        out.append(raw[i + 8 : i + 8 + size])
        i += 8 + size
    return b"".join(out).decode(errors="replace")


def tail(ref: str, lines: int = 50) -> list[str]:
    r = _call("GET", f"/containers/{ref}/logs", params={"stdout": 1, "stderr": 1, "tail": lines}, ok=(404, 409))
    return _demux(r.content).splitlines() if r.is_success else []


def execute(cid: str, cmd: list[str]) -> tuple[int, str]:
    eid = _call(
        "POST", f"/containers/{cid}/exec", json={"Cmd": cmd, "AttachStdout": True, "AttachStderr": True}
    ).json()["Id"]
    out = _demux(_call("POST", f"/exec/{eid}/start", json={"Detach": False, "Tty": False}).content)
    return _call("GET", f"/exec/{eid}/json").json()["ExitCode"], out


# --- images -------------------------------------------------------------------

def inspect_image(ref: str) -> dict | None:
    r = _call("GET", f"/images/{ref}/json", ok=(404,))
    return None if r.status_code == 404 else r.json()


def list_image_tags() -> list[str]:
    images = _call("GET", "/images/json", params=_filters("app-image")).json()
    return [tag for image in images for tag in image.get("RepoTags") or []]


def check_image(ref: str, slug: str) -> bool:
    """True if the image exists; raises if it exists but is not this app's."""
    info = inspect_image(ref)
    if info is None:
        return False
    found = info["Config"].get("Labels")
    _require_ours(found, "app-image", ref)
    if found.get("slipway.app") != slug:
        raise NotOurs(f"{ref} belongs to another app")
    return True


def remove_image(ref: str):
    info = inspect_image(ref)
    if info is None:
        return
    _require_ours(info["Config"].get("Labels"), "app-image", ref)
    _call("DELETE", f"/images/{ref}", ok=(404, 409))  # 409: still in use; the next pass gets it


# --- networks -----------------------------------------------------------------

def network_name(slug: str) -> str:
    return f"{config.INSTANCE}-app-{slug}"


def ensure_network(slug: str) -> str:
    """One private network per app, so apps can reach neither each other nor the platform."""
    name = network_name(slug)
    r = _call("GET", f"/networks/{name}", ok=(404,))
    if r.status_code == 404:
        _create_network(name, slug)
    else:
        _require_ours(r.json().get("Labels"), "app-network", name)
    return name


def _create_network(name: str, slug: str):
    blocks = list(ipaddress.ip_network(config.APP_SUBNETS).subnets(new_prefix=28))
    first = zlib.crc32(name.encode()) % len(blocks)
    for i in range(len(blocks)):  # nearly always the first try; move along if something else has the block
        try:
            _call("POST", "/networks/create", ok=(409,), json={
                "Name": name, "Driver": "bridge", "Internal": not config.APP_EGRESS,
                "Labels": labels("app-network", app=slug),
                "IPAM": {"Config": [{"Subnet": str(blocks[(first + i) % len(blocks)])}]},
            })
            return
        except DockerError as e:
            if "overlap" not in str(e).lower():
                raise
    raise DockerError(f"no free addresses left in {config.APP_SUBNETS}")


def connect(network: str, cid: str):
    _call("POST", f"/networks/{network}/connect", json={"Container": cid}, ok=(403, 409))  # already attached


def list_networks() -> list[dict]:
    return _call("GET", "/networks", params=_filters("app-network")).json()


def remove_network(name: str):
    r = _call("GET", f"/networks/{name}", ok=(404,))
    if r.status_code == 404:
        return
    _require_ours(r.json().get("Labels"), "app-network", name)
    for cid in r.json().get("Containers") or {}:
        _call("POST", f"/networks/{name}/disconnect", json={"Container": cid, "Force": True}, ok=(404,))
    _call("DELETE", f"/networks/{name}", ok=(404,))
