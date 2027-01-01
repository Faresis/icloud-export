import unittest
from scripts import mail_export as m


def example(duplicate=False):
    head = b'Message-ID: <example@test.invalid>\nMIME-Version: 1.0\nContent-Type: multipart/mixed; boundary="b"\n\n'
    text = b'--b\nContent-Type: text/plain\n\nHello\n'
    stub = (b'--b\nContent-Type: application/octet-stream; name="sample.bin"\n'
            b'Content-Transfer-Encoding: base64\nX-Apple-Content-Length: 4\n\n\n')
    return head+text+stub*(2 if duplicate else 1)+b'--b--\n'


class MailTests(unittest.TestCase):
    def test_extract(self):
        self.assertEqual(m.emlx(b' 3\nabc<plist>'),b'abc')
        for bad in [b'999\nabc',b'-1\nabc',b'abc']:
            with self.assertRaises(ValueError):
                m.emlx(bad)

    def test_rebuild(self):
        for nl in (b'\n',b'\r\n'):
            msg=example().replace(b'\n',nl)
            result,n,_=m.reconstruct(msg,{'2':b'abc'},{},[('2','sample.bin')])
            self.assertEqual(n,1)
            self.assertEqual(result,msg.replace(b'X-Apple-Content-Length: 4'+nl+nl,nl+b'YWJj'))
            self.assertEqual(m.decoded(dict(m.leaves(m.parse(result)))['2']),b'abc')

    def test_preserve_full(self):
        raw=b'From: nobody@example.invalid\r\nSubject: test\r\n\r\nAlready complete.'
        self.assertEqual(m.reconstruct(raw,{},{},[]),(raw,0,0))

    def test_dedup_with_evidence(self):
        raw=example(True)
        live=raw.replace(b'X-Apple-Content-Length: 4\n\n',b'\nYWJj')
        evidence=m.proof(raw,live)
        refs=[('2','sample.bin'),('3','sample.bin')]
        result,total,special=m.reconstruct(raw,{'2':b'abc'},{},refs,evidence)
        self.assertEqual((total,special),(2,1))
        self.assertEqual(result,live)
        for bad in [None,m.proof(raw,live.replace(b'YWJj',b'YWJk'))]:
            with self.assertRaises(ValueError):
                m.reconstruct(raw,{'2':b'abc'},{},refs,bad)
        with self.assertRaises(ValueError):
            m.proof(raw,live.replace(b'example@',b'different@'))

    def test_missing(self):
        with self.assertRaises(ValueError):
            m.reconstruct(example(),{},{},[])

    def test_embedded(self):
        raw=example().replace(b'X-Apple-Content-Length: 4\n\n',b'\nYWJj')
        self.assertEqual(m.reconstruct(raw,{},{},[('1.2','sample.bin')],m.proof(raw,raw)),(raw,0,1))

    def test_paths(self):
        self.assertEqual(m.safe_component('a:b'),'a_b')
        self.assertEqual(m.safe_component('NUL'),'_NUL')
        with self.assertRaises(ValueError):
            m.safe_component('..')



    def test_mixed_line_endings(self):
        raw=example().replace(b'base64',b'quoted-printable')
        data=b'first\r\nsecond\nthird\rfourth'
        result,_,_=m.reconstruct(raw,{'2':data},{},[('2','sample.bin')])
        self.assertEqual(m.decoded(dict(m.leaves(m.parse(result)))['2']),data)

    def test_live_recovery(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        inv=object.__new__(m.Inventory)
        inv.recovered={}
        prefix=b'Date: Mon, 1 Jan 2024 01:00:00 +0000\n'
        raw=prefix+example()
        live=raw.replace(b'X-Apple-Content-Length: 4\n\n',b'\nYWJj')
        inv.refs={1:[('2','sample.bin')]}
        with TemporaryDirectory() as td:
            inv.folder=Path(td)
            p=inv.folder/'sample.bin'
            p.write_bytes(b'abc')
            inv.files={1:{'2':p}}
            record=m.proof(raw,live)
            inv.recover(1,raw,live,record)
            self.assertEqual(record['sourceSHA256'],m.sha(live))
            self.assertEqual(record['nativeOnly'],[])
            with self.assertRaises(ValueError):
                inv.recover(1,raw,live.replace(b'2024',b'2025'),{})
            with self.assertRaises(ValueError):
                inv.recover(1,raw,live.replace(b'YWJj',b'YWJk'),{})

    def test_nested_and_marker(self):
        raw=example().replace(b'boundary="b"',b'boundary="nest"').replace(b'--b',b'--nest')
        raw=raw.split(b'--nest\nContent-Type: application')[0]+b'--nest\n'+example()+b'--nest--\n'
        result,total,special=m.reconstruct(raw,{'2.2':b'abc'},{},[('2.2','sample.bin')])
        self.assertEqual(total,1)
        self.assertEqual(m.decoded(dict(m.leaves(m.parse(result)))['2.2']),b'abc')

    @unittest.skipUnless(m.sys.platform=='darwin','APFS integration')
    def test_incremental(self):
        import contextlib
        import io
        import tempfile
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            root=m.Path(td).resolve()
            folder=root/'account'
            folder.mkdir()
            p=folder/'1.emlx'
            dest=root/'archive'
            dev=folder.stat().st_dev
            inv=object.__new__(m.Inventory)
            inv.account='synthetic'
            inv.folder=folder
            inv.boxes={1:'Inbox/Example'}
            inv.rows={1:dict(date_sent=1600000000,date_received=1600000200,mailbox=1)}
            inv.recovered={}
            inv.src={1:p}
            inv.files={}
            inv.refs={}
            inv.sides={}
            def make(data):
                raw=b'Message-ID: <synthetic@example.invalid>\n\n'+data
                p.write_bytes(str(len(raw)).encode()+b'\n'+raw+b'fake-trailer')
                inv.native=m.drive.scan({'Native':folder})
            def run(mode='export'):
                m.archive(inv,{},dest,dev,mode)
                return m.json.loads((dest/m.drive.STATE/'mail-verification.json').read_bytes())
            make(b'first')
            self.assertEqual(run()['matchingEML'],1)
            out=dest/'EML/Inbox/Example/1.eml'
            ino=out.stat().st_ino
            self.assertEqual(run()['mail']['reused'],4)
            self.assertEqual(ino,out.stat().st_ino)
            make(b'second')
            run()
            self.assertTrue(out.read_bytes().endswith(b'second'))
            versions=(dest/m.drive.STATE/'versions').glob('*/*')
            self.assertTrue(any(v.read_bytes().endswith(b'first') for v in versions))
            self.assertEqual(run('verify')['stage'],'verified')
            out.write_bytes(b'damaged')
            with self.assertRaises(ValueError):
                run('verify')


if __name__=='__main__':
    unittest.main()
