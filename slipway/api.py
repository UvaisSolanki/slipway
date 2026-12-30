"""The control API and dashboard. It talks to PostgreSQL and nothing else: no Docker, no Caddy admin."""
import asyncio
import hashlib
import json
import os
import re
import secrets
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

from . import config, crypto, db, jobs

COOKIE = "slipway_session"
SESSION_DAYS = 7
MAX_STREAMS = 100

pool = ConnectionPool(config.DATABASE_URL, min_size=1, max_size=10, open=False,
                      kwargs={"autocommit": True, "row_factory": dict_row})


@asynccontextmanager
async def lifespan(_):
    await run_in_threadpool(db.migrate)
    pool.open()
    yield
    pool.close()


app = FastAPI(title="Slipway", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def guard(request: Request, call_next):
    """Changes must come from our own page. Webhooks have no Origin and carry a signature instead."""
    origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD") and origin and origin.partition("://")[2] != request.headers.get("host"):
        return Response("Cross-site request refused", 403)
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'")
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


# --- login --------------------------------------------------------------------

def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def is_admin(request: Request) -> bool:
    token = request.cookies.get(COOKIE)
    if not token:
        return False
    with pool.connection() as conn:
        return conn.execute("select 1 from sessions where token_hash = %s and expires_at > now()",
                            (_token_hash(token),)).fetchone() is not None


def require_admin(admin: Annotated[bool, Depends(is_admin)]):
    if not admin:
        raise HTTPException(401, "Log in to do this")


Admin = Depends(require_admin)
_failures: dict[str, list[float]] = defaultdict(list)  # ponytail: in memory, fine while there is one API process


class Login(BaseModel):
    password: str = Field(max_length=200)


@app.post("/api/login")
def login(body: Login, request: Request, response: Response):
    client = request.headers.get("x-forwarded-for", request.client.host)
    recent = _failures[client] = [t for t in _failures[client] if t > time.monotonic() - 60]
    if len(recent) >= 5:
        raise HTTPException(429, "Too many attempts. Wait a minute and try again")
    if not crypto.check_password(body.password, os.environ["SLIPWAY_ADMIN_PASSWORD_HASH"]):
        recent.append(time.monotonic())
        raise HTTPException(401, "That password is not right")
    token = secrets.token_urlsafe(32)
    with pool.connection() as conn:
        conn.execute("delete from sessions where expires_at < now()")
        conn.execute("insert into sessions values (%s, now() + %s * interval '1 day')", (_token_hash(token), SESSION_DAYS))
    response.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="strict",
                        secure=os.environ.get("SLIPWAY_SECURE_COOKIE") == "1")
    return {"ok": True}


@app.post("/api/logout")
def logout(request: Request, response: Response):
    with pool.connection() as conn:
        conn.execute("delete from sessions where token_hash = %s", (_token_hash(request.cookies.get(COOKIE, "")),))
    response.delete_cookie(COOKIE)
    return {"ok": True}


# --- reading (public) ---------------------------------------------------------

@app.get("/api/health")
def health():
    with pool.connection() as conn:
        conn.execute("select 1")
    return {"ok": True}


@app.get("/api/state")
def state(admin: Annotated[bool, Depends(is_admin)]):
    with pool.connection() as conn:
        apps = conn.execute(
            "select id, slug, repo_url, branch, port, health_path,"
            " array(select jsonb_object_keys(env) order by 1) as env_names from apps order by slug").fetchall()
        rows = conn.execute(
            "select d.id, d.app_id, d.kind, d.trigger, d.status, d.commit_sha, d.commit_message, d.source_id, d.error,"
            " d.attempt, d.created_at, d.started_at, d.built_at, d.live_at, d.finished_at,"
            " d.image is not null as image_kept"
            " from apps a cross join lateral"
            " (select * from deployments where app_id = a.id order by id desc limit 20) d order by d.id desc").fetchall()
    for a in apps:
        a["deployments"] = [d for d in rows if d["app_id"] == a["id"]]
        if not admin:
            del a["env_names"]
    return {"admin": admin, "apps": apps, "repos": config.ALLOWED_REPOS if admin else []}


