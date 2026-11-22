"""Read-only health and receipt probe for independent external monitoring."""

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen


def probe(urls, receipts=None):
    result = {"checked_at":datetime.now(timezone.utc).isoformat(), "healthy":True, "checks":{}}
    for name, url in urls.items():
        try:
            with urlopen(url, timeout=8) as response:
                result["checks"][name] = response.status == 200
        except Exception:
            result["checks"][name] = False
        result["healthy"] = result["healthy"] and result["checks"][name]
    if receipts:
        for name, hours in (("backup", 26), ("ledgers", 0.1), ("restore", 31 * 24)):
            try:
                value = json.loads((Path(receipts) / (name + ".json")).read_text())
                at = datetime.fromisoformat(value["verified_at"])
                fresh = (datetime.now(timezone.utc) - at).total_seconds() < hours * 3600
            except (OSError, ValueError, KeyError):
                fresh = False
            result["checks"][name] = fresh
            result["healthy"] = result["healthy"] and fresh
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", default="http://127.0.0.1:18091")
    parser.add_argument("--receipts", type=Path)
    args = parser.parse_args()
    value = probe({"landing":args.origin + "/de", "ready":args.origin + "/health/ready/"}, args.receipts)
    print(json.dumps(value))
    raise SystemExit(0 if value["healthy"] else 1)
