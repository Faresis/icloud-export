"""Incremental archive of macOS iCloud Drive. Never follow links into external trees."""
import argparse
import collections
import ctypes as ct
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
import sys
import time
import unicodedata
import uuid

HOME = Path.home()
MOBILE = HOME / 'Library/Mobile Documents'
CLOUD = MOBILE / 'com~apple~CloudDocs'
DATALESS = 0x40000000
STATE = '.icloud-export'
APPS = {'Pages': 'com~apple~Pages', 'Numbers': 'com~apple~Numbers',
        'Keynote': 'com~apple~Keynote', 'GarageBand': 'F3LWYJ7GM7~com~apple~mobilegarageband',
        'Shortcuts': 'iCloud~is~workflow~my~workflows'}
IGNORED = {'.DS_Store', '.Trash', '.Trashes', '.DocumentRevisions-V100', '.TemporaryItems'}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def roots(apps):
    require(CLOUD.is_dir() and not CLOUD.is_symlink(), 'missing-drive')
    result = {}
    for p in CLOUD.iterdir():
        if p.name in IGNORED:
            continue
        if p.name in ('Documents', 'Desktop') and p.is_symlink():
            real = HOME / p.name
            require(real.is_dir() and not real.is_symlink() and p.samefile(real), 'unexpected-alias')
            p = real
        result[p.name] = p
    for name in apps:
        app = MOBILE / APPS[name]
        folder = app / 'Documents'
        if not folder.is_dir() or not any(p.name not in IGNORED for p in folder.iterdir()):
            continue
        require(not app.is_symlink() and not folder.is_symlink(), 'unsafe-container')
        if name in result:
            require(result[name].samefile(folder), 'container-name-conflict')
        result[name] = folder
    require(STATE not in result, 'reserved-name')
    return result


def scan(mapping):
    out = {}
    pending = list(mapping.items())
    seen = set()
    while pending:
        name, p = pending.pop()
        key = unicodedata.normalize('NFD', name).casefold()
        require(key not in seen and key.split('/')[0] != STATE, 'ambiguous-path')
        seen.add(key)
        s = p.lstat()
        kind = stat.S_IFMT(s.st_mode)
        require(kind in (stat.S_IFLNK, stat.S_IFDIR, stat.S_IFREG), 'unsupported-file')
        require(not (p.name.startswith('.') and p.suffix == '.icloud'), 'legacy-placeholder')
        out[name] = (p, kind)
        if stat.S_ISDIR(s.st_mode):
            with os.scandir(p) as folder:
                for entry in folder:
                    if entry.name not in IGNORED:
                        pending.append((name + '/' + entry.name, Path(entry.path)))
    return out


def fetch(items, helper):
    paths = [str(p) for p,k in items.values() if k == stat.S_IFREG and p.lstat().st_flags & DATALESS]
    print('Cloud files to request',len(paths),flush=True)
    if paths:
        subprocess.run([helper],input=json.dumps(paths).encode(),check=True,stderr=subprocess.DEVNULL)


# macOS copyfile(3), getattrlist(2), setattrlist(2) and xattr(2).
lib = ct.CDLL(None, use_errno=True)
class Attr(ct.Structure):
    _fields_ = [('count',ct.c_ushort),('reserved',ct.c_ushort),('common',ct.c_uint32),
                ('volume',ct.c_uint32),('directory',ct.c_uint32),('file',ct.c_uint32),
                ('fork',ct.c_uint32)]

def native(rv):
    if rv < 0:
        code = ct.get_errno()
        raise OSError(code, os.strerror(code))
    return rv

def dates(p):
    attr = Attr(5,0,0x600)
    buf = ct.create_string_buffer(36)
    native(lib.getattrlist(os.fsencode(p),ct.byref(attr),buf,36,1))
    return list((ct.c_longlong*4).from_buffer_copy(buf.raw[4:]))