_streams = 0


@app.get("/api/deployments/{deployment}/logs")
async def logs(deployment: int, request: Request, admin: Annotated[bool, Depends(is_admin)]):
    """Server-sent events. A reconnecting browser sends the last id it saw and continues from there."""
    if _streams >= MAX_STREAMS:
        raise HTTPException(503, "Too many open log streams")
    last = request.headers.get("last-event-id", "0")
    seen = int(last) if last.isdigit() else 0

    def read(after: int):
        with pool.connection() as conn:
            # "Settled" leaves time for the lines written while the old version drains.
            job = conn.execute(
                "select status in ('failed', 'superseded') or (status in ('live', 'retired') and"
                " live_at < now() - %s * interval '1 second') as settled from deployments where id = %s",
                (config.DRAIN_SECONDS + 15, deployment)).fetchone()
            # An app's own output may hold anything, so only the owner sees it.
            return job, conn.execute(
                "select id, stream, line, at from log_lines where deployment_id = %s and id > %s"
                " and (stream <> 'app' or %s) order by id limit 500", (deployment, after, admin)).fetchall()

    async def events():
        # ponytail: polls twice a second per viewer; LISTEN/NOTIFY if there are ever many viewers
        global _streams
        _streams += 1
        try:
            after, quiet = seen, 0
            while True:
                job, lines = await run_in_threadpool(read, after)
                for line in lines:
                    after = line["id"]
                    data = json.dumps({"stream": line["stream"], "line": line["line"], "at": line["at"].isoformat()})
                    yield f"id: {after}\ndata: {data}\n\n"
                if not lines and (job is None or job["settled"]):
                    yield "event: end\ndata: {}\n\n"
                    return
                quiet = 0 if lines else quiet + 1
                if quiet % 30 == 29:
                    yield ": still here\n\n"
                if len(lines) < 500:
                    await asyncio.sleep(0.5)
        finally:
            _streams -= 1

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


# --- changes (login needed) ---------------------------------------------------

class NewApp(BaseModel):
    slug: str = Field(pattern=r"^[a-z][a-z0-9-]{0,30}$")
    repo_url: str = Field(max_length=300)
    branch: str = Field("main", pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,100}$")
    port: int = Field(8080, ge=1, le=65535)
    health_path: str = Field("/health", pattern=r"^/[A-Za-z0-9._~/?=&%-]{0,200}$")


class EnvChange(BaseModel):
    set: dict[Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,100}$")],
              Annotated[str, Field(max_length=32_000, pattern=r"^[^\x00]*$")]] = {}
    unset: list[str] = []


class Target(BaseModel):
    deployment: int


def _app(conn, slug: str, lock: bool = False) -> dict:
    row = conn.execute("select * from apps where slug = %s" + (" for update" if lock else ""), (slug,)).fetchone()
    if row is None:
        raise HTTPException(404, "No app with that name")
    return row


@app.post("/api/apps", dependencies=[Admin], status_code=201)
def create_app(body: NewApp):
    if body.slug == "slipway":
        raise HTTPException(422, "That name is taken by the dashboard")
    if not config.repo_allowed(body.repo_url):
        raise HTTPException(422, "That repo is not on the allowlist. Add it to SLIPWAY_ALLOWED_REPOS first")
    with pool.connection() as conn:
        try:
            conn.execute("insert into apps (slug, repo_url, branch, port, health_path) values (%s, %s, %s, %s, %s)",
                         (body.slug, body.repo_url, body.branch, body.port, body.health_path))
        except psycopg.errors.UniqueViolation:
            raise HTTPException(409, "An app with that name already exists")
    return {"slug": body.slug}


