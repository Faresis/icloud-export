"""Offline iCloud Mail archive. stdout contains totals only except private pipeline requests."""
import argparse
import base64
import collections
from email import policy
from email.parser import BytesParser
import hashlib
import json
import os
from pathlib import Path
import quopri
import re
import sqlite3
import stat
import sys
import tempfile
import unicodedata
from urllib.parse import unquote, urlsplit

if __package__:
    from . import drive
else:
    import drive

require = drive.require
def sha(data):
    return hashlib.sha256(data).hexdigest()


def canon(s):
    return unicodedata.normalize('NFC',s or '').casefold()


def read(path):
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW),'rb') as src:
        require(stat.S_ISREG(os.fstat(src.fileno()).st_mode),'file-type')
        return src.read()


def emlx(data):
    line,sep,rest = data.partition(b'\n')
    require(sep and line.strip().isdigit(),'invalid-emlx')
    count = int(line)
    require(0<count<=len(rest),'short-emlx')
    return rest[:count]


def leaves(msg,prefix=''):
    if msg.is_multipart():
        for i,child in enumerate(msg.get_payload(),1):
            yield from leaves(child,(prefix+'.' if prefix else '')+str(i))
    else:
        yield prefix or '1',msg


def parse(data):
    return BytesParser(policy=policy.compat32).parsebytes(data)


def decoded(p):
    return p.get_payload(decode=True) or b''


def label(part):
    return canon(part.get_filename() or '')


def mid(msg):
    return str(msg.get('Message-ID','')).strip()


def proof(raw,live):
    msg,source = parse(raw),parse(live)
    require(mid(msg) and mid(msg)==mid(source),'live-identity')
    entries = {}
    for k,p in leaves(source):
        data = decoded(p)
        if data and (p.get_filename() or p.get('Content-ID')):
            entries[k] = dict(name=sha(label(p).encode()),digest=sha(data))
    return dict(original=sha(raw),entries=entries)


def encode_part(p,data):
    enc = str(p.get('Content-Transfer-Encoding','7bit')).lower().strip()
    if enc=='base64':
        return base64.encodebytes(data).rstrip(b'\n')
    if enc=='quoted-printable':
        # Represent every byte, including CR and LF, without normalizing text.
        return b'=\n'.join(b''.join(b'=%02X'%x for x in data[i:i+24])
                            for i in range(0,len(data),24))
    require(enc in ('7bit','8bit','binary'),'encoding')
    return data


def splice(raw, replacements):
    # Change only the omitted MIME leaves. Do not regenerate the original headers.
    if not replacements:
        return raw
    def patch(buf,prefix):
        head,sep,body = split_header(buf)
        part = BytesParser(policy=policy.compat32).parsebytes(head+sep,headersonly=True)
        boundary = part.get_boundary()
        if boundary and part.get_content_maintype()=='multipart':
            delim = re.compile(rb'(?m)^--'+re.escape(boundary.encode('ascii'))+rb'(--)?[ \t]*(?:\r?\n|$)')
            markers = list(delim.finditer(body))
            require(len(markers)>=2,'mime-boundaries')
            out = bytearray()
            last = 0
            for n,(start,end) in enumerate(zip(markers,markers[1:]),1):
                if start[1]:
                    break
                pos = end.start()
                newline = 2 if body[:pos].endswith(b'\r\n') else 1
                path = (prefix+'.' if prefix else '')+str(n)
                if any(k==path or k.startswith(path+'.') for k in replacements):
                    out.extend(body[last:start.end()])
                    child = body[start.end():pos]
                    # An empty placeholder can have just the header separator.
                    if not re.search(rb'\r?\n\r?\n$',child):
                        child = child[:-newline]
                    out.extend(patch(child,path))
                    out.extend(body[pos-newline:pos])
                    last = pos
            return head+sep+bytes(out)+body[last:]
        if part.get_content_type()=='message/rfc822':
            return head+sep+patch(body,(prefix+'.' if prefix else '')+'1')
        k = prefix or '1'
        if k not in replacements:
            return buf
        require(not body.strip(),'occupied-part')
        new = encode_part(part,replacements[k])
        if b'\r\n' in sep and part.get('Content-Transfer-Encoding','').lower()=='base64':
            new = new.replace(b'\n',b'\r\n')
        lines = [x for x in head.splitlines(keepends=True)
                 if not x.lower().startswith(b'x-apple-content-length:')]
        return b''.join(lines).rstrip(b'\r\n')+sep+new
    return patch(raw,'')


