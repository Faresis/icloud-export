"""Export a static Apple Reminders snapshot on macOS. Print aggregate results only."""
import argparse
import base64
import collections
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import unicodedata
import uuid
from zoneinfo import ZoneInfo

if __package__:
    from . import drive
else:
    import drive

require = drive.require
EPOCH = dt.datetime(2001, 1, 1, tzinfo=dt.timezone.utc)
FREQUENCIES = ('DAILY', 'WEEKLY', 'MONTHLY', 'YEARLY')
SELECTORS = {
    'BYMONTHDAY': 'ZDAYSOFTHEMONTH', 'BYMONTH': 'ZMONTHSOFTHEYEAR',
    'BYSETPOS': 'ZSETPOSITIONS', 'BYYEARDAY': 'ZDAYSOFTHEYEAR',
    'BYWEEKNO': 'ZWEEKSOFTHEYEAR', 'BYDAY': 'ZDAYSOFTHEWEEK'
}


def uid(x):
    return str(uuid.UUID(bytes=x)) if isinstance(x,bytes) else str(uuid.UUID(x))


def opaque(x):
    if isinstance(x,bytes):
        try:
            return json.loads(x)
        except (ValueError,UnicodeError):
            return {'base64':base64.b64encode(x).decode('ascii')}
    return x


def instant(x):
    return EPOCH+dt.timedelta(seconds=x)


def iso(x):
    return instant(x).isoformat(timespec='microseconds').replace('+00:00','Z') if x is not None else None


def dates(created,modified):
    result=[]
    for t in (created,modified):
        sec,ns=divmod(round(t*1_000_000_000),1_000_000_000)
        result.extend((sec+978307200,ns))
    return result


def stamp(x):
    return instant(x).strftime('%Y%m%dT%H%M%SZ')


def text(s):
    s=re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '',s or '')
    return (s.replace('\\','\\\\').replace('\r\n','\n').replace('\r','\n')
            .replace('\n','\\n').replace(';','\\;').replace(',','\\,'))


def fold(line):
    require('\r' not in line and '\n' not in line,'ical-line')
    chunks=[]
    current=bytearray()
    for ch in line:
        b=ch.encode()
        if len(current)+len(b)>75:
            chunks.append(bytes(current))
            current=bytearray(b' ')
        current.extend(b)
    return b'\r\n'.join(chunks+[bytes(current)])+b'\r\n'


def rule(row):
    freq=row['ZFREQUENCY']
    require(isinstance(freq,int) and 0<=freq<len(FREQUENCIES),'recurrence-frequency')
    interval=row['ZINTERVAL'] or 1
    require(isinstance(interval,int) and interval>0,'recurrence-interval')
    parts=['FREQ='+FREQUENCIES[freq],'INTERVAL='+str(interval)]
    selectors={}
    portable=True
    for field,col in SELECTORS.items():
        if row[col] is not None:
            values=opaque(row[col])
            selectors[field]=values
            if not values:
                continue
            if field=='BYDAY' or not isinstance(values,list) or not all(type(v)==int for v in values):
                portable=False
                continue
            parts.append(field+'='+','.join(map(str,values)))
    if row['ZOCCURRENCECOUNT']:
        parts.append('COUNT='+str(int(row['ZOCCURRENCECOUNT'])))
    elif row['ZENDDATE'] is not None:
        parts.append('UNTIL='+stamp(row['ZENDDATE']))
    if row['ZFIRSTDAYOFTHEWEEK'] in range(1,8):
        parts.append('WKST='+('SU','MO','TU','WE','TH','FR','SA')[row['ZFIRSTDAYOFTHEWEEK']-1])
    return dict(id=uid(row['ZIDENTIFIER']),frequency=FREQUENCIES[freq],interval=interval,
                firstWeekday=row['ZFIRSTDAYOFTHEWEEK'],count=row['ZOCCURRENCECOUNT'],
                end=iso(row['ZENDDATE']),selectors=selectors,rrule=';'.join(parts) if portable else None)


