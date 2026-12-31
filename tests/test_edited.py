import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from scripts import edited


class Edits(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.base = Path(work.name).resolve()
        self.version = "a"*64
        self.file = dict(key=self.version+"-5", id="synthetic", created="", type=5,
                         source="fullSize", file=self.version+"-5.jpg", bytes=4,
                         sha256=hashlib.sha256(b"test").hexdigest())
        self.item = dict(id="synthetic", version=self.version, created="", files=[self.file],
                         kind="photo", albumIDs=["fixture"], keywords=[], originalFiles=[],
                         caption="", favorite=True, state="skipped", error="")
        self.root = self.base/"Edited"
        self.run = self.root/"Manifests"/"fixture"
        self.run.mkdir(parents=True)
        (self.base/"manifest.jsonl").touch()
        (self.root/self.file["file"]).write_bytes(b"test")
        (self.root/"export-status.json").write_text(json.dumps(dict(
            failed=0, archived=1, target=1, stage="complete")))
        self.fixture()

    def fixture(self):
        (self.root/"manifest.jsonl").write_text(json.dumps(self.file)+"\n")
        items = (json.dumps(self.item)+"\n").encode()
        albums = json.dumps([dict(id="fixture",archivedMembers=1)]).encode()
        (self.run/"items.jsonl").write_bytes(items)
        (self.run/"albums.json").write_bytes(albums)
        (self.run/"summary.json").write_text(json.dumps(dict(
            itemsSHA256=hashlib.sha256(items).hexdigest(),albumsSHA256=hashlib.sha256(albums).hexdigest(),
            exported=0, skipped=1, failed=0, target=1)))

    def test_repeat(self):
        result = edited.audit(self.base,1)
        self.assertEqual(result["skipped"],1)
        self.assertEqual(result["verified_files"],1)
        self.assertEqual(result["untracked"],0)

    def test_old_revision_retained(self):
        old = dict(self.file, key="b"*64+"-5", file="b"*64+"-5.jpg")
        (self.root/old["file"]).write_bytes(b"test")
        with (self.root/"manifest.jsonl").open("a") as file:
            file.write(json.dumps(old)+"\n")
        result = edited.audit(self.base,1)
        self.assertEqual((result["verified_files"],result["current_files"]),(2,1))

    def test_same_length_corruption(self):
        (self.root/self.file["file"]).write_bytes(b"fail")
        self.assertEqual(edited.audit(self.base,1)["bad_files"],1)

    def test_no_untracked_media(self):
        (self.root/"untracked.mov").touch()
        self.assertEqual(edited.audit(self.base,1)["untracked"],1)

    def test_mixed_album_or_digest(self):
        (self.run/"albums.json").write_text("[]")
        with self.assertRaises(ValueError):
            edited.audit(self.base,1)

    def test_incorrect_version(self):
        self.item["version"]="b"*64
        self.fixture()
        with self.assertRaises(ValueError):
            edited.audit(self.base,1)

    def test_unsafe_filename(self):
        with self.assertRaises(ValueError):
            edited.validate(dict(self.file,file="../"+self.file["file"]))

    def test_wrong_release(self):
        status = dict(edited=True, stage="edited-ready", available=4, target=2, total=2,
                      editStats=dict(photoItems=1,videoItems=1), requests=0, failed=0, archived=0)
        (self.base/"status.json").write_text(json.dumps(status))
        with self.assertRaises(ValueError):
            edited.allow(self.base,3)
        self.assertFalse((self.base/"GO").exists())
        edited.allow(self.base,2)
        with self.assertRaises(FileExistsError):
            edited.allow(self.base,2)