def split_header(buf):
    sep = re.search(rb'\r?\n\r?\n',buf)
    require(sep is not None,'no-header-end')
    return buf[:sep.start()],sep[0],buf[sep.end():]


def reconstruct(raw,files,sidecars,indexed,evidence=None):
    original = parse(raw)
    parts = dict(leaves(original))
    if evidence:
        require(evidence['original']==sha(raw),'changed-proof')
    replacements = {}
    checked = set()
    special = set()
    for k,name in indexed:
        if k in files:
            continue
        require(evidence is not None,'missing-evidence')
        matches = [j for j,p in parts.items() if label(p)==canon(name) and label(p)]
        chosen = k if k in matches else matches[0] if len(matches)==1 else None
        confirmation = evidence['entries'].get(chosen)
        require(confirmation and confirmation['name']==sha(canon(name).encode()),'unconfirmed-part')
        embedded = decoded(parts[chosen])
        if embedded:
            require(sha(embedded)==confirmation['digest'],'embedded-hash')
        else:
            copies = [content for content in files.values() if sha(content)==confirmation['digest']]
            require(copies,'missing-local-payload')
            replacements[chosen] = copies[0]
        special.add(chosen)
    for k,p in parts.items():
        value = decoded(p)
        needed = int(p.get('X-Apple-Content-Length','0') or 0)
        if k in files:
            content = files[k]
            if value:
                require(content==value,'duplicate-content')
            else:
                replacements[k] = content
            checked.add(k)
        if not value and needed and k not in replacements:
            require(k in sidecars,'missing-part')
            side = sidecars[k]
            if str(p.get('Content-Transfer-Encoding','')).lower()=='base64':
                side = base64.b64decode(b''.join(side.split()),validate=True)
            elif str(p.get('Content-Transfer-Encoding','')).lower()=='quoted-printable':
                side = quopri.decodestring(side)
            require(side,'empty-sidecar')
            replacements[k] = side
        if needed and not value:
            require(replacements.get(k),'empty-placeholder')
    require(checked==set(files),'unmapped-file')
    result = splice(raw,replacements)
    rebuilt = parse(result)
    result_parts = dict(leaves(rebuilt))
    require(mid(original)==mid(rebuilt) and set(result_parts)==set(parts),'mime-tree')
    for k,p in parts.items():
        new = result_parts[k]
        require(p.get_content_type()==new.get_content_type() and label(p)==label(new)
                and p.get('Content-ID')==new.get('Content-ID'),'part-metadata')
        require(decoded(new)==(replacements[k] if k in replacements else decoded(p)),'payload-hash')
    return result,len(replacements),len(special)



