"""Start an immutable Treffuno production release on the configured Linux VPS."""

import argparse
import json
import re
import subprocess
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
DIGEST = re.compile(r"^[^\s@]+@sha256:[0-9a-f]{64}$")
IMAGE_SERVICES = ("backend", "frontend")


def run(args, **kwargs):
    return subprocess.run(args, cwd=ROOT, check=True, **kwargs)


def writer_args(config):
    return ["docker", "compose", "-p", "treffuno-production",
            "--env-file", str(config.resolve()), "-f", str(ROOT / "compose.production.yaml")]


def validate(config):
    rendered = run([*writer_args(config), "config", "--format", "json"], capture_output=True, text=True)
    model = json.loads(rendered.stdout)
    services = model["services"]
    for name in IMAGE_SERVICES:
        if not DIGEST.fullmatch(services[name]["image"]):
            raise SystemExit(f"{name} requires a repository image digest")
    for name, service in services.items():
        for port in service.get("ports", []):
            if name != "gateway" or port.get("host_ip") != "127.0.0.1":
                raise SystemExit("Unexpected published port")
        if service.get("build") or name == "mailpit":
            raise SystemExit("Production must use runtime images and private mail configuration")
    frontend = services["frontend"]
    if frontend["environment"].get("TREFFUNO_PUBLICATION") == "1":
        mount = next(item for item in frontend["volumes"] if item["target"] == "/run/treffuno-legal")
        documents = Path(mount["source"])
        for locale in ("de", "en"):
            for name in ("legal", "privacy"):
                document = documents / f"{locale}-{name}.txt"
                if not document.is_file() or not document.read_text(encoding="utf-8").strip():
                    raise SystemExit(f"Approved document missing: {document.name}")
    return {name:services[name]["image"] for name in IMAGE_SERVICES}


def apply(config, port):
    images = validate(config)
    dc = writer_args(config)
    run([*dc, "pull"])
    run([*dc, "up", "-d", "--wait", "db", "valkey"])
    run([*dc, "run", "--rm", "--no-deps", "backend", "uv", "run", "--no-sync",
         "python", "manage.py", "check", "--deploy", "--fail-level", "ERROR"])
    run([*dc, "run", "--rm", "--no-deps", "backend", "uv", "run", "--no-sync",
         "python", "manage.py", "migrate", "--noinput"])
    run([*dc, "up", "-d", "--wait"])
    run([*dc, "up", "-d", "--no-deps", "--force-recreate", "--wait", "gateway"])
    with urlopen(f"http://127.0.0.1:{port}/health/ready/", timeout=8) as response:
        if response.status != 200:
            raise SystemExit("Treffuno gateway failed readiness")
    for name, image in images.items():
        print(f"{name}: {image}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("validate", "apply"))
    parser.add_argument("configuration", type=Path)
    parser.add_argument("--port", type=int, default=18091)
    args = parser.parse_args()
    if args.command == "validate":
        validate(args.configuration)
        print("Production Compose configuration validated.")
    else:
        apply(args.configuration, args.port)