def alarm_utc(data):
    if not isinstance(data,dict):
        return None
    zone=(data.get('timeZone') or {}).get('identifier')
    if zone and all(isinstance(data.get(k),int) for k in ('year','month','day','hour','minute')):
        try:
            instant_local=dt.datetime(*(data[k] for k in ('year','month','day','hour','minute')),
                                      data.get('second',0),tzinfo=ZoneInfo(zone))
            return instant_local.astimezone(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        except (KeyError,ValueError,OverflowError):
            pass
    return None


def todo(r):
    d=r['sourceDates']
    lines=['BEGIN:VTODO','UID:'+r['id'],'DTSTAMP:'+stamp(d['modified']),
           'CREATED:'+stamp(d['created']),'LAST-MODIFIED:'+stamp(d['modified']),
           'SUMMARY:'+text(r['title']),'STATUS:'+('COMPLETED' if r['completed'] else 'NEEDS-ACTION'),
           'PRIORITY:'+str(int(r['priority'] or 0)),
           'X-APPLE-FLAGGED:'+('TRUE' if r['flagged'] else 'FALSE')]
    if r['notes']:
        lines.append('DESCRIPTION:'+text(r['notes']))
    if r['parent']:
        lines.append('RELATED-TO;RELTYPE=PARENT:'+r['parent'])
    if d['completed'] is not None:
        lines.append('COMPLETED:'+stamp(d['completed']))
    if r['tags']:
        lines.append('CATEGORIES:'+','.join(text(t['name']) for t in r['tags']))
    day=r['allDay']
    def calendar_time(k,t):
        return k+(';VALUE=DATE:'+stamp(t)[:8] if day else ':'+stamp(t))
    if d['start'] is not None:
        # Avoid an invalid DUE <= DTSTART pair. Preserve the exact start in JSON.
        valid=d['due'] is None or (stamp(d['start'])[:8 if day else 16]<stamp(d['due'])[:8 if day else 16])
        lines.append(calendar_time('DTSTART' if valid else 'X-APPLE-START',d['start']))
    if d['due'] is not None:
        lines.append(calendar_time('DUE',d['due']))
    if r['timeZone']:
        lines.append('X-APPLE-TIMEZONE:'+text(r['timeZone']))
    for rule_data in r['recurrence']:
        if rule_data['rrule']:
            rr=rule_data['rrule']
            if day:
                rr=re.sub(r'UNTIL=(\d{8})T\d+Z',r'UNTIL=\1',rr)
            lines.append('RRULE:'+rr)
    for i,url in enumerate(r['urls']):
        link=url['url']
        if link and re.match(r'(?i)^https?://',link) and not re.search(r'[\s\x00-\x1f]',link):
            lines.append(('URL:' if i==0 else 'ATTACH;VALUE=URI:')+link)
        else:
            lines.append('X-APPLE-URL:'+text(link))
    for f in r['attachments']:
        lines.append('ATTACH;VALUE=URI:../'+f['path'])
    for a in r['alarms']:
        if a.get('utc'):
            lines.extend(['BEGIN:VALARM','ACTION:DISPLAY','DESCRIPTION:'+text(r['title'] or 'Reminder'),
                          'TRIGGER;VALUE=DATE-TIME:'+a['utc'],'END:VALARM'])
    lines.append('END:VTODO')
    return b''.join(fold(line) for line in lines)


def calendar(name,rows):
    return (b'BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//iCloud Export//Reminders//EN\r\n'
            +fold('X-WR-CALNAME:'+text(name))+b''.join(todo(r) for r in rows)+b'END:VCALENDAR\r\n')


def verify_calendar(data,rows):
    require(data.endswith(b'END:VCALENDAR\r\n'),'calendar-end')
    for line in data.split(b'\r\n'):
        require(len(line)<=75,'calendar-fold')
        line.decode('utf-8')
    unfolded=data.replace(b'\r\n ',b'').decode().split('\r\n')
    ids=[s[4:] for s in unfolded if s.startswith('UID:')]
    require(ids==[r['id'] for r in rows] and len(ids)==len(set(ids)),'calendar-ids')
    require(unfolded.count('BEGIN:VTODO')==unfolded.count('END:VTODO')==len(rows),'calendar-count')
    require(unfolded.count('STATUS:COMPLETED')==sum(r['completed'] for r in rows),'calendar-status')
    require(sum(s.startswith('RRULE:') for s in unfolded)==sum(
        bool(rule['rrule']) for r in rows for rule in r['recurrence']),'calendar-rules')


def database_files(src,work,items):
    stores=sorted(p for p,k in items.values() if k==stat.S_IFREG and
                  p.suffix=='.sqlite' and p.parent.name=='Stores')
    require(stores,'no-database')
    available={p for p,k in items.values() if k==stat.S_IFREG}
    targets=[]
    for i,path in enumerate(stores):
        to=work/('store-%d.sqlite'%i)
        for suffix in ('','-wal','-journal'):
            p=Path(str(path)+suffix)
            if os.path.lexists(p):
                require(p in available,'unsafe-db-file')
                dst=Path(str(to)+suffix)
                shutil.copyfile(p,dst)
                require(drive.digest(p)==drive.digest(dst),'copy-changed')
        db=connect(to)
        try:
            require(db.execute('PRAGMA integrity_check(1)').fetchone()[0]=='ok','database-integrity')
            if db.execute('SELECT count(*) FROM ZREMCDREMINDER WHERE NOT coalesce(ZMARKEDFORDELETION,0)').fetchone()[0]:
                targets.append(to)
        finally:
            db.close()
    require(len(targets)==1,'multiple-or-missing-populated-stores')
    return targets[0],len(stores)


def connect(path):
    db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)
    db.row_factory=sqlite3.Row
    for option in ['query_only=ON','temp_store=MEMORY','trusted_schema=OFF']:
        db.execute('PRAGMA '+option)
    db.execute('BEGIN')
    return db


