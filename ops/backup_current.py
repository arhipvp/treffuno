"""Back up exactly the release recorded after a successful deployment."""

import json
import subprocess
import sys
from pathlib import Path

private = Path("/srv/treffuno-secrets")
record = json.loads((private / "release.json").read_text())
subprocess.run([sys.executable, str(Path(__file__).with_name("backup.py")),
                str(private / "release.env"), record["sha"]], check=True)
