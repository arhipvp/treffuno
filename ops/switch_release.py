"""Switch retained Treffuno images after an explicit schema compatibility check."""

import argparse
import json
from pathlib import Path

import release
import runtime


def replace_environment(path, content):
    temporary = path.with_suffix(".switch")
    temporary.write_text(content, encoding="utf-8")
    temporary.chmod(0o600)
    temporary.replace(path)


def switch(configuration, direction, schema_compatible):
    if not schema_compatible:
        raise ValueError("Review migration compatibility before switching retained images")
    configuration = Path(configuration).resolve()
    if configuration.name != "release.env":
        raise ValueError("Switch only the active release.env")
    private = configuration.parent
    name = "previous-release" if direction == "previous" else "rollback-return"
    with runtime.operation_lock(configuration):
        desired = json.loads((private / (name + ".json")).read_text())
        sha = desired["sha"]
        if not runtime.SHA.fullmatch(sha):
            raise ValueError("Invalid retained release")
        release_directory = Path("/opt/treffuno/releases") / sha
        bootstrap_directory = Path("/opt/treffuno") / ("closed-bootstrap-" + sha)
        target = Path(desired.get("deployment_directory", release_directory))
        if not target.is_dir() or target.resolve() not in {release_directory, bootstrap_directory}:
            raise ValueError("The retained deployment files are unavailable")
        runtime.ROOT = target
        source = private / (name + ".env")
        images, data_profile = release.resolve_configuration(source)
        if images != desired["images"] or data_profile != desired.get("data_profile", "closed"):
            raise ValueError("Retained configuration does not match its receipt")
        current = json.loads((private / "release.json").read_text())
        if data_profile != current.get("data_profile", "closed"):
            raise ValueError("Image rollback must keep the active data profile")
        changed = current["sha"] != sha or current["images"] != desired["images"]
        original = configuration.read_text(encoding="utf-8")
        if direction == "previous" and changed:
            runtime.write_json(private / "rollback-return.json", current)
            replace_environment(private / "rollback-return.env", original)
        replace_environment(configuration, source.read_text(encoding="utf-8"))
        try:
            release.apply(configuration, 18091, sha, migrate=False, locked=True, cached=True)
        except BaseException:
            replace_environment(configuration, original)
            raise
        if changed:
            replace_environment(private / "previous-release.env", original)
        link = Path("/opt/treffuno/.current-next")
        link.unlink(missing_ok=True)
        link.symlink_to(target, target_is_directory=True)
        link.replace("/opt/treffuno/current")
        print(json.dumps({"active_sha":sha, "database_restored":False, "cached_images":True}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("configuration", type=Path)
    parser.add_argument("direction", choices=("previous", "return"))
    parser.add_argument("--schema-compatible", action="store_true")
    args = parser.parse_args()
    switch(args.configuration, args.direction, args.schema_compatible)