def put_dates(p, values):
    attr = Attr(5,0,0x600)
    buf = (ct.c_longlong*4)(*values)
    native(lib.setattrlist(os.fsencode(p),ct.byref(attr),buf,32,1))
    require(dates(p)==values, 'dates')

def xnames(p):
    b = os.fsencode(p)
    length = native(lib.listxattr(b,None,0,1))
    if not length:
        return []
    data = ct.create_string_buffer(length)
    n = native(lib.listxattr(b,data,length,1))
    return [k for k in data.raw[:n].split(b'\x00') if k]

def attributes(p):
    attrs = {}
    path = os.fsencode(p)
    for key in xnames(p):
        # Sync state, system trust records and storage implementation are local to macOS.
        if key.startswith((b'com.apple.fileprovider.', b'com.apple.file-provider-', b'com.apple.icloud.', b'com.apple.CloudDocs.')) or key in (
                b'com.apple.decmpfs',b'com.apple.provenance',b'com.apple.macl',b'com.apple.system.Security'):
            continue
        n = native(lib.getxattr(path,key,None,0,0,1))
        buf = ct.create_string_buffer(n+1)
        k = native(lib.getxattr(path,key,buf,n+1,0,1))
        attrs[os.fsdecode(key)]=hashlib.sha256(buf.raw[:k]).hexdigest()
    return attrs

def copy_native(src, dest, directory=False):
    # Never follow links. COPYFILE_ACL | COPYFILE_STAT | COPYFILE_XATTR | COPYFILE_DATA.
    # macOS protects the sync domain attributes of Desktop and Documents.
    # Never assign a live iCloud identity to an external directory.
    protected = directory and b'com.apple.file-provider-domain-id' in xnames(src)
    metadata = 3 if protected else 7
    flags = (metadata if directory else (15 | (1<<17))) | (3<<18)
    native(lib.copyfile(os.fsencode(src),os.fsencode(dest),None,flags))
    if protected:
        for k in attributes(src):
            key=os.fsencode(k)
            value=bytes.fromhex(attr_value(src,key))
            native(lib.setxattr(os.fsencode(dest),key,value,len(value),0,1))
    for key in xnames(dest):
        if key == b'com.apple.fileprovider.detached#B':
            continue
        if key.startswith((b'com.apple.fileprovider.', b'com.apple.file-provider-', b'com.apple.icloud.', b'com.apple.CloudDocs.')):
            native(lib.removexattr(os.fsencode(dest),key,1))
    put_dates(dest,dates(src))

def fingerprint(path, kind):
    info=path.lstat()
    require(stat.S_IFMT(info.st_mode)==kind,'kind-changed')
    if kind==stat.S_IFREG:
        require(not info.st_flags & DATALESS,'offline')
    return dict(times=dates(path),mode=stat.S_IMODE(info.st_mode),
                flags=info.st_flags & 0x8800, xattrs=attributes(path),
                size=info.st_size if kind==stat.S_IFREG else 0)

