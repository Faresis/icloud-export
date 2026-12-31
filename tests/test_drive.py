import contextlib
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from scripts import drive


@unittest.skipUnless(sys.platform == "darwin", "Needs macOS copyfile and timestamps")
class DriveTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name).resolve()
        self.dst = self.root/"archive"
        self.dev = self.root.stat().st_dev
        self.src = self.root/"source"
        self.src.mkdir()
        (self.src/"empty").mkdir()
        self.data = self.src/"file with spaces"
        self.data.write_bytes(b"abc")
        (self.src/"link").symlink_to(self.data.name)
        self.map = {"Documents": self.src}

    def export(self):
        a = drive.Archive(self.dst, self.dev)
        with contextlib.redirect_stdout(io.StringIO()):
            try:
                a.copy_tree(drive.scan(self.map))
            finally:
                if hasattr(a, "lock"):
                    os.close(a.lock)
        return a

    def audit(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return drive.verify_tree(self.dst, self.dev, drive.scan(self.map))

    def test_duplicate_run(self):
        self.assertEqual(self.export().count['added'], 2)
        self.assertEqual(self.export().count['skipped'], 2)
        self.assertEqual(self.audit(), 0)
        self.assertEqual(drive.dates(self.data),drive.dates(self.dst/"Documents"/self.data.name))
        self.assertTrue((self.dst/"Documents"/"empty").is_dir())
        self.assertEqual((self.dst/"Documents"/"link").resolve(),self.dst/"Documents"/self.data.name)

    def test_outside_link(self):
        outside = self.root/"private"
        outside.write_text("private")
        (self.src/"outside").symlink_to(outside)
        self.assertEqual(self.export().count['externalLinks'],1)
        self.assertFalse(os.path.lexists(self.dst/"Documents"/"outside"))
        self.assertEqual(self.audit(),0)

    def test_changed_and_deleted(self):
        self.export()
        self.data.write_bytes(b"xyz")
        self.assertEqual(self.export().count["updated"],1)
        self.assertTrue(any(p.read_bytes()==b"abc" for p in
            (self.dst/drive.STATE/"versions").glob("*/*") if p.name!="index.jsonl"))
        self.assertEqual(self.audit(),0)
        (self.src/"link").unlink()
        self.data.unlink()
        self.assertEqual(self.export().count["retained"],2)
        self.assertEqual(self.audit(),0)

    def test_damage(self):
        self.export()
        copied = self.dst/"Documents"/self.data.name
        copied.write_bytes(b"bad")
        self.assertEqual(self.audit(),1)
        self.assertEqual(self.export().errors["destination-conflict"],1)
        self.assertEqual(copied.read_bytes(),b"bad")

    def test_directory_symlink(self):
        self.dst.mkdir()
        (self.dst/drive.STATE).mkdir()
        (self.dst/"Documents").symlink_to(self.src)
        with self.assertRaises(ValueError):
            self.export()

    def test_collision(self):
        with self.assertRaises(ValueError):
            drive.scan({"FILE":self.data,"file":self.data})

    def test_legacy(self):
        (self.src/".template.icloud").touch()
        with self.assertRaises(ValueError):
            drive.scan(self.map)
