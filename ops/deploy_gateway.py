"""Restricted SSH entry point for the Treffuno main release workflow."""

import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

PRIVATE = Path("/srv/treffuno-secrets")
RELEASES = Path("/opt/treffuno/releases")
SHA = re.compile(r"[a-f0-9]{40}")
IMAGE = re.compile(r"ghcr\.io/arhipvp/treffuno-(backend|frontend)@sha256:[a-f0-9]{64}")
ALLOWED_FILES = {"compose.production.yaml", "compose.preview.yaml", "compose.restore.yaml"}


def unpack(encoded, directory, expected):
    raw = base64.b64decode(encoded, validate=True)
    if len(raw) > 2_000_000:
        raise ValueError("Release archive is too large")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        for member in archive.getmembers():
            path = Path(member.name)
            if (
                not member.isfile() or path.is_absolute() or ".." in path.parts
                or not (member.name in ALLOWED_FILES or (len(path.parts) == 2 and path.parts[0] == "ops"))
            ):
                raise ValueError("Unexpected release archive member")
            target = directory / path
            target.parent.mkdir(parents=True, exist_ok=True)
            source = archive.extractfile(member)
            content = source.read(2_000_001)
            digest = hashlib.sha1(f"blob {len(content)}\0".encode() + content).hexdigest()
            if expected.get(member.name) != digest:
                raise ValueError("Release content differs from the verified main tree")
            with target.open("wb") as stream:
                stream.write(content)


def github(path, token):
    request = Request("https://api.github.com/repos/arhipvp/treffuno/" + path,
                      headers={"Authorization":"Bearer " + token, "Accept":"application/vnd.github+json"})
    with urlopen(request, timeout=10) as response:
        return json.load(response)


def verify_manifest(raw, sha, images):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries = archive.infolist()
        if len(entries) != 1 or entries[0].filename != "release-manifest.json" or entries[0].file_size > 8192:
            raise ValueError("Unexpected CI manifest archive")
        value = json.loads(archive.read(entries[0]))
    if value != {"sha":sha, "images":images}:
        raise ValueError("Runtime images differ from the checked CI artifact")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def verify_artifact(run_id, token, sha, images):
    artifacts = github("actions/runs/" + run_id + "/artifacts", token)["artifacts"]
    entries = [row for row in artifacts if row["name"] == "treffuno-release" and not row["expired"]]
    if len(entries) != 1:
        raise ValueError("The checked CI release artifact is missing")
    request = Request("https://api.github.com/repos/arhipvp/treffuno/actions/artifacts/" + str(entries[0]["id"]) + "/zip",
                      headers={"Authorization":"Bearer " + token, "Accept":"application/vnd.github+json"})
    try:
        response = build_opener(NoRedirect()).open(request, timeout=15)
    except HTTPError as error:
        if error.code != 302:
            raise
        location = error.headers.get("Location", "")
        error.close()
        if not location.startswith("https://"):
            raise ValueError("Unexpected artifact download location")
        # Do not forward the repository credential to the signed blob URL.
        response = urlopen(location, timeout=15)
    with response:
        raw = response.read(65537)
    if len(raw) > 65536:
        raise ValueError("The release manifest archive is too large")
    verify_manifest(raw, sha, images)


def main():
    if os.environ.get("SSH_ORIGINAL_COMMAND", "") not in ("", "release"):
        raise SystemExit("Only the Treffuno release protocol is accepted")
    request = json.loads(sys.stdin.buffer.read(3_000_001))
    if set(request) != {"sha", "images", "archive", "token", "run_id"}:
        raise SystemExit("Invalid release request")
    sha, token = request["sha"], request["token"]
    if not SHA.fullmatch(sha) or len(token) > 1024:
        raise SystemExit("Invalid release identity")
    if github("branches/main", token)["commit"]["sha"] != sha:
        raise SystemExit("The requested commit is no longer main")
    run_id = str(request["run_id"])
    if not run_id.isdigit():
        raise SystemExit("Invalid CI identity")
    workflow = github("actions/runs/" + run_id, token)
    if workflow["head_sha"] != sha or workflow["event"] != "push" or workflow["head_branch"] != "main":
        raise SystemExit("Unexpected CI revision")
    jobs = github("actions/runs/" + run_id + "/jobs", token)["jobs"]
    if not any(job["name"] == "verify" and job["conclusion"] == "success" for job in jobs):
        raise SystemExit("Main has not passed required checks")
    images = request["images"]
    if set(images) != {"backend", "frontend"}:
        raise SystemExit("Invalid runtime manifest")
    for component, image in images.items():
        match = IMAGE.fullmatch(image)
        if not match or match[1] != component:
            raise SystemExit("Unexpected runtime repository")
    verify_artifact(run_id, token, sha, images)
    RELEASES.mkdir(parents=True, exist_ok=True)
    tree = github("git/trees/" + sha + "?recursive=1", token)
    if tree.get("truncated"):
        raise SystemExit("Unable to verify the complete release tree")
    expected = {row["path"]:row["sha"] for row in tree["tree"] if row["type"] == "blob"}
    target = RELEASES / sha
    with tempfile.TemporaryDirectory(prefix=".treffuno-release-", dir=RELEASES) as staging:
        unpack(request["archive"], Path(staging), expected)
        if not target.exists():
            Path(staging).rename(target)
    # Load only the operations verified above against the current main tree.
    sys.path.insert(0, str(target / "ops"))
    from runtime import operation_lock
    from release import apply, validate

    configuration = PRIVATE / "release.env"
    with tempfile.TemporaryDirectory(prefix="treffuno-registry-") as credentials:
        env = {**os.environ, "DOCKER_CONFIG":credentials}
        subprocess.run(["docker", "login", "ghcr.io", "--username", "arhipvp", "--password-stdin"],
                       input=token.encode(), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        os.environ["DOCKER_CONFIG"] = credentials
        # Includes the env swap and current symlink: a snapshot must never resume
        # writers with an unrelated release configuration.
        with operation_lock(configuration):
            original = configuration.read_text(encoding="utf-8")
            lines = [line for line in original.splitlines()
                     if not line.startswith(("TREFFUNO_BACKEND_IMAGE=", "TREFFUNO_FRONTEND_IMAGE="))]
            lines.extend("TREFFUNO_" + key.upper() + "_IMAGE=" + value for key, value in images.items())
            temporary = configuration.with_suffix(".next")
            temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
            temporary.chmod(0o600)
            validate(temporary)
            previous = PRIVATE / "release.json"
            old = json.loads(previous.read_text()) if previous.exists() else None
            if old and (old["sha"] != sha or old["images"] != images):
                shutil.copyfile(configuration, PRIVATE / "previous-release.env")
            os.replace(temporary, configuration)
            apply(configuration, 18091, sha, locked=True)
            subprocess.run(["docker", "compose", "-p", "treffuno-production", "--env-file", str(configuration),
                            "-f", str(target / "compose.production.yaml"), "-f", str(target / "compose.preview.yaml"),
                            "up", "-d", "--no-deps", "preview"], env=env, check=True)
            current = Path("/opt/treffuno/current")
            replacement = current.with_name(".current-next")
            replacement.unlink(missing_ok=True)
            replacement.symlink_to(target, target_is_directory=True)
            replacement.replace(current)


if __name__ == "__main__":
    main()