def active(db,table,where=''):
    return db.execute('SELECT * FROM '+table+' WHERE NOT coalesce(ZMARKEDFORDELETION,0) '+
                      where+' ORDER BY ZIDENTIFIER')


def list_slug(name,identifier):
    title=re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]', '-',unicodedata.normalize('NFC',name or 'List'))
    return (title.encode()[:100].decode('utf8','ignore').strip(' .') or 'List')+' - '+identifier[:8]


def load(db,items):
    types=dict(db.execute('SELECT Z_ENT,Z_NAME FROM Z_PRIMARYKEY'))
    lists={}
    for row in active(db,'ZREMCDBASELIST'):
        ident=uid(row['ZIDENTIFIER'])
        typ=types[row['Z_ENT']]
        require(typ in ('REMCDList','REMCDSmartList'),'list-type')
        lists[row['Z_PK']]=dict(id=ident,name=row['ZNAME'],smart=typ=='REMCDSmartList',
            smartType=row['ZSMARTLISTTYPE'],filterData=opaque(row['ZFILTERDATA']),
            color=opaque(row['ZCOLOR']),emblem=opaque(row['ZBADGEEMBLEM']),group=bool(row['ZISGROUP']),
            pinned=bool(row['ZISPINNEDBYCURRENTUSER']),sharingStatus=row['ZSHARINGSTATUS'],
            sortingStyle=opaque(row['ZSORTINGSTYLE']),order=row['ZDADISPLAYORDER'],
            parentKey=row['ZPARENTLIST'] or row['ZPARENTLIST1'],
            memberships=opaque(row['ZMEMBERSHIPSOFREMINDERSINSECTIONSASDATA']),
            itemOrder=opaque(row['ZREMINDERIDSMERGEABLEORDERING_V2_JSON']),sections=[])
    for info in lists.values():
        parent=info.pop('parentKey')
        info['parent']=lists[parent]['id'] if parent in lists else None
    for row in active(db,'ZREMCDBASESECTION'):
        ref=row['ZLIST'] or row['ZSMARTLIST']
        if ref in lists:
            lists[ref]['sections'].append(dict(id=uid(row['ZIDENTIFIER']),name=row['ZDISPLAYNAME'],
                                               created=iso(row['ZCREATIONDATE'])))
    records={}
    for row in active(db,'ZREMCDREMINDER'):
        require(row['ZLIST'] in lists,'unknown-list')
        raw=dict(created=row['ZCREATIONDATE'],modified=row['ZLASTMODIFIEDDATE'],
                 start=row['ZSTARTDATE'],due=row['ZDUEDATE'],completed=row['ZCOMPLETIONDATE'])
        require(raw['created'] is not None and raw['modified'] is not None,'missing-dates')
        item=dict(id=uid(row['ZIDENTIFIER']),listId=lists[row['ZLIST']]['id'],title=row['ZTITLE'],
            notes=row['ZNOTES'],parent=row['ZPARENTREMINDER'],completed=bool(row['ZCOMPLETED']),
            priority=row['ZPRIORITY'],flagged=bool(row['ZFLAGGED']),order=row['ZICSDISPLAYORDER'],
            allDay=bool(row['ZALLDAY']),timeZone=row['ZTIMEZONE'],displayTimeZone=row['ZDISPLAYDATETIMEZONE'],
            calendarId=row['ZDACALENDARITEMUNIQUEIDENTIFIER'],calendarURL=row['ZICSURL'],
            relativeAlerts=opaque(row['ZDUEDATEDELTAALERTSDATA']),urgent=bool(row['ZISURGENTSTATEENABLEDFORCURRENTUSER']),
            urgentAlerts=opaque(row['ZURGENTPRESENTATIONALARMSASDATA']),sourceDates=raw,
            tags=[],recurrence=[],attachments=[],urls=[],alarms=[])
        for k,v in raw.items():
            item[k+'At']=iso(v)
        if item['allDay'] and raw['due'] is not None:
            item['dueDate']=instant(raw['due']).date().isoformat()
        records[row['Z_PK']]=item
    require(len(records)==len({r['id'] for r in records.values()}),'duplicate-reminder')
    for r in records.values():
        if r['parent'] is not None:
            require(r['parent'] in records,'missing-parent')
            r['parent']=records[r['parent']]['id']
    alerts={};triggers=[];images={}
    media={p.stem.lower():p for p,k in items.values() if k==stat.S_IFREG and
           re.fullmatch('[a-fA-F0-9]{128}',p.stem)}
    for row in active(db,'ZREMCDOBJECT'):
        typ=types[row['Z_ENT']]
        if typ=='REMCDAlarm' and row['ZREMINDER'] in records:
            alerts[row['Z_PK']]=(row['ZREMINDER'],uid(row['ZIDENTIFIER']),row['ZACKNOWLEDGEDDATE'])
        elif typ.startswith('REMCDAlarm') and typ.endswith('Trigger'):
            triggers.append(row)
        elif typ=='REMCDHashtag' and row['ZREMINDER3'] in records:
            records[row['ZREMINDER3']]['tags'].append(dict(id=uid(row['ZIDENTIFIER']),name=row['ZNAME1']))
        elif typ=='REMCDRecurrenceRule' and row['ZREMINDER4'] in records:
            records[row['ZREMINDER4']]['recurrence'].append(rule(row))
        elif typ.endswith('Attachment') and row['ZREMINDER2'] in records:
            r=records[row['ZREMINDER2']]
            ident=uid(row['ZIDENTIFIER'])
            if typ=='REMCDURLAttachment':
                r['urls'].append(dict(id=ident,url=row['ZURL'],title=row['ZTITLE'],uti=row['ZUTI']))
                continue
            checksum=(row['ZSHA512SUM'] or '').lower()
            p=media.get(checksum)
            require(p and p.stat().st_size==row['ZFILESIZE'],'attachment-size')
            h=hashlib.sha512()
            with p.open('rb') as f:
                for block in iter(lambda:f.read(1024*1024),b''):
                    h.update(block)
            require(h.hexdigest()==checksum,'attachment-sha512')
            require(re.fullmatch(r'\.[a-zA-Z0-9]{1,12}',p.suffix),'extension')
            rel='Attachments/'+ident+p.suffix.lower()
            images[rel]=p
            r['attachments'].append(dict(id=ident,path=rel,filename=row['ZFILENAME'],uti=row['ZUTI'],
                width=row['ZWIDTH'],height=row['ZHEIGHT'],bytes=row['ZFILESIZE'],sha512=checksum))
    for row in triggers:
        if row['ZALARM'] not in alerts:
            continue
        ref,alarmid,ack=alerts[row['ZALARM']]
        data=opaque(row['ZDATECOMPONENTSDATA'])
        records[ref]['alarms'].append(dict(id=alarmid,trigger=uid(row['ZIDENTIFIER']),
            type=types[row['Z_ENT']],acknowledged=iso(ack),components=data,utc=alarm_utc(data),
            event=row['ZEVENT'],interval=row['ZTIMEINTERVAL'],proximity=row['ZPROXIMITY'],
            latitude=row['ZLATITUDE'],longitude=row['ZLONGITUDE'],radius=row['ZRADIUS']))
    return list(lists.values()),list(records.values()),images


