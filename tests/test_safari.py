import datetime
import json
import plistlib
import unittest

from scripts import safari


def link(target='https://example.org/?a=1&b=2'):
    return dict(WebBookmarkType='WebBookmarkTypeLeaf', URLString=target,
                URIDictionary={'title': 'Fish & <chips>'})


def folder(name, children):
    return dict(WebBookmarkType='WebBookmarkTypeList', Children=children, Title=name)


def convert(children):
    raw = plistlib.dumps(folder('Root', children), fmt=plistlib.FMT_BINARY)
    counts, blobs = safari.render(raw)
    assert blobs['Bookmarks.plist'] == raw
    return counts, json.loads(blobs['Bookmarks.json']), blobs['Bookmarks.html'].decode()


class SafariTests(unittest.TestCase):
    def test_folders_and_reading_list(self):
        item = link()
        item['ReadingList'] = dict(DateAdded=datetime.datetime(2020, 1, 1))
        counts, data, page = convert([
            folder('BookmarksBar', [folder('Test', [link()])]),
            folder('com.apple.ReadingList', [item]),
            dict(WebBookmarkType='WebBookmarkTypeProxy')])
        self.assertEqual((counts['total'], counts['bookmarks'], counts['favorites'],
                          counts['folders'], counts['readingList'], counts['proxies']),
                         (2, 1, 1, 1, 1, 1))
        self.assertEqual(data['entries'][0]['folders'], ['Favorites', 'Test'])
        self.assertTrue(data['entries'][1]['readingList'])
        self.assertIn('Fish &amp; &lt;chips&gt;', page)
        self.assertIn('a=1&amp;b=2', page)
        self.assertEqual(page.count('ADD_DATE="1577836800"'), 1)
        self.assertEqual(page.count('<A HREF='), 2)

    def test_safe_html(self):
        counts, data, page = convert([link('javascript:void(0)'), link('file:///test'),
                                      link(''), link('https://[')])
        self.assertEqual(counts['htmlOmitted'], 4)
        self.assertEqual(len(data['entries']), 4)
        self.assertNotIn('<A ', page)
        self.assertNotIn('javascript:', page)

    def test_nested_sync_dates(self):
        uid = plistlib.UID

        def archive(objects, top):
            return plistlib.dumps({'$archiver': 'NSKeyedArchiver', '$objects': objects,
                                   '$top': top}, fmt=plistlib.FMT_BINARY)

        dates = archive([{'$classname': 'NSDate'}, {'$class': uid(0), 'NS.time': 0.0},
                         {'$class': uid(0), 'NS.time': 1.25}],
                        {'RecordCtime': uid(1), 'RecordMtime': uid(2)})
        item = link()
        item['Sync'] = dict(Data=archive([{'data': dates}], {}))
        counts, data, page = convert([item])
        self.assertEqual(counts['withSyncDates'], 1)
        self.assertEqual(data['entries'][0]['syncRecord']['modifiedUTC'],
                         '2001-01-01T00:00:01.250000Z')
        self.assertNotIn('ADD_DATE', page)
        self.assertIn('$base64', data['plist']['Children'][0]['Sync']['Data'])

    def test_schema_and_opaque_data(self):
        with self.assertRaises(ValueError):
            safari.render(plistlib.dumps({}))
        counts, data, page = convert([dict(WebBookmarkType='Unrecognized', Extra=b'abc')])
        self.assertEqual(counts['other'], 1)
        self.assertEqual(data['plist']['Children'][0]['Extra']['$base64'], 'YWJj')


if __name__ == '__main__':
    unittest.main()
