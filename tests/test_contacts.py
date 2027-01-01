import sqlite3
import unittest
from unittest.mock import Mock

from scripts import contacts as c


def sample():
    return dict(uid='test-card', record=dict(ZFIRSTNAME='Test', ZLASTNAME='Example',
                ZCREATIONDATE=0, ZMODIFICATIONDATE=1, ZORGANIZATION='A; B'),
                properties=dict(PHONENUMBER=[dict(ZFULLNUMBER='123', ZLABEL='mobile')],
                                NOTE=[dict(ZTEXT='a\nb 🍏' * 20)]),
                groups=[dict(name='A,B')])


class ContactTests(unittest.TestCase):
    def test_vcard(self):
        card = sample()
        photo = b'\xff\xd8'+bytes(100)+b'\xff\xd9'
        data = c.make_vcard(card, photo)
        c.check_vcard(data,card,photo)
        self.assertIn(b'N:Example;Test;;;',data)
        self.assertIn(b'ORG:A\\; B;',data)
        self.assertIn(b'NOTE:a\\nb',data)
        self.assertIn(b'CATEGORIES:A\\,B',data)
        self.assertIn(b'TEL;TYPE=CELL:123',data)
        self.assertIn(b'REV:20010101T000001Z',data)
        for bad in (data.replace(b'UID:test-card',b'UID:bad'), data.replace(b'TEL;',b'BAD;')):
            with self.assertRaises(ValueError):
                c.check_vcard(bad,card,photo)
        with self.assertRaises(ValueError):
            c.check_vcard(data,card,b'wrong')

    def test_missing_images(self):
        self.assertEqual(c.image_bytes(None,{}),(None,'absent'))
        self.assertEqual(c.image_bytes(b'\x01<html>404</html>',{}),(None,'http404'))
        with self.assertRaises(ValueError):
            c.image_bytes(b'not an image',{})

    def test_external_image(self):
        name = '00000000-0000-0000-0000-000000000000'
        raw = b'\x02'+name.encode()+b'\x00'
        image = b'\xff\xd8\xff\xd9'
        with self.assertRaises(ValueError):
            c.image_bytes(raw,{})
        f = Mock()
        f.read_bytes.return_value = image
        self.assertEqual(c.image_bytes(raw,{name:f}),(image,'jpg'))
        self.assertEqual(c.image_bytes(b'\x01'+image,{}),(image,'jpg'))

    def test_dates_and_ids(self):
        r = sample()['record']
        self.assertEqual(c.timestamps(r)['times'],[978307200,0,978307201,0])
        self.assertEqual(c.card_date(0,2001),'2001-01-01')
        self.assertNotEqual(c.key('one:card'),c.key('two:card'))
        self.assertNotIn('/', c.key('../sample'))

    def test_invalid_wal(self):
        f = Mock()
        f.read_bytes.return_value = bytes(64)
        with self.assertRaises(ValueError):
            c.check_wal(f)

    def test_group_and_properties(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE Z_PRIMARYKEY(Z_ENT, Z_NAME);
            INSERT INTO Z_PRIMARYKEY VALUES(22,'ABCDContact'), (19,'ABCDGroup');
            CREATE TABLE ZABCDRECORD(Z_PK,Z_ENT,ZUNIQUEID,ZEXTERNALCOLLECTIONPATH,ZEXTERNALUUID,
                ZNAME,ZCREATIONDATE,ZMODIFICATIONDATE,ZIMAGEDATA,ZTHUMBNAILIMAGEDATA,ZIMAGEREFERENCE);
            INSERT INTO ZABCDRECORD VALUES(1,22,'card','collection','c',NULL,0,1,NULL,NULL,NULL),
                (2,19,'group','collection','g','Group',0,1,NULL,NULL,NULL);
            CREATE TABLE Z_22PARENTGROUPS(Z_22CONTACTS,Z_19PARENTGROUPS1);
            INSERT INTO Z_22PARENTGROUPS VALUES(1,2);
            CREATE TABLE Z_18PARENTGROUPS(Z_18CHILDGROUPS,Z_19PARENTGROUPS);
            CREATE TABLE ZABCDEMAILADDRESS(Z_PK,ZOWNER,ZADDRESS);
            INSERT INTO ZABCDEMAILADDRESS VALUES(5,1,'sample');
        """)
        store = c.store_records(db,c.Path('example'),{})
        self.assertEqual(store['groups'][0]['members'],[store['cards'][0]['id']])
        self.assertEqual(c.summary([store])['emails'],1)
        self.assertEqual(c.summary([store])['memberships'],1)
        db.execute('INSERT INTO Z_22PARENTGROUPS VALUES(1,3)')
        with self.assertRaises(ValueError):
            c.store_records(db,c.Path('example'),{})


if __name__=='__main__':
    unittest.main()
