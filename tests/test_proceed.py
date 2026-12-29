import json
from pathlib import Path
import tempfile
import unittest

from scripts.proceed import allow


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, **values):
        info = dict(stage="ready", skipped=1000, total=1000, failed=0, requests=0)
        info.update(values)
        (self.root / "status.json").write_text(json.dumps(info))

    def test_fresh(self):
        self.write()
        allow(self.root, 1000, 2000)
        self.assertTrue((self.root / "GO").exists())
        with self.assertRaises(FileExistsError):
            allow(self.root, 1000, 2000)

    def test_resume(self):
        self.write(skipped=1600, total=400)
        allow(self.root, 1000, 2000)
        self.assertTrue((self.root / "GO").exists())

    def test_no_go(self):
        for invalid in [dict(skipped=999),dict(stage="complete"),dict(requests=1),
                        dict(total=1001),dict(failed=1),dict(total=0,skipped=2000)]:
            self.write(**invalid)
            with self.assertRaises(ValueError):
                allow(self.root, 1000, 2000)
        self.assertFalse((self.root / "GO").exists())