@app.delete("/api/apps/{slug}", dependencies=[Admin])
def delete_app(slug: str):
    """Only removes the record. The worker notices and removes the container, network and images."""
    with pool.connection() as conn, conn.transaction():
        row = _app(conn, slug, lock=True)
        if conn.execute(f"select 1 from deployments where app_id = %s and status in {jobs.ACTIVE}", (row["id"],)).fetchone():
            raise HTTPException(409, "A deploy is running. Wait for it to finish, then delete")
        conn.execute("delete from apps where id = %s", (row["id"],))
    return {"ok": True}


@app.patch("/api/apps/{slug}/env", dependencies=[Admin])
def change_env(slug: str, body: EnvChange):
    """Values go in and never come back out. They apply from the next deploy."""
    with pool.connection() as conn, conn.transaction():
        row = _app(conn, slug, lock=True)
        env = {k: v for k, v in row["env"].items() if k not in body.unset}
        env |= {k: crypto.seal(v) for k, v in body.set.items()}
        conn.execute("update apps set env = %s where id = %s", (Jsonb(env), row["id"]))
    return {"env_names": sorted(env)}


@app.post("/api/apps/{slug}/deploy", dependencies=[Admin], status_code=202)
def deploy(slug: str):
    with pool.connection() as conn:
        return {"deployment": jobs.enqueue(conn, _app(conn, slug)["id"], trigger="button")}


@app.post("/api/apps/{slug}/rollback", dependencies=[Admin], status_code=202)
def rollback(slug: str, body: Target):
    with pool.connection() as conn:
        try:
            return {"deployment": jobs.rollback(conn, _app(conn, slug)["id"], body.deployment)}
        except LookupError as e:
            raise HTTPException(409, f"Cannot roll back: {e}")


# --- GitHub -------------------------------------------------------------------

@app.post("/api/webhook")
async def webhook(request: Request):
    body = await request.body()
    # Nothing in the request is looked at, or stored, until the signature checks out.
    if not crypto.check_signature(body, request.headers.get("x-hub-signature-256", ""),
                                  os.environ.get("SLIPWAY_WEBHOOK_SECRET", "")):
        raise HTTPException(401, "Bad signature")
    event, delivery = request.headers.get("x-github-event"), request.headers.get("x-github-delivery", "")
    if event != "push":
        return {"result": "pong" if event == "ping" else "ignored"}
    try:
        push = json.loads(body)
        repo, ref, sha = push["repository"]["clone_url"], push["ref"], push["after"]
        message = (push.get("head_commit") or {}).get("message", "").split("\n")[0][:200]
        if not re.fullmatch(r"[0-9a-f]{40}", sha) or not 0 < len(delivery) <= 100:
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(400, "Not a push event this server understands")
    if push.get("deleted"):
        return {"result": "ignored"}
    return await run_in_threadpool(_push, delivery, hashlib.sha256(body).hexdigest(), repo, ref, sha, message)


def _push(delivery: str, body_hash: str, repo: str, ref: str, sha: str, message: str):
    # One transaction: a delivery is remembered if and only if its deploy was queued.
    with pool.connection() as conn, conn.transaction():
        if not conn.execute("insert into webhook_deliveries (delivery_id, body_hash) values (%s, %s)"
                            " on conflict do nothing", (delivery, body_hash)).rowcount:
            return {"result": "duplicate"}
        apps = [a for a in conn.execute("select id, repo_url, branch from apps order by id")
                if config.normalise_repo(a["repo_url"]) == config.normalise_repo(repo)
                and ref == f"refs/heads/{a['branch']}"]
        queued = [jobs.enqueue(conn, a["id"], trigger="push", sha=sha, message=message) for a in apps]
        return {"result": "queued" if queued else "ignored", "deployments": queued}


_static = Path(__file__).parent.parent / "static"
if _static.is_dir():
    app.mount("/", StaticFiles(directory=_static, html=True))
