"""Release a waiting writer after checking the authorized target against its status."""
import argparse
import json
from pathlib import Path


def allow(base, start, target):
    data = json.loads((base / "status.json").read_bytes())
    if (data["stage"] != "ready" or data["requests"] or data["failed"]
            or not 1 <= start < target
            or (target > start + 1000 and not (
                data.get("full") is True and data.get("target") == target
                and data.get("available", 0) >= target))
            or not start <= data["skipped"] < target
            or data["skipped"] + data["total"] != target
            or (base / "STOP").exists()):
        raise ValueError("Unexpected live counts or state")
    (base / "GO").touch(mode=0o600, exist_ok=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("start", type=int)
    parser.add_argument("target", type=int)
    args = parser.parse_args()
    allow(args.build, args.start, args.target)
