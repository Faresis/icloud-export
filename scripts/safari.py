"""Archive only the copied Safari bookmarks plist. Print aggregate results."""
import argparse
import base64
import collections
import datetime as dt
import hashlib
import html
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import plistlib
import re
import stat
import sys
import tempfile
from urllib.parse import urlsplit

if __package__:
    from . import drive
else:
    import drive

require = drive.require
UTC = dt.timezone.utc
EPOCH = dt.datetime(2001, 1, 1, tzinfo=UTC)
BUILTINS = {'BookmarksBar': 'Favorites', 'BookmarksMenu': 'Bookmarks Menu',
            'com.apple.ReadingList': 'Reading List'}


def iso(value):
    # plistlib reads naive dates in UTC.
    return value.replace(tzinfo=UTC).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def portable(value):
    if isinstance(value, bytes):
        return {'$base64': base64.b64encode(value).decode('ascii')}
    if isinstance(value, plistlib.UID):
        return {'$uid': value.data}
    if isinstance(value, dt.datetime):
        return {'$date': iso(value)}
    if isinstance(value, dict):
        return {k: portable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [portable(v) for v in value]
    return value


def sync_dates(data):
    """Read only explicit NSDate fields, without instantiating archived classes."""
    if not isinstance(data, bytes) or not data.startswith(b'bplist'):
        return {}
    try:
        outer = plistlib.loads(data)
        archives = [outer]
        for obj in outer.get('$objects', []):
            for b in (obj.values() if isinstance(obj, dict) else [obj]):
                if isinstance(b, bytes) and b.startswith(b'bplist'):
                    archives.append(plistlib.loads(b))
        found = []
        for archive in archives:
            if archive.get('$archiver') != 'NSKeyedArchiver':
                continue
            objects = archive['$objects']
            for obj in [archive.get('$top')] + objects:
                if not isinstance(obj, dict) or 'RecordCtime' not in obj or 'RecordMtime' not in obj:
                    continue
                dates = {}
                for key, field in [('RecordCtime', 'createdUTC'), ('RecordMtime', 'modifiedUTC')]:
                    date = objects[obj[key].data]
                    if objects[date['$class'].data]['$classname'] == 'NSDate':
                        dates[field] = iso(EPOCH + dt.timedelta(seconds=date['NS.time']))
                if dates:
                    found.append(dates)
        return found[0] if len(found) == 1 else {}
    except (plistlib.InvalidFileException, ValueError, TypeError, AttributeError,
            IndexError, KeyError, OverflowError):
        return {}


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self.urls.append(dict(attrs)['href'])


def web_link(url):
    try:
        parts = urlsplit(url)
        return (parts.scheme in ('http', 'https') and parts.hostname
                and not re.search(r'[\s\x00-\x1f\x7f]', url))
    except ValueError:
        return False


def render(raw):
    tree = plistlib.loads(raw)
    require(isinstance(tree, dict) and isinstance(tree.get('Children'), list), 'invalid-root')
    counts = collections.Counter(bookmarks=0, favorites=0, folders=0, readingList=0,
                                 proxies=0, other=0, htmlOmitted=0, withSyncDates=0)
    entries, urls = [], []
    lines = ['<!DOCTYPE NETSCAPE-Bookmark-file-1>',
             '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">',
             '<TITLE>Safari Bookmarks</TITLE>', '<H1>Safari Bookmarks</H1>', '<DL><p>']

    def visit(node, path, area):
        typ = node.get('WebBookmarkType')
        name = node.get('Title', '')
        if typ == 'WebBookmarkTypeList':
            special = BUILTINS.get(name) if not path else None
            label = special or name
            if not special:
                counts['folders'] += 1
            toolbar = ' PERSONAL_TOOLBAR_FOLDER="true"' if special == 'Favorites' else ''
            lines.extend(['<DT><H3' + toolbar + '>' + html.escape(label) + '</H3>', '<DL><p>'])
            for child in node.get('Children', []):
                visit(child, path + [label], special or area)
            lines.append('</DL><p>')
        elif typ == 'WebBookmarkTypeLeaf':
            reading = area == 'Reading List'
            counts['readingList' if reading else 'bookmarks'] += 1
            counts['favorites'] += int(area == 'Favorites')
            url = node.get('URLString') or ''
            title = node.get('URIDictionary', {}).get('title') or name or url
            dates = sync_dates(node.get('Sync', {}).get('Data'))
            counts['withSyncDates'] += int(len(dates) == 2)
            entries.append(dict(title=title, url=url, folders=path, readingList=reading,
                                id=node.get('WebBookmarkUUID'), syncRecord=dates,
                                readingMetadata=portable(node.get('ReadingList'))))
            if web_link(url):
                urls.append(url)
                added = node.get('ReadingList', {}).get('DateAdded')
                attr = ''
                if isinstance(added, dt.datetime):
                    attr = ' ADD_DATE="%d"' % added.replace(tzinfo=UTC).timestamp()
                lines.append('<DT><A HREF="' + html.escape(url) + '"' + attr +
                             '>' + html.escape(title) + '</A>')
            else:
                counts['htmlOmitted'] += 1
        elif typ == 'WebBookmarkTypeProxy':
            counts['proxies'] += 1
        else:
            counts['other'] += 1

    for node in tree['Children']:
        visit(node, [], None)
    lines.append('</DL><p>')
    counts['total'] = len(entries)
    counts['htmlLinks'] = len(urls)
    page = '\n'.join(lines) + '\n'
    parser = Links()
    parser.feed(page)
    parser.close()
    require(parser.urls == urls, 'html-links')
    data = dict(formatVersion=1, counts=dict(counts), entries=entries, plist=portable(tree))
    encoded = drive.encode(data)
    require(json.loads(encoded) == data, 'json-mismatch')
    return dict(counts), {'Bookmarks.plist': raw, 'Bookmarks.json': encoded,
                          'Bookmarks.html': page.encode('utf-8')}


def archive(src, dest, dev, expected, mode):
    require(src.is_absolute() and src.resolve() == src and src.name == 'Bookmarks.plist'
            and dest not in src.parents and src != dest, 'snapshot-path')
    source = drive.signature(src, stat.S_IFREG)
    with os.fdopen(os.open(src, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as inp:
        raw = inp.read()
    require(hashlib.sha256(raw).hexdigest() == source['sha256'], 'source-changed')
    stats, payloads = render(raw)
    print(json.dumps(stats), flush=True)
    if mode == 'preview':
        return stats
    require(stats['total'] == expected and not stats['other'], 'check-count-or-schema')
    require(dest.parent.stat().st_dev == dev, 'different-device')
    with tempfile.TemporaryDirectory(prefix='.safari-work-', dir=dest.parent) as folder:
        work = Path(folder)
        items = {}
        for name, data in payloads.items():
            path = src if name == src.name else work / name
            if path != src:
                with path.open('xb') as out:
                    out.write(data)
                drive.put_dates(path, source['times'])
            items[name] = (path, stat.S_IFREG)
        require(drive.signature(src, stat.S_IFREG) == source, 'source-changed')
        if mode == 'export':
            require(not drive.Archive(dest, dev).copy_tree(items), 'copy-failed')
        drive.guard_dir(dest, dev, False)
        require(not drive.verify_tree(dest, dev, items), 'verification-failed')
        for name, data in payloads.items():
            require(drive.digest(dest / name) == hashlib.sha256(data).hexdigest(), 'checksum')
            require(drive.dates(dest / name) == source['times'], 'dates')
        require(drive.signature(src, stat.S_IFREG) == source, 'source-changed')
        state = dest / drive.STATE
        report = json.loads((state / 'verification.json').read_bytes())
        report.update(safari=stats)
        dated = state / 'runs' / (report['run'] + '.safari.json')
        if not dated.exists():
            drive.atomic(dated, drive.encode(report))
        drive.atomic(state / 'safari-verification.json', drive.encode(report))
    print('Verified Safari files, SHA-256, dates, JSON and HTML links.')
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('preview', 'export', 'verify'))
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--dest', type=Path, required=True)
    parser.add_argument('--volume-id', required=True)
    parser.add_argument('--expected', type=int)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        dev = drive.checked_volume(args.dest, args.volume_id)
        archive(args.source, args.dest, dev, args.expected, args.mode)
    except Exception as exc:
        print('Stopped', type(exc).__name__, getattr(exc, 'errno', None),
              str(exc) if type(exc) == ValueError and re.fullmatch('[a-z0-9-]+', str(exc)) else '')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
