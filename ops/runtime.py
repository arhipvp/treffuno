"""Shared primitives for the Treffuno-only production operations."""

import contextlib
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIGEST = re.compile(r"^[^\s@]+@sha256:[0-9a-f]{64}$")
SHA = re.compile(r"^[0-9a-f]{40}$")
PROJECTS = {"treffuno-production", "treffuno-restore"}
WRITERS = ("gateway", "scheduler", "worker", "realtime", "media", "notifications",
           "data_rights", "measurement", "backend")


def run(args, **kwargs):
    return subprocess.run([str(part) for part in args], cwd=ROOT, check=True, **kwargs)


def read_env(path):
    values = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, separator, value = line.partition("=")
        if not separator or not re.fullmatch(r"[A-Z][A-Z0-9_]*", name):
            raise ValueError("Invalid private environment file")
        values[name] = value.strip().strip("'\"")
    return values


def compose(configuration, *args, project="treffuno-production", file=None, **kwargs):
    if project not in PROJECTS:
        raise ValueError("Unrecognised Treffuno project")
    return run(["docker", "compose", "-p", project, "--env-file", Path(configuration).resolve(),
                "-f", file or ROOT / "compose.production.yaml", *args], **kwargs)


def model(configuration):
    output = compose(configuration, "config", "--format", "json", capture_output=True, text=True)
    return json.loads(output.stdout)


@contextlib.contextmanager
def operation_lock(configuration):
    import fcntl

    target = Path(configuration).resolve().parent / "operation.lock"
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a") as stream:
        os.chmod(target, 0o600)
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def write_json(path, value):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=target.parent, delete=False, encoding="utf-8") as stream:
        temporary = Path(stream.name)
        json.dump(value, stream, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(temporary, 0o600)
    temporary.replace(target)


def receipt(configuration, name, values):
    write_json(Path(configuration).resolve().parent / (name + ".json"), values)


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while data := stream.read(1024 * 1024):
            digest.update(data)
    return digest.hexdigest()
