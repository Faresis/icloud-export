"""Incremental, account-filtered export of a macOS Calendar snapshot."""

import argparse
import base64
import collections
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import struct
import sys
import tempfile
from urllib.parse import unquote
import uuid
from zoneinfo import ZoneInfo

if __package__:
    from . import drive, reminders
else:
    import drive, reminders

require = drive.require
text, fold, stamp = reminders.text, reminders.fold, reminders.stamp
instant, dates, iso = reminders.instant, reminders.dates, reminders.iso


def wal_sum(data, order, x=0, y=0):
    for a, b in struct.iter_unpack(order + 'II', data):
        x = (x + y + a) & 0xffffffff
        y = (x + y + b) & 0xffffffff
    return x, y


def recover(main, wal):
    """Replay complete committed WAL frames only. Reject stale or partial copies."""
    require(main.startswith(b'SQLite format 3\0'), 'database-header')
    page = int.from_bytes(main[16:18], 'big')
    if page == 1:
        page = 65536
    if wal:
        require(len(wal) >= 32, 'wal-header')
        magic, version, size, _, a, b, x, y = struct.unpack('>8I', wal[:32])
        require(magic in (0x377f0682, 0x377f0683) and version == 3007000
                and size == page and page >= 512, 'wal-format')
        order = '>' if magic & 1 else '<'
        require(wal_sum(wal[:24], order) == (x, y), 'wal-header-checksum')
        step = 24 + page
        require((len(wal)-32) % step == 0, 'partial-wal')
        final = 0
        for offset in range(32, len(wal), step):
            pg, final, sa, sb, u, v = struct.unpack_from('>6I', wal, offset)
            require(pg > 0 and (sa, sb) == (a, b), 'wal-frame')
            data = wal[offset+24:offset+step]
            x, y = wal_sum(data, order, *wal_sum(wal[offset:offset+8], order, x, y))
            require((x, y) == (u, v), 'wal-frame-checksum')
            require(pg <= len(main)//page + len(wal)//step, 'page-outside-database')
            if len(main) < pg*page:
                main.extend(bytes(pg*page-len(main)))
            main[(pg-1)*page:pg*page] = data
        if len(wal) > 32:
            require(0 < final*page <= len(main), 'uncommitted-tail')
            del main[final*page:]
    # Only the temporary, single-file snapshot uses rollback journal mode.
    main[18:20] = b'\x01\x01'
    return main


def snapshot(src, work, files):
    db = src / 'Calendar.sqlitedb'
    log = src / 'Calendar.sqlitedb-wal'
    require(db in files and not os.path.lexists(str(db)+'-journal'), 'database-path')
    require(not os.path.lexists(log) or log in files, 'unsafe-wal')
    main = bytearray(db.read_bytes())
    wal = log.read_bytes() if log in files else b''
    require(drive.digest(db) == hashlib.sha256(main).hexdigest()
            and (not os.path.lexists(log) if log not in files else
                 drive.digest(log) == hashlib.sha256(wal).hexdigest()), 'source-changed')
    copy = work/'calendar.sqlite'
    with copy.open('xb') as out:
        out.write(recover(main, wal))
    db = sqlite3.connect(copy.as_uri()+'?mode=ro&immutable=1', uri=True)
    db.row_factory = sqlite3.Row
    db.executescript('PRAGMA query_only=ON; PRAGMA trusted_schema=OFF; PRAGMA temp_store=MEMORY;')
    require(db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok', 'integrity')
    return db


def raw(row):
    return {k: ({'base64': base64.b64encode(v).decode('ascii')}
                if isinstance(v, bytes) else v) for k, v in dict(row).items()}


def ident(value):
    return str(uuid.UUID(value))


def resolve_attachment(data, files, src, attachments):
    data['path'] = None
    if not data['local_path']:
        return
    loc = unquote(data['local_path'])
    key = ident(data['UUID'])
    found = [p for p in files if p.name == data['filename']
             and key in str(p.relative_to(src)).lower()
             and loc.endswith(str(p.relative_to(src)))]
    if not found:
        return
    require(len(found) == 1, 'ambiguous-attachment')
    path = found[0]
    require(path.stat().st_size == data['file_size'], 'attachment-size')
    suffix = path.suffix.lower()
    if not re.fullmatch(r'\.[a-z0-9]{1,12}', suffix):
        suffix = '.bin'
    name = 'Attachments/' + key + suffix
    require(name not in attachments or attachments[name] == path, 'attachment-conflict')
    attachments[name] = path
    data.update(path=name, sha256=drive.digest(path))


def collect(db, files, src):
    def query(sql, *args):
        return [raw(r) for r in db.execute(sql, args)]

    def one(table, key):
        if not key:
            return None
        rows = query('SELECT ROWID,* FROM '+table+' WHERE ROWID=?', key)
        return rows[0] if rows else None

    def related(table, key, col='owner_id'):
        return query('SELECT * FROM '+table+' WHERE '+col+'=? ORDER BY ROWID', key)

    stores = query("SELECT ROWID FROM Store WHERE name='iCloud' AND type=2 AND NOT coalesce(disabled,0)")
    require(len(stores) == 1, 'ambiguous-icloud')
    store = stores[0]['ROWID']
    calendars = query('SELECT * FROM Calendar WHERE store_id=? ORDER BY UUID', store)
    records, attachments = [], {}
    for cal in calendars:
        cid = cal['ROWID']
        cal['id'] = ident(cal['UUID'])
        cal['sharees'] = related('Sharee', cid)
        for p in cal['sharees']:
            p['identity'] = one('Identity', p['identity_id'])
        cal['alarms'] = related('Alarm', cid, 'calendar_owner_id')
        for row in related('CalendarItem', cid, 'calendar_id'):
            require(row['entity_type'] == 2 and not row['hidden'] and not row['phantom_master'],
                    'review-item-scope')
            key = row['ROWID']
            require(all(row[k] is not None for k in ('last_modified','start_date','end_date')),
                    'missing-date')
            r = dict(id=ident(row['UUID']), calendar=cal['id'], source=row,
                     timestamps={k: iso(row[k]) for k in ['creation_date','last_modified',
                                 'start_date','end_date','orig_date']},
                     recurrence=related('Recurrence', key),
                     exclusions=related('ExceptionDate', key),
                     conferences=related('Conference', key),
                     alarms=related('Alarm', key, 'calendaritem_owner_id'),
                     participants=related('Participant', key),
                     attachments=related('Attachment', key),
                     categories=related('CategoryLink', key),
                     locations={k: one('Location', row[k]) for k in ['location_id',
                       'client_location_id','start_location_id','end_location_id'] if row[k]},
                     color=one('Color', row['color_id']))
            for part in r['participants']:
                part['identity'] = one('Identity', part['identity_id'])
            for alarm in r['alarms']:
                alarm['location'] = one('Location', alarm['location_id'])
            for cat in r['categories']:
                cat['category'] = one('Category', cat['category_id'])
            for att in r['attachments']:
                f = one('AttachmentFile', att['file_id'])
                require(f and f['store_id'] == store, 'attachment-store')
                resolve_attachment(f, files, src, attachments)
                att['file'] = f
            require(bool(r['recurrence']) == bool(row['has_recurrences'])
                    and bool(r['attachments']) == bool(row['has_attachment']), 'missing-relation')
            records.append(r)
    by_row = {r['source']['ROWID']: r for r in records}
    for r in records:
        parent = r['source']['orig_item_id']
        master = by_row.get(parent) if parent else r
        require(master and r['calendar'] == master['calendar'] and
                (not parent or (master['recurrence'] and r['source']['orig_date'] is not None)),
                'orphan-instance')
        r['master'] = master['id']
    require(len(set(r['id'] for r in records)) == len(records), 'duplicate-event')
    require(len(set(c['id'] for c in calendars)) == len(calendars), 'duplicate-calendar')
    return calendars, records, attachments

def rrule(rule, day=False):
    require(rule['frequency'] in (1, 2, 3, 4) and not rule['by_month_months'], 'unsupported-rule')
    freq = ('DAILY','WEEKLY','MONTHLY','YEARLY')[rule['frequency']-1]
    parts = ['FREQ='+freq, 'INTERVAL='+str(rule['interval'] or 1)]
    if rule['count']:
        parts.append('COUNT='+str(rule['count']))
    elif rule['end_date'] is not None:
        until = stamp(rule['end_date'])
        parts.append('UNTIL='+(until[:8] if day else until))
    if rule['week_start']:
        parts.append('WKST='+('MO','TU','WE','TH','FR','SA','SU')[rule['week_start']-1])
    if rule['specifier']:
        for part in rule['specifier'].split(';'):
            key, val = part.split('=')
            if key == 'D':
                val = ','.join(re.sub(r'^0(?=[A-Z])', '', x) for x in val.split(','))
                require(re.fullmatch(r'[-0-9A-Z,]+', val), 'invalid-weekday')
                parts.append('BYDAY='+val)
            else:
                require(key == 'S' and re.fullmatch(r'[-0-9,]+', val), 'unknown-selector')
                parts.append('BYSETPOS='+val)
    return ';'.join(parts)


def offset(delta):
    n = int(delta.total_seconds())
    h, m = divmod(abs(n)//60, 60)
    return ('-' if n < 0 else '+')+f'{h:02d}{m:02d}'


def vtimezone(name, first, last):
    zone = ZoneInfo(name)
    start = dt.datetime(first-1, 1, 1, tzinfo=dt.timezone.utc)
    stop = dt.datetime(last+2, 1, 1, tzinfo=dt.timezone.utc)
    lines = ['BEGIN:VTIMEZONE','TZID:'+name]
    prev = start.astimezone(zone)
    changes = collections.defaultdict(list)
    def add(before, after, local):
        kind = 'DAYLIGHT' if after.dst() else 'STANDARD'
        changes[(kind, offset(before.utcoffset()), offset(after.utcoffset()))].append(
            local.strftime('%Y%m%dT%H%M%S'))
    add(prev, prev, prev)
    while start < stop:
        end = start + dt.timedelta(days=1)
        after = end.astimezone(zone)
        if after.utcoffset() != prev.utcoffset():
            lo, hi = 0, 86400
            while hi-lo > 1:
                mid = (lo+hi)//2
                if (start+dt.timedelta(seconds=mid)).astimezone(zone).utcoffset() == prev.utcoffset():
                    lo = mid
                else:
                    hi = mid
            add(prev, after, start+dt.timedelta(seconds=hi)+prev.utcoffset())
        start, prev = end, after
    for (kind, old, new), moments in changes.items():
        lines.extend(['BEGIN:'+kind, 'DTSTART:'+moments[0], 'TZOFFSETFROM:'+old, 'TZOFFSETTO:'+new])
        if len(moments)>1:
            lines.append('RDATE:'+','.join(moments[1:]))
        lines.append('END:'+kind)
    return lines+['END:VTIMEZONE']


def moment(key, t, row, zones, end=False):
    day = row['all_day']
    zone = row['end_tz' if end else 'start_tz']
    if day:
        # Calendar stores inclusive 23:59:59 ends. iCalendar uses exclusive ends.
        if end and int(t) % 86400 == 86399:
            t += 1
        return key+';VALUE=DATE:'+stamp(t)[:8]
    if zone == '_float':
        return key+':'+stamp(t)[:-1]
    if not zone or zone in ('UTC','GMT') or re.fullmatch(r'GMT[+-]\d\d:?\d\d',zone):
        return key+':'+stamp(t)
    require(re.fullmatch(r'[A-Za-z0-9_./+-]+', zone), 'unsafe-time-zone')
    local = instant(t).astimezone(ZoneInfo(zone))
    zones[zone].append(local.year)
    return key+';TZID='+zone+':'+local.strftime('%Y%m%dT%H%M%S')


def event_lines(r, master, zones):
    row = r['source']
    mod = stamp(row['last_modified'])
    lines = ['BEGIN:VEVENT', 'UID:'+r['master'], 'DTSTAMP:'+mod, 'LAST-MODIFIED:'+mod,
             'SUMMARY:'+text(row['summary']), moment('DTSTART', row['start_date'], row, zones)]
    if row['creation_date'] is not None:
        lines.append('CREATED:'+stamp(row['creation_date']))
    require(row['end_date'] >= row['start_date'], 'end-before-start')
    if row['end_date'] > row['start_date']:
        lines.append(moment('DTEND', row['end_date'], row, zones, True))
    if r['id'] != r['master']:
        lines.append(moment('RECURRENCE-ID', row['orig_date'], master, zones))
    if row['description']:
        lines.append('DESCRIPTION:'+text(row['description']))
    if row['status'] in (1,2,3):
        lines.append('STATUS:'+('CONFIRMED','TENTATIVE','CANCELLED')[row['status']-1])
    if row['availability'] == 1:
        lines.append('TRANSP:TRANSPARENT')
    if row['url'] and not re.search(r'[\x00-\x20]', row['url']):
        lines.append('URL:'+row['url'])
    place = r['locations'].get('location_id')
    if place and (place['title'] or place['address']):
        lines.append('LOCATION:'+text(place['title'] or place['address']))
    categories = [c['category']['name'] for c in r['categories'] if c['category']]
    if categories:
        lines.append('CATEGORIES:'+','.join(text(k) for k in categories))
    for rule in r['recurrence']:
        value = rrule(rule, row['all_day'])
        end = rule['end_date']
        if end is not None and end < row['start_date']:
            lines.append('X-APPLE-ORIGINAL-RRULE:'+text(value))
        else:
            lines.append('RRULE:'+value)
            name = row['start_tz']
            if name in zones:
                zones[name].append(instant(end).year if end is not None else
                                   instant(row['start_date']).year+100)
    for ex in r['exclusions']:
        lines.append(moment('EXDATE', ex['date'], row, zones))
    for a in r['attachments']:
        if a['file']['path']:
            lines.append('ATTACH;VALUE=URI:../'+a['file']['path'])
    for a in r['alarms']:
        if a['disabled'] or a['proximity'] or a['type']:
            continue
        if a['trigger_date'] is not None:
            trigger = 'TRIGGER;VALUE=DATE-TIME:'+stamp(a['trigger_date'])
        elif a['trigger_interval'] is not None:
            seconds = int(a['trigger_interval'])
            trigger = 'TRIGGER:'+('-' if seconds < 0 else '')+'PT'+str(abs(seconds))+'S'
        else:
            continue
        lines.extend(['BEGIN:VALARM','ACTION:DISPLAY',trigger,
                      'DESCRIPTION:'+text(row['summary'] or 'Event'),'END:VALARM'])
    return lines+['END:VEVENT']


def calendar(cal, rows):
    zones = collections.defaultdict(list)
    by_id = {r['id']: r['source'] for r in rows}
    events = []
    for r in rows:
        events.extend(event_lines(r, by_id[r['master']], zones))
    lines = ['BEGIN:VCALENDAR','VERSION:2.0','PRODID:-//iCloud Export//Calendar//EN',
             'X-WR-CALNAME:'+text(cal['title'])]
    for name, years in sorted(zones.items()):
        lines.extend(vtimezone(name, min(years), max(years)))
    data = b''.join(fold(line) for line in lines+events+['END:VCALENDAR'])
    verify_ics(data, rows)
    return data


def verify_ics(data, rows):
    require(data.endswith(b'END:VCALENDAR\r\n') and
            all(len(line)<=75 for line in data.split(b'\r\n')), 'calendar-lines')
    lines = data.replace(b'\r\n ',b'').decode().split('\r\n')
    require(lines.count('BEGIN:VEVENT') == lines.count('END:VEVENT') == len(rows)
            and [s[4:] for s in lines if s.startswith('UID:')] == [r['master'] for r in rows],
            'event-identity')
    require(sum(l.startswith('RECURRENCE-ID') for l in lines) ==
            sum(r['id'] != r['master'] for r in rows), 'override-count')
    require(sum(l.startswith(('RRULE:', 'X-APPLE-ORIGINAL-RRULE:')) for l in lines) ==
            sum(len(r['recurrence']) for r in rows), 'rule-count')
    require(sum(l.startswith('EXDATE') for l in lines) ==
            sum(len(r['exclusions']) for r in rows), 'exclusion-count')
    expected_alarms = sum(not a['disabled'] and not a['proximity'] and not a['type']
                          and (a['trigger_date'] is not None or a['trigger_interval'] is not None)
                          for r in rows for a in r['alarms'])
    require(lines.count('BEGIN:VALARM') == lines.count('END:VALARM') == expected_alarms
            and sum(l.startswith(('TRIGGER:', 'TRIGGER;')) for l in lines) == expected_alarms,
            'alarm-count')
    require(sum(l.startswith('ATTACH;') for l in lines) ==
            sum(bool(a['file']['path']) for r in rows for a in r['attachments']), 'file-count')

def totals(calendars, rows, files):
    refs = [a['file'] for r in rows for a in r['attachments']]
    return dict(calendars=len(calendars), events=len(rows),
                main=sum(r['master']==r['id'] for r in rows),
                overrides=sum(r['master']!=r['id'] for r in rows),
                recurring=sum(bool(r['recurrence']) for r in rows),
                invalidRanges=sum(rule['end_date'] is not None and
                                  rule['end_date'] < r['source']['start_date']
                                  for r in rows for rule in r['recurrence']),
                exclusions=sum(len(r['exclusions']) for r in rows),
                missingCreated=sum(r['source']['creation_date'] is None for r in rows),
                alarms=sum(len(r['alarms']) for r in rows),
                attachmentReferences=len(refs), files=len(files),
                unresolved=sum(not f['path'] for f in refs))


def span(rows):
    return dates(min(creation(r['source']) for r in rows),
                 max(r['source']['last_modified'] for r in rows))


def creation(row):
    return row['last_modified'] if row['creation_date'] is None else row['creation_date']


def prepare(calendars, rows, files, work, dest, mode, stats):
    checks, items, groups = {}, {}, {}
    overall = span(rows)

    def add(name, data, times):
        rel = Path(name)
        require(drive.safe_name(name) and name not in items, 'unsafe-output')
        for parent in reversed(rel.parents):
            if parent != Path('.') and str(parent) not in items:
                p = work/parent
                p.mkdir()
                items[str(parent)] = (p, stat.S_IFDIR)
        target = dest/name
        require(target.resolve() == target, 'unsafe-destination')
        if isinstance(data, Path):
            src = data
            digest = drive.digest(src)
        else:
            digest = hashlib.sha256(data).hexdigest()
            src = target
            if not (src.is_file() and drive.dates(src) == times and drive.digest(src) == digest):
                require(mode != 'verify', 'target-differs')
                src = work/name
                with src.open('xb') as f:
                    f.write(data)
                drive.put_dates(src, times)
        items[name] = (src, stat.S_IFREG)
        checks[name] = dict(sha256=digest, times=times)

    for name, path in files.items():
        add(name, path, drive.dates(path))
    add('JSON/calendars.json', drive.encode(calendars), overall)
    for cal in calendars:
        group = [r for r in rows if r['calendar']==cal['id']]
        slug = reminders.list_slug(cal['title'] or 'Calendar', cal['id'])
        require(slug not in groups, 'calendar-name-conflict')
        groups[slug] = group
        add('iCalendar/'+slug+'.ics', calendar(cal, group), span(group) if group else overall)
        for r in group:
            for a in r['attachments']:
                f = a['file']
                if f['path']:
                    require(f['sha256']==checks[f['path']]['sha256'], 'attachment-changed')
            row = r['source']
            add('JSON/'+slug+'/'+r['id']+'.json', drive.encode(r),
                dates(creation(row), row['last_modified']))
    manifest = dict(formatVersion=1, counts=stats, files=checks)
    add('Manifests/current.json', drive.encode(manifest), overall)
    for p, kind in items.values():
        if kind == stat.S_IFDIR:
            drive.put_dates(p, overall)
    return items, checks, groups


def audit(dest, checks, groups, calendars):
    for name, info in checks.items():
        p = dest/name
        require(p.resolve()==p and drive.digest(p)==info['sha256'], 'checksum')
        require(drive.dates(p)==info['times'], 'dates')
    require(json.loads((dest/'JSON/calendars.json').read_bytes()) == calendars, 'calendar-data')
    for slug, group in groups.items():
        verify_ics((dest/'iCalendar'/(slug+'.ics')).read_bytes(), group)
        for r in group:
            p = dest/'JSON'/slug/(r['id']+'.json')
            require(json.loads(p.read_bytes()) == r, 'event-data')


def run(args):
    os.umask(0o077)
    src, dest = args.source, args.dest
    dev = drive.checked_volume(dest, args.volume_id)
    require(src.is_absolute() and src.resolve()==src and src.is_dir() and
            src != dest and dest not in src.parents and src not in dest.parents, 'source-path')
    if dest.exists() and any(p.name!='.DS_Store' for p in dest.iterdir()):
        require((dest/drive.STATE).is_dir() and not (dest/drive.STATE).is_symlink()
                and ((dest/'JSON/calendars.json').is_file() or
                     not (dest/'Manifests/current.json').exists()), 'archive-scope')
    files = [p for p,k in drive.scan({'Source':src}).values() if k==stat.S_IFREG]
    require(all(not p.lstat().st_flags & drive.DATALESS for p in files), 'offline-source')
    with tempfile.TemporaryDirectory(prefix='.calendar-work-',dir=dest.parent) as tmp:
        work = Path(tmp)
        db = snapshot(src, work, files)
        try:
            calendars, rows, attachments = collect(db, files, src)
        finally:
            db.close()
        stats = totals(calendars, rows, attachments)
        print(json.dumps(dict(calendar=stats)), flush=True)
        require(rows and (args.expected is None or len(rows)==args.expected)
                and (args.calendars is None or len(calendars)==args.calendars), 'check-count')
        items, checks, groups = prepare(calendars, rows, attachments, work, dest, args.mode, stats)
        if args.mode=='preview':
            print('Preview validated.')
            return
        require(dest.parent.stat().st_dev==dev, 'volume-changed')
        if args.mode=='export':
            require(not drive.Archive(dest,dev).copy_tree(items), 'copy-failed')
        require(not drive.verify_tree(dest,dev,items), 'verification-failed')
        audit(dest, checks, groups, calendars)
        report = json.loads((dest/drive.STATE/'verification.json').read_bytes())
        report.update(calendar=stats, verifiedJSON=len(rows), verifiedCalendars=len(calendars))
        dated = dest/drive.STATE/'runs'/(report['run']+'.calendar.json')
        if not dated.exists():
            drive.atomic(dated,drive.encode(report))
        drive.atomic(dest/drive.STATE/'calendar-verification.json',drive.encode(report))
        print('Calendar data, dates and SHA-256 verified.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('preview','export','verify'))
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--dest', type=Path, required=True)
    parser.add_argument('--volume-id', required=True)
    parser.add_argument('--expected', type=int)
    parser.add_argument('--calendars', type=int)
    args = parser.parse_args()
    try:
        run(args)
    except Exception as e:
        import traceback
        reason = str(e) if type(e)==ValueError and re.fullmatch('[a-z-]+',str(e)) else ''
        print('Stopped',type(e).__name__, getattr(e,'errno',None), reason,
              [f.lineno for f in traceback.extract_tb(e.__traceback__)[-5:]], file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())
