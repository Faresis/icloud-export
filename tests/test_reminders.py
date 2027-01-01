import collections
import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest

from scripts import reminders as rem


def example():
    return dict(id='task',title='Milk, fruit; 🍎',listId='list',notes='one\ntwo',
                parent='parent',allDay=True,priority=0,flagged=True,completed=True,
                tags=[dict(name='test')],recurrence=[],attachments=[],alarms=[],urls=[],
                sourceDates=dict(created=500000000,modified=600000000,completed=600000000,
                                 due=510000000,start=None),timeZone=None)


class ReminderTests(unittest.TestCase):
    def test_escaping_and_folding(self):
        t='Test\ntext\\;,'+'🍎'*68
        raw=rem.fold('SUMMARY:'+rem.text(t))
        self.assertTrue(all(len(x)<=75 for x in raw.split(b'\r\n')))
        self.assertEqual(raw.replace(b'\r\n ',b'').decode(),'SUMMARY:Test\\ntext\\\\\\;\\,'+'🍎'*68+'\r\n')

    def test_calendar(self):
        r=example()
        data=rem.calendar('Test',[r])
        rem.verify_calendar(data,[r])
        for s in (b'RELATED-TO;RELTYPE=PARENT:parent',b'STATUS:COMPLETED',b'DUE;VALUE=DATE:',
                  b'DESCRIPTION:one\\ntwo',b'CATEGORIES:test'):
            self.assertIn(s,data)
        with self.assertRaises(ValueError):
            rem.verify_calendar(data.replace(b'UID:task',b'UID:wrong'),[r])

    def test_recurrence(self):
        row=collections.defaultdict(lambda:None,ZFREQUENCY=2,ZINTERVAL=1,
                                    ZIDENTIFIER=bytes(16),ZDAYSOFTHEMONTH=b'[1,2]',ZSETPOSITIONS=b'[-1]')
        self.assertEqual(rem.rule(row)['rrule'],'FREQ=MONTHLY;INTERVAL=1;BYMONTHDAY=1,2;BYSETPOS=-1')
        row['ZDAYSOFTHEWEEK']=b'[{"dayOfWeek":1}]'
        self.assertIsNone(rem.rule(row)['rrule'])

    def test_dates(self):
        self.assertEqual(rem.stamp(0),'20010101T000000Z')
        self.assertEqual(rem.dates(0.25,1.5),[978307200,250000000,978307201,500000000])
        self.assertEqual(rem.alarm_utc(dict(year=2024,month=3,day=1,hour=17,minute=0,
                                           timeZone={'identifier':'UTC'})),'20240301T170000Z')
        self.assertIsNone(rem.alarm_utc(None))
        r=example()
        r['sourceDates']['start']=550000000
        self.assertNotIn(b'\r\nDTSTART',rem.todo(r))
        self.assertIn(b'X-APPLE-START;',rem.todo(r))

    def test_path(self):
        self.assertNotIn('/',rem.list_slug('../unsafe:name','list'))
        self.assertNotEqual(rem.list_slug('same','one'),rem.list_slug('same','two'))

    @unittest.skipUnless(sys.platform=='darwin','macOS dates')
    def test_incremental(self):
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            root=Path(td).resolve()
            archive=root/'archive'
            dev=root.stat().st_dev
            lists=[dict(name='Example',id='list',smart=False)]
            r=example()
            r['parent']=None

            def run():
                with tempfile.TemporaryDirectory(dir=root) as scratch:
                    items={}
                    checks,folders=rem.prepare(items,lists,[r],{},Path(scratch),archive,'export',{})
                    ar=rem.drive.Archive(archive,dev)
                    self.assertFalse(ar.copy_tree(items))
                    self.assertEqual(rem.drive.verify_tree(archive,dev,items),0)
                    rem.audit(archive,checks,folders,[r])
                    return ar.count

            self.assertEqual(run()['added'],4)
            path=next((archive/'JSON').glob('*/*.json'))
            ino=path.stat().st_ino
            self.assertEqual(run()['skipped'],4)
            self.assertEqual(ino,path.stat().st_ino)
            r['title']='Revised'
            self.assertEqual(run()['updated'],3)
            path.write_text('damaged')
            with self.assertRaises(AssertionError):
                run()
            self.assertEqual(path.read_text(),'damaged')


if __name__=='__main__':
    unittest.main()
