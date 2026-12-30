"""Read-only archive audit and simulation. Print aggregate counts only."""
import argparse
from collections import Counter
import datetime
import hashlib
import json
import re
import sys
from pathlib import Path


def require(condition):
    if not condition:
        raise ValueError("Invalid archive or inventory")


def records(path):
    require(not path.is_symlink() and path.is_file())
    with path.open("rb") as stream:
        for line in stream:
            # Treat a torn final write as an interruption. Never discard a row.
            require(line.endswith(b"\n"))
            row = json.loads(line)
            require(isinstance(row["id"], str) and row["id"])
            require(row["kind"] in ("photo", "video") and type(row["live"]) is bool)
            require(isinstance(row["files"], list))
            yield row


def signature(row):
    """Compare resource sets without relying on filename, order, or date."""
    components = []
    for f in row["files"]:
        require(type(f["type"]) is int and f["type"] in (1, 2, 3, 4, 9))
        require(type(f["bytes"]) is int and f["bytes"] > 0)
        require(isinstance(f["contentType"], str) and f["contentType"])
        components.append((f["type"], f["contentType"], f["bytes"]))
    return row["kind"], row["live"], tuple(sorted(components))


def known_digests(row):
    result = Counter()
    for f in row["files"]:
        if f.get("sha256") is not None:
            require(re.fullmatch("[0-9a-f]{64}", f["sha256"]))
            result[f["type"], f["contentType"], f["sha256"]] += 1
    return result


def complete(row):
    require(row["kind"] in ("photo", "video") and type(row["live"]) is bool)
    require(isinstance(row["files"], list))
    for f in row["files"]:
        require(isinstance(f, dict) and type(f["type"]) is int)
    kinds = {f["type"] for f in row["files"]}
    return (not row.get("errors") and (1 if row["kind"] == "photo" else 2) in kinds
            and (not row["live"] or (row["kind"] == "photo" and 9 in kinds))
            and all(f.get("bytes") is not None for f in row["files"]))


def intact(file, info):
    require(not file.is_symlink())
    if not file.is_file() or file.stat().st_size != info["bytes"]:
        return False
    digest = hashlib.sha256()
    with file.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest() == info["sha256"]


def audit(root, expected):
    require(1 <= expected <= 99_999_999)
    folder = root / "Originals"
    require(not root.is_symlink() and not folder.is_symlink() and folder.is_dir())
    stats = dict(assets=0, verified_files=0, verified_bytes=0, repair_assets=0,
                 untracked=0, count_ok=False)
    index, names = {}, set()
    # Append order can differ from capture order for items imported later.
    for i, row in enumerate(records(root / "manifest.jsonl"), 1):
        require(i == row["index"] and row["id"] not in index)
        if row.get("undated") is True:
            require(row["created"] == "")
        else:
            date = datetime.datetime.fromisoformat(row["created"].replace("Z", "+00:00"))
            require(date.tzinfo is not None)
        good = complete(row) and row["errors"] == []
        sig = signature(row)
        for f in row["files"]:
            name = f["file"]
            require(re.fullmatch(r"Originals/[0-9]{4,8}-[0-9]{2}\.[a-z0-9]{1,12}", name))
            require(name not in names and re.fullmatch("[0-9a-f]{64}", f["sha256"]))
            names.add(name)
            if intact(root / name, f):
                stats["verified_files"] += 1
                stats["verified_bytes"] += f["bytes"]
            else:
                good = False
        stats["assets"] += 1
        stats["repair_assets"] += int(not good)
        index[row["id"]] = (sig, good, known_digests(row))
    stats["untracked"] = sum("Originals/" + f.name not in names
                             for f in folder.iterdir() if f.name != ".DS_Store")
    stats["count_ok"] = stats["assets"] == expected
    return index, stats


def compare(index, rows):
    counts = dict(skip=0, new=0, repair=0, review=0)
    seen = set()
    for row in rows:
        key = row["id"]
        require(isinstance(key, str) and key and key not in seen)
        seen.add(key)
        valid = complete(row)
        if valid:
            sig = signature(row)
            digests = known_digests(row)
        if key in index and not index[key][1]:
            action = "repair"
        elif not valid:
            action = "review"
        elif key not in index:
            action = "new"
        elif index[key][0] != sig or (digests - index[key][2]):
            action = "review"
        else:
            action = "skip"
        counts[action] += 1
    counts["archive_only"] = len(index.keys() - seen)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--expected", type=int, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--replay", action="store_true", help="simulate an unchanged inventory")
    mode.add_argument("--inventory", type=Path, help="compare a same-library JSONL snapshot")
    args = parser.parse_args()
    try:
        index, summary = audit(args.archive, args.expected)
        if args.replay or args.inventory:
            source = args.archive / "manifest.jsonl" if args.replay else args.inventory
            summary["replay" if args.replay else "comparison"] = compare(index, records(source))
        print(json.dumps(summary, sort_keys=True))
        return int(bool(summary["repair_assets"] or summary["untracked"] or not summary["count_ok"]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as error:
        print("Audit stopped:", type(error).__name__, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
