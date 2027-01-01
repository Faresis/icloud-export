"""Export synchronized macOS Contacts stores from an offline snapshot."""
import argparse
import base64
import collections
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import sys
import tempfile
import uuid

if __package__:
    from . import drive, reminders
else:
    import drive
    import reminders

require = drive.require
dates, iso = reminders.dates, reminders.iso
text, fold = reminders.text, reminders.fold


def key(value):
    return hashlib.sha256(value.encode()).hexdigest()[:32]


def convert(value):
    if isinstance(value, bytes):
        return {'base64': base64.b64encode(value).decode('ascii')}
    return value


def row_data(row):
    return {k: convert(row[k]) for k in row.keys() if row[k] is not None}


def card_date(value, year):
    date = reminders.instant(value)
    require(year is None or date.year == year, 'ambiguous-date')
    return ('--' if year == 1604 else date.strftime('%Y-')) + date.strftime('%m-%d')


def make_vcard(card, photo=None):
    r, values = card['record'], card['properties']
    def get(field):
        return r.get('Z'+field, '')

    name = [get(f) for f in ('LASTNAME','FIRSTNAME','MIDDLENAME','TITLE','SUFFIX')]
    display = ' '.join(x for x in (name[3], name[1], name[2], name[0], name[4]) if x)
    fallback = [v.get('ZFULLNUMBER') or v.get('ZADDRESS') for kind in ('PHONENUMBER','EMAILADDRESS')
                for v in values.get(kind, [])]
    display = display or get('ORGANIZATION') or get('NICKNAME') or next(filter(None, fallback), 'Contact')
    lines = ['BEGIN:VCARD', 'VERSION:3.0', 'UID:'+card['uid'], 'FN:'+text(display),
             'N:'+';'.join(map(text, name)), 'REV:'+reminders.stamp(r['ZMODIFICATIONDATE'])]
    if get('ORGANIZATION') or get('DEPARTMENT'):
        lines.append('ORG:'+text(get('ORGANIZATION'))+';'+text(get('DEPARTMENT')))
    for prop, column in [('TITLE','JOBTITLE'), ('NICKNAME','NICKNAME'), ('X-MAIDENNAME','MAIDENNAME'),
                         ('X-PHONETIC-FIRST-NAME','PHONETICFIRSTNAME'),
                         ('X-PHONETIC-LAST-NAME','PHONETICLASTNAME')]:
        if get(column):
            lines.append(prop+':'+text(get(column)))
    if 'ZBIRTHDAY' in r:
        birthday = card_date(r['ZBIRTHDAY'], get('BIRTHDAYYEAR') or None)
        lines.append(('BDAY;X-APPLE-OMIT-YEAR=1604:1604-'+birthday[2:]
                      if birthday.startswith('--') else 'BDAY:'+birthday))
    for v in values.get('NOTE', []):
        if v.get('ZTEXT'):
            lines.append('NOTE:'+text(v['ZTEXT']))
    if card['groups']:
        lines.append('CATEGORIES:'+','.join(text(g['name']) for g in card['groups']))
    n = 0
    for kind, prop, field in [('PHONENUMBER','TEL','ZFULLNUMBER'), ('EMAILADDRESS','EMAIL','ZADDRESS'),
                              ('POSTALADDRESS','ADR',None), ('URLADDRESS','URL','ZURL'),
                              ('RELATEDNAME','X-ABRELATEDNAMES','ZNAME'), ('CONTACTDATE','X-ABDATE',None)]:
        for v in values.get(kind, []):
            n += 1
            prefix = 'item%d.' % n
            label = v.get('ZLABEL', '')
            category = label.replace('_$!<','').replace('>!$_','').lower()
            types = []
            if category in ('home','work') and prop in ('TEL','EMAIL','ADR'):
                types.append(category.upper())
            if prop == 'TEL' and category in ('mobile','iphone','cell'):
                types.append('CELL')
            if prop == 'EMAIL':
                types.append('INTERNET')
            if v.get('ZISPRIMARY') and prop in ('TEL','EMAIL','ADR'):
                types.append('PREF')
            if kind == 'POSTALADDRESS':
                value = ';;'+';'.join(text(v.get(k)) for k in
                         ('ZSTREET','ZCITY','ZSTATE','ZZIPCODE','ZCOUNTRYNAME'))
            elif kind == 'CONTACTDATE':
                value = card_date(v['ZDATE'], v.get('ZDATEYEAR'))
            else:
                value = text(v.get(field))
            lines.append(prefix+prop+(';TYPE='+','.join(types) if types else '')+':'+value)
            if label:
                lines.append(prefix+'X-ABLabel:'+text(label))
    if photo:
        kind = 'PNG' if photo.startswith(b'\x89PNG') else 'JPEG'
        lines.append('PHOTO;ENCODING=b;TYPE='+kind+':'+base64.b64encode(photo).decode('ascii'))
    lines.append('END:VCARD')
    return b''.join(fold(s) for s in lines)


