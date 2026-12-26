#!/usr/bin/env python3
"""Actual loopback HTTP registry, exact locks, integrity and offline JXZ projects."""
import argparse
import hashlib
import http.server
import json
import os
from pathlib import Path
import shutil
import signal
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import unquote, urlsplit

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--jxz', type=Path, required=True)
parser.add_argument('--aethc', type=Path, required=True)
parser.add_argument('--work-dir', type=Path, required=True)
parser.add_argument('--backend', choices=['llvm', 'c'], default='llvm')
args, rest = parser.parse_known_args()
jxz = args.jxz.resolve(); compiler = args.aethc.resolve(); work = args.work_dir.resolve()
work.mkdir(parents=True, exist_ok=True)
records = []
meta = {'jxz_sha256': hashlib.sha256(jxz.read_bytes()).hexdigest(),
        'compiler_sha256': hashlib.sha256(compiler.read_bytes()).hexdigest(), 'backend': args.backend}

def record(label, command, result, expected):
    item = {'label': label, 'command': list(map(str, command)), 'exit': result.returncode,
            'expected_exit': expected, 'stdout': result.stdout, 'stderr': result.stderr,
            'passed': result.returncode == expected}
    records.append(item)
    (work / 'results.json').write_text(json.dumps({**meta, 'records': records}, indent=2) + '\n')
    return item