def totals(lists,records):
    return dict(lists=sum(not v['smart'] for v in lists),smartLists=sum(v['smart'] for v in lists),
        total=len(records),topLevel=sum(r['parent'] is None for r in records),
        subtasks=sum(r['parent'] is not None for r in records),
        completed=sum(r['completed'] for r in records),active=sum(not r['completed'] for r in records),
        due=sum(r['dueAt'] is not None for r in records),flagged=sum(r['flagged'] for r in records),
        recurrence=sum(len(r['recurrence']) for r in records),
        calendarRules=sum(bool(v['rrule']) for r in records for v in r['recurrence']),
        tags=sum(len(r['tags']) for r in records),urls=sum(len(r['urls']) for r in records),
        attachments=sum(len(r['attachments']) for r in records),
        alarms=sum(len(r['alarms']) for r in records),
        calendarAlarms=sum(bool(a['utc']) for r in records for a in r['alarms']),
        notes=sum(r['notes'] is not None for r in records))


def checked_source(src,dest):
    require(src.is_absolute() and src.resolve()==src and (src/'Container_v1/Stores').is_dir()
            and src!=dest and dest not in src.parents and src not in dest.parents,'snapshot-path')
    items=drive.scan({'Native':src})
    require(all(not p.lstat().st_flags & drive.DATALESS for p,k in items.values()),'offline')
    return items


