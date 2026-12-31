"""Archive an offline group.com.apple.notes copy on encrypted APFS. Python 3.9+."""
import argparse
import collections
import datetime as dt
import fcntl
import hashlib
import html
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
import urllib.parse
import zlib

if __package__:
    from . import drive
else:
    import drive

require = drive.require
STORE = 'NoteStore.sqlite'
TABLE = 'ZICCLOUDSYNCINGOBJECT'
EPOCH = 978307200


def native_items(src):
    require(src.is_absolute() and src.resolve() == src and src.is_dir()
            and (src / STORE).is_file() and (src / 'Accounts').is_dir(), 'source-folder')
    items = drive.scan({'Native': src})
    require(all(kind != stat.S_IFLNK and not path.lstat().st_flags & drive.DATALESS
                for path, kind in items.values()), 'source-link-or-placeholder')
    return items


def snapshot(src, work):
    # SQLite may update shared memory even on a read-only connection.
    # Use a disposable copy of the database and its transaction log on encrypted storage.
    for suffix in ('', '-wal', '-journal'):
        p = src / (STORE + suffix)
        if p.exists():
            dest = work / p.name
            shutil.copyfile(p, dest)
            require(drive.digest(p) == drive.digest(dest), 'sqlite-copy')
    db = sqlite3.connect((work / STORE).as_uri()+'?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA query_only=ON')
    db.execute('PRAGMA trusted_schema=OFF')
    db.execute('PRAGMA temp_store=MEMORY')
    db.execute('BEGIN')
    require(db.execute('PRAGMA integrity_check(1)').fetchone()[0] == 'ok', 'integrity')
    return db


def check_db(db, expected=None):
    types = dict(db.execute('SELECT Z_NAME,Z_ENT FROM Z_PRIMARYKEY'))
    for name, n in (('ICNote',12),('ICAttachment',5),('ICFolder',15),
                    ('ICMedia',11),('ICInlineAttachment',9),('ICAccount',14)):
        require(types.get(name) == n, 'schema')
    require(db.execute(f'SELECT count(*) FROM {TABLE} WHERE Z_ENT=14').fetchone()[0] == 1,
            'account-scope')
    counts = collections.Counter()
    for row in db.execute(f"""SELECT n.ZISPASSWORDPROTECTED locked,
        d.ZCRYPTOTAG IS NOT NULL encrypted,length(d.ZDATA) bytes FROM {TABLE} n
        JOIN {TABLE} f ON f.Z_PK=n.ZFOLDER LEFT JOIN ZICNOTEDATA d ON d.Z_PK=n.ZNOTEDATA
        WHERE n.Z_ENT=12 AND f.ZFOLDERTYPE=0 AND NOT coalesce(n.ZMARKEDFORDELETION,0)
        AND NOT coalesce(f.ZMARKEDFORDELETION,0)"""):
        require((row['bytes'] or 0)>0,'missing-note-data')
        counts['protected' if row['locked'] or row['encrypted'] else 'unprotected'] += 1
    require(counts['unprotected'] and (expected is None or expected == counts['unprotected']),
            'unexpected-count')
    return counts


if __package__:
    from . import notes_text as rich
else:
    import notes_text as rich


def key(s):
    return unicodedata.normalize('NFC',s or '').casefold()


def token(s, width=12):
    return hashlib.sha256(s.encode()).hexdigest()[:width]


def component(value, default, limit=136):
    s = unicodedata.normalize('NFC',value or '')
    s = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|\u202a-\u202e\u2066-\u2069]', '-', s)
    s = s.encode()[:limit].decode('utf-8','ignore').strip(' .')
    if re.fullmatch(r'(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?',s):
        s = '_'+s
    return s or default


def timestamps(created, modified):
    result = []
    for sec in (created, modified):
        require(isinstance(sec,(int,float)), 'missing-date')
        result.extend(divmod(round(sec*1_000_000_000),1_000_000_000))
        result[-2] += EPOCH
    return result


def iso(sec):
    return dt.datetime.fromtimestamp(sec+EPOCH,dt.timezone.utc).isoformat(
        timespec='microseconds').replace('+00:00','Z')


def relative(parent, target):
    return urllib.parse.quote(os.path.relpath(target,parent),safe='/._-')


def filelink(parent,target,label):
    image = target.suffix.lower() in ('.png','.jpg','.jpeg','.gif','.webp','.heic','.tif','.tiff')
    return ('!' if image else '')+'['+rich.escape(label)+']('+relative(parent,target)+')'


def markdown_header(meta):
    return '---\n'+''.join(k+': '+json.dumps(v,ensure_ascii=False)+'\n'
                         for k,v in meta.items())+'---\n\n'


