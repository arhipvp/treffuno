"""Restore a synthetic test snapshot to a temporary database and private directory."""

import os
import subprocess
import tempfile
import uuid

from dev import ROOT, compose


def transfer(args, **streams):
    subprocess.run(
        ["docker", "compose", "-p", "treffuno-test", "-f", str(ROOT / "compose.yaml"), *args],
        cwd=ROOT,
        env={**os.environ, "APP_ENV": "test", "APP_PORT": "18090"},
        check=True,
        **streams,
    )


def main():
    suffix = uuid.uuid4().hex
    database = "restore_s06_" + suffix
    directory = "/tmp/" + database
    # Database and files are captured while application writers are stopped.
    compose(True, "stop", "gateway", "scheduler", "backend", "worker", "realtime", "media", "notifications", "data_rights", "measurement")
    try:
        compose(True, "run", "--rm", "--no-deps", "backend", "uv", "run", "--no-sync",
                "python", "manage.py", "smoke_erasure", "prepare")
        with tempfile.TemporaryFile() as snapshot:
            transfer(["exec", "-T", "db", "pg_dump", "-U", "local", "-Fc", "treffuno"], stdout=snapshot)
            compose(True, "exec", "-T", "db", "createdb", "-U", "local", database)
            try:
                snapshot.seek(0)
                transfer(
                    ["exec", "-T", "db", "pg_restore", "-U", "local", "--exit-on-error", "-d", database],
                    stdin=snapshot,
                )
                # Only this temporary backend sees the restored file tree and restored database.
                compose(
                    True, "run", "--rm", "--no-deps",
                    "-e", "POSTGRES_DB=" + database,
                    "-e", "PRIVATE_STORAGE_ROOT=" + directory,
                    "backend", "sh", "-ec",
                    'mkdir "$PRIVATE_STORAGE_ROOT" '
                    '&& tar -C /media/private -cf /tmp/media.tar quarantine ready derivatives '
                    '&& tar -C "$PRIVATE_STORAGE_ROOT" -xf /tmp/media.tar '
                    '&& uv run --no-sync python manage.py smoke_erasure restore '
                    '&& uv run --no-sync python manage.py smoke_media --persistence',
                )
            finally:
                compose(True, "exec", "-T", "db", "dropdb", "-U", "local", database)
    finally:
        try:
            compose(True, "run", "--rm", "--no-deps", "backend", "uv", "run", "--no-sync",
                    "python", "manage.py", "smoke_erasure", "clean")
        finally:
            compose(True, "up", "-d", "--wait")


if __name__ == "__main__":
    main()