def check_vcard(data, card, photo):
    require(data.startswith(b'BEGIN:VCARD\r\nVERSION:3.0\r\n') and
            data.endswith(b'END:VCARD\r\n'), 'card-format')
    for line in data.split(b'\r\n'):
        require(len(line) <= 75, 'card-line')
        line.decode('utf8')
    lines = data.replace(b'\r\n ', b'').decode().split('\r\n')
    require([l for l in lines if l.startswith('UID:')] == ['UID:'+card['uid']], 'card-id')
    require(sum(l.startswith('FN:') for l in lines) == 1, 'card-name')
    for keyname, field in [('PHONENUMBER','TEL'), ('EMAILADDRESS','EMAIL'), ('POSTALADDRESS','ADR'),
                           ('URLADDRESS','URL'), ('CONTACTDATE','X-ABDATE'), ('RELATEDNAME','X-ABRELATEDNAMES')]:
        count = sum(bool(re.match(r'item[0-9]+\.'+field+'[:;]', l)) for l in lines)
        require(count == len(card['properties'].get(keyname, [])), 'card-property')
    photos = [base64.b64decode(l.split(':',1)[1], validate=True) for l in lines if l.startswith('PHOTO;')]
    require(photos == ([photo] if photo else []), 'photo-mismatch')


def image_bytes(raw, files):
    if raw is None:
        return None, 'absent'
    if len(raw) == 38 and raw[0] == 2:
        name = str(uuid.UUID(raw[1:37].decode('ascii')))
        require(name in files, 'missing-image-file')
        data = files[name].read_bytes()
    elif raw[:1] == b'\x01':
        data = raw[1:]
    else:
        data = raw
    if b'<html' in data[:512].lower() and b'404' in data:
        return None, 'http404'
    if data.startswith(b'\xff\xd8') and data.endswith(b'\xff\xd9'):
        return data, 'jpg'
    if data.startswith(b'\x89PNG\r\n\x1a\n') and b'IEND' in data[-16:]:
        return data, 'png'
    raise ValueError('unknown-image-format')


def timestamps(r):
    start, end = r['ZCREATIONDATE'], r['ZMODIFICATIONDATE']
    return dict(created=iso(start), modified=iso(end), times=dates(start, end))


