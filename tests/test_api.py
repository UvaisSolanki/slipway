import json
import os
import uuid

import httpx
import pytest

from slipway import crypto, engine, sample
from slipway.cli import signed_push

from .helpers import finished, live, log, make_app, push, queue, row, sql

HOST = {"Host": "slipway.localhost"}
SECRET = os.environ["SLIPWAY_WEBHOOK_SECRET"]


@pytest.fixture(scope="module")
def admin():
    c = httpx.Client(base_url="http://caddy", headers=HOST, timeout=10)
    r = c.post("/api/login", json={"password": "test-password"})
    assert r.status_code == 200
    # The cookie is bound to slipway.localhost, which httpx does not see through the Host header.
    c.headers["Cookie"] = r.headers["set-cookie"].split(";")[0]
    return c


visitor = httpx.Client(base_url="http://caddy", headers=HOST, timeout=10)


def deployments(app):
    return sql("select * from deployments where app_id = %s order by id", app)


def test_whole_path_from_new_app_to_live_with_secret_variable(admin):
    secret = "s3cret-" + uuid.uuid4().hex
    sample.push("o", "first", {"app.py": (sample.SAMPLE / "app.py").read_text() + "\n", "version.txt": "1"})
    assert admin.post("/api/apps", json={"slug": "o", "repo_url": "file:///repos/o.git"}).status_code == 201
    assert admin.patch("/api/apps/o/env", json={"set": {"GREETING": secret}}).json() == {"env_names": ["GREETING"]}
    d = admin.post("/api/apps/o/deploy").json()["deployment"]
    live(d)
    assert secret in httpx.get("http://caddy/", headers={"Host": "o.localhost"}).text  # the app has it

    state = admin.get("/api/state").text
    assert "GREETING" in state and secret not in state
    assert "GREETING" not in visitor.get("/api/state").text
    stored = sql("select env::text as e from apps where slug = 'o' union all select env::text from deployments where id = %s", d)
    assert all(secret not in r["e"] for r in stored)

    # An app that prints its secret and dies: hidden in the log, and its output is not public.
    push("o", 2, files={"app.py": "import os; print('leaking', os.environ['GREETING']); raise SystemExit(1)"})
    bad = admin.post("/api/apps/o/deploy").json()["deployment"]
    assert finished(bad)["status"] == "failed"
    assert "leaking [hidden]" in log(bad) and not any(secret in line for line in log(bad))
    assert "leaking" in admin.get(f"/api/deployments/{bad}/logs").text
    assert "leaking" not in visitor.get(f"/api/deployments/{bad}/logs").text


def test_visitors_can_look_but_not_touch():
    assert visitor.get("/api/state").json()["admin"] is False
    for method, path, body in [
        ("POST", "/api/apps", {"slug": "zz", "repo_url": "file:///repos/a.git"}), ("DELETE", "/api/apps/a", None),
        ("PATCH", "/api/apps/a/env", {"set": {}}), ("POST", "/api/apps/a/deploy", None),
        ("POST", "/api/apps/a/rollback", {"deployment": 1}),
    ]:
        assert visitor.request(method, path, json=body).status_code == 401, path


def test_only_allowlisted_repos_even_if_the_database_says_otherwise(admin):
    r = admin.post("/api/apps", json={"slug": "evil", "repo_url": "https://github.com/someone/else"})
    assert r.status_code == 422
    app = sql("insert into apps (slug, repo_url) values ('evil', 'https://github.com/someone/else') returning id")[0]["id"]
    assert "allowlist" in finished(queue(app))["error"]
    sql("delete from apps where id = %s", app)


def test_cross_site_and_repeated_wrong_logins_are_refused(admin):
    assert admin.post("/api/logout", headers={"Origin": "http://evil.localhost"}).status_code == 403
    guess = lambda: httpx.post("http://api:8000/api/login", json={"password": "no"}).status_code
    assert [guess() for _ in range(6)] == [401] * 5 + [429]


def test_webhook_queues_once_and_ignores_repeats():
    app = make_app("p")
    sha = push("p", 2)
    ident = str(uuid.uuid4())
    first = signed_push("file:///repos/p.git", sha, "version 2", SECRET, ident)
    assert first.json()["result"] == "queued"
    assert signed_push("file:///repos/p.git", sha, "version 2", SECRET, ident).json()["result"] == "duplicate"
    # The same signed body under a fresh id is a replay, not a new push.
    assert signed_push("file:///repos/p.git", sha, "version 2", SECRET).json()["result"] == "duplicate"
    assert len(deployments(app)) == 1
    done = live(first.json()["deployments"][0])
    assert done["commit_sha"] == sha and done["trigger"] == "push"


def test_forged_webhooks_are_refused_and_leave_no_trace():
    before = sql("select count(*) as n from webhook_deliveries where delivery_id like 'forged%%'")[0]["n"]
    sha = "a" * 40
    assert signed_push("file:///repos/a.git", sha, "x", "wrong secret", "forged-1").status_code == 401
    body = b'{"ref": "refs/heads/main"}'
    headers = {**HOST, "X-GitHub-Event": "push", "X-GitHub-Delivery": "forged-2"}
    send = lambda content, **h: httpx.post("http://caddy/api/webhook", content=content, headers={**headers, **h}).status_code
    assert send(body) == 401
    assert send(body + b" ", **{"X-Hub-Signature-256": crypto.sign(body, SECRET)}) == 401  # changed after signing
    assert sql("select count(*) as n from webhook_deliveries where delivery_id like 'forged%%'")[0]["n"] == before == 0


def test_log_stream_is_live_and_resumes_after_a_refresh():
    app = make_app("q")
    d = queue(app)
    seen, last = [], None
    with visitor.stream("GET", f"/api/deployments/{d}/logs") as r:
        for line in r.iter_lines():
            if line.startswith("id: "):
                last = line[4:]
            if line.startswith("data: "):
                seen.append(json.loads(line[6:])["line"])
                if len(seen) == 5:
                    break  # the browser goes away mid-build
    assert row(d)["status"] in ("building", "checking"), "lines should arrive while the build is running"
    live(d)
    with visitor.stream("GET", f"/api/deployments/{d}/logs", headers={"Last-Event-ID": last}) as r:
        for line in r.iter_lines():
            if line.startswith("data: "):
                seen.append(json.loads(line[6:])["line"])
                if seen[-1].startswith("Live."):
                    break
    expected = log(d)
    assert seen == expected[: len(seen)], "no line lost or repeated"


def test_log_has_a_size_limit():
    fresh = uuid.uuid4().hex  # or Docker's cache would skip the noisy step
    dockerfile = f"FROM python:3.13-alpine\nRUN echo {fresh} && python -c \"[print('x' * 1000) for _ in range(1500)]\"\nWORKDIR /app\nCOPY . .\nCMD [\"python\", \"-u\", \"app.py\"]\n"
    d = queue(make_app("d2", {"Dockerfile": dockerfile}))
    live(d)
    size = sql("select sum(octet_length(line)) as n from log_lines where deployment_id = %s", d)[0]["n"]
    assert 90_000 < size < 105_000
    assert any("Log limit" in line for line in log(d)) and any(line.startswith("Live.") for line in log(d))


def test_api_container_has_no_docker_or_caddy_access():
    api = engine._call("GET", "/containers/json", params=engine._filters("api")).json()[0]["Id"]
    info = engine.inspect_container(api)
    assert not [m for m in info["Mounts"] if "docker.sock" in m["Source"] or "caddy" in m.get("Name", "")]
    assert not [e for e in info["Config"]["Env"] if "PRIVATE" in e]
    assert info["Config"]["User"] == "10001"