def digest(p):
    h=hashlib.sha256()
    with os.fdopen(os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as inp:
        before=os.fstat(inp.fileno())
        require(stat.S_ISREG(before.st_mode) and not before.st_flags & DATALESS,'not-materialized')
        for block in iter(lambda:inp.read(1024*1024),b''):
            h.update(block)
        after=p.lstat()
        require((before.st_ino,before.st_size,before.st_mtime_ns) ==
                (after.st_ino,after.st_size,after.st_mtime_ns),'changed-during-read')
    return h.hexdigest()


def attr_value(path, name):
    path = os.fsencode(path)
    length = native(lib.getxattr(path,name,None,0,0,1))
    buf = ct.create_string_buffer(length+1)
    n = native(lib.getxattr(path,name,buf,length+1,0,1))
    return buf.raw[:n].hex()


def signature(p, kind, content=True):
    out = fingerprint(p,kind)
    if 'com.apple.quarantine' in out['xattrs']:
        out['quarantine'] = attr_value(p,b'com.apple.quarantine')
    if kind == stat.S_IFREG and content:
        out['sha256'] = digest(p)
    if kind == stat.S_IFLNK:
        out['link'] = os.readlink(p)
    return out


def comparable(info):
    result = dict(info)
    # macOS can change quarantine flags on copy. Keep both the original and destination values.
    result.pop('quarantine',None)
    result['xattrs']={k:(True if k=='com.apple.quarantine' else v)
                      for k,v in info['xattrs'].items()}
    return result


def verify_copy(src, dst):
    require(src.get('sha256')==dst.get('sha256'), 'sha256')
    a,b=comparable(src),comparable(dst)
    for k,v in a.items():
        require(v==b.get(k),'mismatch-'+k)


def checked_volume(dest, expected):
    require(dest.is_absolute() and dest.resolve()==dest and len(dest.parts)>=4 and
            dest.parts[1]=='Volumes' and dest.parent.is_dir(), 'archive-path')
    volume=Path('/Volumes')/dest.parts[2]
    info=plistlib.loads(subprocess.check_output(
        ['/usr/sbin/diskutil','info','-plist',str(volume)],stderr=subprocess.DEVNULL))
    require(info.get('MountPoint')==str(volume) and info.get('Internal') is False
            and info.get('FileVault') is True and info.get('FilesystemType')=='apfs'
            and info.get('WritableVolume') and info['VolumeUUID'].lower()==expected.lower(),
            'wrong-volume')
    require(dest.parent.stat().st_dev==volume.stat().st_dev,'different-device')
    return volume.stat().st_dev


def safe_name(name):
    return isinstance(name,str) and name and not name.startswith('/') and not any(
        x in ('','.','..',STATE) for x in name.split('/'))


def load_records(p):
    rows={}
    if p.exists():
        require(p.is_file() and not p.is_symlink(),'invalid-log')
        with p.open('rb') as h:
            for line in h:
                require(line.endswith(b'\n'),'partial-record')
                r=json.loads(line)
                require(safe_name(r['path']),'unsafe-name')
                rows[r['path']]=r
    return rows


def encode(data):
    return (json.dumps(data,ensure_ascii=True,sort_keys=True,separators=(',',':'))+'\n').encode()


def atomic(path,data):
    tmp=path.parent/('.new-'+uuid.uuid4().hex)
    with tmp.open('xb') as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp,path)


def guard_dir(p,dev,create=True):
    if create and not os.path.lexists(p):
        p.mkdir()
    st=p.lstat()
    require(stat.S_ISDIR(st.st_mode) and st.st_dev==dev,'unsafe-directory')


def move_new(old,new):
    # RENAME_EXCL prevents a concurrent change from overwriting an existing file.
    native(lib.renamex_np(os.fsencode(old),os.fsencode(new),4))


def classify_link(p, sources):
    raw=os.readlink(p)
    if os.path.isabs(raw):
        return None
    try:
        final=p.resolve(strict=True)
    except (OSError,RuntimeError):
        return None
    return sources.get(str(final))


def link_ok(dest,r):
    p=dest/r['path']
    require(safe_name(r['pointsTo']),'unsafe-link')
    return p.is_symlink() and p.resolve(strict=True)==dest/r['pointsTo']