def store_records(db, root, items):
    types = dict(db.execute('SELECT Z_ENT,Z_NAME FROM Z_PRIMARYKEY'))
    records = collections.defaultdict(dict)
    for r in db.execute('SELECT * FROM ZABCDRECORD ORDER BY ZUNIQUEID'):
        records[types[r['Z_ENT']]][r['Z_PK']] = r
    people = records['ABCDContact']
    groups = records['ABCDGroup']
    require(people and all(r['ZEXTERNALCOLLECTIONPATH'] for r in people.values()), 'store-scope')
    store = key(root.name)
    files = {}
    for p, kind in items.values():
        if kind == stat.S_IFREG and root in p.parents and re.fullmatch('[a-fA-F0-9-]{36}', p.name):
            require(p.name.lower() not in files, 'duplicate-image-file')
            files[p.name.lower()] = p
    props = {k:collections.defaultdict(list) for k in people}
    for table, in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'ZABCD*' ORDER BY name"):
        require(re.fullmatch('ZABCD[A-Z0-9_]+', table), 'table-name')
        if table in ('ZABCDRECORD','ZABCDCONTACTINDEX'):
            continue
        columns = {c[1] for c in db.execute('PRAGMA table_info('+table+')')}
        owner = next((n for n in ('ZOWNER','ZCONTACT') if n in columns), None)
        if not owner:
            continue
        order = 'ZORDERINGINDEX,Z_PK' if 'ZORDERINGINDEX' in columns else 'Z_PK'
        for row in db.execute('SELECT * FROM '+table+' ORDER BY '+order):
            if row[owner] in people:
                props[row[owner]][table[5:]].append(row_data(row))
    ids = {k:key(store+':'+r['ZUNIQUEID']) for k,r in people.items()}
    group_ids = {k:key(store+':'+r['ZUNIQUEID']) for k,r in groups.items()}
    members = collections.defaultdict(list)
    links = collections.defaultdict(list)
    for k,g in db.execute('SELECT Z_22CONTACTS,Z_19PARENTGROUPS1 FROM Z_22PARENTGROUPS ORDER BY 1,2'):
        require(k in people and g in groups, 'group-reference')
        members[g].append(ids[k])
        if groups[g]['ZEXTERNALUUID']:
            links[k].append(dict(id=group_ids[g], name=groups[g]['ZNAME']))
    children = collections.defaultdict(list)
    for child,parent in db.execute('SELECT Z_18CHILDGROUPS,Z_19PARENTGROUPS FROM Z_18PARENTGROUPS ORDER BY 1,2'):
        children[parent].append(group_ids[child])
    group_data = [dict(id=group_ids[k], name=r['ZNAME'], automatic=not bool(r['ZEXTERNALUUID']),
                       members=sorted(members[k]), children=sorted(children[k]), record=row_data(r),
                       **timestamps(r)) for k,r in groups.items()]
    cards, images = [], {}
    for k,r in people.items():
        card = dict(id=ids[k], store=store, uid=str(uuid.UUID(ids[k])), record=row_data(r),
                    properties=dict(props[k]), groups=sorted(links[k], key=lambda g:g['id']), **timestamps(r))
        for field,col,folder in [('photo','ZIMAGEDATA','Photos'), ('thumbnail','ZTHUMBNAILIMAGEDATA','Thumbnails')]:
            data,kind = image_bytes(r[col],files)
            info = dict(status=kind)
            if data:
                path = folder+'/'+store+'/'+ids[k]+'.'+kind
                images[path] = data
                info.update(path=path, sha256=hashlib.sha256(data).hexdigest())
            card[field] = info
        card['missingPhoto'] = bool(r['ZIMAGEREFERENCE'] or r['ZTHUMBNAILIMAGEDATA']) and 'path' not in card['photo']
        cards.append(card)
    require(len(ids) == len(set(ids.values())), 'duplicate-card')
    return dict(id=store, cards=cards, groups=group_data, images=images)

def check_wal(path):
    if not path.exists() or not path.stat().st_size:
        return
    data = path.read_bytes()
    magic,version,page = struct.unpack('>III',data[:12])
    require(magic in (0x377f0682,0x377f0683) and 512 <= page <= 65536 and page%8 == 0, 'wal-header')
    def checksum(part, state):
        a,b = state
        for x,y in struct.iter_unpack(('>' if magic&1 else '<')+'II',part):
            a = (a+x+b)&0xffffffff
            b = (b+y+a)&0xffffffff
        return a,b
    state = checksum(data[:24], (0,0))
    require(state == struct.unpack('>II',data[24:32]), 'wal-header-checksum')
    last = 0
    for pos in range(32,len(data),page+24):
        frame = data[pos:pos+page+24]
        require(len(frame) == page+24 and frame[8:16] == data[16:24], 'wal-frame')
        state = checksum(frame[:8]+frame[24:], state)
        require(state == struct.unpack('>II',frame[16:24]), 'wal-checksum')
        last = int.from_bytes(frame[4:8],'big')
    require(last or len(data) == 32, 'uncommitted-wal')


