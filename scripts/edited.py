"""Release a checked edit export or audit all saved renditions. Print totals only."""
import argparse
from collections import Counter
import datetime
import fcntl
import hashlib
import json
from pathlib import Path
import re
import sys

if __package__:
    from .plan import intact, require
else:
    from plan import intact, require


def allow(build, expected):
    data = read(build / "status.json")
    counts = data["editStats"]
    require(data.get("edited") is True and data["stage"] == "edited-ready")
    require(0 < expected == data["target"] == data["total"] <= data["available"])
    require(counts.get("photoItems", 0) + counts.get("videoItems", 0) == expected)
    require(data["requests"] == data["failed"] == data["archived"] == 0)
    require(not (build / "STOP").exists())
    (build / "GO").touch(mode=0o600, exist_ok=False)


def read(path):
    require(path.is_file() and not path.is_symlink())
    return json.loads(path.read_bytes())


def lines(path):
    require(path.is_file() and not path.is_symlink())
    with path.open("rb") as stream:
        for raw in stream:
            require(raw.endswith(b"\n"))
            yield json.loads(raw)


def validate(row):
    key = row["key"]
    require(row["type"] in (5, 6, 10))
    require(re.fullmatch("[a-f0-9]{64}-" + str(row["type"]), key))
    require(re.fullmatch(key + r"\.[a-z0-9]{1,12}", row["file"]))
    require(row["id"] and row["bytes"] > 0 and re.fullmatch("[a-f0-9]{64}", row["sha256"]))
    require(row["source"] in ("fullSize", "currentImage", "currentMovie"))
    return key


def verify_run(run, files, expected):
    require(run.is_dir() and not run.is_symlink())
    summary = read(run / "summary.json")
    for name, field in (("items.jsonl", "itemsSHA256"), ("albums.json", "albumsSHA256")):
        p = run / name
        require(p.is_file() and not p.is_symlink())
        require(hashlib.sha256(p.read_bytes()).hexdigest() == summary[field])
    albums = {r["id"]: r["archivedMembers"] for r in read(run / "albums.json")}
    members, states, seen, linked = Counter(), Counter(), set(), set()
    for row in lines(run / "items.jsonl"):
        require(row["id"] not in seen and row["kind"] in ("photo", "video"))
        seen.add(row["id"])
        require(row["state"] in ("skipped", "failed", "exported"))
        states[row["state"]] += 1
        members.update(row["albumIDs"])
        require(isinstance(row["keywords"], list) and isinstance(row["favorite"], bool))
        require(isinstance(row["caption"], str) and isinstance(row["originalFiles"], list))
        types = set()
        for entry in row["files"]:
            key = validate(entry)
            require(key == row["version"] + "-" + str(entry["type"]))
            require(files.get(key) == entry and entry["id"] == row["id"])
            require(entry["created"] == row["created"] and key not in linked)
            types.add(entry["type"])
            linked.add(key)
        if row["state"] != "failed":
            require(not row["error"] and (6 if row["kind"] == "video" else 5) in types)
    require(len(seen) == expected == summary["target"] and dict(members) == albums)
    for state in ("exported", "skipped", "failed"):
        require(states[state] == summary[state])
    return dict(items=len(seen), current_files=len(linked), albums=len(albums),
                skipped=states["skipped"], exported=states["exported"], failed=states["failed"])


def audit(archive, expected):
    require(archive.resolve() == archive.absolute())
    root = archive / "Edited"
    runs = root / "Manifests"
    require(root.is_dir() and not root.is_symlink() and not runs.is_symlink())
    anchor = archive / "manifest.jsonl"
    require(anchor.is_file() and not anchor.is_symlink())
    with anchor.open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        status = read(root / "export-status.json")
        require(status["stage"] in ("complete", "incomplete") and status["target"] == expected)
        ledger = {}
        for row in lines(root / "manifest.jsonl"):
            key = validate(row)
            require(key not in ledger)
            ledger[key] = row
        run = max(p for p in runs.iterdir() if not p.name.startswith(".") and p.is_dir())
        totals = verify_run(run, ledger, expected)
        require(status["failed"] == totals["failed"] and status["archived"] + totals["failed"] == expected)
        names = {r["file"] for r in ledger.values()}
        extras = {p.name for p in root.iterdir()} - names - {
            ".DS_Store", "Manifests", "export-status.json", "manifest.jsonl", ".pending", "STOP"}
        totals.update(verified_files=0, verified_bytes=0, bad_files=0, date_errors=0,
                      undated=0, untracked=len(extras))
        for i, entry in enumerate(ledger.values(), 1):
            p = root / entry["file"]
            if not intact(p, entry):
                totals["bad_files"] += 1
                continue
            totals["verified_files"] += 1
            totals["verified_bytes"] += entry["bytes"]
            if entry["created"]:
                dt = datetime.datetime.fromisoformat(entry["created"].replace("Z", "+00:00"))
                require(dt.tzinfo is not None)
                sec = int(dt.timestamp())
                info = p.stat()
                if info.st_birthtime != sec or info.st_mtime_ns != sec * 10**9:
                    totals["date_errors"] += 1
            else:
                totals["undated"] += 1
            if i % 5000 == 0:
                print("Checked", i, "files", flush=True)
        return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--release", type=Path)
    group.add_argument("--audit", type=Path)
    parser.add_argument("--expected", type=int, required=True)
    args = parser.parse_args()
    try:
        if args.release:
            allow(args.release, args.expected)
            return 0
        stats = audit(args.audit, args.expected)
        print(json.dumps(stats, sort_keys=True))
        return int(any(stats[k] for k in ("failed", "bad_files", "date_errors", "untracked")))
    except (OSError, KeyError, TypeError, ValueError, OverflowError, AttributeError) as exc:
        print("Edited export check stopped", type(exc).__name__, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
