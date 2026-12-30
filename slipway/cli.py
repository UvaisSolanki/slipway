"""Commands, run inside the worker container: python -m slipway.cli --help"""
import argparse
import json
import os
import secrets
import time
import uuid
from pathlib import Path

import httpx

from . import config, crypto, db, jobs, sample


def deploy(args):
    """Queue a deploy and follow its log until it ends."""
    if not config.repo_allowed(args.repo):
        raise SystemExit(f"{args.repo} is not in SLIPWAY_ALLOWED_REPOS")
    db.migrate()
    conn, seen = db.connect(), 0
    app = conn.execute(
        "insert into apps (slug, repo_url, branch, port, health_path) values (%s, %s, %s, %s, %s)"
        " on conflict (slug) do update set slug = excluded.slug returning id",
        (args.name, args.repo, args.ref, args.port, args.health)).fetchone()
    job = jobs.enqueue(conn, app["id"], trigger="command")
    while True:
        row = conn.execute("select status, error from deployments where id = %s", (job,)).fetchone()
        for line in conn.execute(
                "select id, line from log_lines where deployment_id = %s and id > %s order by id", (job, seen)):
            print(line["line"])
            seen = line["id"]
        if row["status"] not in ("queued", "building", "checking"):
            print(f"Deployment {job}: {row['status']}")
            raise SystemExit(row["status"] != "live")
        time.sleep(0.5)


def secrets_for(password: str) -> dict[str, str]:
    public, private = crypto.new_keypair()
    return {
        "POSTGRES_PASSWORD": secrets.token_hex(24),
        "SLIPWAY_ADMIN_PASSWORD_HASH": crypto.hash_password(password),
        "SLIPWAY_WEBHOOK_SECRET": secrets.token_hex(32),
        "SLIPWAY_SEAL_PUBLIC_KEY": public,
        "SLIPWAY_SEAL_PRIVATE_KEY": private,
    }


def init(args):
    """Write a .env with fresh secrets. Never replaces one that exists."""
    password = args.password or secrets.token_urlsafe(12)
    lines = "".join(f"{k}={v}\n" for k, v in secrets_for(password).items())
    if args.out == "-":
        print(lines, end="")
        return
    try:
        with open(Path(args.out) / ".env", "x", newline="\n") as f:
            f.write(lines + "# Comma separated. Only these repos can ever be built.\n"
                            "SLIPWAY_ALLOWED_REPOS=file:///repos/hello.git\n")
    except FileExistsError:
        raise SystemExit(".env already exists; nothing was changed")
    print(f"Wrote .env\nDashboard password (shown once): {password}")


def signed_push(repo: str, sha: str, message: str, secret: str, delivery: str | None = None, url="http://caddy") -> httpx.Response:
    """What GitHub sends for a push, signed the same way."""
    body = json.dumps({"ref": "refs/heads/main", "after": sha, "deleted": False,
                       "repository": {"clone_url": repo}, "head_commit": {"id": sha, "message": message}}).encode()
    return httpx.post(f"{url}/api/webhook", content=body, timeout=10, headers={
        "Host": "slipway.localhost", "Content-Type": "application/json", "X-GitHub-Event": "push",
        "X-GitHub-Delivery": delivery or str(uuid.uuid4()),
        "X-Hub-Signature-256": crypto.sign(body, secret)})


def push_sample(args):
    files = {"version.txt": args.version + "\n"}
    if args.broken:
        files["app.py"] = "raise SystemExit('this version is broken on purpose')\n"
    url, sha = sample.push(args.name, args.message or f"Release version {args.version}", files)
    print(url, sha)


def webhook(args):
    r = signed_push(args.repo, args.sha, args.message, os.environ["SLIPWAY_WEBHOOK_SECRET"])
    print(r.status_code, r.text)


def main():
    parser = argparse.ArgumentParser(prog="slipway")
    sub = parser.add_subparsers(required=True)
    p = sub.add_parser("deploy", help="deploy a repo and follow the log")
    p.add_argument("--repo", required=True)
    p.add_argument("--ref", default="main")
    p.add_argument("--name", default="hello")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--health", default="/health")
    p.set_defaults(func=deploy)
    p = sub.add_parser("push-sample", help="commit a new version of the sample app to a local repo")
    p.add_argument("--name", default="hello")
    p.add_argument("--version", default="1")
    p.add_argument("--message")
    p.add_argument("--broken", action="store_true", help="commit a version that crashes on start")
    p.set_defaults(func=push_sample)
    p = sub.add_parser("webhook", help="send the signed request GitHub sends for a push (run in the api container)")
    p.add_argument("--repo", default="file:///repos/hello.git")
    p.add_argument("--sha", required=True)
    p.add_argument("--message", default="")
    p.set_defaults(func=webhook)
    p = sub.add_parser("init", help="create .env with fresh secrets")
    p.add_argument("--out", default="/out", help="folder to write to, or - to print")
    p.add_argument("--password")
    p.set_defaults(func=init)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
