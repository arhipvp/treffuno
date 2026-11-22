"""Capture consistent Treffuno data and upload to its independently managed restic repository."""

import argparse
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from ledgers import capture as capture_ledgers
from release import validate, writer_args
from runtime import file_hash, operation_lock, read_env, receipt, run

UTC = timezone.utc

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
        capture_ledgers(config, target)
    finally:
        run([*compose, "up", "-d", "--wait"])
        run([*compose, "up", "-d", "--no-deps", "--force-recreate", "--wait", "gateway"])

    hashes = {}
    for file in target.iterdir():
        hashes[file.name] = file_hash(file)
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
    backup_environment = Path(options.configuration).resolve().parent / "backup.env"
    if backup_environment.is_file():
        os.environ.update(read_env(backup_environment))
    if not os.getenv("RESTIC_REPOSITORY") or not os.getenv("RESTIC_PASSWORD_FILE"):
        parser.error("provide the dedicated independent Treffuno restic configuration")
    os.umask(0o077)
    with operation_lock(options.configuration):
        with tempfile.TemporaryDirectory(prefix="treffuno-backup-") as temporary:
            target = Path(temporary)
            capture(options.configuration, target, options.release)
            run(["restic", "backup", "--json", "--tag", "treffuno-data", str(target)])
            run(["restic", "check"])
            run(["restic", "forget", "--tag", "treffuno-data", "--keep-within", "35d",
                 "--group-by", "tags", "--prune"])
            receipt(options.configuration, "backup", {
                "verified_at":datetime.now(UTC).isoformat(), "sha":options.release,
            })


if __name__ == "__main__":
    main()