def snapshot(src, dest, work, expected_stores):
    require(src.is_absolute() and src.resolve()==src and src!=dest and dest not in src.parents
            and src not in dest.parents, 'snapshot-path')
    sources = src/'Sources'
    require(sources.is_dir() and not sources.is_symlink(), 'sources')
    dbs = sorted(p for d in sources.iterdir() if not d.is_symlink() and d.is_dir()
                 for p in d.glob('*.abcddb'))
    roots = {p.parent for p in dbs}
    require(len(dbs)==len(roots)>0 and (expected_stores is None or len(dbs)==expected_stores), 'store-count')
    items = drive.scan({'Native/'+p.name:p for p in roots})
    native = work/'Native'
    native.mkdir()
    items['Native'] = (native,stat.S_IFDIR)
    require(all(k!=stat.S_IFLNK and not p.lstat().st_flags & drive.DATALESS
                for p,k in items.values()), 'unsafe-source')
    fingerprints = {p:drive.digest(p) for p,k in items.values() if k==stat.S_IFREG}
    stores = []
    for i,p in enumerate(dbs):
        out = work/('contacts-%d.sqlite'%i)
        for suffix in ('','-wal','-journal'):
            f = Path(str(p)+suffix)
            if f.exists():
                require(f in fingerprints, 'source-file')
                to = Path(str(out)+suffix)
                shutil.copyfile(f,to)
                require(drive.digest(to)==fingerprints[f], 'source-changed')
        check_wal(Path(str(out)+'-wal'))
        db = reminders.connect(out)
        try:
            require(db.execute('PRAGMA integrity_check').fetchall()[0][0]=='ok', 'database-integrity')
            stores.append(store_records(db,p.parent,items))
        finally:
            db.close()
    return stores,items,fingerprints


def summary(stores):
    cards = [c for s in stores for c in s['cards']]
    groups = [g for s in stores for g in s['groups'] if not g['automatic']]
    return dict(stores=len(stores), cards=len(cards), groups=len(groups),
        memberships=sum(len(g['members']) for g in groups),
        automaticGroups=sum(len(s['groups']) for s in stores)-len(groups),
        photos=sum('path' in c['photo'] for c in cards),
        thumbnails=sum('path' in c['thumbnail'] for c in cards),
        missingPhotos=sum(c['missingPhoto'] for c in cards),
        failedThumbnails=sum(c['thumbnail']['status']=='http404' for c in cards),
        phones=sum(len(c['properties'].get('PHONENUMBER',[])) for c in cards),
        emails=sum(len(c['properties'].get('EMAILADDRESS',[])) for c in cards))


def span(rows):
    return min(r['times'][:2] for r in rows) + max(r['times'][2:] for r in rows)


def prepare(stores,items,work,dest,stats,mode):
    all_times = span([c for s in stores for c in s['cards']])
    dirs = {Path('Native'):all_times} if 'Native' in items else {}
    checks = {}
    for name,(p,kind) in items.items():
        if kind==stat.S_IFREG:
            checks[name] = dict(sha256=drive.digest(p),times=drive.dates(p))

    def generate(name,data,times):
        require(drive.safe_name(name) and name not in items, 'overlap')
        for parent in reversed(Path(name).parents):
            if parent!=Path('.') and parent not in dirs:
                (work/parent).mkdir()
                dirs[parent] = all_times
                items[str(parent)] = (work/parent,stat.S_IFDIR)
        out = dest/name
        require(out.resolve()==out, 'unsafe-target')
        digest = hashlib.sha256(data).hexdigest()
        if not (out.is_file() and drive.dates(out)==times and drive.digest(out)==digest):
            require(mode!='verify', 'generated-difference')
            out = work/name
            with out.open('xb') as f:
                f.write(data)
            drive.put_dates(out,times)
        checks[name] = dict(sha256=digest, times=times)
        items[name] = (out,stat.S_IFREG)

    for s in stores:
        prefix = s['id']+'/'
        for card in s['cards']:
            filename = prefix+card['id']
            photo = s['images'].get(card['photo'].get('path'))
            for field in ('photo','thumbnail'):
                path = card[field].get('path')
                if path:
                    generate(path,s['images'][path],card['times'])
            vcf = make_vcard(card,photo)
            check_vcard(vcf,card,photo)
            generate('vCards/'+filename+'.vcf',vcf,card['times'])
            generate('JSON/'+filename+'.json',drive.encode(card),card['times'])
        for group in s['groups']:
            generate('Groups/'+prefix+group['id']+'.json',drive.encode(group),group['times'])
    generate('Manifests/current.json',drive.encode(dict(formatVersion=1,counts=stats,files=checks)),all_times)
    for d,t in dirs.items():
        drive.put_dates(work/d,t)
    return checks


