"""Synthetic archives only. No Apple account or drive required."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from scripts.plan import audit, compare


class PilotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.media = self.root / "Originals"
        self.media.mkdir()
        self.record = self.root / "manifest.jsonl"
        self.row = dict(index=1, id="example", kind="photo", live=True, errors=[],
                        created="2021-02-01T00:00:00Z", files=[])
        for part, kind in enumerate([1, 9], start=1):
            data = bytes([part]) * 64
            name = "Originals/0001-%02d.bin" % part
            (self.root / name).write_bytes(data)
            self.row["files"].append(dict(type=kind, contentType="public.data",
                                          file=name, bytes=len(data),
                                          sha256=hashlib.sha256(data).hexdigest()))
        self.save()

    def save(self):
        self.record.write_text(json.dumps(self.row) + "\n")

    def plan(self, *rows):
        index, summary = audit(self.root, 1)
        return summary, compare(index, rows)

    def test_new_asset_with_earlier_date_and_same_filenames(self):
        new = dict(self.row, id="another", created="2001-01-01T00:00:00Z")
        result = self.plan(new, self.row)[1]
        self.assertEqual(result, dict(new=1, skip=1, review=0, repair=0, archive_only=0))

    def test_changed_order(self):
        other = dict(self.row, files=self.row["files"][::-1])
        self.assertEqual(self.plan(other)[1]["skip"], 1)

    def test_missing_motion(self):
        (self.media / "0001-02.bin").unlink()
        stats, result = self.plan(self.row)
        self.assertEqual(stats["verified_files"], 1)
        self.assertEqual(result["repair"], 1)

    def test_same_size_corruption(self):
        (self.media / "0001-01.bin").write_bytes(b"x" * 64)
        self.assertEqual(self.plan(self.row)[1]["repair"], 1)

    def test_untracked_and_short(self):
        (self.media / ".partial").write_bytes(b"x")
        _, stats = audit(self.root, 2)
        self.assertEqual(stats["untracked"], 1)
        self.assertFalse(stats["count_ok"])

    def test_deleted_source_preserved(self):
        self.assertEqual(self.plan()[1]["archive_only"], 1)
        self.assertEqual(len(list(self.media.iterdir())), 2)

    def test_unknown_size_or_change(self):
        new = copy.deepcopy(self.row)
        for size in [None, 65]:
            new["files"][0]["bytes"] = size
            self.assertEqual(self.plan(new)[1]["review"], 1)

    def test_interrupted_record(self):
        with self.record.open("ab") as handle:
            handle.write(b'{"id":')
        with self.assertRaises(ValueError):
            audit(self.root, 1)

    def test_missing_component_in_record(self):
        self.row["files"].pop()
        self.save()
        self.assertEqual(self.plan(self.row)[1]["repair"], 1)

    def test_duplicate_identity(self):
        with self.assertRaises(ValueError):
            self.plan(self.row, self.row)

    def test_broken_new_snapshot(self):
        row = dict(self.row, id="unseen", files=[], errors=["missing"])
        self.assertEqual(self.plan(row)[1]["review"], 1)
        with self.assertRaises(ValueError):
            self.plan(dict(row, files=[None]))

    def test_conflicting_source_digest(self):
        row = copy.deepcopy(self.row)
        row["files"][0]["sha256"] = "a" * 64
        self.assertEqual(self.plan(row)[1]["review"], 1)

    def test_snapshot_without_checksums(self):
        row = copy.deepcopy(self.row)
        for f in row["files"]:
            del f["sha256"]
        self.assertEqual(self.plan(row)[1]["skip"], 1)

    def test_bad_path(self):
        self.row["files"][0]["file"] = "../outside"
        self.save()
        with self.assertRaises(ValueError):
            audit(self.root, 1)

    def test_symlink(self):
        path = self.media / "0001-01.bin"
        path.unlink()
        path.symlink_to(self.media / "0001-02.bin")
        with self.assertRaises(ValueError):
            audit(self.root, 1)


if __name__ == "__main__":
    unittest.main()