class Inventory:
    def __init__(self,base,account):
        require(re.fullmatch('[0-9a-fA-F-]{36}',account) and account.count('-')==4,'account')
        self.folder = base/account
        require(self.folder.resolve()==self.folder and self.folder.is_dir(),'account-directory')
        self.account = account
        self.recovered = {}
        idx = base/'MailData/Envelope Index'
        require(idx.is_file() and idx.resolve()==idx,'mail-index')
        for ext in ('','-shm','-wal','-journal'):
            p = Path(str(idx)+ext)
            require(not os.path.lexists(p) or (stat.S_ISREG(p.lstat().st_mode)
                    and not p.lstat().st_flags & drive.DATALESS),'unsafe-index')
        db = sqlite3.connect(idx.as_uri()+'?mode=ro',uri=True)
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA temp_store=MEMORY')
        db.execute('BEGIN')
        require(db.execute('PRAGMA quick_check(1)').fetchone()==('ok',),'index-integrity')
        self.boxes = {i:unquote(urlsplit(url).path.lstrip('/')) for i,url in
            db.execute('SELECT ROWID,url FROM mailboxes') if url and
            unquote(urlsplit(url).netloc).casefold()==account.casefold()}
        require(self.boxes,'account-mailboxes')
        ids = ','.join(str(int(i)) for i in self.boxes)
        sql = ' WHERE m.deleted=0 AND m.mailbox IN ('+ids+')'
        db.row_factory=sqlite3.Row
        self.rows = {r['id']:dict(r) for r in db.execute(
            'SELECT m.ROWID AS id,m.mailbox,m.remote_id,m.flags,m.read,m.flagged,m.flag_color,'
            'm.date_sent,m.date_received,m.size FROM messages m'+sql+' ORDER BY m.ROWID')}
        self.refs = collections.defaultdict(list)
        for r in db.execute('SELECT a.message,a.attachment_id,a.name FROM attachments a '
                'JOIN messages m ON a.message=m.ROWID'+sql+' ORDER BY a.ROWID'):
            self.refs[r[0]].append((str(r[1]),r[2]))
        db.close()
        self.native = drive.scan({'Native':self.folder})
        self.src,self.files,self.sides = {},collections.defaultdict(dict),collections.defaultdict(dict)
        for rel,(p,kind) in self.native.items():
            require(kind!=stat.S_IFLNK and not p.lstat().st_flags & drive.DATALESS,'offline-or-link')
            if kind!=stat.S_IFREG:
                continue
            z = p.relative_to(self.folder).parts
            if 'Attachments' in z:
                pos = z.index('Attachments')
                if len(z)==pos+4 and z[pos+1].isdigit():
                    i,k = int(z[pos+1]),z[pos+2]
                    if i in self.rows:
                        require(k not in self.files[i],'duplicate-file')
                        self.files[i][k]=p
                continue
            match = re.fullmatch(r'(\d+)(?:\.partial)?\.emlx',p.name)
            side = re.fullmatch(r'(\d+)\.([\d.]+)\.emlxpart',p.name)
            if match:
                i = int(match[1])
                require(i not in self.src,'duplicate-message')
                self.src[i] = p
            if side:
                self.sides[int(side[1])][side[2]]=p
        require(self.rows and self.rows.keys()<=self.src.keys(),'missing-message')
        self.special = sorted(i for i,refs in self.refs.items() if any(k not in self.files[i] for k,_ in refs))

    def sample(self):
        ids = list(self.special)
        for group in range(4):
            candidates = [i for i in self.rows if i not in ids and (
                (group==0 and not self.src[i].name.endswith('.partial.emlx')) or
                (group==1 and self.src[i].name.endswith('.partial.emlx') and not self.files.get(i)) or
                (group==2 and self.files.get(i)) or (group==3 and self.sides.get(i)))]
            ids.extend(dict.fromkeys(candidates[:3]+candidates[-1:]))
        return list(dict.fromkeys(ids))

    def requests(self):
        ids=list(self.special)
        for i in self.rows:
            if i in self.special or not self.src[i].name.endswith('.partial.emlx'):
                continue
            try:
                self.build(i,{})
            except ValueError as exc:
                if str(exc) not in ('unmapped-file','missing-part','payload-hash'):
                    raise
                ids.append(i)
        return ids

    def evidence(self,stream):
        output = {}
        for line in stream:
            if not line.strip():
                continue
            i,encoded = line.strip().split(' ',1)
            require(int(i) in self.rows and i not in output,'unexpected-response')
            raw = emlx(read(self.src[int(i)]))
            live=base64.b64decode(encoded,validate=True)
            output[i] = proof(raw,live)
            if int(i) not in self.special:
                self.recover(int(i),raw,live,output[i])
        require(all(str(i) in output for i in self.special),'incomplete-live-comparison')
        return output

    def recover(self,i,raw,live,record):
        # A different MIME tree cannot be combined safely by position.
        # Require the same identity, date and bytes for all indexed attachments.
        msg=parse(live)
        require(mid(msg) and mid(msg)==mid(parse(raw)) and
                msg.get('Date') and msg.get('Date')==parse(raw).get('Date'),'live-message')
        parts=[p for k,p in leaves(msg)]
        require(parts and any(decoded(p) for p in parts) and
                not any((label(p) or p.get('X-Apple-Content-Length')) and
                        not decoded(p) for p in parts),'live-incomplete')
        hashes={sha(decoded(p)) for p in parts if decoded(p)}
        for k,name in self.refs.get(i,[]):
            require(k in self.files[i] and any(label(p)==canon(name) and
                    sha(decoded(p))==drive.digest(self.files[i][k]) for p in parts),'live-attachment')
        record['sourceSHA256']=sha(live)
        record['nativeOnly']=[str(p.relative_to(self.folder)) for p in self.files.get(i,{}).values()
                              if drive.digest(p) not in hashes]
        self.recovered[i]=live

    def build(self,i,proofs):
        raw = emlx(read(self.src[i]))
        if i in self.recovered:
            require(proofs[str(i)]['original']==sha(raw) and
                    proofs[str(i)]['sourceSHA256']==sha(self.recovered[i]),'recovery-checksum')
            return self.recovered[i],0,0
        if not self.src[i].name.endswith('.partial.emlx') and not (
                self.files.get(i) or self.sides.get(i) or self.refs.get(i)):
            if re.search(br'(?im)^X-Apple-Content-Length:\s*[1-9]',raw):
                require(all(decoded(p) for _,p in leaves(parse(raw))
                            if int(p.get('X-Apple-Content-Length',0) or 0)>0),'missing-part')
            return raw,0,0
        return reconstruct(raw,{k:read(p) for k,p in self.files.get(i,{}).items()},
            {k:read(p) for k,p in self.sides.get(i,{}).items()},self.refs.get(i,[]),proofs.get(str(i)))

    def exercise(self,ids,proofs):
        stats=collections.Counter()
        for i in ids:
            try:
                msg,changed,special=self.build(i,proofs)
                require(msg,'no-data')
                stats['passed']+=1
                stats['rebuiltParts']+=changed
                stats['confirmedExceptions']+=special
                stats['references']+=len(self.refs.get(i,[]))
            except ValueError as exc:
                if not re.fullmatch('[a-z-]+',str(exc)):
                    raise
                stats[str(exc)]+=1
        print(json.dumps(dict(sample=stats)),flush=True)
        require(stats['passed']==len(ids) and stats['confirmedExceptions']==sum(
            k not in self.files[i] for i in self.special for k,_ in self.refs[i]),'sample-failed')


