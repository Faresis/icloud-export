
"""Decode Notes rich text and its ordered tables. No third-party dependencies."""
import collections
import html
import re
import urllib.parse
import zlib


def check(test):
    if not test:
        raise ValueError('unsupported-note-format')


def fields(buf):
    pos = 0
    out = collections.defaultdict(list)

    def number():
        nonlocal pos
        val = 0
        for shift in range(0,70,7):
            check(pos < len(buf))
            b = buf[pos]
            pos += 1
            val |= (b & 127) << shift
            if b < 128:
                return val
        raise ValueError('invalid-varint')

    while pos < len(buf):
        key = number()
        tag, wire = divmod(key,8)
        check(tag and wire in (0,1,2,5))
        if wire == 0:
            val = number()
        else:
            size = number() if wire == 2 else {1:8,5:4}[wire]
            check(pos+size <= len(buf))
            val = buf[pos:pos+size]
            pos += size
        out[tag].append(val)
    return out


def val(obj, key, default=b''):
    return obj.get(key,[default])[-1]


def nested(obj, *keys):
    for key in keys:
        obj = fields(val(obj,key))
    return obj


def payload(blob):
    if blob.startswith(b'\x1f\x8b'):
        decoder = zlib.decompressobj(31)
        blob = decoder.decompress(blob,128*1024*1024)
        check(decoder.eof)
    body = nested(fields(blob),2,3)
    check(bool(body))
    return body


def table(blob, convert):
    data = payload(blob)
    objects = [fields(b) for b in data[3]]
    keys, kinds, ids = data[4], data[5], data[6]

    def ref(pair, key):
        return objects[val(nested(pair,key),6,0)]

    def uid(pair, key):
        obj = ref(pair,key)
        slot = fields(nested(obj,13)[3][0])
        return ids[val(nested(slot,2),2,0)]

    def positions(obj):
        order = nested(obj,16,1)
        seq = {val(fields(b),2):i for i,b in enumerate(nested(order,1)[2])}
        loc = {}
        for raw in nested(order,2)[1]:
            pair = fields(raw)
            if uid(pair,1) in seq:
                loc[uid(pair,2)] = seq[uid(pair,1)]
        check(seq and loc)
        return len(seq),loc

    root = next(nested(o,13) for o in objects if 13 in o and
                kinds[val(nested(o,13),1,0)] == b'com.apple.notes.ICTable')
    index = {}
    for raw in root[3]:
        pair = fields(raw)
        key = keys[val(pair,1,0)]
        if key in (b'crRows',b'crColumns',b'cellColumns'):
            index[key] = ref(pair,2)
    nr, rows = positions(index[b'crRows'])
    nc, cols = positions(index[b'crColumns'])
    check(0 < nr * nc <= 1000000)
    cells = [['']*nc for _ in range(nr)]
    for raw in nested(index[b'cellColumns'],6)[1]:
        col = fields(raw)
        j = cols.get(uid(col,1))
        if j is None:
            continue
        for buf in nested(ref(col,2),6)[1]:
            row = fields(buf)
            i = rows.get(uid(row,1))
            if i is not None:
                note = nested(ref(row,2),10)
                cells[i][j] = convert(note).strip().replace('|',r'\|').replace('\n','<br>')
    lines = ['| '+' | '.join(r)+' |' for r in cells]
    lines.insert(1, '|'+ ' --- |'*nc)
    return '\n\n'+'\n'.join(lines)+'\n\n'


def runs(note):
    check(2 in note)
    data = val(note,2).decode().encode('utf-16-le')
    pos = 0
    for raw in note[5]:
        a = fields(raw)
        end = pos + 2*val(a,1,0)
        check(end <= len(data))
        yield data[pos:end].decode('utf-16-le'),a
        pos = end
    if pos < len(data):
        yield data[pos:].decode('utf-16-le'),{}


def escape(s):
    return re.sub(r'([\\\x60*_\[\]~])',r'\\\1',html.escape(s,quote=False))


def target(s):
    return urllib.parse.quote(s,safe=':/?&=#%+@!$,;~-.')


def external(label,url):
    if url.split(':',1)[0].lower() in ('https','http','mailto','tel','notes','applenotes','x-apple-notes'):
        return '['+label+']('+target(url)+')'
    return label+' ('+escape(url)+')'


def render(note, attachment, link=external):
    out = []
    start = True
    for text,attrs in runs(note):
        para = nested(attrs,2)
        style = val(para,1,-1)
        weight = val(attrs,5,0)
        url = val(attrs,9).decode()
        for part in re.split('(\n|\u2028|\u2029|\ufffc)',text):
            if not part:
                continue
            if part in ('\n','\u2028','\u2029'):
                out.append('  \n' if part=='\u2028' else '\n')
                start = True
                continue
            if start:
                depth = min(16,val(para,4,0))
                prefix = {0:'# ',1:'## ',2:'### ',100:'- ',101:'- ',102:'1. '}.get(style,'')
                if style==103:
                    prefix = '- [x] ' if val(nested(para,5),2,0) else '- [ ] '
                out.append(('> ' if val(para,8,0) else '')+'  '*depth+prefix)
                start = False
            if part=='\ufffc':
                info = nested(attrs,12)
                check(1 in info)
                out.append(attachment(val(info,1).decode()))
                continue
            if not part.strip():
                out.append(part)
                continue
            s = escape(part.strip())
            if style==4:
                s = '<code>'+html.escape(part.strip(),quote=False)+'</code>'
            else:
                marker = {1:'**',2:'*',3:'***'}.get(weight,'')
                s = marker+s+marker
                if val(attrs,7,0):
                    s = '~~'+s+'~~'
                if val(attrs,6,0):
                    s = '<u>'+s+'</u>'
            if url:
                s = link(s,url)
            out.append(part[:len(part)-len(part.lstrip())]+s+part[len(part.rstrip()):])
    return ''.join(out)
