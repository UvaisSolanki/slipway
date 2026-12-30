"""Commands, run inside the worker container: python -m slipway.cli --help"""
import argparse
import time

from . import config, db, jobs, sample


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


def push_sample(args):
    files = {"version.txt": args.version + "\n"}
    if args.broken:
        files["app.py"] = "raise SystemExit('this version is broken on purpose')\n"
    url, sha = sample.push(args.name, args.message or f"Release version {args.version}", files)
    print(url, sha)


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
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
