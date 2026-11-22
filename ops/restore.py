"""Verify a decrypted Treffuno snapshot in a disposable, disconnected Compose project."""

import argparse
import json
import os
import shutil
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from runtime import DIGEST, ROOT, SHA, file_hash, operation_lock, read_env, receipt, run

UTC = timezone.utc


def extract_media(archive_path, target):
    with tarfile.open(archive_path) as archive:
        for member in archive:
            path = Path(member.name)
            if (
                not path.parts or path.parts[0] not in {"ready", "derivatives", "quarantine"}
                or path.is_absolute() or ".." in path.parts or not (member.isfile() or member.isdir())
            ):
                raise ValueError("Unexpected media archive member")
            destination = target / path
            if member.isdir():
                destination.mkdir(parents=True, exist_ok=True)
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                with destination.open("wb") as output:
                    shutil.copyfileobj(archive.extractfile(member), output)
    for directory in ("ready", "derivatives", "quarantine", "exports"):
        (target / directory).mkdir(exist_ok=True)
    # Runtime UID owns only the isolated restored tree.
    for path in (target, *target.rglob("*")):
        os.chown(path, 10001, 10001)


def verify(configuration, snapshot, ledgers):
    started = time.monotonic()
    snapshot, ledgers = snapshot.resolve(), ledgers.resolve()
    manifest = json.loads((snapshot / "manifest.json").read_text())
    if not SHA.fullmatch(manifest["release"]) or not DIGEST.fullmatch(manifest["images"]["backend"]):
        raise ValueError("Invalid snapshot release identity")
    for name, expected in manifest["sha256"].items():
        if Path(name).name != name:
            raise ValueError("Unexpected snapshot path")
        if file_hash(snapshot / name) != expected:
            raise ValueError("Snapshot checksum mismatch")
    with operation_lock(configuration):
        with tempfile.TemporaryDirectory(prefix="treffuno-restore-") as temporary:
            root = Path(temporary)
            media = root / "media"
            media.mkdir()
            extract_media(snapshot / "private-media.tar", media)
            environment = {**os.environ, **read_env(configuration),
                           "TREFFUNO_BACKEND_IMAGE":manifest["images"]["backend"],
                           "TREFFUNO_RESTORE_MEDIA":str(media),
                           "TREFFUNO_RESTORE_LEDGERS":str(ledgers)}
            dc = ["docker", "compose", "-p", "treffuno-restore", "-f", ROOT / "compose.restore.yaml"]
            try:
                run([*dc, "up", "-d", "--wait", "db", "valkey"], env=environment)
                with (snapshot / "postgres.dump").open("rb") as stream:
                    run([*dc, "exec", "-T", "db", "pg_restore", "-U", "treffuno", "--exit-on-error",
                         "--no-owner", "-d", "treffuno_restore"], stdin=stream, env=environment)
                script = "uv run --no-sync python manage.py migrate --noinput"
                for kind in ("account", "measurement", "suppression"):
                    if not (ledgers / (kind + "-erasures.jsonl")).is_file():
                        raise ValueError("The current independent erasure ledger is missing")
                    script += " && uv run --no-sync python manage.py " + kind + "_erasures replay < /ledgers/" + kind + "-erasures.jsonl"
                script += " && uv run --no-sync python manage.py verify_restored"
                output = run([*dc, "run", "--rm", "--no-deps", "-T", "backend", "sh", "-ec", script],
                             env=environment, capture_output=True, text=True)
                verification = json.loads(output.stdout.strip().splitlines()[-1])
                result = {"verified_at":datetime.now(UTC).isoformat(), "source_sha":manifest["release"],
                          "duration_seconds":round(time.monotonic() - started, 2), **verification}
                receipt(configuration, "restore", result)
                print(json.dumps(result))
            finally:
                run([*dc, "down", "--volumes", "--remove-orphans"], env=environment)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("configuration", type=Path)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("ledgers", type=Path)
    options = parser.parse_args()
    verify(options.configuration, options.snapshot, options.ledgers)
