"""Validate and deploy only immutable Treffuno runtime releases."""

import argparse
import contextlib
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen

import runtime
from runtime import DIGEST, SHA, compose, model, operation_lock, receipt, run

IMAGE_SERVICES = ("backend", "frontend")
DATA_VOLUMES = ("postgres-data", "valkey-data", "media-quarantine", "media-ready",
                "media-derivatives", "exports")
UTC = timezone.utc


def writer_args(config):
    from runtime import ROOT

    return ["docker", "compose", "-p", "treffuno-production", "--env-file", str(Path(config).resolve()),
            "-f", str(ROOT / "compose.production.yaml")]


def resolve_configuration(config):
    values = model(config)
    services = values["services"]
    for name in IMAGE_SERVICES:
        if not DIGEST.fullmatch(services[name]["image"]):
            raise SystemExit(f"{name} requires a repository image digest")
    for name, service in services.items():
        for port in service.get("ports", []):
            if name != "gateway" or port.get("host_ip") != "127.0.0.1":
                raise SystemExit("Unexpected published port")
        if service.get("build") or name == "mailpit":
            raise SystemExit("Production must use runtime images and a configured SMTP relay")
    backend_env = services["backend"]["environment"]
    frontend = services["frontend"]
    opening = (backend_env.get("REGISTRATION_ENABLED") == "1"
               or frontend["environment"].get("TREFFUNO_PUBLICATION") == "1")
    volume_names = tuple(values["volumes"][name]["name"] for name in DATA_VOLUMES)
    data_profile = next((profile for profile, suffix in (("closed", ""), ("live", "-live"))
                         if volume_names == tuple(f"treffuno-production{suffix}_{name}" for name in DATA_VOLUMES)),
                        None)
    if data_profile is None:
        raise SystemExit("Treffuno data volumes must all belong to the same supported profile")
    if opening:
        if data_profile != "live" or backend_env.get("CLOSED_ACCEPTANCE") == "1":
            raise SystemExit("Public access requires the live data profile and closed acceptance disabled")
        mount = next(item for item in frontend["volumes"] if item["target"] == "/run/treffuno-legal")
        documents = Path(mount["source"])
        for locale in ("de", "en"):
            for name in ("legal", "privacy"):
                document = documents / f"{locale}-{name}.txt"
                content = document.read_text(encoding="utf-8").strip() if document.is_file() else ""
                if not content or content.upper().startswith(("DRAFT", "ENTWURF")):
                    raise SystemExit(f"Approved document missing: {document.name}")
    return {name:services[name]["image"] for name in IMAGE_SERVICES}, data_profile


def validate(config):
    return resolve_configuration(config)[0]


def apply(config, port, sha, migrate=True, *, locked=False, cached=False):
    if not SHA.fullmatch(sha):
        raise SystemExit("A full release SHA is required")
    with contextlib.nullcontext() if locked else operation_lock(config):
        images, data_profile = resolve_configuration(config)
        state_path = Path(config).resolve().parent / "release.json"
        previous = json.loads(state_path.read_text()) if state_path.exists() else None
        if previous and previous.get("data_profile", "closed") == "live" and data_profile != "live":
            raise SystemExit("An active live release cannot switch back to the closed data profile")
        if not cached:
            compose(config, "pull")
        for component, image in images.items():
            label = run(["docker", "image", "inspect", image,
                         "--format", '{{index .Config.Labels "org.opencontainers.image.revision"}}'],
                        capture_output=True, text=True).stdout.strip()
            if label != sha:
                raise SystemExit(f"Runtime revision mismatch for {component}")
        compose(config, "up", "-d", "--wait", "db", "valkey")
        compose(config, "run", "--rm", "--no-deps", "backend", "uv", "run", "--no-sync",
                "python", "manage.py", "check", "--deploy", "--fail-level", "ERROR")
        if migrate:
            compose(config, "run", "--rm", "--no-deps", "backend", "uv", "run", "--no-sync",
                    "python", "manage.py", "migrate", "--noinput")
        compose(config, "up", "-d", "--wait")
        compose(config, "up", "-d", "--no-deps", "--force-recreate", "--wait", "gateway")
        with urlopen(f"http://127.0.0.1:{port}/health/ready/", timeout=8) as response:
            if response.status != 200:
                raise SystemExit("Treffuno gateway failed readiness")
        if previous and (previous["sha"] != sha or previous["images"] != images
                         or previous.get("data_profile", "closed") != data_profile):
            receipt(config, "previous-release", previous)
        result = {"sha":sha, "images":images, "verified_at":datetime.now(UTC).isoformat(),
                  "migration_applied":migrate, "deployment_directory":str(runtime.ROOT),
                  "data_profile": data_profile}
        receipt(config, "release", result)
        print(json.dumps(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("validate", "apply"))
    parser.add_argument("configuration", type=Path)
    parser.add_argument("--port", type=int, default=18091)
    parser.add_argument("--sha")
    parser.add_argument("--skip-migration", action="store_true")
    parser.add_argument("--cached", action="store_true", help="Use locally retained immutable images without registry access")
    args = parser.parse_args()
    if args.command == "validate":
        validate(args.configuration)
        print("Production Compose configuration validated.")
    elif not args.sha:
        parser.error("--sha is required for a release")
    else:
        apply(args.configuration, args.port, args.sha, migrate=not args.skip_migration, cached=args.cached)
