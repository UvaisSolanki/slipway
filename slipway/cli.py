"""Commands, run inside the worker container: python -m slipway.cli --help"""
import argparse
import tempfile
import threading
import time
from pathlib import Path

from . import build, config, engine, sample


def run(args):
    never, stamp = threading.Event(), int(time.time())
    tag = f"{config.INSTANCE}/{args.name}:{stamp}"
    with tempfile.TemporaryDirectory() as tmp:
        sha, message = build.checkout(args.repo, args.ref, Path(tmp), print, never)
        print(f"Building {sha[:7]} {message}")
        build.build(Path(tmp), tag, args.name, stamp, print, never)
    name = f"{engine.network_name(args.name)}-{stamp}"
    engine.run_app(name=name, image=tag, slug=args.name, deployment=stamp,
                   network=engine.ensure_network(args.name), port=args.port, env={})
    time.sleep(1)
    print(*engine.tail(name), sep="\n")
    host = engine.inspect_container(name)["HostConfig"]
    print(f"{name}: memory={host['Memory'] >> 20}MB cpus={host['NanoCpus'] / 1e9} pids={host['PidsLimit']}")


def push_sample(args):
    files = {"version.txt": args.version + "\n"}
    if args.broken:
        files["app.py"] = "raise SystemExit('this version is broken on purpose')\n"
    url, sha = sample.push(args.name, args.message or f"Release version {args.version}", files)
    print(url, sha)


def main():
    parser = argparse.ArgumentParser(prog="slipway")
    sub = parser.add_subparsers(required=True)
    p = sub.add_parser("run", help="build a repo and run it with limits")
    p.add_argument("--repo", required=True)
    p.add_argument("--ref", default="main")
    p.add_argument("--name", default="hello")
    p.add_argument("--port", type=int, default=8080)
    p.set_defaults(func=run)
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
