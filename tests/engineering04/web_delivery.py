"""Offline page collection, with no browser or installed compiler needed."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"scripts"))
from engineering04_web import VERSION, collect, digest, label


class OfflineBundle(unittest.TestCase):
    def setUp(self):
        work=tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root=Path(work.name)
        self.dest=self.root/"pack Ω"
        self.meta=dict(profile="web",head="acb0971"+"b"*33,dirty=False,
                       tools={"compiler":{"sha256":"a"*64}},
                       steps=[dict(name=name,exit=0) for name in ("bb84","hybrid_web","playground04")])
        shared=dict(status="passed",commit=self.meta["head"])
        for name,page in [("bb84","bb84"),("hybrid_web","compare"),("playground04","playground04")]:
            d=self.root/name
            d.mkdir()
            content=json.dumps({"manifest":{"version":VERSION}})
            src=d/(page+".html")
            src.write_text("<script>const inlinePackage="+content+"</script>")
            sha=digest(src)
            if name=="bb84":
                data=dict(**shared,compiler_sha256="a"*64,web={"html_sha256":sha})
            elif name=="hybrid_web":
                data=dict(html_sha256=sha,compiler_sha256="a"*64)
                (self.root/"hybrid_web.log").write_text(sha+" {}\n")
            else:
                data=dict(**shared,sha256="a"*64,page={"sha256":sha})
            (d/("hybrid.json" if name=="hybrid_web" else name+".json")).write_text(json.dumps(data))

    def test_measured_commit_and_recollection(self):
        files=collect(self.root,self.dest,self.meta)
        self.assertEqual(set(files),{"index.html","bb84.html","compare.html","playground04.html"})
        self.assertIn(VERSION+" · acb0971",(self.dest/"index.html").read_text(encoding="utf-8"))
        self.assertEqual(files,collect(self.root,self.root/"copy",dict(self.meta,offline=files)))
        with self.assertRaises(FileExistsError):
            collect(self.root,self.dest,self.meta)
        self.assertTrue(label(dict(self.meta,dirty=True)).endswith("+dirty"))
        self.assertTrue(label({}).endswith("archive"))

    def test_optional_tool_preparation(self):
        for i,prefix in enumerate([("jxz",),("bootstrap",),("seed","bootstrap"),("extra","jxz")]):
            with self.subTest(prefix=prefix):
                prep=[dict(name=name,exit=0) for name in prefix]
                meta=dict(self.meta,steps=prep+self.meta["steps"])
                self.assertEqual(len(collect(self.root,self.root/str(i),meta)),4)
                prep[0]["exit"]=1
                with self.assertRaises(ValueError):
                    collect(self.root,self.dest,meta)
        steps=self.meta["steps"]
        for invalid in (steps[::-1],steps+[dict(name="extra",exit=0)]):
            with self.assertRaises(ValueError):
                collect(self.root,self.dest,dict(self.meta,steps=invalid))
        self.assertFalse(self.dest.exists())

    def test_mixed_comparison_reports(self):
        report=self.root/"hybrid_web/hybrid.json"
        original=json.loads(report.read_bytes())
        for stale in (dict(compiler_sha256="0"*64),dict(html_sha256="b"*64)):
            report.write_text(json.dumps(dict(original,**stale)))
            with self.assertRaises(ValueError):
                collect(self.root,self.dest,self.meta)
            self.assertFalse(self.dest.exists())
        del original["compiler_sha256"]
        report.write_text(json.dumps(original))
        self.assertEqual(len(collect(self.root,self.dest,self.meta)),4)

    def test_no_partial_output(self):
        for meta in [dict(self.meta,head="0"*40),dict(self.meta,steps=[]),dict(self.meta,offline={})]:
            with self.assertRaises(ValueError):
                collect(self.root,self.dest,meta)
            self.assertFalse(self.dest.exists())
        (self.root/"playground04/playground04.html").write_text("truncated")
        with self.assertRaisesRegex(ValueError,"differs from tested bytes"):
            collect(self.root,self.dest,self.meta)
        self.assertFalse(self.dest.exists())
        self.assertFalse(list(self.root.glob(".web-*")))


if __name__=="__main__":
    unittest.main()
