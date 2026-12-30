"""Verify a complete archive and seal each run as a dated manifest and summary."""
import argparse
from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
from tempfile import NamedTemporaryFile

if __package__:
    from .plan import audit, require
else:
    from plan import audit, require


def publish(path, raw, lock):
    """Publish without replacing another file. An identical repeat is harmless."""
    require(not path.is_symlink())
    if not path.exists():
        # Hard link within one APFS directory, after flushing the temporary file.
        with NamedTemporaryFile(dir=path.parent) as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
            os.fchmod(f.fileno(), 0o444)
            os.link(f.name, path)
    require(path.is_file() and path.read_bytes() == raw)
    require(path.stat().st_mode & 0o222 == 0)
    if lock:
        state = path.stat().st_flags
        if not state & stat.UF_IMMUTABLE:
            os.chflags(path, state | stat.UF_IMMUTABLE)
        require(path.stat().st_flags & stat.UF_IMMUTABLE)


def prepare(lines, start, end, status):
    require(0 <= start < end <= len(lines) and (end - start <= 1000 or (status.get("full") and status.get("target")==end)))
    require(status["stage"] == "complete" and status["failed"] == 0)
    matched = status.get("skipped", 0)
    require(start <= matched < end and matched + status["total"] == end)
    rows = [json.loads(line) for line in lines[start:end]]
    tail = rows[matched-start:]
    require(len(tail) == status["photos"] + status["videos"])
    require(sum(r["kind"] == "video" for r in tail) == status["videos"])
    require(sum(r["live"] for r in tail) == status["live"])
    files = [f for row in rows for f in row["files"]]
    if matched == start:
        require(len(files) == status["files"])
        require(sum(f["bytes"] for f in files) == status["bytes"])
    stamp = datetime.fromisoformat(status["time"].replace("Z", "+00:00"))
    require(stamp.tzinfo is not None)
    local = stamp.astimezone().strftime("%Y-%m-%d_%H%M%S%z")
    key = f"{local}_{start+1:08d}-{end:08d}"
    raw = b"".join(lines[start:end])
    result = dict(completed=status["time"], first_index=start+1, last_index=end,
                  matched=matched, skipped=matched, exported=end-matched,
                  previously_completed_in_run=matched-start, failed=status["failed"],
                  requests=status.get("requests"), retries=status["retries"],
                  files=len(files), photos=sum(r["kind"] == "photo" for r in rows),
                  videos=sum(r["kind"] == "video" for r in rows),
                  live_photos=sum(r["live"] for r in rows),
                  bytes=sum(f["bytes"] for f in files),
                  manifest_sha256=hashlib.sha256(raw).hexdigest())
    return key, raw, result


def seal(root, runs, lock=False):
    require(runs and not root.is_symlink() and root.resolve() == root.absolute())
    manifest = root / "manifest.jsonl"
    require(not manifest.is_symlink() and manifest.is_file())
    with manifest.open("rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _, checked = audit(root, runs[-1][0])
        require(checked["count_ok"] and not checked["untracked"] and not checked["repair_assets"])
        lines = handle.readlines()
        history = root / "Manifests"
        require(not history.is_symlink())
        history.mkdir(exist_ok=True)
        start = 0
        # No gaps or edits in any previously published range.
        for path in sorted(history.glob("*.jsonl"), key=lambda p: p.stem.split("_")[-1]):
            require(path.is_file() and not path.is_symlink())
            first, last = map(int, path.stem.split("_")[-1].split("-"))
            require(first == start+1 and first <= last <= len(lines))
            raw = b"".join(lines[start:last])
            require(path.read_bytes() == raw)
            summary = path.with_suffix(".json")
            if not summary.exists():
                # A crash between the two publishes can be recovered on retry.
                require(any(end == last for end, _ in runs))
                break
            require(not summary.is_symlink())
            require(json.loads(summary.read_bytes())["manifest_sha256"] ==
                    hashlib.sha256(raw).hexdigest())
            start = last
        todo = []
        for end, status in runs:
            if end <= start:
                continue
            todo.append(prepare(lines, start, end, status))
            start = end
        require(start == len(lines))
        for key, raw, stats in todo:
            publish(history / (key+".jsonl"), raw, lock)
            data = (json.dumps(stats, sort_keys=True, indent=2)+"\n").encode()
            publish(history / (key+".json"), data, lock)
        print(json.dumps(dict(checked, sealed=len(todo))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--run", action="append", required=True, nargs=2,
                        metavar=("TARGET", "STATUS"))
    parser.add_argument("--lock", action="store_true", help="set macOS user immutable flags")
    args = parser.parse_args()
    try:
        runs = [(int(end), json.loads(Path(status).read_bytes())) for end, status in args.run]
        seal(args.archive, runs, args.lock)
    except (ValueError, TypeError, KeyError, OSError, AttributeError, OverflowError) as exc:
        print("Snapshot stopped:", type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
