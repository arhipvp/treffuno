"""Persist the latest privacy ledgers outside the restorable database."""

import argparse
import hashlib
from datetime import datetime, timezone
from pathlib import Path

from runtime import compose, operation_lock, receipt

UTC = timezone.utc


def capture(configuration, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    checksums = {}
    for name in ("account", "measurement", "suppression"):
        output = compose(configuration, "run", "--rm", "--no-deps", "-T", "backend",
                         "uv", "run", "--no-sync", "python", "manage.py", name + "_erasures", "export",
                         capture_output=True)
        target = directory / (name + "-erasures.jsonl")
        temporary = target.with_suffix(".tmp")
        temporary.write_bytes(output.stdout)
        temporary.chmod(0o600)
        temporary.replace(target)
        checksums[target.name] = hashlib.sha256(output.stdout).hexdigest()
    receipt(configuration, "ledgers", {"verified_at":datetime.now(UTC).isoformat(), "sha256":checksums})
    return checksums


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("configuration", type=Path)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    with operation_lock(args.configuration):
        capture(args.configuration, args.directory)
