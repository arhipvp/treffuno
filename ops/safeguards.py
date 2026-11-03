"""Check tracked paths and accidental credentials without printing matched values."""
from pathlib import Path
import re
import subprocess

root = Path(__file__).resolve().parents[1]
paths = subprocess.check_output(["git", "ls-files", "-z"], cwd=root).decode().split("\0")
patterns = [r"gh[pousr]_[A-Za-z0-9]{30,}", r"github_pat_[A-Za-z0-9_]{40,}",
            r"AKIA[A-Z0-9]{16}", r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"]
for name in filter(None, paths):
    path = Path(name)
    assert not any(part in {".local", ".venv", "node_modules", ".next", "test-results"} for part in path.parts), name
    assert path.name != "AGENTS.md" and (not path.name.startswith(".env") or path.name == ".env.example"), name
    content = (root / path).read_text(encoding="utf-8")
    assert not any(re.search(pattern, content) for pattern in patterns), f"Credential pattern in {name}"
print("Tracked path and credential guards passed.")
