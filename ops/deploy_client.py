"""Send the checked main manifest through the restricted SSH release protocol."""

import base64
import io
import json
import os
import subprocess
import tarfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
archive_bytes = io.BytesIO()
with tarfile.open(fileobj=archive_bytes, mode="w:gz") as archive:
    files = [root / "compose.production.yaml", root / "compose.preview.yaml", root / "compose.restore.yaml",
             *sorted((root / "ops").glob("*"))]
    for file in files:
        if file.is_file() and file.suffix in {".py", ".conf", ".slice", ".service", ".timer", ".yaml", ".mjs"}:
            archive.add(file, arcname=file.relative_to(root), recursive=False)
manifest = json.loads((root / "release-manifest.json").read_text())
payload = {**manifest, "archive":base64.b64encode(archive_bytes.getvalue()).decode(),
           "token":os.environ["REGISTRY_TOKEN"], "run_id":os.environ["GITHUB_RUN_ID"]}
subprocess.run(["ssh", "-i", os.environ["TREFFUNO_DEPLOY_KEY"], "-o", "IdentitiesOnly=yes",
                "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10",
                os.environ["TREFFUNO_DEPLOY_HOST"], "release"], input=json.dumps(payload).encode(), check=True)