class Archive:
    def __init__(self, dest, dev):
        self.dest=dest
        self.dev=dev
        self.state=dest/STATE
        self.stage=self.state/'pending'
        self.history=self.state/'versions'
        self.log=self.state/'records.jsonl'
        self.label=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ-')+uuid.uuid4().hex[:8]
        self.count=collections.Counter()
        self.errors=collections.Counter()
        self.rows={}
        self.start=time.monotonic()
        self.last=0

    def report(self,stage,force=False):
        now=time.monotonic()
        if not force and now-self.last<20:
            return
        current=dict(stage=stage,elapsed=int(now-self.start),counts=dict(self.count),errors=dict(self.errors))
        atomic(self.state/'status.json',encode(current))
        print(json.dumps(current),flush=True)
        self.last=now

    def check(self):
        guard_dir(self.dest,self.dev,False)
        guard_dir(self.state,self.dev,False)
        require(not (self.state/'STOP').exists(),'user-stop')
        info=os.statvfs(self.dest)
        require(info.f_bavail*info.f_frsize>5_000_000_000,'low-destination-space')

    def start_run(self):
        guard_dir(self.dest,self.dev)
        if not os.path.lexists(self.state):
            require(all(p.name=='.DS_Store' for p in self.dest.iterdir()),'nonempty-destination')
        guard_dir(self.state,self.dev)
        for d in [self.stage,self.history,self.state/'runs']:
            guard_dir(d,self.dev)
        path=self.state/'lock'
        self.lock=os.open(path,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
        fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        self.check()
        self.rows=load_records(self.log)
        self.writer=os.fdopen(os.open(self.log,os.O_CREAT|os.O_APPEND|os.O_WRONLY|os.O_NOFOLLOW,0o600),'ab')
        self.errorfile=(self.state/'runs'/(self.label+'.issues.jsonl')).open('xb')

    def save(self,row):
        if self.rows.get(row['path'])!=row:
            self.writer.write(encode(row))
            self.rows[row['path']]=row
        self.count['processed']+=1
        if self.count['processed'] % 500 == 0:
            self.writer.flush()
            os.fsync(self.writer.fileno())
            self.check()
            self.report('copying')

    def fail(self,name,e):
        code='os-'+str(e.errno) if isinstance(e,OSError) else str(e)
        self.errors[code]+=1
        self.errorfile.write(encode(dict(path=name,reason=code)))
        self.errorfile.flush()
        if self.errors[code]==1:
            self.report('copying',True)
        if code in ('wrong-volume','unsafe-directory','user-stop','low-destination-space','os-28','os-5'):
            raise e

    def copy_one(self,name,p,kind,target=None):
        d=self.dest/name
        before=signature(p,kind)
        row=dict(path=name,kind=kind,source=before)
        if kind==stat.S_IFLNK:
            if not target:
                row['external']=True
                self.count['externalLinks']+=1
                require(not os.path.lexists(d),'external-link-conflict')
                self.save(row)
                return
            row['pointsTo']=target
        existing=os.path.lexists(d)
        old=self.rows.get(name)
        if existing:
            require(d.lstat().st_dev==self.dev,'different-device')
            actual=signature(d,kind)
            if comparable(before)==comparable(actual) and (not old or old['source']==before):
                row['saved']=actual
                self.count['skipped']+=1
                self.save(row)
                return
            require(old and old.get('saved')==actual,'destination-conflict')
            require(before!=old['source'],'destination-conflict')
        tmp=self.stage/uuid.uuid4().hex
        copy_native(p,tmp)
        after=signature(tmp,kind)
        verify_copy(before,after)
        current=signature(p,kind,False)
        require(current=={k:v for k,v in before.items() if k!='sha256'},'source-changed')
        if existing:
            previous=self.history/self.label
            guard_dir(previous,self.dev)
            file=previous/(hashlib.sha256(os.fsencode(name)).hexdigest()+'-'+uuid.uuid4().hex[:8])
            require(signature(d,kind)==actual,'destination-changed')
            with (previous/'index.jsonl').open('ab') as out:
                out.write(encode(dict(previous=old,version=file.name)))
                out.flush()
                os.fsync(out.fileno())
            move_new(d,file)
            try:
                move_new(tmp,d)
            except Exception:
                move_new(file,d)
                raise
            self.count['updated']+=1
        else:
            move_new(tmp,d)
            self.count['added']+=1
        row['saved']=after
        self.count['copiedBytes']+=before['size']
        self.save(row)

    def copy_tree(self,items):
        try:
            self.start_run()
            return self._copy_tree(items)
        finally:
            for key in ("writer","errorfile"):
                handle=getattr(self,key,None)
                if handle is not None:
                    handle.close()
            if hasattr(self,'lock'):
                os.close(self.lock)
                del self.lock

    def _copy_tree(self,items):
        self.count['inventory']=len(items)
        self.report('preparing',True)
        folders=sorted([n for n,(_,k) in items.items() if k==stat.S_IFDIR],key=lambda n:n.count('/'))
        for name in folders:
            guard_dir(self.dest/name,self.dev)
        sources={str(p):name for name,(p,k) in items.items() if k!=stat.S_IFLNK}
        for name,(p,k) in items.items():
            if k!=stat.S_IFREG:
                continue
            try:
                if p.lstat().st_flags & DATALESS:
                    self.count['offline']+=1
                    continue
                self.copy_one(name,p,k)
            except (ValueError,OSError) as e:
                self.fail(name,e)
        for name,(p,k) in items.items():
            if k==stat.S_IFLNK:
                try:
                    self.copy_one(name,p,k,classify_link(p,sources))
                except (ValueError,OSError) as e:
                    self.fail(name,e)
        for name in reversed(folders):
            p,kind=items[name]
            d=self.dest/name
            try:
                guard_dir(d,self.dev,False)
                src=signature(p,kind)
                dst=signature(d,kind)
                if comparable(src)!=comparable(dst):
                    copy_native(p,d,True)
                    dst=signature(d,kind)
                verify_copy(src,dst)
                self.count['folders']+=1
                self.save(dict(path=name,kind=kind,source=src,saved=dst))
            except (ValueError,OSError) as e:
                self.fail(name,e)
        self.writer.flush()
        os.fsync(self.writer.fileno())
        manifest=self.state/'runs'/(self.label+'.jsonl')
        with manifest.open('xb') as out:
            for row in self.rows.values():
                out.write(encode(row))
            out.flush()
            os.fsync(out.fileno())
        self.count['retained']=len(set(self.rows)-set(items))
        self.count['pending']=len(items)-self.count['processed']
        summary=dict(run=self.label,counts=dict(self.count),errors=dict(self.errors),sha256=digest(manifest))
        atomic(manifest.with_suffix('.json'),encode(summary))
        self.report('incomplete' if self.count['pending'] or self.errors else 'copied',True)
        return self.count['pending'] or self.errors



def verify_tree(dest,dev,items):
    state=dest/STATE
    guard_dir(state,dev,False)
    guard_dir(state/'runs',dev,False)
    lock=os.open(state/'lock',os.O_RDONLY|os.O_NOFOLLOW)
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    last=max((p for p in (state/'runs').glob('*.json') if re.fullmatch(
        r'\d{8}T\d{6}Z-[a-f0-9]{8}\.json',p.name)),key=lambda p:p.stat().st_mtime_ns)
    summary=json.loads(last.read_bytes())
    manifest=last.with_suffix('.jsonl')
    require(digest(manifest)==summary['sha256'],'manifest-checksum')
    rows=load_records(manifest)
    require(rows==load_records(state/'records.jsonl'),'ledger-mismatch')
    stats=collections.Counter()
    errors=collections.Counter()
    missing=set(items)-set(rows)
    stats['unrecorded']=len(missing)
    stats['retained']=len(set(rows)-set(items))
    now=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ-')+uuid.uuid4().hex[:8]
    issues=state/'runs'/(now+'.audit-issues.jsonl')
    started=time.monotonic()
    with issues.open('xb') as problems:
        for i,(name,row) in enumerate(rows.items(),1):
            try:
                if i%500==0:
                    guard_dir(state,dev,False)
                    require(not (state/'STOP').exists(),'user-stop')
                kind=row['kind']
                if name in items:
                    src,k=items[name]
                    require(k==kind,'source-kind')
                    require(signature(src,k)==row['source'],'source-changed')
                if row.get('external'):
                    require(kind==stat.S_IFLNK and not os.path.lexists(dest/name),'external-conflict')
                    stats['externalLinkRecords']+=1
                    continue
                p=dest/name
                require(p.parent.resolve()==p.parent and p.lstat().st_dev==dev,'path-conflict')
                actual=signature(p,kind)
                verify_copy(row['source'],actual)
                require(actual==row['saved'],'metadata-changed')
                if kind==stat.S_IFLNK:
                    require(link_ok(dest,row),'invalid-link')
                    stats['verifiedLinks']+=1
                if kind==stat.S_IFDIR:
                    stats['verifiedFolders']+=1
                if kind==stat.S_IFREG:
                    stats['verifiedFiles']+=1
                    stats['verifiedBytes']+=actual['size']
            except (ValueError,OSError,RuntimeError) as e:
                reason='os-'+str(e.errno) if isinstance(e,OSError) else ('link-error' if isinstance(e,RuntimeError) else str(e))
                if reason in ('unsafe-directory','user-stop'):raise
                errors[reason]+=1
                problems.write(encode(dict(path=name,reason=reason)))
            if i%20000==0:
                print(json.dumps(dict(checked=i,totals=stats,errors=errors)),flush=True)
        for name in sorted(missing):
            problems.write(encode(dict(path=name,reason='unrecorded')))
    found=set()
    def walk_error(e):
        raise e
    for folder,ds,fs in os.walk(dest,followlinks=False,onerror=walk_error):
        if Path(folder)==dest:
            ds[:]=[d for d in ds if d!=STATE]
        for entry in ds+fs:
            if entry!='.DS_Store':
                found.add(str((Path(folder)/entry).relative_to(dest)))
    expected={name for name,row in rows.items() if not row.get('external')}
    stats['extraPaths']=len(found-expected)
    stats['missingPaths']=len(expected-found)
    stats['pendingFiles']=sum(1 for f in (state/'pending').iterdir() if f.name!='.DS_Store')
    ok=not (errors or missing or found!=expected or stats['pendingFiles'] or summary['counts'].get('pending'))
    report=dict(stage='verified' if ok else 'needs-review',run=summary['run'],
                counts=stats,errors=errors,elapsed=int(time.monotonic()-started))
    atomic(state/'runs'/(now+'.audit.json'),encode(report))
    atomic(state/'verification.json',encode(report))
    print(json.dumps(report),flush=True)
    os.close(lock)
    return int(not ok)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=('inventory','download','copy','verify'))
    parser.add_argument('--app',action='append',default=[],choices=sorted(APPS))
    parser.add_argument('--helper',type=Path)
    parser.add_argument('--dest',type=Path,required=True)
    parser.add_argument('--volume-id',required=True)
    args=parser.parse_args()
    os.umask(0o077)
    dev=checked_volume(args.dest,args.volume_id)
    items=scan(roots(args.app))
    if args.mode=='inventory':
        counts=collections.Counter()
        for path,k in items.values():
            counts[{stat.S_IFLNK:'links',stat.S_IFDIR:'folders',stat.S_IFREG:'files'}[k]]+=1
            if k==stat.S_IFREG:
                st=path.lstat()
                counts['bytes']+=st.st_size
                if st.st_flags & DATALESS:
                    counts['offline']+=1
                    counts['offlineBytes']+=st.st_size
        print(json.dumps(counts))
    elif args.mode=='download':
        require(args.helper is not None,'no-download-helper')
        fetch(items,args.helper)
    elif args.mode=='copy':
        return int(bool(Archive(args.dest,dev).copy_tree(items)))
    else:
        return verify_tree(args.dest,dev,items)
    return 0


if __name__=='__main__':
    try:
        sys.exit(main())
    except (OSError,ValueError,KeyError,TypeError,subprocess.CalledProcessError) as exc:
        print("Stopped",type(exc).__name__,getattr(exc,'errno',None),str(exc) if type(exc)==ValueError and re.fullmatch('[a-z-]+',str(exc)) else '')
        sys.exit(2)
