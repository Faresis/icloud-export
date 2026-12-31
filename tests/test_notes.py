import gzip
import hashlib
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

from scripts import notes, notes_text as nt


def number(n):
    data = bytearray()
    while n > 127:
        data.append(128 | (n & 127))
        n >>= 7
    data.append(n)
    return bytes(data)


def field(tag, data):
    if isinstance(data, int):
        return number(tag*8)+number(data)
    return number(tag*8+2)+number(len(data))+data


def item(text, attributes=b''):
    return field(5,field(1,len(text.encode('utf-16-le'))//2)+attributes)


def document(body):
    return gzip.compress(field(2,field(2,1)+field(3,body)))


class NotesTests(unittest.TestCase):
    def test_unicode_and_checklist(self):
        text = 'Sample 🍎\nDone'
        a = field(2,field(1,0))
        b = field(2,field(1,103)+field(5,field(2,1)))
        body = field(2,text.encode())+item('Sample 🍎\n',a)+item('Done',b)
        self.assertEqual(nt.render(nt.payload(document(body)),None),'# Sample 🍎\n- [x] Done')

    def test_attachment_and_unsafe_markup(self):
        buf = field(2,'<img>\ufffc'.encode())+item('<img>')+item('\ufffc',field(12,field(1,b'asset')))
        self.assertEqual(nt.render(nt.fields(buf),lambda ident:ident),'&lt;img&gt;asset')
        self.assertNotIn('](',nt.external('x','javascript:alert(1)'))

    def test_truncation(self):
        for buf in [b'\x12\x06cut',b'\x80',b'\x00\x03']:
            with self.assertRaises(ValueError):
                nt.fields(buf)
        with self.assertRaises(ValueError):
            nt.render(nt.fields(field(2,b'x')+item('long')), None)

    def test_paths(self):
        self.assertEqual(notes.component('....','Note'),'Note')
        self.assertNotIn('/',notes.component('../a:b','Note'))
        self.assertEqual(notes.relative(Path('Markdown/A'),Path('Attachments/file #1.pdf')),
                         '../../Attachments/file%20%231.pdf')
        plan = notes.Plan(None,None,{})
        p = plan.unique(Path('Markdown'),'Item','1','.md')
        p2 = plan.unique(Path('Markdown'),'item','2','.md')
        self.assertNotEqual(notes.key(str(p)),notes.key(str(p2)))

    def test_core_data_dates(self):
        self.assertEqual(notes.timestamps(1.5,2.75),[978307201,500000000,978307202,750000000])
        self.assertEqual(notes.iso(0),'2001-01-01T00:00:00.000000Z')

    @unittest.skipUnless(sys.platform=='darwin','APFS metadata')
    def test_generated_file(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            plan = notes.Plan(None,root,{})
            plan.directory(Path('Markdown/Folder'))
            rel = Path('Markdown/Folder/Test.md')
            dates = notes.timestamps(500000000,600000000)
            plan.generated(rel,'abc',dates)
            self.assertEqual(notes.drive.dates(root/rel),dates)
            self.assertEqual(plan.expected[str(rel)],hashlib.sha256(b'abc').hexdigest())
            plan.audit(root)
            (root/rel).write_text('changed')
            with self.assertRaises(ValueError):
                plan.audit(root)

    def test_protected_notes_excluded(self):
        con = sqlite3.connect(':memory:')
        self.addCleanup(con.close)
        con.row_factory = sqlite3.Row
        con.executescript("""
          CREATE TABLE Z_PRIMARYKEY(Z_NAME,Z_ENT);
          INSERT INTO Z_PRIMARYKEY VALUES ('ICNote',12),('ICAttachment',5),('ICFolder',15),
            ('ICMedia',11),('ICInlineAttachment',9),('ICAccount',14);
          CREATE TABLE ZICCLOUDSYNCINGOBJECT(
            Z_PK,Z_ENT,ZFOLDER,ZFOLDERTYPE,ZNOTEDATA,ZISPASSWORDPROTECTED,ZMARKEDFORDELETION);
          INSERT INTO ZICCLOUDSYNCINGOBJECT VALUES
            (1,14,NULL,NULL,NULL,NULL,0),(2,15,NULL,0,NULL,NULL,0),
            (3,12,2,NULL,3,0,0),(4,12,2,NULL,4,1,0),(5,12,2,NULL,5,0,0),
            (6,12,2,NULL,6,0,1);
          CREATE TABLE ZICNOTEDATA(Z_PK,ZCRYPTOTAG,ZDATA);
          INSERT INTO ZICNOTEDATA VALUES (3,NULL,'valid'),(4,NULL,'locked'),(5,'tag','protected');
        """)
        self.assertEqual(notes.check_db(con,1),dict(unprotected=1,protected=2))
        with self.assertRaises(ValueError):
            notes.check_db(con,2)




@unittest.skipUnless(sys.platform=='darwin','macOS archive tests')
class IncrementalNotesTests(unittest.TestCase):
    def test_note_replay_update_and_verification(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            root = Path(td).resolve()
            dev = root.stat().st_dev
            dest = root/'archive'
            src = root/'copy'
            (src/'Accounts').mkdir(parents=True)
            store = src/notes.STORE
            db = sqlite3.connect(store)
            db.executescript("""
                CREATE TABLE Z_PRIMARYKEY(Z_NAME,Z_ENT);
                INSERT INTO Z_PRIMARYKEY VALUES ('ICNote',12),('ICAttachment',5),('ICFolder',15),
                  ('ICMedia',11),('ICInlineAttachment',9),('ICAccount',14);
                CREATE TABLE ZICCLOUDSYNCINGOBJECT(
                  Z_PK,Z_ENT,ZFOLDER,ZFOLDERTYPE,ZNOTEDATA,ZISPASSWORDPROTECTED,ZMARKEDFORDELETION,
                  ZIDENTIFIER,ZTITLE2,ZPARENT,ZTITLE1,ZCREATIONDATE3,ZMODIFICATIONDATE1,ZISPINNED,
                  ZSERVERSHAREDATA,ZNOTE,ZTYPEUTI,ZPARENTATTACHMENT,ZFILESIZE,ZURLSTRING,ZTITLE,
                  ZFALLBACKPDFGENERATION,ZFALLBACKIMAGEGENERATION,ZMEDIA,ZGENERATION1,ZFILENAME,
                  ZMERGEABLEDATA1,ZASSETCRYPTOTAG,ZNOTE1,ZALTTEXT,ZTOKENCONTENTIDENTIFIER,ZTYPEUTI1);
                INSERT INTO ZICCLOUDSYNCINGOBJECT (Z_PK,Z_ENT) VALUES (1,14);
                INSERT INTO ZICCLOUDSYNCINGOBJECT (Z_PK,Z_ENT,ZFOLDERTYPE,ZTITLE2,ZIDENTIFIER,ZPARENT)
                  VALUES (2,15,0,'Shelf','one',NULL),(3,15,0,'Child','two',2);
                INSERT INTO ZICCLOUDSYNCINGOBJECT
                  (Z_PK,Z_ENT,ZFOLDER,ZNOTEDATA,ZIDENTIFIER,ZTITLE1,ZCREATIONDATE3,
                  ZMODIFICATIONDATE1,ZISPASSWORDPROTECTED) VALUES
                  (4,12,3,4,'test-id','Page',500000000,510000000,0),
                  (5,12,3,5,'other','Hidden',510000000,530000000,1);
                CREATE TABLE ZICNOTEDATA(Z_PK,ZCRYPTOTAG,ZDATA);
                INSERT INTO ZICNOTEDATA VALUES (5,'test','encrypted');
            """)
            db.execute('INSERT INTO ZICNOTEDATA VALUES (4,NULL,?)',(document(field(2,b'first')),))
            db.commit()
            db.close()

            def run_copy():
                with tempfile.TemporaryDirectory(dir=root) as scratch:
                    work = Path(scratch)
                    items = notes.native_items(src)
                    db = notes.snapshot(src,work)
                    try:
                        notes.check_db(db,1)
                        plan = notes.Plan(db,work,items)
                        plan.build()
                    finally:
                        db.close()
                    archive = notes.drive.Archive(dest,dev)
                    self.assertFalse(archive.copy_tree(items))
                    self.assertEqual(notes.drive.verify_tree(dest,dev,items),0)
                    plan.audit(dest)
                    return archive.count

            added = run_copy()['added']
            self.assertEqual(added,3)
            path = dest/'Markdown'/'Shelf'/'Child'/'Page.md'
            self.assertIn('first',path.read_text())
            self.assertNotIn('Hidden',(dest/'Metadata'/'notes.json').read_text())
            inode = path.stat().st_ino
            second = run_copy()
            self.assertEqual(second['skipped'],added)
            self.assertEqual(second['added']+second['updated'],0)
            self.assertEqual(path.stat().st_ino,inode)
            db = sqlite3.connect(store)
            db.execute('UPDATE ZICNOTEDATA SET ZDATA=? WHERE Z_PK=4',(document(field(2,b'second')),))
            db.commit()
            db.close()
            self.assertEqual(run_copy()['updated'],3)
            self.assertIn('second',path.read_text())
            self.assertTrue(any(b'first' in f.read_bytes() for f in
                (dest/notes.drive.STATE/'versions').glob('*/*') if f.name!='index.jsonl'))


if __name__=='__main__':
    unittest.main()
