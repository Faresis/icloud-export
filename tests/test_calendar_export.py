import struct
import unittest
from scripts import calendar_export as cal


def example():
    src = dict(last_modified=10, creation_date=None, start_date=0, end_date=86399,
               start_tz='_float', end_tz='_float', all_day=True, status=0, availability=0,
               description=None, summary='Task, test', url=None)
    return dict(id='master', master='master', source=src, categories=[], locations={},
                attachments=[], recurrence=[], exclusions=[], alarms=[])


def rule(**fields):
    data = dict(frequency=2, interval=1, count=0, end_date=None, by_month_months=0,
                week_start=7, specifier=None)
    data.update(fields)
    return data


class CalendarTests(unittest.TestCase):
    def test_day(self):
        r = example()
        data = cal.calendar(dict(title='Example'), [r])
        self.assertIn(b'DTSTART;VALUE=DATE:20010101', data)
        self.assertIn(b'DTEND;VALUE=DATE:20010102', data)
        self.assertNotIn(b'CREATED:', data)
        self.assertEqual(cal.creation(r['source']), 10)

    def test_weekday(self):
        self.assertIn('BYDAY=TU,TH', cal.rrule(rule(specifier='D=0TU,0TH')))
        self.assertIn('BYDAY=FR;BYSETPOS=1',
                      cal.rrule(rule(frequency=3, specifier='D=0FR;S=1')))
        with self.assertRaises(ValueError):
            cal.rrule(rule(specifier='U=0'))

    def test_alarm_and_exception(self):
        r, override = example(), example()
        r['recurrence'] = [rule()]
        r['exclusions'] = [dict(date=604800)]
        override['id'] = 'changed'
        override['source']['orig_date'] = 1209600
        r['alarms'] = [dict(disabled=False, proximity=0, type=0,
                            trigger_date=None, trigger_interval=v) for v in (-300, 0, None)]
        data = cal.calendar(dict(title='Example'), [r, override])
        self.assertEqual(data.count(b'UID:master'), 2)
        self.assertIn(b'EXDATE;VALUE=DATE:20010108', data)
        self.assertIn(b'RECURRENCE-ID;VALUE=DATE:20010115', data)
        self.assertIn(b'TRIGGER:-PT300S', data)
        self.assertEqual(data.count(b'BEGIN:VALARM'), 2)
        with self.assertRaises(ValueError):
            cal.verify_ics(data.replace(b'TRIGGER:', b'INVALID:'), [r, override])

    def test_invalid_range(self):
        r = example()
        r['recurrence'] = [rule(end_date=-86400)]
        data = cal.calendar(dict(title='Example'), [r])
        self.assertNotIn(b'\r\nRRULE:', data)
        self.assertIn(b'X-APPLE-ORIGINAL-RRULE:', data)

    def test_zone(self):
        lines = cal.vtimezone('America/New_York', 2020, 2020)
        self.assertIn('BEGIN:DAYLIGHT', lines)
        self.assertIn('TZOFFSETTO:-0400', lines)
        self.assertIn('TZOFFSETTO:-0500', lines)

    def test_wal(self):
        main = bytearray(512)
        main[:16] = b'SQLite format 3\x00'
        main[16:18] = b'\x02\x00'
        header = struct.pack('>6I', 0x377f0682, 3007000, 512, 0, 2, 3)
        x, y = cal.wal_sum(header, '<')
        frame = struct.pack('>4I', 2, 2, 2, 3)
        data = b'X'*512
        u, v = cal.wal_sum(frame[:8]+data, '<', x, y)
        wal = header+struct.pack('>II', x, y)+frame+struct.pack('>II', u, v)+data
        self.assertEqual(cal.recover(main[:], wal)[512:], data)
        with self.assertRaises(ValueError):
            cal.recover(main[:], wal[:-1]+b'Y')
        with self.assertRaises(ValueError):
            cal.recover(main[:], wal[:-1])

    def test_missing_file(self):
        item = dict(local_path=None)
        cal.resolve_attachment(item, [], None, {})
        self.assertIsNone(item['path'])


if __name__ == '__main__':
    unittest.main()