def audit(dest,stores,checks):
    for name,expected in checks.items():
        p = dest/name
        require(p.resolve()==p and drive.digest(p)==expected['sha256'], 'checksum')
        require(drive.dates(p)==expected['times'], 'timestamps')
    for s in stores:
        for card in s['cards']:
            name = s['id']+'/'+card['id']
            require(json.loads((dest/'JSON'/(name+'.json')).read_bytes())==card, 'contact-data')
            check_vcard((dest/'vCards'/(name+'.vcf')).read_bytes(),card,s['images'].get(card['photo'].get('path')))
        for group in s['groups']:
            p = dest/'Groups'/s['id']/(group['id']+'.json')
            require(json.loads(p.read_bytes())==group, 'group-data')


def run(args):
    os.umask(0o077)
    src,dest = args.source,args.dest
    dev = drive.checked_volume(dest,args.volume_id)
    if dest.exists():
        require(dest.is_dir() and ((dest/drive.STATE/'records.jsonl').is_file()
                or not any(dest.iterdir())), 'unexpected-destination')
    with tempfile.TemporaryDirectory(prefix='.contacts-work-',dir=dest.parent) as temp:
        work = Path(temp)
        stores,items,before = snapshot(src,dest,work,args.stores)
        stats = summary(stores)
        print(json.dumps(dict(contacts=stats)),flush=True)
        require(stats['cards'] and (args.expected is None or stats['cards']==args.expected), 'check-count')
        if args.mode!='preview':
            require(args.stores and args.expected, 'expected-counts-required')
        checks = prepare(stores,items,work,dest,stats,args.mode)
        require(all(drive.digest(p)==digest for p,digest in before.items()), 'source-changed')
        if args.mode=='preview':
            print('Preview validated.',flush=True)
            return
        require(dest.parent.stat().st_dev==dev, 'volume-changed')
        if args.mode=='export':
            require(not drive.Archive(dest,dev).copy_tree(items), 'copy-failed')
        require(not drive.verify_tree(dest,dev,items), 'verification-failed')
        audit(dest,stores,checks)
        report = json.loads((dest/drive.STATE/'verification.json').read_bytes())
        report.update(contacts=stats,verifiedJSON=stats['cards'],verifiedVCards=stats['cards'])
        dated = dest/drive.STATE/'runs'/(report['run']+'.contacts.json')
        if not dated.exists():
            drive.atomic(dated,drive.encode(report))
        drive.atomic(dest/drive.STATE/'contacts-verification.json',drive.encode(report))
        print('SHA-256, contact data, vCards, groups and dates verified.',flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=('preview','export','verify'))
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--dest',type=Path,required=True)
    parser.add_argument('--volume-id',required=True)
    parser.add_argument('--expected',type=int)
    parser.add_argument('--stores',type=int)
    args = parser.parse_args()
    try:
        run(args)
    except Exception as e:
        import traceback
        reason = str(e) if type(e)==ValueError and re.fullmatch('[a-z-]+',str(e)) else ''
        print('Stopped',type(e).__name__,getattr(e,'errno',None),reason,
              [f.lineno for f in traceback.extract_tb(e.__traceback__)[-5:]],file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())