def safe_component(s):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', '_',unicodedata.normalize('NFC',s)).strip(' .')
    require(bool(name) and len(name.encode())<230,'invalid-mailbox')
    if re.fullmatch(r'(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?',name):
        name='_'+name
    return name


def stamp(row):
    dt=row['date_received'] or row['date_sent']
    require(isinstance(dt,(int,float)) and 0<dt<32503680000,'message-date')
    return [int(dt),0,int(dt),0]


def archive(inv,proofs,dest,dev,mode):
    require(dest.resolve()==dest and dest not in inv.folder.parents and inv.folder not in dest.parents,
            'archive-directory')
    items=dict(inv.native)
    expected={}
    counters=collections.Counter()
    folder_dates={}
    last=max(stamp(r)[0] for r in inv.rows.values())
    default_times=[last,0,last,0]
    with tempfile.TemporaryDirectory(prefix='.mail-work-',dir=dest.parent) as scratch:
        work=Path(scratch)
        def directory(rel):
            if rel==Path('.') or rel in folder_dates:
                return
            directory(rel.parent)
            require(drive.safe_name(str(rel)),'bad-directory')
            (work/rel).mkdir()
            folder_dates[rel]=default_times
            items[str(rel)]=(work/rel,stat.S_IFDIR)

        def generated(rel,data,dates):
            name=str(rel)
            require(name not in items and drive.safe_name(name),'generated-name')
            digest=sha(data)
            expected[name]=(digest,dates)
            p=dest/rel
            require(p.resolve()==p,'unsafe-existing-output')
            if p.exists() and stat.S_ISREG(p.lstat().st_mode) and drive.dates(p)==dates and drive.digest(p)==digest:
                counters['reused']+=1
            else:
                require(mode!='verify','stored-file-difference')
                p=work/rel
                with p.open('xb') as out:
                    out.write(data)
                drive.put_dates(p,dates)
                require(drive.digest(p)==digest,'staging-hash')
            items[name]=(p,stat.S_IFREG)
            return digest

        directory(Path('Metadata'))
        paths={}
        for i,label in inv.boxes.items():
            p=Path('EML').joinpath(*(safe_component(v) for v in label.split('/')))
            require(canon(str(p)) not in {canon(str(v)) for v in paths.values()},'mailbox-collision')
            directory(p)
            paths[i]=p
        meta=work/'index.tmp'
        with meta.open('xb') as index:
            for i,r in inv.rows.items():
                where=paths[r['mailbox']]/(str(i)+'.eml')
                if mode=='verify' and proofs.get(str(i),{}).get('sourceSHA256'):
                    require((dest/where).resolve()==dest/where,'verify-path')
                    inv.recovered[i]=read(dest/where)
                result,changed,special=inv.build(i,proofs)
                digest=generated(where,result,stamp(r))
                counters['messages']+=1
                counters['rebuiltParts']+=changed
                counters['confirmedExceptions']+=special
                counters['attachmentReferences']+=len(inv.refs.get(i,[]))
                counters['emlBytes']+=len(result)
                index.write(drive.encode(dict(r,path=str(where),sha256=digest,
                    originalPath=str(inv.src[i].relative_to(inv.folder)),rebuilt=changed,
                    attachments=len(inv.refs.get(i,[])))))
                if counters['messages']%5000==0:
                    require(dest.parent.stat().st_dev==dev,'volume-change')
                    print('Prepared messages',counters['messages'],flush=True)
        generated(Path('Metadata/messages.jsonl'),read(meta),default_times)
        generated(Path('Metadata/mailboxes.json'),drive.encode(
            {str(i):dict(name=b,path=str(paths[i])) for i,b in inv.boxes.items()}),default_times)
        generated(Path('Metadata/attachment-evidence.json'),drive.encode(proofs),default_times)
        for path,dates in folder_dates.items():
            drive.put_dates(work/path,dates)
        counters['mailboxes']=len(paths)
        counters['fromMail']=len(inv.recovered)
        counters['nativeOnlyParts']=sum(len(r.get('nativeOnly',[])) for r in proofs.values())
        counters['unindexedNative']=len(set(inv.src)-set(inv.rows))
        require(len(items)==len(set(canon(s) for s in items)),'path-collision')
        print(json.dumps(dict(mail=counters)),flush=True)
        if mode=='export':
            require(not drive.Archive(dest,dev).copy_tree(items),'copy-incomplete')
        require(not drive.verify_tree(dest,dev,items),'verification-failed')
        for name,(checksum,dates) in expected.items():
            require(drive.digest(dest/name)==checksum and drive.dates(dest/name)==dates,'final-check')
        report=json.loads(read(dest/drive.STATE/'verification.json'))
        report['mail']=counters
        report['matchingEML']=len(inv.rows)
        report['accountSnapshot']=sha(inv.account.encode())
        dated=dest/drive.STATE/'runs'/(report['run']+'.mail.json')
        if not dated.exists():
            drive.atomic(dated,drive.encode(report))
        drive.atomic(dest/drive.STATE/'mail-verification.json',drive.encode(report))
        print('Verified generated EML, metadata, dates and native files.',flush=True)