def prepare(items,lists,records,images,work,dest,mode,stats):
    directory_times={}
    checks={}
    folders={}
    all_times=dates(min(r['sourceDates']['created'] for r in records),
                    max(r['sourceDates']['modified'] for r in records))

    def add_dir(path):
        if path==Path('.') or path in directory_times:
            return
        add_dir(path.parent)
        require(drive.safe_name(str(path)),'unsafe-path')
        (work/path).mkdir()
        directory_times[path]=all_times
        items[str(path)]=(work/path,stat.S_IFDIR)

    def generate(name,data,dates_value):
        rel=Path(name)
        require(drive.safe_name(name) and name not in items,'overlap')
        add_dir(rel.parent)
        out=dest/rel
        require(out.resolve()==out,'unsafe-target')
        digest=hashlib.sha256(data).hexdigest()
        if not (out.exists() and stat.S_ISREG(out.lstat().st_mode)
                and drive.dates(out)==dates_value and drive.digest(out)==digest):
            require(mode!='verify','generated-difference')
            out=work/rel
            with out.open('xb') as f:
                f.write(data)
            drive.put_dates(out,dates_value)
        checks[name]=dict(sha256=digest,times=dates_value)
        items[name]=(out,stat.S_IFREG)

    for name,(p,k) in items.items():
        if k==stat.S_IFREG:
            checks[name]=dict(sha256=drive.digest(p),times=drive.dates(p))
    for name,p in images.items():
        add_dir(Path('Attachments'))
        items[name]=(p,stat.S_IFREG)
        checks[name]=dict(sha256=drive.digest(p),times=drive.dates(p))
    generate('JSON/lists.json',drive.encode(lists),all_times)
    for info in lists:
        if info['smart']:
            continue
        slug=list_slug(info['name'],info['id'])
        folders[info['id']]=slug
        add_dir(Path('JSON')/slug)
        rows=[r for r in records if r['listId']==info['id']]
        ics=calendar(info['name'],rows)
        verify_calendar(ics,rows)
        span=dates(min(r['sourceDates']['created'] for r in rows),
                   max(r['sourceDates']['modified'] for r in rows)) if rows else all_times
        generate('iCalendar/'+slug+'.ics',ics,span)
    for r in records:
        d=r['sourceDates']
        name='JSON/'+folders[r['listId']]+'/'+r['id']+'.json'
        generate(name,drive.encode(r),dates(d['created'],d['modified']))
    manifest=drive.encode(dict(formatVersion=1,counts=stats,files=checks))
    generate('Manifests/current.json',manifest,all_times)
    for path,values in directory_times.items():
        drive.put_dates(work/path,values)
    require(len(items)==len({unicodedata.normalize('NFD',x).casefold() for x in items}),'case-collision')
    return checks,folders


