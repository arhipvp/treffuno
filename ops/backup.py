"""Capture consistent Treffuno data and upload to its independently managed restic repository."""

import argparse
import hashlib
import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from release import run, validate, writer_args

WRITERS = ("gateway", "scheduler", "worker", "realtime", "media", "notifications", "data_rights", "measurement", "backend")


def capture(config, target, sha):
    images = validate(config)
    compose = writer_args(config)
    run([*compose, "stop", *WRITERS])
    try:
        with (target / "postgres.dump").open("wb") as output:
            run([*compose, "exec", "-T", "db", "pg_dump", "-U", "treffuno", "-Fc", "treffuno"], stdout=output)
        with (target / "private-media.tar").open("wb") as output:
            run([*compose, "run", "-T", "--no-deps", "--rm", "backend",
                 "tar", "-C", "/media/private", "-cf", "-", "quarantine", "ready", "derivatives"], stdout=output)
        for kind in ("account", "measurement"):
            with (target / (kind + "-erasures.jsonl")).open("wb") as output:
                run([*compose, "run", "-T", "--no-deps", "--rm", "backend",
                     "uv", "run", "--no-sync", "python", "manage.py", kind + "_erasures", "export"], stdout=output)
    finally:
        run([*compose, "up", "-d", "--wait"])
        run([*compose, "up", "-d", "--no-deps", "--force-recreate", "--wait", "gateway"])

    hashes = {}
    for file in target.iterdir():
        with file.open("rb") as stream:
            hashes[file.name] = hashlib.file_digest(stream, "sha256").hexdigest()
    (target / "manifest.json").write_text(json.dumps({
        "created_at": datetime.now(UTC).isoformat(), "release": sha, "images": images, "sha256": hashes,
    }, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("configuration", type=Path)
    parser.add_argument("release")
    options = parser.parse_args()
    if len(options.release) != 40 or any(char not in "0123456789abcdef" for char in options.release):
        parser.error("release must be the deployed SHA")
    if not os.getenv("RESTIC_REPOSITORY") or not os.getenv("RESTIC_PASSWORD_FILE"):
        parser.error("provide the dedicated independent Treffuno restic configuration")
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="treffuno-backup-") as temporary:
        target = Path(temporary)
        capture(options.configuration, target, options.release)
        run(["restic", "backup", "--tag", "treffuno", str(target)])
        run(["restic", "check"])


if __name__ == "__main__":
    main()
