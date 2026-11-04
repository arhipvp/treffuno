"""Isolated local/test lifecycle. Python 3.11+, Windows and Linux."""
import argparse
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def compose(test=False, *args, check=True, capture=False):
    env = {**os.environ, "APP_ENV": "test" if test else "development",
           "APP_PORT": "18090" if test else "8090"}
    return subprocess.run(
        ["docker", "compose", "-p", "treffuno-test" if test else "treffuno-local",
         "-f", str(ROOT / "compose.yaml"), *args], cwd=ROOT, env=env, check=check,
        stdout=subprocess.PIPE if capture else None, stderr=subprocess.STDOUT if capture else None,
        text=True,
    )


def up(test=False, build=True):
    if build:
        compose(test, "build", "backend")
        compose(test, "build", "frontend")
    compose(test, "up", "-d", "--wait", "db", "valkey", "mailpit")
    # Explicit migration step; never hidden in the web/worker entrypoint.
    compose(test, "run", "--rm", "--no-deps", "backend", "uv", "run", "--no-sync",
            "python", "manage.py", "migrate", "--noinput")
    compose(test, "up", "-d", "--wait")
    # Reload mounted configuration and resolve current application container IPs.
    compose(test, "up", "-d", "--no-deps", "--force-recreate", "--wait", "gateway")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["up", "down", "status"])
    parser.add_argument("--test", action="store_true")
    parser.add_argument("--no-build", action="store_true")
    args = parser.parse_args()
    if args.command == "up":
        up(args.test, not args.no_build)
    elif args.command == "down":
        compose(args.test, "down", "--remove-orphans")  # Preserve all named data volumes.
    else:
        compose(args.test, "ps")


if __name__ == "__main__":
    main()