def audit(dest,checks,folders,records):
    for name,row in checks.items():
        p=dest/name
        require(p.resolve()==p and drive.digest(p)==row['sha256'],'checksum')
        require(drive.dates(p)==row['times'],'timestamps')
    for r in records:
        p=dest/'JSON'/folders[r['listId']]/(r['id']+'.json')
        require(json.loads(p.read_bytes())==r,'record-data')
    for list_id,slug in folders.items():
        verify_calendar((dest/'iCalendar'/(slug+'.ics')).read_bytes(),
                        [r for r in records if r['listId']==list_id])


def run(args):
    os.umask(0o077)
    src,dest=args.source,args.dest
    dev=drive.checked_volume(dest,args.volume_id)
    items=checked_source(src,dest)
    with tempfile.TemporaryDirectory(prefix='.reminders-work-',dir=dest.parent) as temp:
        work=Path(temp)
        database,n=database_files(src,work,items)
        db=connect(database)
        try:
            lists,records,images=load(db,items)
        finally:
            db.close()
        stats=totals(lists,records)
        stats['databases']=n
        require(stats['total']>0 and (args.expected is None or stats['total']==args.expected),
                'check-count')
        print(json.dumps(dict(reminders=stats)),flush=True)
        checks,folders=prepare(items,lists,records,images,work,dest,args.mode,stats)
        if args.mode=='preview':
            print('Preview validated.',flush=True)
            return
        require(dest.parent.stat().st_dev==dev,'volume-changed')
        if args.mode=='export':
            require(not drive.Archive(dest,dev).copy_tree(items),'copy-failed')
        require(not drive.verify_tree(dest,dev,items),'verification-failed')
        audit(dest,checks,folders,records)
        report=json.loads((dest/drive.STATE/'verification.json').read_bytes())
        report.update(reminders=stats,verifiedJSON=len(records),verifiedCalendars=len(folders))
        dated=dest/drive.STATE/'runs'/(report['run']+'.reminders.json')
        if not dated.exists():
            drive.atomic(dated,drive.encode(report))
        drive.atomic(dest/drive.STATE/'reminders-verification.json',drive.encode(report))
        print('SHA-256, JSON data, calendar records and dates verified.',flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=('preview','export','verify'))
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--dest',type=Path,required=True)
    parser.add_argument('--volume-id',required=True)
    parser.add_argument('--expected',type=int)
    args=parser.parse_args()
    try:
        run(args)
    except Exception as e:
        import traceback
        reason=str(e) if type(e)==ValueError and re.fullmatch('[a-z-]+',str(e)) else ''
        print('Stopped',type(e).__name__,getattr(e,'errno',None),reason,
              [f.lineno for f in traceback.extract_tb(e.__traceback__)[-5:]],file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())