class Plan:
    def __init__(self, db, work, items):
        self.db, self.work, self.items = db, work, items
        self.expected = {}
        self.used = set()
        self.folders, self.paths, self.by_id = {}, {}, {}
        self.files = {}
        self.stats = collections.Counter()
        self.catalog = dict(version=1,folders=[],notes=[])
        self.dirs = set()
        self.assets = collections.defaultdict(list)
        self.inline = collections.defaultdict(dict)
        self.sources = {}
        for name,(p,kind) in items.items():
            if kind != stat.S_IFREG:
                continue
            parts = Path(name).parts
            if len(parts) >= 5 and parts[-4] in ('Media','FallbackPDFs','FallbackImages'):
                ident = (parts[-4],key(parts[-3]),key(parts[-2]))
                require(ident not in self.sources, 'ambiguous-media')
                self.sources[ident] = p

    def query(self,sql):
        return self.db.execute(sql.replace('@O',TABLE))

    def directory(self,rel):
        if rel not in self.dirs:
            require(drive.safe_name(str(rel)) and not rel.is_absolute(),'unsafe-folder')
            if rel.parent != Path('.'):
                self.directory(rel.parent)
            (self.work/rel).mkdir(mode=0o700)
            self.dirs.add(rel)
            self.items[str(rel)] = (self.work/rel,stat.S_IFDIR)

    def unique(self,parent,stem,identity,ext=''):
        result = parent/(stem+ext)
        if key(str(result)) in self.used:
            result = parent/(stem+' - '+token(identity)+ext)
        require(key(str(result)) not in self.used,'collision')
        self.used.add(key(str(result)))
        return result

    def prepare(self):
        for name in ('Markdown','Metadata','Attachments'):
            self.directory(Path(name))
        folders = {f['id']:f for f in self.query("""
          SELECT Z_PK id,ZIDENTIFIER uid,ZTITLE2 title,ZPARENT parent FROM @O
          WHERE Z_ENT=15 AND ZFOLDERTYPE=0 AND NOT coalesce(ZMARKEDFORDELETION,0)
          ORDER BY ZIDENTIFIER""")}
        def folder(i,chain):
            if i in self.folders:
                return self.folders[i]
            require(i in folders and i not in chain,'folder-parent')
            f = folders[i]
            parent = folder(f['parent'],chain|{i}) if f['parent'] else Path('Markdown')
            p = self.unique(parent,component(f['title'],'Folder',94),f['uid'])
            self.directory(p)
            self.folders[i] = p
            self.catalog['folders'].append(dict(id=f['uid'],name=f['title'],path=str(p),
                parent=folders[f['parent']]['uid'] if f['parent'] else None))
            return p
        for i in folders:
            folder(i,set())
        self.stats['folders'] = len(folders)
        self.notes = {}
        for n in self.query("""SELECT n.Z_PK id,n.ZIDENTIFIER uid,n.ZTITLE1 title,n.ZFOLDER folder,
            n.ZCREATIONDATE3 created,n.ZMODIFICATIONDATE1 modified,n.ZISPINNED pinned,
            n.ZSERVERSHAREDATA IS NOT NULL shared,d.ZDATA body
          FROM @O n JOIN ZICNOTEDATA d ON d.Z_PK=n.ZNOTEDATA
          JOIN @O f ON f.Z_PK=n.ZFOLDER WHERE n.Z_ENT=12 AND f.ZFOLDERTYPE=0
          AND NOT coalesce(n.ZMARKEDFORDELETION,0) AND NOT coalesce(f.ZMARKEDFORDELETION,0)
          AND NOT coalesce(n.ZISPASSWORDPROTECTED,0) AND d.ZCRYPTOTAG IS NULL
          ORDER BY n.ZIDENTIFIER"""):
            uid = n['uid']
            require(uid and key(uid) not in self.by_id,'duplicate-note')
            p = self.unique(self.folders[n['folder']],component(n['title'],'Untitled'),uid,'.md')
            self.by_id[key(uid)] = p
            self.paths[n['id']] = p
            self.notes[n['id']] = n
        for a in self.query("""SELECT a.Z_PK id,a.ZIDENTIFIER uid,a.ZNOTE note,
          a.ZTYPEUTI uti,a.ZPARENTATTACHMENT parent,a.ZFILESIZE bytes,a.ZURLSTRING url,
          a.ZTITLE title,a.ZFALLBACKPDFGENERATION pdf,a.ZFALLBACKIMAGEGENERATION image,
          a.ZMEDIA media,m.ZIDENTIFIER mid,m.ZGENERATION1 gen,m.ZFILENAME name,
          CASE WHEN a.ZTYPEUTI LIKE '%table%' THEN a.ZMERGEABLEDATA1 END tbl,
          a.ZISPASSWORDPROTECTED protected,a.ZASSETCRYPTOTAG IS NOT NULL encrypted
          FROM @O a JOIN @O n ON n.Z_PK=a.ZNOTE LEFT JOIN @O m ON a.ZMEDIA=m.Z_PK
          WHERE a.Z_ENT=5 AND NOT coalesce(n.ZISPASSWORDPROTECTED,0)
          AND NOT coalesce(a.ZMARKEDFORDELETION,0) ORDER BY a.ZIDENTIFIER"""):
            if a['note'] in self.notes:
                require(not a['protected'] and not a['encrypted'],'protected-attachment')
                self.assets[a['note']].append(a)
        for a in self.query("""SELECT a.ZIDENTIFIER uid,a.ZNOTE1 note,a.ZALTTEXT label,
          a.ZTOKENCONTENTIDENTIFIER target,a.ZTYPEUTI1 uti FROM @O a JOIN @O n ON a.ZNOTE1=n.Z_PK
          WHERE a.Z_ENT=9 AND NOT coalesce(n.ZISPASSWORDPROTECTED,0)"""):
            if a['note'] in self.notes:
                self.inline[a['note']][key(a['uid'])] = a

    def generated(self,path,content,times):
        data = content.encode() if isinstance(content,str) else content
        require(str(path) not in self.items and drive.safe_name(str(path)),'path-conflict')
        p = self.work/path
        with p.open('xb') as out:
            out.write(data)
        drive.put_dates(p,times)
        self.expected[str(path)] = hashlib.sha256(data).hexdigest()
        self.items[str(path)] = (p,stat.S_IFREG)

    def media(self,a):
        result = []
        for group,ident,gen in [('Media',a['mid'],a['gen']),('FallbackPDFs',a['uid'],a['pdf']),
                                ('FallbackImages',a['uid'],a['image'])]:
            if not (a['media'] if group=='Media' else gen):
                continue
            src = self.sources.get((group,key(ident),key(gen)))
            require(src is not None and src.lstat().st_size>0,'missing-media')
            name = (a['name'] if group=='Media' else None) or src.name
            sub = Path('Attachments')/token(ident,20)
            self.directory(sub)
            ext = component(Path(name).suffix,'',16)
            filename = component(Path(name).stem,'File')+('.'+ext if ext else '')
            path = sub/filename
            require(str(path) not in self.items or self.items[str(path)][0]==src,'attachment-conflict')
            self.items[str(path)] = (src,stat.S_IFREG)
            self.stats[group]+=1
            if group=='Media' and src.lstat().st_size != a['bytes']:
                self.stats['differentRecordedSizes']+=1
            result.append((path,name))
        return result

    def convert(self,n):
        nid = n['id']
        path = self.paths[nid]
        links, warnings, records = set(), set(), []
        files, entries = {}, {}
        kids = collections.defaultdict(list)
        for a in self.assets[nid]:
            files[a['id']] = self.media(a)
            entries[key(a['uid'])] = a
            if a['parent']:
                kids[a['parent']].append(a)
            records.append(dict(id=a['uid'],type=a['uti'],recordedSize=a['bytes'],
                                files=[dict(name=name,path=str(p)) for p,name in files[a['id']]]))

        def link(label,url):
            if 'apple' in url.lower() or url.lower().startswith('notes:'):
                for uid in re.findall(r'[\da-fA-F]{8}-(?:[\da-fA-F]{4}-){3}[\da-fA-F]{12}',url):
                    dest = self.by_id.get(key(uid))
                    if dest:
                        links.add(dest)
                        return '['+label+']('+relative(path.parent,dest)+')'
            return rich.external(label,url)

        def file(p,name):
            links.add(p)
            return filelink(path.parent,p,name)

        def attachment(uid):
            i = key(uid)
            if i in self.inline[nid]:
                inline = self.inline[nid][i]
                text = rich.escape(inline['label'] or inline['target'] or '')
                if 'link' in (inline['uti'] or '') and inline['target']:
                    target = inline['target']
                    dest = self.by_id.get(key(target))
                    if dest:
                        links.add(dest)
                        return '['+text+']('+relative(path.parent,dest)+')'
                    return link(text,target)
                return text
            require(i in entries,'unknown-attachment')
            a = entries[i]
            kind = (a['uti'] or '').lower()
            if a['tbl']:
                self.stats['tables']+=1
                return rich.table(a['tbl'],lambda cell:rich.render(cell,attachment,link))
            if a['url']:
                return link(rich.escape(a['title'] or a['url']),a['url'])
            if files[a['id']]:
                return '\n\n'.join(file(p,name) for p,name in files[a['id']])
            if kids[a['id']]:
                members = [file(p,name) for child in kids[a['id']] for p,name in files[child['id']]]
                if members:
                    self.stats['galleries']+=1
                    return '\n\n'+'\n\n'.join(members)+'\n\n'
            code = 'drawing' if 'drawing' in kind else 'embedded item'
            warnings.add((code,uid))
            self.stats['missingRendering']+=1
            return '[No local copy of this '+code+' was found.]'

        body = rich.render(rich.payload(n['body']),attachment,link)
        require(body.strip() and '\ufffc' not in body,'empty-or-incomplete-body')
        extra = []
        for group in files.values():
            for p,name in group:
                if p not in links:
                    extra.append(file(p,name))
        if extra:
            body += '\n\n## Additional attachments\n\n'+'\n\n'.join(extra)
        meta = dict(title=n['title'] or '',id=n['uid'],created=iso(n['created']),
                    modified=iso(n['modified']),pinned=bool(n['pinned']),shared=bool(n['shared']))
        output = markdown_header(meta)+body+'\n'
        for dest in links:
            url = relative(path.parent,dest)
            require(']('+url+')' in output and
                    os.path.normpath(path.parent/urllib.parse.unquote(url))==str(dest),'broken-link')
        self.stats['links']+=len(links)
        self.stats['notes']+=1
        self.stats['shared']+=int(meta['shared'])
        self.generated(path,output,timestamps(n['created'],n['modified']))
        self.catalog['notes'].append(dict(**meta,path=str(path),attachments=records,
            bodySHA256=hashlib.sha256(n['body']).hexdigest(),markdownSHA256=self.expected[str(path)],
            sourceDates=[n['created'],n['modified']],links=sorted(str(p) for p in links),
            warnings=sorted(warnings)))

    def build(self):
        self.prepare()
        for n in self.notes.values():
            self.convert(n)
        for n in self.catalog['notes']:
            require(all(p in self.items for p in n['links']),'unplanned-link')
        # Generated containers and the catalog use deterministic dates on each replay.
        stamp = timestamps(min(n['created'] for n in self.notes.values()),
                           max(n['modified'] for n in self.notes.values()))
        self.generated(Path('Metadata/notes.json'),drive.encode(self.catalog),stamp)
        for p in self.dirs:
            drive.put_dates(self.work/p,stamp)
        require(len(set(key(n) for n in self.items))==len(self.items),'case-collision')
        print(json.dumps(dict(conversion=self.stats)),flush=True)

    def audit(self,dest):
        for name,expected in self.expected.items():
            p = dest/name
            require(drive.digest(p)==expected,'generated-checksum')
        for n in self.catalog['notes']:
            p = dest/n['path']
            require(drive.dates(p)==timestamps(*n['sourceDates']),'note-dates')
            for target in n['links']:
                linked = dest/target
                require(linked.is_file() and linked.resolve()==linked,'link-target')


