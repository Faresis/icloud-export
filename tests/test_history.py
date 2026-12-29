"""Synthetic runs on a disposable archive. No live PhotoKit calls."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from scripts.history import seal
from scripts.plan import audit


class HistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.media = self.root / "Originals"
        self.media.mkdir()
        self.history = self.root / "Manifests"
        self.log = self.root / "manifest.jsonl"
        self.lines = []
        self.runs = []
        for i in [1, 2]:
            raw = bytes([i]) * 80
            f = self.media / f"{i:04d}-01.bin"
            f.write_bytes(raw)
            part = dict(type=1, file="Originals/"+f.name, bytes=len(raw), contentType="public.data",
                        sha256=hashlib.sha256(raw).hexdigest())
            row = dict(index=i, id="example"+str(i), kind="photo", live=False, errors=[],
                       created=f"200{3-i}-01-01T00:00:00Z", files=[part])
            self.lines.append((json.dumps(row)+"\n").encode())
            self.runs.append((i, dict(stage="complete", time="2026-01-05T12:00:00Z",
                                      skipped=i-1, total=1, photos=1, videos=0, live=0,
                                      files=1, failed=0, retries=0, bytes=len(raw))))
        self.log.write_bytes(b"".join(self.lines))

    def test_separate_snapshots_one_media_folder(self):
        seal(self.root, self.runs)
        manifests = sorted(self.history.glob("*.jsonl"))
        self.assertEqual([p.read_bytes() for p in manifests], self.lines)
        self.assertTrue(all(p.stat().st_mode & 0o222 == 0 for p in manifests))
        summary = json.loads(manifests[1].with_suffix(".json").read_bytes())
        self.assertEqual((summary["matched"], summary["skipped"], summary["exported"]), (1,1,1))
        old = [(p.stat().st_ino,p.stat().st_mtime_ns) for p in manifests]
        seal(self.root, self.runs)
        self.assertEqual(old, [(p.stat().st_ino,p.stat().st_mtime_ns) for p in manifests])
        self.assertEqual(len(list(self.media.iterdir())), 2)

    def test_mismatched_status_prevents_publication(self):
        wrong = copy.deepcopy(self.runs)
        wrong[1][1]["bytes"] += 1
        with self.assertRaises(ValueError):
            seal(self.root, wrong)
        self.assertEqual(list(self.history.glob("*")), [])

    def test_skip_incomplete_run(self):
        self.runs[1][1]["stage"] = "stopped"
        with self.assertRaises(ValueError):
            seal(self.root, self.runs)

    def test_refuse_damaged_snapshot(self):
        seal(self.root, self.runs)
        item = next(self.history.glob("*.jsonl"))
        item.chmod(0o600)
        item.write_bytes(b"damaged")
        with self.assertRaises(ValueError):
            seal(self.root, self.runs)

    def test_unfinished_publication(self):
        seal(self.root, self.runs)
        summaries = sorted(self.history.glob("*.json"))
        summaries[-1].unlink()
        seal(self.root, self.runs[-1:])
        self.assertTrue(summaries[-1].is_file())

    def test_bad_archive(self):
        (self.media/"0001-01.bin").write_bytes(b"x"*80)
        with self.assertRaises(ValueError):
            seal(self.root, self.runs)
        self.assertFalse(self.history.exists())

    def test_earlier_import_allowed(self):
        records, stats = audit(self.root, 2)
        self.assertEqual(len(records), 2)
        self.assertTrue(stats["count_ok"])