class LoopbackRegistry(http.server.ThreadingHTTPServer):
    def server_bind(self):
        # The fixture never needs DNS. HTTPServer.server_bind asks a system
        # resolver for the loopback FQDN even on an offline build worker.
        socketserver.TCPServer.server_bind(self)
        self.server_name,self.server_port=self.server_address


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix=self._testMethodName+'-',dir=work))
        meta.setdefault('projects',{})[self._testMethodName] = str(self.folder)
        self.project = self.folder / 'project Ω'
        self.project.mkdir()
        self.cache = self.folder / 'cache Ω'
        self.routes = {}; self.index = {}; self.requests = []
        self.slow_path = None; self.started = threading.Event(); self.release = threading.Event()
        owner = self
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_): pass
            def do_GET(self):
                path = unquote(urlsplit(self.path).path)
                owner.requests.append(path)
                body = owner.routes.get(path)
                if body is None:
                    self.send_error(404); return
                self.send_response(200); self.send_header('Content-Length', str(len(body))); self.end_headers()
                try:
                    if path == owner.slow_path:
                        split = max(1, len(body)//2)
                        self.wfile.write(body[:split]); self.wfile.flush(); owner.started.set()
                        owner.release.wait(8)
                        self.wfile.write(body[split:])
                    else:
                        self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass
        self.server = LoopbackRegistry(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True); self.thread.start()
        self.origin = f'http://127.0.0.1:{self.server.server_port}'
        self.env = {**os.environ, 'AETHC': str(compiler), 'AETHER_BACKEND': args.backend,
                    'JXZ_REGISTRY': self.origin, 'JXZ_CACHE': str(self.cache),
                    'JXZ_OFFLINE': '0', 'TMPDIR': str(self.folder)}
        self.env.pop('JXZ_TRUST', None)
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.release.set(); self.server.shutdown(); self.server.server_close(); self.thread.join(2)

    def source(self, path, content):
        dest = self.project / path; dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content)

    def project_manifest(self, dependencies, expression='common::value()'):
        self.source('Jxz.toml', "[package]\nname='registry_app'\nversion='0.1.0'\n[dependencies]\n" + dependencies + '\n')
        self.source('src/main.aeth', 'use common;extern "C"{fn printf(format:*u8,...)->i32;}fn main()->i32{printf("registry=%d\\n",'+expression+');0}')

    def package(self, name, version='1.0.0', body='pub fn value()->i32{7}', dependencies='', files=None, build=''):
        entries = {'Jxz.toml': f"[package]\nname='{name}'\nversion='{version}'\n[build]\nsrc='src'\n{build}\n[dependencies]\n{dependencies}\n".encode(),
                   'src/lib.aeth': body.encode()}
        entries.update(files or {})
        manifest = b'JXZ-PACKAGE-1\n' + b''.join(hashlib.sha256(content).hexdigest().encode()+b'\t'+path.encode()+b'\n' for path,content in sorted(entries.items()))
        base = f'/{name}/{version}/'
        for path, content in entries.items(): self.routes[base+path] = content
        self.routes[base+'files.jxz'] = manifest
        digest = hashlib.sha256(manifest).hexdigest(); self.index[(name,version)] = digest; self.write_index()
        return digest

    def write_index(self):
        self.routes['/index.jxz'] = ('JXZ-REGISTRY-1\n' + ''.join(f'{name}\t{version}\t{digest}\n' for (name,version),digest in sorted(self.index.items()))).encode()

    def invoke(self, *command, expected=0, env=None):
        cmd = [jxz, *command]
        result = subprocess.run(list(map(str, cmd)), cwd=self.project, env={**self.env, **(env or {})},
                                capture_output=True, text=True, timeout=45)
        record(self._testMethodName+'/'+':'.join(command), cmd, result, expected)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result

    def execute(self, expected):
        cmd = [self.project/'target/registry_app']
        result = subprocess.run(list(map(str, cmd)), env=self.env, capture_output=True, text=True, timeout=10)
        record(self._testMethodName+'/program', cmd, result, 0)
        self.assertEqual((result.returncode,result.stdout,result.stderr), (0,f'registry={expected}\n',''))

    def lock(self): return (self.project/'Jxz.lock').read_bytes()

    def test_solver_backtracks_over_transitive_edges_and_freezes_the_choice(self):
        self.package("common","1.2.0",body="pub fn value()->i32{12}")
        self.package("common","1.10.0",body="pub fn value()->i32{110}")
        self.package("common","2.0.0",body="pub fn value()->i32{20}")
        self.package("other",dependencies="common={require='>=1.2.0, <1.10.0'}")
        self.project_manifest("common={require='^1.0.0'}\nother='1.0.0'")
        self.invoke("fetch")
        self.assertIn("/common/1.10.0/files.jxz",self.requests)
        self.assertIn("/common/1.2.0/files.jxz",self.requests)
        self.assertEqual(self.requests.count("/index.jxz"),1)
        locked=self.lock()
        self.assertIn(b"common\t1.2.0\t",locked)
        before=self.requests.copy()
        self.invoke("build","--frozen");self.execute(12)
        self.invoke("check","--frozen")
        self.assertEqual(self.requests,before)
        self.assertEqual(self.lock(),locked)
        self.project_manifest("common={require='^2.0.0'}\nother='1.0.0'")
        failure=self.invoke("update",expected=1)
        for detail in ("previously selected","dependency chain","registry_app","other","common",">=1.2.0"):
            self.assertIn(detail,failure.stderr)
        self.assertEqual(self.lock(),locked)
        self.invoke("build","--frozen",expected=1);self.execute(12)

    def test_solver_changes_parent_and_orders_unsigned_components(self):
        self.package("base","0.2.0")
        self.package("base","0.3.0")
        self.package("common","1.2.10",body="pub fn value()->i32{12}",
                     dependencies="base={require='~0.2.0'}")
        self.package("common","1.10.0",body="pub fn value()->i32{110}",
                     dependencies="base='0.3.0'")
        self.project_manifest("common={require='<=4294967295.0.0'}\nbase={require='^0.2.0'}")
        self.invoke("build");self.execute(12)
        self.assertIn(b"base\t0.2.0\t",self.lock())
        self.assertNotIn(b"0.3.0",self.lock())
        self.assertIn("/common/1.10.0/files.jxz",self.requests)
        self.package("common","0.0.0")
        self.package("common","0.0.1")
        self.project_manifest("common={require='^0.0.0'}")
        self.invoke("update")
        self.assertIn(b"common\t0.0.0\t",self.lock())
        self.assertNotIn(b"base\t",self.lock())

    def test_solver_never_downgrades_after_identity_or_integrity_failure(self):
        self.package("common","1.1.0")
        self.package("common","1.9.0")
        self.routes["/common/1.9.0/src/lib.aeth"]=b"pub fn value()->i32{999}"
        self.project_manifest("common={require='^1.0.0'}")
        self.invoke("fetch",expected=1)
        self.assertNotIn("/common/1.1.0/files.jxz",self.requests)
        self.assertFalse((self.project/"Jxz.lock").exists())
        for bad in ("1.*", "^1", ">=00.0.0", "1.0.0,garbage",">3.0.0,","~4294967296.1.1",
                    "1.0.0 || 2.0.0","1.0.0-beta",">=0.0.0,"*16+"1.0.0"):
            self.project_manifest("common={require='"+bad+"'}")
            before=self.requests.copy()
            self.invoke("fetch",expected=1)
            self.assertEqual(self.requests,before)

    def test_scoped_registry_aliases_keep_two_versions_and_their_real_names(self):
        for v in (2,10):
            self.package("common",f"{v}.0.0",body=f"pub fn value()->i32{{{v}}}")
            self.package("side"+str(v),body="use common;pub fn number()->i32{common::value()}",
                         dependencies="common={package='common',require='^"+str(v)+".0.0'}")
        self.project_manifest("left={package='side2',version='1.0.0'}\nright={package='side10',version='1.0.0'}")
        self.source("src/main.aeth",'use left;use right;extern "C"{fn printf(format:*u8,...)->i32;}'
                    'fn main()->i32{printf("registry=%d\\n",left::number()*10+right::number());0}')
        self.invoke("build");self.execute(30)
        locked=self.lock()
        self.assertEqual([x.split(b"\t")[:2] for x in locked.splitlines()[1:3]],
                         [[b"common",b"2.0.0"],[b"common",b"10.0.0"]])
        self.assertNotIn(b"left\t",locked)
        first=(self.project/"target/.jxz-dependencies").read_bytes()
        self.assertTrue(first.startswith(b"JXZ-PATH-DEPS-2\n"))
        self.invoke("build","--frozen");self.execute(30)
        self.assertEqual(first,(self.project/"target/.jxz-dependencies").read_bytes())
        self.assertEqual(locked,self.lock())
        self.source("src/main.aeth","use common;fn main()->i32{common::value()}")
        self.invoke("check","--frozen",expected=1)

    def test_solver_checks_the_publisher_per_version_not_per_alias(self):
        key,public=self.publisher_key()
        digest=self.package("common","1.0.0")
        self.package("common","2.0.0",build="link_objects=['native.o']",files={"native.o":b"not linked"})
        self.sign_package("common",key)
        self.sign_package("common",key,"2.0.0")
        self.project_manifest("first={package='common',version='1.0.0'}\nsecond={package='common',require='^2.0.0'}")
        self.publisher_policy([("first",self.origin,public,"source"),("second",self.origin,public,"source")])
        self.invoke("fetch","--trusted",expected=1)
        self.assertEqual(self.requests,[])
        self.publisher_policy([("common",self.origin,public,"native:"+digest)])
        failure=self.invoke("fetch","--trusted",expected=1)
        self.assertIn("link_objects",failure.stderr)
        self.assertFalse((self.project/"Jxz.lock").exists())

    def test_diamond_fetch_build_run_test_clean_and_offline(self):
        common = self.package(
            'common', body='use support;pub fn value()->i32{support::number()}',
            build="module_paths=['src/工具 空格']", files={'assets/binary Ω.bin': b'\0\xff\n','src/工具 空格/support.aeth':b'pub fn number()->i32{7}'})
        self.package('left', body='use common;pub fn value()->i32{common::value()+1}', dependencies="common='1.0.0'")
        self.package('right', body='use common;pub fn value()->i32{common::value()+2}', dependencies="common={version='1.0.0'}")
        self.project_manifest("left='1.0.0'\nright={version='1.0.0'}")
        self.source('src/main.aeth','use left;use right;extern "C"{fn printf(format:*u8,...)->i32;}fn main()->i32{printf("registry=%d\\n",left::value()+right::value());0}')
        self.source('tests/test_registry.aeth','use left;use right;fn main()->i32{if left::value()+right::value()==17{0}else{1}}')
        self.invoke('fetch'); lock = self.lock()
        self.assertEqual((self.cache/common/'assets/binary Ω.bin').read_bytes(), b'\0\xff\n')
        self.assertEqual([line.split(b'\t')[0] for line in lock.splitlines()[1:]], [b'common',b'left',b'right'])
        self.invoke('build'); self.execute(17)
        self.assertIn('registry=17', self.invoke('run').stdout)
        self.assertIn('tests/test_registry.aeth', self.invoke('test').stdout)
        self.invoke('clean'); self.assertEqual(self.lock(), lock)
        requests = len(self.requests)
        self.invoke('build', env={'JXZ_OFFLINE':'1'}); self.execute(17)
        self.assertEqual(len(self.requests), requests); self.assertEqual(self.lock(), lock)

    def test_lock_stays_pinned_and_update_is_explicit(self):
        original = self.package('common'); self.project_manifest("common='1.0.0'")
        self.invoke('build'); locked = self.lock(); self.execute(7)
        replacement = self.package('common',body='pub fn value()->i32{19}')
        before = len(self.requests); self.invoke('build'); self.execute(7)
        self.assertEqual(len(self.requests),before); self.assertEqual(self.lock(),locked)
        self.env.pop('JXZ_REGISTRY')  # Updates reuse the pinned origin by default.
        self.invoke('update'); self.assertNotEqual(self.lock(),locked)
        self.assertIn(replacement.encode(),self.lock()); self.assertTrue((self.cache/original).is_dir())
        self.invoke('build',env={'JXZ_OFFLINE':'1'}); self.execute(19)
        self.package('common','2.0.0','pub fn value()->i32{23}')
        self.project_manifest("common='2.0.0'"); saved=self.lock()
        self.assertIn('jxz update',self.invoke('fetch',expected=1).stderr); self.assertEqual(self.lock(),saved)
        self.invoke('update'); self.invoke('build',env={'JXZ_OFFLINE':'1'}); self.execute(23)

    def test_frozen_graph_cannot_change_lock_or_fetch(self):
        self.package('leaf')
        self.package('common', dependencies="leaf='1.0.0'",
                     body='use leaf;pub fn value()->i32{leaf::value()}')
        self.project_manifest("common='1.0.0'")
        lock = self.project/'Jxz.lock'
        self.invoke('build', '--locked', expected=1)
        self.invoke('fetch', '--frozen', expected=1)
        self.invoke('update', '--locked', expected=2)
        self.assertEqual(self.requests, [])
        self.assertFalse(lock.exists())
        self.assertFalse(self.cache.exists())
        self.invoke('fetch')
        locked = self.lock()
        meta = lock.stat()
        before = len(self.requests)
        fresh = self.folder/'empty cache'
        self.invoke('fetch', '--frozen', env={'JXZ_CACHE': str(fresh)}, expected=1)
        self.assertFalse(fresh.exists())
        self.assertEqual(len(self.requests), before)
        self.invoke('fetch', '--locked', env={'JXZ_CACHE': str(fresh)})
        self.assertGreater(len(self.requests), before)
        self.assertNotIn('/index.jxz', self.requests[before:])
        before = len(self.requests)
        self.invoke('build', '--release', '--frozen')
        self.execute(7)
        self.invoke('check', '--locked')
        self.source('tests/test_frozen.aeth', 'use common;fn main()->i32{common::value()-7}')
        self.invoke('test', '--frozen')
        self.assertIn('registry=7', self.invoke('run', '--frozen', '--', '--locked').stdout)
        self.assertEqual((lock.stat().st_ino,lock.stat().st_mtime_ns),(meta.st_ino,meta.st_mtime_ns))
        self.assertEqual(self.lock(), locked)
        # Remove the indirect pin, then try a manifest with leftover pins.
        lock.write_bytes(b''.join(line for line in locked.splitlines(True) if not line.startswith(b'leaf\t')))
        self.invoke('fetch','--locked',expected=1)
        self.assertNotEqual(self.lock(),locked)
        lock.write_bytes(locked)
        for dependencies in ("leaf='1.0.0'", ""):
            self.project_manifest(dependencies)
            self.invoke('build','--locked',expected=1)
            self.assertEqual(self.lock(),locked)
        self.assertEqual(len(self.requests),before)
        lock.unlink()
        self.invoke('fetch','--frozen')
        self.assertFalse(lock.exists())

    def publisher_key(self, algorithm='ED25519'):
        tool = os.environ.get('JXZ_TEST_OPENSSL') or shutil.which('openssl')
        if not tool:
            self.skipTest('OpenSSL 3 is needed for detached package signatures')
        version = subprocess.check_output([tool, 'version'], text=True).split()
        if version[0] != 'OpenSSL' or int(version[1].split('.')[0]) < 3:
            self.skipTest('Select OpenSSL 3 with JXZ_TEST_OPENSSL')
        if algorithm == 'ML-DSA-65' and tuple(map(int, version[1].split('.')[:2])) < (3, 5):
            self.skipTest('ML-DSA needs OpenSSL 3.5 or newer')
        self.env['JXZ_OPENSSL'] = str(Path(tool).resolve())
        # Test keys never leave the host. Retain only the public key in test logs.
        key = subprocess.check_output([tool, 'genpkey', '-algorithm', algorithm])
        public = self.folder / (algorithm+' public.pem')
        public.write_bytes(subprocess.check_output([tool, 'pkey', '-pubout'], input=key))
        return key, public

    def sign_package(self, name, private, version='1.0.0'):
        route = f'/{name}/{version}/files.jxz'
        manifest = self.folder / 'signing-input'
        manifest.write_bytes(self.routes[route])
        self.routes[route+'.sig'] = subprocess.check_output([
            self.env['JXZ_OPENSSL'], 'pkeyutl', '-sign', '-rawin', '-inkey', '/dev/stdin',
            '-in', str(manifest)], input=private, timeout=10)

    def publisher_policy(self, rules):
        policy = self.folder/'trusted publishers'
        policy.write_text('JXZ-TRUST-1\n'+''.join(
            f'{name}\t{origin}\t{key}\t{mode}\n' for name,origin,key,mode in rules))
        self.env['JXZ_TRUST'] = str(policy)
        return policy

    def test_publisher_proof_is_required_on_cold_cached_and_editor_paths(self):
        key,public = self.publisher_key()
        digest = self.package('common')
        self.project_manifest("common='1.0.0'")
        self.invoke('fetch','--trusted',expected=1)
        self.assertEqual(self.requests,[])
        row = ('common',self.origin,public,'source')
        self.publisher_policy([row,row])
        self.invoke('fetch',expected=1)
        self.publisher_policy([('common',self.origin+'/other',public,'source')])
        self.invoke('fetch',expected=1)
        self.assertEqual(self.requests,[])
        self.publisher_policy([row])
        self.invoke('fetch','--trusted',expected=1)
        self.assertNotIn('/common/1.0.0/Jxz.toml', self.requests)
        self.assertFalse((self.project/'Jxz.lock').exists())
        self.assertFalse((self.cache/digest).exists())
        self.sign_package('common',key)
        self.invoke('fetch','--trusted')
        original=self.lock()
        self.assertTrue(original.startswith(b'JXZ-REGISTRY-LOCK-2\n'))
        before=len(self.requests)
        self.invoke('build','--frozen');self.execute(7)
        self.invoke('check')
        self.invoke('symbols')
        policy = self.env.pop('JXZ_TRUST')
        self.invoke('fetch',expected=1)
        self.invoke('update',expected=1)
        self.env['JXZ_TRUST']=policy
        proof=self.cache/(digest+'.sig')
        signed=proof.read_bytes()
        proof.write_bytes(bytes([signed[0]^1])+signed[1:])
        self.invoke('build','--frozen',expected=1)
        self.invoke('check',expected=1)
        self.assertEqual(self.lock(),original)
        self.assertEqual(len(self.requests),before)
        self.invoke('fetch','--locked')
        self.assertEqual(proof.read_bytes(),signed)
        self.assertEqual(self.requests[before:],['/common/1.0.0/files.jxz.sig'])
        self.publisher_key()  # same public path, a new identity
        self.invoke('build','--frozen',expected=1)
        self.invoke('fetch',expected=1)
        self.assertEqual(self.lock(),original)
        self.assertEqual(proof.read_bytes(),signed)
        self.assertFalse(list(self.cache.glob('.jxz-proof-*')))

    def test_unsigned_cache_upgrade_and_immutable_signed_version(self):
        key,public=self.publisher_key()
        self.package('common')
        self.project_manifest("common='1.0.0'")
        self.invoke('fetch')
        legacy=self.lock()
        self.publisher_policy([('common',self.origin,public,'source')])
        self.invoke('fetch','--locked',expected=1)
        self.invoke('fetch',expected=1)
        self.assertEqual(self.lock(),legacy)
        self.sign_package('common',key)
        self.invoke('fetch')
        locked=self.lock()
        self.assertEqual(legacy.replace(b'LOCK-1',b'LOCK-2'),locked)
        self.package('common',body='pub fn value()->i32{8}')
        self.sign_package('common',key)
        self.invoke('update','--trusted',expected=1)
        self.assertEqual(self.lock(),locked)
        self.package('common','1.0.1',body='pub fn value()->i32{8}')
        self.project_manifest("common='1.0.1'")
        self.sign_package('common',key,'1.0.1')
        self.invoke('update','--trusted')
        self.invoke('build','--frozen');self.execute(8)

    def test_transitive_registry_objects_need_digest_approval(self):
        key,public=self.publisher_key()
        obj=self.folder/'number.o'
        subprocess.run([os.environ.get('CC','clang'),'-x','c','-','-c','-o',obj],
                       input=b'int native_number(void){return 42;}',check=True,env=self.env,timeout=30)
        digest=self.package('native_lib',body='extern "C"{fn native_number()->i32;}pub fn value()->i32{native_number()}',
                            build="link_objects=['native/number.o']", files={'native/number.o':obj.read_bytes()})
        self.package('common',body='use native_lib;pub fn value()->i32{native_lib::value()}',dependencies="native_lib='1.0.0'")
        self.project_manifest("common='1.0.0'")
        self.sign_package('common',key);self.sign_package('native_lib',key)
        self.assertIn('link_objects',self.invoke('build',expected=1).stderr)
        root=('common',self.origin,public,'source')
        self.publisher_policy([root])
        self.invoke('build',expected=1)
        for mode in ('source','native:'+'0'*64):
            self.publisher_policy([root,('native_lib',self.origin,public,mode)])
            self.assertIn('link_objects',self.invoke('build',expected=1).stderr)
        self.assertFalse((self.project/'target/registry_app').exists())
        self.assertFalse((self.project/'Jxz.lock').exists())
        self.publisher_policy([root,('native_lib',self.origin,public,'native:'+digest)])
        self.invoke('fetch','--trusted')
        self.invoke('build','--frozen')
        self.execute(42)
        self.publisher_policy([root,('native_lib',self.origin,public,'source')])
        self.invoke('run','--frozen',expected=1)

    def test_mldsa_publisher_uses_the_same_detached_format(self):
        key,public=self.publisher_key('ML-DSA-65')
        self.package('common')
        self.project_manifest("common='1.0.0'")
        self.sign_package('common',key)
        self.publisher_policy([('common',self.origin,public,'source')])
        self.invoke('fetch','--trusted')
        self.invoke('check','--frozen')

    def test_cache_corruption_extra_files_and_symlinks(self):
        digest=self.package('common');self.project_manifest("common='1.0.0'");self.invoke('build')
        locked=self.lock(); artifact=hashlib.sha256((self.project/'target/registry_app').read_bytes()).digest()
        cached=self.cache/digest/'src/lib.aeth';cached.write_text('pub fn value()->i32{99}')
        requests=len(self.requests)
        self.invoke('build','--frozen',expected=1)
        self.assertFalse(list(self.cache.glob('.jxz-corrupt-*')))
        self.invoke('build',expected=1,env={'JXZ_OFFLINE':'1'})
        self.assertEqual(len(self.requests),requests);self.assertEqual(self.lock(),locked)
        self.assertEqual(hashlib.sha256((self.project/'target/registry_app').read_bytes()).digest(),artifact)
        self.invoke('build');self.execute(7);self.assertTrue(list(self.cache.glob('.jxz-corrupt-*')))
        (self.cache/digest/'src/extra.aeth').write_text('unlisted input')
        self.invoke('fetch',expected=1,env={'JXZ_OFFLINE':'1'});self.invoke('fetch')
        outside=self.folder/'outside.aeth';outside.write_text('must not touch')
        cached.unlink();cached.symlink_to(outside)
        self.invoke('fetch',expected=1,env={'JXZ_OFFLINE':'1'});self.invoke('fetch')
        self.assertEqual(outside.read_text(),'must not touch');self.assertFalse(cached.is_symlink())
        (self.cache/digest/'.jxz-files').write_bytes(b'x' * 1048577)
        self.invoke('fetch',expected=1,env={'JXZ_OFFLINE':'1'});self.invoke('fetch')

    def test_wrong_hash_missing_files_and_retry(self):
        digest=self.package('common');self.project_manifest("common='1.0.0'")
        original=self.routes['/common/1.0.0/src/lib.aeth'];self.routes['/common/1.0.0/src/lib.aeth']=b'corrupted transfer'
        self.invoke('fetch',expected=1);self.assertFalse((self.project/'Jxz.lock').exists());self.assertFalse((self.cache/digest).exists())
        del self.routes['/common/1.0.0/src/lib.aeth'];self.invoke('fetch',expected=1)
        self.routes['/common/1.0.0/src/lib.aeth']=original;self.invoke('fetch')
        self.assertTrue((self.cache/digest).is_dir())
        locked=self.lock();self.index[('common','1.0.0')]='0'*64;self.write_index()
        self.invoke('update',expected=1);self.assertEqual(self.lock(),locked)
        self.assertFalse((self.cache/('0'*64)).exists())

    def test_bad_metadata_and_path_traversal_never_publish(self):
        self.project_manifest("common='1.0.0'")
        outside=self.folder/'escape.aeth';outside.write_text('owner data')
        cases=['../escape.aeth','/absolute.aeth','src/../../escape.aeth','src//double.aeth','src/./dot.aeth','src\\bad.aeth','.jxz-files','Jxz.toml']
        for path in cases:
            with self.subTest(path=path):
                self.package('common')
                body=b'JXZ-PACKAGE-1\n'+b'0'*64+b'\tJxz.toml\n'+b'0'*64+b'\t'+path.encode()+b'\n'
                self.routes['/common/1.0.0/files.jxz']=body
                self.index[('common','1.0.0')]=hashlib.sha256(body).hexdigest();self.write_index()
                before=len(self.requests);self.invoke('fetch',expected=1)
                self.assertFalse((self.project/'Jxz.lock').exists())
                self.assertFalse(any('escape' in value or 'absolute' in value for value in self.requests[before:]))
                self.assertEqual(outside.read_text(),'owner data')
        self.package('common');self.routes['/index.jxz']+=self.routes['/index.jxz'].splitlines(keepends=True)[1]
        self.invoke('fetch',expected=1);self.assertFalse((self.project/'Jxz.lock').exists())

    def test_conflicting_versions_preserve_previous_lock(self):
        self.package('common');self.package('common','2.0.0')
        self.project_manifest("common='1.0.0'");self.invoke('fetch');locked=self.lock()
        self.package('left',dependencies="common='1.0.0'")
        self.package('right',dependencies="common='2.0.0'")
        self.project_manifest("left='1.0.0'\nright='1.0.0'")
        error=self.invoke('fetch',expected=1).stderr;self.assertIn('conflicting exact versions',error)
        self.assertEqual(self.lock(),locked)
        self.invoke('update',expected=1);self.assertEqual(self.lock(),locked)

    def test_failed_temporary_acquisition_preserves_user_paths(self):
        self.package('common');self.package('common','2.0.0');self.project_manifest("common='1.0.0'")
        library=self.folder/('temp-failure.dylib' if sys.platform=='darwin' else 'temp-failure.so')
        command=[os.environ.get('CC','clang'),*(['-dynamiclib'] if sys.platform=='darwin' else ['-shared','-fPIC']),
                 str(Path(__file__).with_name('registry_temp_failure.c')),'-o',str(library),
                 *([] if sys.platform=='darwin' else ['-ldl'])]
        built=subprocess.run(command,env=self.env,capture_output=True,text=True,timeout=30)
        record(self._testMethodName+'/fault-library',command,built,0)
        self.assertEqual(built.returncode,0,built.stderr)
        key='DYLD_INSERT_LIBRARIES' if sys.platform=='darwin' else 'LD_PRELOAD'
        lock_template=self.project/'.jxz-lock-XXXXXX';lock_template.write_bytes(b'user lock template\n')
        self.invoke('fetch',expected=1,env={key:str(library),'JXZ_REGISTRY_TEMP_FAULT':'lock'})
        self.assertEqual(lock_template.read_bytes(),b'user lock template\n')
        self.assertFalse((self.project/'Jxz.lock').exists())
        index_template=self.cache/'.jxz-index-XXXXXX';index_template.write_bytes(b'user index template\n')
        self.project_manifest("common='2.0.0'")
        self.invoke('fetch',expected=1,env={key:str(library),'JXZ_REGISTRY_TEMP_FAULT':'index'})
        self.assertEqual(index_template.read_bytes(),b'user index template\n')
        self.assertEqual(lock_template.read_bytes(),b'user lock template\n')
        self.assertFalse((self.project/'Jxz.lock').exists())
        self.invoke('fetch')
        self.assertEqual(index_template.read_bytes(),b'user index template\n')
        self.assertEqual(lock_template.read_bytes(),b'user lock template\n')

    def test_old_curl_fails_before_download(self):
        self.package('common');self.project_manifest("common='1.0.0'")
        tools=self.folder/'tools';tools.mkdir()
        curl=tools/'curl';curl.write_text('#!/bin/sh\nprintf "curl 7.88.1 old transport\\n"\n');curl.chmod(0o755)
        failure=self.invoke('fetch',expected=1,env={'PATH':str(tools)+os.pathsep+self.env['PATH']})
        self.assertIn('curl 8.4',failure.stderr);self.assertEqual(self.requests,[])
        self.assertFalse((self.project/'Jxz.lock').exists())

    def test_exact_version_syntax_and_identity(self):
        self.package('common')
        for version in ['1.0','^1.0.0','01.0.0','1.0.0-alpha','4294967296.0.0','1.0.0+build']:
            self.project_manifest(f"common='{version}'");before=len(self.requests)
            self.invoke('fetch',expected=1);self.assertEqual(len(self.requests),before)
        self.project_manifest("common='1.0.0'")
        self.package('common',files={'Jxz.toml':b"[package]\nname='different'\nversion='1.0.0'\n"})
        self.invoke('fetch',expected=1);self.assertFalse((self.project/'Jxz.lock').exists())

    def test_registry_identity_must_explicitly_declare_the_requested_version(self):
        self.package('common','0.1.0',files={'Jxz.toml':b"[package]\nname='common'\n"})
        self.project_manifest("common='0.1.0'")
        self.assertIn("identity or paths",self.invoke("fetch",expected=1).stderr)
        self.assertFalse((self.project/'Jxz.lock').exists())

    def test_registry_packages_cannot_escape_into_local_dependencies(self):
        self.project_manifest("common='1.0.0'")
        self.package('common',dependencies="outside={path='../../outside'}")
        self.invoke('fetch',expected=1);self.assertFalse((self.project/'Jxz.lock').exists())
        self.package('common',build="module_paths=['../outside']")
        self.invoke('fetch',expected=1);self.assertFalse((self.project/'Jxz.lock').exists())

    def test_unknown_lock_and_cache_are_preserved(self):
        self.package('common');self.project_manifest("common='1.0.0'")
        path=self.project/'Jxz.lock';path.write_bytes(b'owner notes\n')
        self.invoke('fetch',expected=1);self.invoke('update',expected=1)
        self.assertEqual(path.read_bytes(),b'owner notes\n');self.assertEqual(self.requests,[])
        path.unlink();outside=self.folder/'owner-lock';outside.write_bytes(b'keep');path.symlink_to(outside)
        self.invoke('fetch',expected=1);self.assertEqual(outside.read_bytes(),b'keep');path.unlink()
        self.cache.mkdir();(self.cache/'user-data').write_bytes(b'keep')
        self.invoke('fetch',expected=1);self.assertEqual((self.cache/'user-data').read_bytes(),b'keep')
        self.assertFalse((self.cache/'.jxz-cache').exists())
        os.mkfifo(self.cache/'.jxz-cache')
        self.invoke('fetch',expected=1)
        self.assertEqual((self.cache/'user-data').read_bytes(),b'keep')
        os.mkfifo(self.project/'Jxz.lock')
        self.assertIn('regular file',self.invoke('fetch',expected=1).stderr)
        self.assertTrue((self.project/'Jxz.lock').is_fifo())

    def test_offline_cold_and_lsp_do_not_download_or_mutate(self):
        self.package('common');self.project_manifest("common='1.0.0'")
        self.invoke('lsp',expected=1);self.assertFalse(self.cache.exists());self.assertEqual(self.requests,[])
        self.invoke('fetch',expected=1,env={'JXZ_OFFLINE':'1'});self.assertEqual(self.requests,[])
        self.invoke('fetch');locked=self.lock();before=len(self.requests)
        stub=self.folder/'lsp-stub';stub.write_text('#!/bin/sh\nexit 23\n');stub.chmod(0o755)
        snapshot={str(p.relative_to(self.cache)):p.read_bytes() for p in self.cache.rglob('*') if p.is_file() and not p.is_symlink()}
        self.invoke('lsp',expected=23,env={'AETHC':str(stub)})
        self.assertEqual(self.lock(),locked);self.assertEqual(len(self.requests),before)
        self.assertEqual(snapshot,{str(p.relative_to(self.cache)):p.read_bytes() for p in self.cache.rglob('*') if p.is_file() and not p.is_symlink()})
        self.assertFalse((self.project/'target').exists())

    def slow_fetch(self):
        self.slow_path='/common/1.0.0/src/lib.aeth'
        proc=subprocess.Popen([str(jxz),'fetch'],cwd=self.project,env=self.env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        self.addCleanup(lambda: proc.kill() if proc.poll() is None else None)
        self.assertTrue(self.started.wait(8),'curl did not reach controlled HTTP response')
        return proc

    def test_interrupted_fetch_recovers_without_a_partial_lock(self):
        digest=self.package('common');self.project_manifest("common='1.0.0'");proc=self.slow_fetch()
        proc.kill();self.release.set();out,err=proc.communicate(timeout=10)
        record(self._testMethodName+'/killed-fetch',[jxz,'fetch'],subprocess.CompletedProcess([],proc.returncode,out,err),-signal.SIGKILL)
        self.assertFalse((self.project/'Jxz.lock').exists());self.assertFalse((self.cache/digest).exists())
        self.slow_path=None
        # A still-finishing curl may briefly retain the cache lock. It cannot
        # publish a package, and the bounded retry does not erase its evidence.
        deadline=time.monotonic()+5
        while True:
            result=subprocess.run([str(jxz),'fetch'],cwd=self.project,env=self.env,capture_output=True,text=True,timeout=35)
            if result.returncode==0: break
            self.assertIn('busy or cannot be locked',result.stderr)
            self.assertLess(time.monotonic(),deadline);time.sleep(.05)
        record(self._testMethodName+'/recovered-fetch',[jxz,'fetch'],result,0)
        self.assertTrue((self.cache/digest).is_dir());self.invoke('build',env={'JXZ_OFFLINE':'1'});self.execute(7)

    def test_lock_changed_during_download_is_preserved(self):
        self.package('common');self.project_manifest("common='1.0.0'");proc=self.slow_fetch()
        (self.project/'Jxz.lock').write_bytes(b'new owner data\n');self.release.set()
        out,err=proc.communicate(timeout=15)
        record(self._testMethodName+'/changed-lock',[jxz,'fetch'],subprocess.CompletedProcess([],proc.returncode,out,err),1)
        self.assertEqual(proc.returncode,1,out+err);self.assertIn('changed during resolution',err)
        self.assertEqual(self.lock(),b'new owner data\n')

if __name__=='__main__':
    suite=unittest.defaultTestLoader.loadTestsFromTestCase(RegistryTests)
    if rest:
        suite=unittest.defaultTestLoader.loadTestsFromNames(rest,module=__import__(__name__))
    result=unittest.TextTestRunner(verbosity=2).run(suite)
    meta['tests_run']=result.testsRun;meta['failures']=len(result.failures);meta['errors']=len(result.errors)
    (work/'results.json').write_text(json.dumps({**meta,'records':records},indent=2)+'\n')
    raise SystemExit(0 if result.wasSuccessful() else 1)
