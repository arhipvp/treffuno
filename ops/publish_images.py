"""Publish tested main runtime images and emit an immutable release manifest."""

import json
import os
import subprocess
from pathlib import Path

from runtime import SHA

revision = os.environ["GITHUB_SHA"]
repository = os.environ["GITHUB_REPOSITORY"]
if not SHA.fullmatch(revision) or os.environ["GITHUB_REF"] != "refs/heads/main":
    raise SystemExit("Only the checked main revision can publish runtime images")

images = {}
for component in ("backend", "frontend"):
    name = "ghcr.io/" + repository.lower() + "-" + component
    tag = name + ":" + revision
    subprocess.run([
        "docker", "build", "--target", "runtime", "-f", component + "/Dockerfile",
        "--label", "org.opencontainers.image.source=https://github.com/" + repository,
        "--label", "org.opencontainers.image.revision=" + revision, "-t", tag, ".",
    ], check=True)
    subprocess.run(["docker", "push", tag], check=True)
    inspected = subprocess.check_output(["docker", "buildx", "imagetools", "inspect", tag], text=True)
    digest = next(line.split()[1] for line in inspected.splitlines() if line.startswith("Digest:"))
    images[component] = name + "@" + digest
Path("release-manifest.json").write_text(json.dumps({"sha":revision, "images":images}, indent=2), encoding="utf-8")