def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('mode',choices=('requests','sample','export','verify'))
    parser.add_argument('--base',type=Path,required=True)
    parser.add_argument('--dest',type=Path,required=True)
    parser.add_argument('--volume-id',required=True)
    parser.add_argument('--expected',type=int)
    parser.add_argument('--full',action='store_true')
    args=parser.parse_args()
    try:
        os.umask(0o077)
        dev=drive.checked_volume(args.dest,args.volume_id)
        account=sys.stdin.readline().strip()
        inv=Inventory(args.base,account)
        require(not args.expected or len(inv.rows)==args.expected,'message-count')
        if args.mode=='requests':
            ids=inv.requests() if args.full else inv.special
            require(not sys.stdout.isatty() and len(ids)<=20,'live-request-scope')
            print(account)
            for i in ids:
                print(i)
            return
        if args.mode=='verify':
            proofs=json.loads(read(args.dest/'Metadata/attachment-evidence.json'))
        else:
            proofs=inv.evidence(sys.stdin)
        inv.exercise(inv.sample(),proofs)
        if args.mode!='sample':
            archive(inv,proofs,args.dest,dev,args.mode)
    except Exception as e:
        import traceback
        reason=str(e) if type(e)==ValueError and re.fullmatch('[a-z-]+',str(e)) else ''
        print('Stopped',type(e).__name__,getattr(e,'errno',None),reason,
              [f.lineno for f in traceback.extract_tb(e.__traceback__)[-4:]],file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    sys.exit(main())