def run(args):
    src,dest = args.source,args.dest
    dev = drive.checked_volume(dest,args.volume_id)
    require(src!=dest and dest not in src.parents and src not in dest.parents,'overlap')
    items = native_items(src)
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='.notes-work-',dir=dest.parent) as scratch:
        work = Path(scratch)
        db = snapshot(src,work)
        try:
            counts = check_db(db,args.expected)
            print(json.dumps(dict(inventory=counts)),flush=True)
            plan = Plan(db,work,items)
            plan.build()
            require(plan.stats['notes']==counts['unprotected'],'note-count')
        finally:
            db.close()
        if args.mode=='preview':
            return
        require(dev==drive.checked_volume(dest,args.volume_id),'device-changed')
        if args.mode=='export':
            require(not drive.Archive(dest,dev).copy_tree(items),'copy-incomplete')
        require(not drive.verify_tree(dest,dev,items),'audit-failed')
        plan.audit(dest)
        report = json.loads((dest/drive.STATE/'verification.json').read_bytes())
        report.update(inventory=counts,conversion=plan.stats,generatedChecksums=len(plan.expected))
        target = dest/drive.STATE/'runs'/(report['run']+'.notes.json')
        # Keep the drive audit directory restricted to its own summary filename pattern.
        if not target.exists():
            drive.atomic(target,drive.encode(report))
        drive.atomic(dest/drive.STATE/'notes-verification.json',drive.encode(report))
        print('Verified Markdown bytes, link targets and note dates.',flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=('preview','export','verify'))
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--dest',type=Path,required=True)
    parser.add_argument('--volume-id',required=True)
    parser.add_argument('--expected',type=int)
    try:
        run(parser.parse_args())
    except Exception as error:
        import traceback
        trace = traceback.extract_tb(error.__traceback__)
        safe = str(error) if type(error)==ValueError and re.fullmatch('[a-z-]+',str(error)) else ''
        print('Stopped',type(error).__name__,getattr(error,'errno',None),safe,
              [f.lineno for f in trace[-5:]],flush=True)
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())
