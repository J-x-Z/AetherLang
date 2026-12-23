#!/usr/bin/env python3
"""Real JXZ command tests. All projects and artifacts stay under --work-dir."""
import argparse
import json
import os
import resource
import signal
import sys
import time
from pathlib import Path
import subprocess
import tempfile
import unittest

PARSER = argparse.ArgumentParser()
PARSER.add_argument('--jxz', required=True)
PARSER.add_argument('--aethc', required=True)
PARSER.add_argument('--work-dir', required=True)
PARSER.add_argument('--backend', choices=['llvm', 'c'])
ARGS, REST = PARSER.parse_known_args()
JXZ = str(Path(ARGS.jxz).resolve())
AETHC = str(Path(ARGS.aethc).resolve())
WORK = Path(ARGS.work_dir).resolve()
WORK.mkdir(parents=True, exist_ok=True)
ENV = {**os.environ, 'AETHC': AETHC, 'TMPDIR': str(WORK)}
if ARGS.backend:
    ENV['AETHER_BACKEND'] = ARGS.backend
TRANSACTION_INJECTION = None


def transaction_fault(name):
    global TRANSACTION_INJECTION
    if TRANSACTION_INJECTION is None:
        library = WORK / ('transaction_faults.dylib' if sys.platform == 'darwin' else 'transaction_faults.so')
        flags = ['-dynamiclib'] if sys.platform == 'darwin' else ['-shared', '-fPIC']
        command = [os.environ.get('CC', 'clang'), *flags, str(Path(__file__).with_name('transaction_faults.c')),
                   '-o', str(library), *([] if sys.platform == 'darwin' else ['-ldl'])]
        result = subprocess.run(command, capture_output=True, text=True, timeout=30, env=ENV)
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        TRANSACTION_INJECTION = str(library)
    key = 'DYLD_INSERT_LIBRARIES' if sys.platform == 'darwin' else 'LD_PRELOAD'
    return {key: TRANSACTION_INJECTION, 'AETHER_JXZ_FAULT': name}


class LocalCommands(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='jxz project ', dir=WORK)
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def run_jxz(self, *args, expected=0, env=None):
        result = subprocess.run([JXZ, *args], cwd=self.root,
                                env={**ENV, **(env or {})}, capture_output=True,
                                text=True, timeout=60)
        self.assertEqual(result.returncode, expected,
                         f'{args}:\n{result.stdout}\n{result.stderr}')
        return result

    def manifest(self, name='program', source=None, target='target', src='src'):
        # Literal TOML strings make the test's shell metacharacters literal.
        text = f"[package]\nname = '{name}'\nversion = '0.1.0'\n[build]\nsrc = '{src}'\ntarget = '{target}'\n"
        if source is not None:
            text += f"main = '{source}'\n"
        (self.root / 'Jxz.toml').write_text(text)

    def source(self, path='src/main.aeth', text='fn main() -> i32 { return 0; }'):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        return file

    def build_settings(self, text):
        with (self.root / 'Jxz.toml').open('a') as manifest:
            manifest.write(text + '\n')

    def capturing_compiler(self):
        compiler = self.root / 'compiler stub Ω ; touch INJECTED'
        compiler.write_text('''#!/usr/bin/env python3
import json, os, sys
with open(os.environ['JXZ_CAPTURE_ARGS'], 'w') as output:
    json.dump(sys.argv[1:], output)
sys.exit(23)
''')
        compiler.chmod(0o755)
        capture = self.root / 'compiler-argv.json'
        return capture, {'AETHC': str(compiler), 'JXZ_CAPTURE_ARGS': str(capture)}

    def assert_compiler_args(self, actual, source, output, module_paths, link_objects):
        self.assertEqual(actual[0], 'build')
        self.assertEqual(actual[-2:], ['--', source])
        options = actual[1:-2]
        self.assertEqual(len(options) % 2, 0, actual)
        pairs = list(zip(options[::2], options[1::2]))
        # Compare every argument, allowing unrelated option groups to move.
        # Each configured path must remain one argument, in its array's order.
        def normalized(path):
            return './' + path if path.startswith(('-', '@')) else path
        modules = [normalized(path) for path in module_paths]
        objects = [normalized(path) for path in link_objects]
        expected = [('-O', '0'), ('-o', output)]
        if ENV.get('AETHER_BACKEND'):
            expected.append(('--backend', ENV['AETHER_BACKEND']))
        expected += [('-I', path) for path in modules]
        expected += [('--link-object', path) for path in objects]
        self.assertCountEqual(pairs, expected)
        self.assertEqual([value for flag, value in pairs if flag == '-I'], modules)
        self.assertEqual([value for flag, value in pairs if flag == '--link-object'], objects)

    def test_target_validation_and_analysis_share_the_same_triple(self):
        self.manifest()
        self.source()
        target = 'x86_64-w64-windows-gnu'
        capture, env = self.capturing_compiler()
        for args in [('build', '--target'), ('build', '--target', '../unsafe'),
                     ('clean', '--target', '..'), ('build', '--release', '--release'),
                     ('check', '--target', 'native', '--target', target)]:
            self.run_jxz(*args, expected=2, env=env)
        self.assertFalse(capture.exists())
        for command, spelling in [('check', target), ('check', 'x86_64-windows-gnu'),
                                  ('symbols', 'x86_64-pc-windows-gnu')]:
            self.run_jxz(command, '--target', spelling, 'src/main.aeth', expected=23, env=env)
            argv = json.loads(capture.read_text())
            self.assertEqual(argv[0], command)
            self.assertEqual(argv[argv.index('--target') + 1], target)
            self.assertEqual(argv[-2:], ['--', 'src/main.aeth'])
        self.assertFalse((self.root / 'target').exists())

    def test_cross_build_rejects_host_objects_even_in_transitive_packages(self):
        target = 'x86_64-unknown-linux-gnu'
        capture, env = self.capturing_compiler()
        self.manifest()
        self.source()
        self.build_settings("link_objects=['missing-host.o']")
        self.assertIn('link_objects', self.run_jxz('build', '--target', target, expected=1, env=env).stderr)
        self.local_library('leaf', 'leaf', build="link_objects=['missing-host.a']")
        self.local_library('middle', 'middle', 'pub fn helper()->i32{1}', dependencies="leaf={path='../leaf'}")
        self.manifest()
        self.build_settings("[dependencies]\nmiddle={path='middle'}")
        rejected = self.run_jxz('build', '--target', target, expected=1, env=env)
        self.assertIn('link_objects', rejected.stderr)
        self.assertIn('leaf', rejected.stderr)
        self.assertFalse(capture.exists())
        self.assertFalse((self.root / 'target').exists())

    def test_target_directory_isolation_including_symbolic_links(self):
        self.manifest()
        self.source()
        self.run_jxz('build', '--target', 'native')
        output = self.root / 'target' / 'program'
        original = output.read_bytes()
        target = 'x86_64-w64-windows-gnu'
        link = output.parent / target
        link.symlink_to('.', target_is_directory=True)
        for command in ('clean', 'build'):
            self.assertIn('symbolic', self.run_jxz(command, '--target', target, expected=1).stderr)
            self.assertEqual(output.read_bytes(), original)
        link.unlink()
        self.run_jxz('clean', '--target', target)
        self.assertEqual(output.read_bytes(), original)

    def test_analysis_uses_configured_entry_and_modules_without_artifacts(self):
        self.manifest(source='nested/start.aeth')
        self.build_settings("module_paths=['module roots']\nlink_objects=['not-built.o']")
        self.source("module roots/math.aeth", "pub fn answer()->i32{7}")
        self.source("nested/start.aeth", "use math::answer; fn main()->i32{answer()}")
        self.source("-bad.aeth", "fn main()->i32{return true;}")
        before = set(self.root.rglob("*"))
        self.assertEqual(self.run_jxz("check").stdout, "")
        index = json.loads(self.run_jxz("symbols").stdout)
        symbol, = [s for s in index["symbols"] if s["name"] == "answer"]
        self.assertTrue(any(r["symbol"] == symbol["id"] for r in index["references"]))
        for action in ("check", "symbols"):
            diagnostic = self.run_jxz(action, "-bad.aeth", expected=1)
            self.assertEqual(diagnostic.stdout, "")
            self.assertEqual(Path(json.loads(diagnostic.stderr)["location"]["file"]).name, "-bad.aeth")
        self.assertEqual(set(self.root.rglob("*")), before)

    def test_lsp_project_graph_definitions_unsaved_edits_and_clean_shutdown(self):
        shared = self.local_library('deps/shared Ω', 'shared_math', 'pub fn base()->i32{7}')
        library = self.local_library('deps/library Ω', 'library', dependencies="shared_math={path='../shared Ω'}")
        (library/'library source').mkdir()
        (library/'support').mkdir()
        (library/'support/helper.aeth').write_text('pub fn extra()->i32{2}')
        library_text = 'use shared_math::base; use helper::extra;\npub fn answer()->i32{base()+extra()}\n'
        entry = library/'library source/lib.aeth'
        entry.write_text(library_text)
        (library/'Jxz.toml').write_text("[package]\nname='library'\n[build]\nsrc='library source'\nmodule_paths=['support']\nlink_objects=['native-not-built.o']\n[dependencies]\nshared_math={path='../shared Ω'}\n")
        self.manifest()
        self.build_settings("module_paths=['-modules α']\n[dependencies]\nlibrary={path='deps/library Ω'}")
        extra = self.source('-modules α/extra.aeth', 'pub fn offset()->i32{1}')
        text = 'use library::answer; use extra::offset;\nfn main()->i32{answer()+offset()}\n'
        main = self.source(text=text)
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        def notification(method, params):
            return dict(jsonrpc='2.0', method=method, params=params)
        def request(number, method, params):
            return {**notification(method, params), 'id': number}
        def opened(path, value):
            return notification('textDocument/didOpen', {'textDocument': {'uri':path.as_uri(), 'languageId':'aetherlang', 'version':1, 'text':value}})
        def definition(number, path, line, character):
            return request(number, 'textDocument/definition', {'textDocument':{'uri':path.as_uri()}, 'position':{'line':line, 'character':character}})
        main_line = text.splitlines()[1]
        messages = [
            request(1, 'initialize', {'rootUri':self.root.as_uri()}),
            notification('initialized', {}), opened(main, text),
            definition(2, main, 1, main_line.index('answer')),
            definition(3, main, 1, main_line.index('offset')),
            opened(entry, library_text),
            definition(4, entry, 1, library_text.splitlines()[1].index('base()')),
            notification('textDocument/didChange', {'textDocument':{'uri':entry.as_uri(), 'version':2},
                         'contentChanges':[{'text':'pub fn answer()->i32{true}\n'}]}),
            notification('textDocument/didChange', {'textDocument':{'uri':entry.as_uri(), 'version':3},
                         'contentChanges':[{'text':'\n\npub fn answer()->i32{99}\n'}]}),
            definition(5, main, 1, main_line.index('answer')),
            request(6, 'shutdown', None), notification('exit', None),
        ]
        wire = b''
        for message in messages:
            body = json.dumps(message, ensure_ascii=False).encode()
            wire += f'Content-Length: {len(body)}\r\n\r\n'.encode() + body
        result = subprocess.run([JXZ, 'lsp'], input=wire, cwd=self.root, env=ENV,
                                capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(result.stderr, b'')
        replies, data = [], result.stdout
        while data:
            header, separator, rest = data.partition(b'\r\n\r\n')
            self.assertTrue(separator, data)
            self.assertTrue(header.startswith(b'Content-Length: '), header)
            count = int(header.removeprefix(b'Content-Length: '))
            self.assertGreaterEqual(len(rest), count)
            replies.append(json.loads(rest[:count]))
            data = rest[count:]
        by_id = {reply['id']:reply for reply in replies if 'id' in reply}
        self.assertTrue(by_id[1]['result']['capabilities']['definitionProvider'])
        for number, path in [(2,entry), (3,extra), (4,shared/'src/lib.aeth'), (5,entry)]:
            self.assertEqual(by_id[number]['result']['uri'], path.as_uri())
        self.assertEqual(by_id[5]['result']['range']['start']['line'], 2)
        diagnostics = [reply['params']['diagnostics'] for reply in replies
                       if reply.get('method')=='textDocument/publishDiagnostics'
                       and reply['params']['uri']==entry.as_uri()]
        self.assertTrue(any(diagnostics))
        self.assertEqual(diagnostics[-1], [])
        self.assertIsNone(by_id[6]['result'])
        self.assertEqual(before, {p.relative_to(self.root):p.read_bytes() for p in self.root.rglob('*') if p.is_file()})
        self.assertFalse((self.root/'target').exists())
        self.assertFalse(list(self.root.rglob('.jxz-*')))
        # Analysis does not link: the same graph is valid for LSP before its
        # native object exists, while build must still diagnose the missing file.
        failed_build = self.run_jxz('build', expected=1)
        self.assertIn('native-not-built.o', failed_build.stderr)
        self.assertFalse((self.root/'target').exists())

    def test_lsp_arguments_exit_code_and_signal_inherit_without_child_wrapper(self):
        self.manifest()
        roots = ['-root α', '@root β', *[f'module {i} Ω' for i in range(21)]]
        self.build_settings('module_paths='+json.dumps(roots,ensure_ascii=False)+"\nlink_objects=['not-linked.o']")
        capture, environment = self.capturing_compiler()
        result = self.run_jxz('lsp', expected=23, env=environment)
        self.assertEqual(result.stdout, '')
        actual = json.loads(capture.read_text())
        self.assertEqual(actual, ['lsp', *[argument for path in roots for argument in ('-I', './'+path if path.startswith(('-', '@')) else path)]])
        self.assertFalse((self.root/'target').exists())
        stub = self.root/'server stub Ω'
        ready = self.root/'server-ready.json'
        stub.write_text('''#!/usr/bin/env python3
import json, os, signal
path=os.environ['JXZ_SERVER_READY']
with open(path+'.tmp','w') as f:
    json.dump({'pid':os.getpid()},f)
os.replace(path+'.tmp',path)
while True: signal.pause()
''')
        stub.chmod(0o755)
        child = subprocess.Popen([JXZ,'lsp'], cwd=self.root,
                                 env={**ENV,'AETHC':str(stub),'JXZ_SERVER_READY':str(ready)},
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic()+10
            while not ready.exists() and child.poll() is None and time.monotonic()<deadline:
                time.sleep(0.02)
            self.assertTrue(ready.exists(), 'LSP replacement did not start')
            self.assertEqual(json.loads(ready.read_text())['pid'], child.pid)
            child.send_signal(signal.SIGTERM)
            stdout, stderr = child.communicate(timeout=10)
            self.assertEqual(child.returncode, -signal.SIGTERM)
            self.assertEqual(stdout, b'')
            self.assertEqual(stderr, b'')
        finally:
            if child.poll() is None:
                child.kill(); child.communicate(timeout=10)

    def test_lsp_bad_configuration_and_exec_failures_never_write_stdout_or_target(self):
        capture, environment = self.capturing_compiler()
        library = self.local_library('deps/cycle', 'cycle', dependencies="program={path='../..'}")
        for manifest in [None, '[package]\nname=7',
                         "[package]\nname='program'\n[dependencies]\nmissing={path='absent'}",
                         "[package]\nname='program'\n[dependencies]\ncycle={path='deps/cycle'}",
                         "[package]\nname='program'\n[dependencies]\nonline='1.0'"]:
            with self.subTest(manifest=manifest):
                path = self.root/'Jxz.toml'
                if manifest is None: path.unlink(missing_ok=True)
                else: path.write_text(manifest)
                result = self.run_jxz('lsp', expected=1, env=environment)
                self.assertEqual(result.stdout, '')
                self.assertTrue(result.stderr)
                self.assertFalse(capture.exists())
                self.assertFalse((self.root/'target').exists())
                self.assertFalse(list(self.root.rglob('.jxz-*')))
        self.manifest()
        for command, expected in [('missing-compiler',127), ('not-executable',126)]:
            path = self.root/command
            if expected==126: path.write_text('not executable')
            for fault in (None,'perror-errno'):
                with self.subTest(command=command,fault=fault):
                    injection=transaction_fault(fault) if fault else {}
                    result = self.run_jxz('lsp',expected=expected,env={'AETHC':str(path),**injection})
                    self.assertEqual(result.stdout,'')
                    self.assertIn('cannot execute language server',result.stderr)
                    if fault:self.assertIn('injected diagnostic errno change',result.stderr)
                    self.assertFalse((self.root/'target').exists())
        result = self.run_jxz('lsp','unexpected',expected=2)
        self.assertEqual(result.stdout,'')
        self.assertIn('takes no arguments',result.stderr)

    def test_configured_modules_and_native_object_build_run_test(self):
        first = '-modules α ; touch INJECTED'
        second = 'modules β [$HOME]*'
        native = '@native 物件 $(touch INJECTED) [*].o'
        self.manifest()
        self.build_settings(
            f'module_paths = ["{first}", \'{second}\',] # independent roots\n'
            'link_objects = [\n'
            '  # A real object, resolved relative to this project.\n'
            f'  "{native}", # trailing comma and raw Unicode\n'
            ']')
        self.source(first + '/answer.aeth', '''use value::number;
pub fn answer() -> i32 { number() + 20 }
''')
        self.source(second + '/value.aeth', '''extern "C" { fn native_number() -> i32; }
pub fn number() -> i32 { native_number() }
''')
        c_source = self.source('native source.c', '#include <stdint.h>\nint32_t native_number(void) { return 22; }\n')
        native_build = subprocess.run([ENV.get('CC', 'cc'), '-c', str(c_source),
                                       '-o', str(self.root / native)],
                                      cwd=self.root, env=ENV, capture_output=True,
                                      text=True, timeout=30)
        self.assertEqual(native_build.returncode, 0, native_build.stderr)
        self.source(text='''use answer::answer;
extern "C" { fn printf(format: *u8, ...) -> i32; }
fn main() -> i32 {
    let value: i32 = answer();
    printf("configured=%d\\n\\0" as *u8, value);
    if value == 42 { 0 } else { 9 }
}''')
        self.source('tests/test_配置 空格.aeth', '''use answer::answer;
fn main() -> i32 { if answer() == 42 { 0 } else { 9 } }
''')
        self.run_jxz('build')
        self.assertTrue((self.root / 'target/program').is_file())
        self.assertIn('configured=42\n', self.run_jxz('run').stdout)
        tested = self.run_jxz('test')
        self.assertIn('tests/test_配置 空格.aeth', tested.stdout)
        self.assertFalse((self.root / 'INJECTED').exists())

    def test_build_arrays_preserve_exact_argv_and_compiler_failure(self):
        self.source()
        test_source = 'tests/test_配置 空格.aeth'
        self.source(test_source)
        capture, env = self.capturing_compiler()
        modules = ['-root α', '~/$HOME/[a]* ; touch INJECTED', 'quoted "root"\\name']
        objects = ['-native Ω.o', '@response [*].o',
                   str(self.root / 'absolute object ; $(touch INJECTED).o')]
        cases = [
            ('empty', [], [], 'module_paths = []\nlink_objects = [ # empty\n]\n'),
            ('inline', modules, objects,
             'module_paths = ' + json.dumps(modules, ensure_ascii=False) + '\n'
             'link_objects = ' + json.dumps(objects, ensure_ascii=False) + '\n'),
            ('multiline', modules, objects,
             'module_paths = [ # roots\n'
             + ''.join('  ' + json.dumps(path, ensure_ascii=False) + ', # root\n' for path in modules)
             + ']\nlink_objects = [\n'
             + ''.join("  '" + path + "', # literal object\n" for path in objects)
             + '] # final trailing comma accepted\n'),
        ]
        # Cross several parser reallocations and the former fixed argv capacity.
        many_roots = [f'module {i} Ω' for i in range(21)]
        many_objects = [f'object {i} Ω.o' for i in range(17)]
        cases.append(('growth', many_roots, many_objects,
                      'module_paths = ' + json.dumps(many_roots, ensure_ascii=False) + '\n'
                      'link_objects = ' + json.dumps(many_objects, ensure_ascii=False) + '\n'))
        for name, roots, native_objects, settings in cases:
            with self.subTest(syntax=name):
                self.manifest()
                self.build_settings(settings)
                for command in ('build', 'run', 'test'):
                    with self.subTest(command=command):
                        capture.unlink(missing_ok=True)
                        # test aggregates failed tests as 1; build/run preserve
                        # the compiler's precise nonzero exit status.
                        self.run_jxz(command, expected=1 if command == 'test' else 23, env=env)
                        self.assertTrue(capture.is_file(), 'compiler was not invoked')
                        self.assert_compiler_args(
                            json.loads(capture.read_text()),
                            test_source if command == 'test' else 'src/main.aeth',
                            './target/.jxz-test' if command == 'test' else 'target/.jxz-build/program',
                            roots, native_objects)
                        self.assertFalse((self.root / 'INJECTED').exists())

    def test_invalid_build_arrays_rejected_before_compiler(self):
        self.source()
        capture, env = self.capturing_compiler()
        invalid = {
            'scalar': '"single path"',
            'number': '[1]',
            'valid-then-number': '["allocated first", 1]',
            'boolean': '[true]',
            'nested-array': '[["first"]]',
            'empty-basic-path': '[""]',
            'empty-literal-path': "['']",
            'escaped-newline': '["line\\nbreak"]',
            'escaped-tab': '["tab\\tpath"]',
            'escaped-carriage-return': '["carriage\\rreturn"]',
            'raw-del': '["bad\x7fpath"]',
            'missing-comma': '["first" "second"]',
            'unclosed-array': '["first",',
            'unclosed-string': '["first]',
            'extra-token': '["first"] garbage',
        }
        for key in ('module_paths', 'link_objects'):
            declarations = [(label, f'{key} = {value}') for label, value in invalid.items()]
            declarations.append(('duplicate-key', f'{key} = []\n{key} = [\n]'))
            for label, declaration in declarations:
                with self.subTest(key=key, syntax=label):
                    self.manifest()
                    other = 'link_objects' if key == 'module_paths' else 'module_paths'
                    self.build_settings(other + ' = ["already allocated"]')
                    self.build_settings(declaration)
                    self.run_jxz('build', expected=1, env=env)
                    self.assertFalse(capture.exists(), 'invalid config reached the compiler')
                    self.assertFalse((self.root / 'target').exists())

    def test_missing_and_corrupt_link_objects_fail_real_link(self):
        self.source()
        self.source('tests/test_link.aeth')
        for name in ('missing object Ω.o', 'corrupt object Ω.o'):
            with self.subTest(object=name):
                self.manifest()
                self.build_settings('module_paths = []\nlink_objects = ["' + name + '"]')
                if name.startswith('corrupt'):
                    (self.root / name).write_bytes(b'this is not a native object\n')
                for command in ('build', 'test'):
                    with self.subTest(command=command):
                        result = self.run_jxz(command, expected=1)
                        self.assertIn(name, result.stdout + result.stderr)
                        self.assertFalse((self.root / 'target/program').exists())
                        self.assertFalse((self.root / 'target/.jxz-test').exists())

    def test_init_build_run_clean_preserve_source(self):
        (self.root / '.gitignore').write_text('keep-me\n')
        self.run_jxz('init', 'sample')
        self.run_jxz('build', '--release')
        result = self.run_jxz('run')
        self.assertIn('Hello, AetherLang!', result.stdout)
        self.assertTrue((self.root / 'target/sample').is_file())
        self.source('src/native.c', '/* user source */')
        (self.root / 'target/keep-me').write_text('owned by user')
        self.run_jxz('clean')
        self.assertFalse((self.root / 'target/sample').exists())
        self.assertEqual((self.root / 'src/native.c').read_text(), '/* user source */')
        self.assertTrue((self.root / 'target/keep-me').exists())
        self.assertEqual((self.root / '.gitignore').read_text(), 'keep-me\n')
        self.run_jxz('init', expected=1)

    def test_custom_entry_and_long_literal_paths(self):
        directory = '/'.join(['source ' + ('a' * 90)] * 6)
        source = directory + '/entry ; touch INJECTED.aeth'
        target = 'output ; touch INJECTED/nested dir'
        self.manifest(name='an app', source=source, target=target)
        self.source(source, 'fn main() -> i32 { return 7; }')
        self.run_jxz('build')
        self.assertTrue((self.root / target / 'an app').exists())
        self.run_jxz('run', expected=7)
        self.assertFalse((self.root / 'INJECTED').exists())
        self.run_jxz('clean')
        self.assertFalse((self.root / target / 'an app').exists())

    @unittest.skipUnless(sys.platform in ('darwin','linux'), 'hosted Mach-O/ELF symbol policy')
    def test_strip_keeps_external_abi_and_rejects_partial_outputs(self):
        self.manifest()
        self.build_settings("link_objects=['client.o']")
        client = self.root/'client.c'
        client.write_text('''extern int studio_callback(int);
#ifdef __APPLE__
#include <dlfcn.h>
#endif
static __attribute__((noinline)) int local_mixer_probe(int x){ return x+2; }
int host_call(int x){
#ifdef __APPLE__
  int (*callback)(int)=(int(*)(int))dlsym(RTLD_DEFAULT,"studio_callback");
  if (!callback || callback(x)!=studio_callback(x)) return -1;
#endif
  return local_mixer_probe(studio_callback(x));
}
''')
        subprocess.run([ENV.get('CC','clang'),'-O0','-g','-c',client,'-o',self.root/'client.o'],
                       env=ENV,timeout=30,check=True)
        src=self.source(text='''extern "C"{fn host_call(x:i32)->i32;}
#[no_mangle] fn studio_callback(x:i32)->i32{x*4}
fn main()->i32{host_call(10)-42}
''')
        exe=self.root/'target/program'
        def run_and_inspect():
            subprocess.run([exe],env=ENV,timeout=10,check=True)
            return subprocess.check_output(['nm',exe],env=ENV,text=True)
        self.run_jxz('build','--release')
        self.assertIn('local_mixer_probe',run_and_inspect())
        self.run_jxz('build','--release','--strip')
        symbols=run_and_inspect()
        self.assertIn('studio_callback',symbols)
        self.assertNotIn('local_mixer_probe',symbols)
        self.assertNotIn(os.fsencode(self.root),exe.read_bytes())
        if sys.platform=='darwin':
            subprocess.run(['codesign','--verify','--strict',exe],check=True,env=ENV)
        saved=exe.read_bytes()
        for args in (['check',src],['build',src,'--emit-c','-o',exe],['build',src,'--emit-obj','-o',exe]):
            p=subprocess.run([AETHC,*args,'--strip'],env=ENV,cwd=self.root,capture_output=True,timeout=30)
            self.assertNotEqual(p.returncode,0,args)
            self.assertEqual(saved,exe.read_bytes())

    def test_run_preserves_argument_boundaries_and_exit_status(self):
        self.manifest()
        self.source(text='''extern "C" { fn strcmp(a: *u8, b: *u8) -> i32; }
fn main(argc: i32, argv: **u8) -> i32 {
    if argc != 3 { return 20; }
    if strcmp(argv[1], "hello world\\0" as *u8) != 0 { return 21; }
    if strcmp(argv[2], "; touch INJECTED\\0" as *u8) != 0 { return 22; }
    return 37;
}''')
        self.run_jxz('run', '--', 'hello world', '; touch INJECTED', expected=37)
        self.assertFalse((self.root / 'INJECTED').exists())

    def test_signal_status(self):
        self.manifest()
        self.source(text='extern "C" { fn raise(sig: i32) -> i32; } fn main() -> i32 { raise(15); return 0; }')
        self.run_jxz('run', expected=143)

    def test_src_setting_and_absolute_output(self):
        target = str(self.root / 'absolute output')
        self.manifest(src='custom sources', target=target)
        self.source('custom sources/main.aeth')
        self.run_jxz('run')
        self.assertTrue((Path(target) / 'program').exists())

    def test_compiler_errors_are_not_reported_as_success(self):
        self.manifest()
        self.source()
        self.run_jxz('build', env={'AETHC': '/no/such/aethc'}, expected=127)
        self.run_jxz('build', env={'CC': '/no/such/cc'}, expected=1)
        self.source(text='fn main() -> i32 { return true; }')
        self.run_jxz('run', expected=1)

    def test_bad_manifest_rejected_without_side_effects(self):
        self.source()
        variants = [
            '[package-extra]\nname = "wrong"\n',
            '[package]\nname = "first"\nname = "second"\n',
            '[package]\nname = "unterminated\n',
            '[package]\nname = "bad" garbage\n',
            '[package]\nname = "../bad"\n',
            '[package]\nname = "ok"\n[build]\ntarget = ""\n',
            '[package]\nname = "ok"\x00\n',
            '[package]\nname = "ok"\n[dependencies]\nfoo = "1.0"\n',
        ]
        for text in variants:
            with self.subTest(text=text):
                (self.root / 'Jxz.toml').write_text(text)
                self.run_jxz('build', expected=1)
                self.assertFalse((self.root / 'target').exists())

    def test_test_failure_and_stale_outputs(self):
        self.manifest(target='test output')
        self.source('tests/test_pass with space.aeth')
        self.source('tests/nested/test_line\nbreak.aeth')
        self.run_jxz('test')
        self.source('tests/test_exit.aeth', 'fn main() -> i32 { return 9; }')
        self.run_jxz('test', expected=1)
        (self.root / 'tests/test_exit.aeth').unlink()
        self.source('tests/test_bad.aeth', 'fn main() -> i32 { return false; }')
        stale = self.root / 'test output/.jxz-test'
        stale.write_text('#!/bin/sh\ntouch STALE_RAN\n')
        stale.chmod(0o755)
        self.run_jxz('test', expected=1)
        self.assertFalse((self.root / 'STALE_RAN').exists())
        self.assertFalse(stale.exists())

    def test_test_discovery_rejects_a_non_directory(self):
        self.manifest()
        (self.root / 'tests').write_text('user data')
        result = self.run_jxz('test', expected=1)
        self.assertIn('cannot open tests directory', result.stderr)
        self.assertEqual((self.root / 'tests').read_text(), 'user data')
        self.assertFalse((self.root / 'target').exists())

    @unittest.skipUnless(os.name == 'posix' and os.geteuid() != 0, 'requires ordinary POSIX user permissions')
    def test_test_discovery_reports_permission_denial(self):
        self.manifest()
        self.source('tests/test_failure.aeth', 'fn main() -> i32 { return 9; }')
        self.run_jxz('test', expected=1)
        directory = self.root / 'tests'
        directory.chmod(0)
        try:
            with self.assertRaises(PermissionError):
                list(directory.iterdir())
            result = self.run_jxz('test', expected=1)
            self.assertIn('cannot open tests directory', result.stderr)
            self.assertNotIn('no tests directory', result.stdout)
        finally:
            directory.chmod(0o755)

    @unittest.skipUnless(os.name == 'posix' and os.geteuid() != 0, 'requires ordinary POSIX user permissions')
    def test_test_discovery_error_does_not_run_a_partial_list(self):
        self.manifest()
        self.source('tests/test_visible.aeth')
        self.source('tests/hidden/test_unreadable.aeth')
        capture, environment = self.capturing_compiler()
        hidden = self.root / 'tests/hidden'
        hidden.chmod(0)
        try:
            with self.assertRaises(PermissionError):
                list(hidden.iterdir())
            result = self.run_jxz('test', expected=1, env=environment)
            self.assertIn('test discovery failed', result.stdout)
            self.assertFalse(capture.exists())
        finally:
            hidden.chmod(0o755)

    def local_library(self, directory, name, body='pub fn value()->i32{3}', dependencies='', build=''):
        directory = self.root / directory
        (directory / 'src').mkdir(parents=True, exist_ok=True)
        (directory / 'src/lib.aeth').write_text(body)
        (directory / 'Jxz.toml').write_text(f"[package]\nname='{name}'\nversion='0.1.0'\n[build]\nsrc='src'\n{build}\n[dependencies]\n{dependencies}\n")
        return directory

    def test_local_path_dependencies_diamond_rebuild_and_clean(self):
        common = self.local_library('deps/common Ω', 'common', 'mod part;pub fn value()->i32{part::number()}')
        (common / 'src/part.aeth').write_text('pub fn number()->i32{3}')
        (self.root / 'deps/common-alias').symlink_to('common Ω')
        self.local_library('deps/left', 'left', 'use common::value;pub fn number()->i32{value()+10}', "common={path='../common Ω'}")
        self.local_library('deps/right', 'right', 'use common::value;pub fn number()->i32{value()+20}', "common={path='../common-alias'}")
        self.manifest()
        self.build_settings("[dependencies]\nright = { path = 'deps/right' }\nleft = { path = 'deps/left', }")
        self.source(text='use left::number;use right;fn main()->i32{number()+right::number()}')
        self.source('tests/test_dependencies.aeth', 'use left;use right;fn main()->i32{if left::number()+right::number()==36{0}else{1}}')
        self.run_jxz('run', expected=36)
        record = self.root / 'target/.jxz-dependencies'
        before = record.read_bytes()
        rows = before.decode().splitlines()
        self.assertEqual(rows[0], 'JXZ-PATH-DEPS-1')
        self.assertEqual([line.split('\t')[0] for line in rows[1:]], ['common', 'left', 'right'])
        self.assertIn(str((common/'src/lib.aeth').resolve()), rows[1])
        self.assertNotIn('common-alias', before.decode())
        self.run_jxz('test')
        self.manifest()
        self.build_settings("[dependencies]\nleft={path='./deps/left'}\nright={path='deps/right'}")
        self.run_jxz('build')
        self.assertEqual(record.read_bytes(), before)
        # Only dependency source changes: the application's source is identical.
        (common / 'src/part.aeth').write_text('pub fn number()->i32{4}')
        self.run_jxz('run', expected=38)
        self.assertEqual(record.read_bytes(), before)
        # Cleaning must not need to resolve a dependency or delete its sources.
        moved = common.with_name('common moved')
        common.rename(moved)
        self.run_jxz('clean')
        self.assertFalse((self.root / 'target/program').exists())
        self.assertFalse(record.exists())
        self.assertEqual((moved/'src/part.aeth').read_text(), 'pub fn number()->i32{4}')
        self.assertTrue((self.root/'deps/left/Jxz.toml').is_file())

    def test_local_path_dependencies_custom_src_and_native_objects(self):
        library = self.local_library('local lib Ω', 'native_lib')
        (library/'library source').mkdir()
        (library/'helpers').mkdir()
        (library/'native objects').mkdir()
        (library/'helpers/helper.aeth').write_text('pub fn extra()->i32{7}')
        (library/'library source/lib.aeth').write_text('use helper::extra;extern "C"{fn native_number()->i32;}pub fn value()->i32{native_number()+extra()}')
        (library/'Jxz.toml').write_text("[package]\nname='native_lib'\n[build]\nsrc='library source'\nmodule_paths=['helpers']\nlink_objects=['native objects/number.o']\n")
        c = library/'native objects/number.c'
        c.write_text('int native_number(void){return 42;}')
        obj = c.with_suffix('.o')
        result = subprocess.run([os.environ.get('CC','clang'),'-c',c,'-o',obj],capture_output=True,text=True,timeout=30,env=ENV)
        self.assertEqual(result.returncode,0,result.stderr)
        self.manifest()
        # The same canonical native object is present at root and dependency.
        self.build_settings("link_objects=['local lib Ω/native objects/number.o']\n[dependencies]\nnative_lib={path='local lib Ω'}")
        self.source(text='use native_lib::value;fn main()->i32{value()-49}')
        self.run_jxz('run')
        self.run_jxz('clean')
        self.assertTrue(obj.is_file())
        self.assertTrue((library/'Jxz.toml').is_file())

    def test_local_path_dependencies_grow_and_sort_owned_graph(self):
        for index in range(12):
            name = f'node_{index}'
            dependency = '' if index==11 else f"node_{index+1}={{path='../node_{index+1}'}}"
            # Each package exports the same name without recursive name capture.
            body = 'pub fn value()->i32{1}' if index==11 else f'use node_{index+1};pub fn value()->i32{{node_{index+1}::value()+1}}'
            self.local_library('deps/'+name,name,body,dependency)
        self.manifest()
        self.build_settings("[dependencies]\nnode_0={path='deps/node_0'}")
        self.source(text='use node_0::value;fn main()->i32{value()-12}')
        self.run_jxz('run')
        names = [line.split('\t')[0] for line in (self.root/'target/.jxz-dependencies').read_text().splitlines()[1:]]
        self.assertEqual(names,sorted(f'node_{i}' for i in range(12)))
        self.run_jxz('clean')
        self.assertTrue((self.root/'deps/node_11/src/lib.aeth').exists())

    def test_local_path_dependencies_reject_invalid_graphs_before_compiler(self):
        self.source()
        a = self.local_library('deps/a', 'a')
        b = self.local_library('deps/b', 'b')
        common1 = self.local_library('deps/common1', 'common')
        common2 = self.local_library('deps/common2', 'common')
        no_entry = self.local_library('deps/no_entry', 'no_entry')
        (no_entry/'src/lib.aeth').unlink()
        (self.root/'deps/no_manifest').mkdir()
        cases = [
            ("missing={path='absent'}", 'cannot resolve dependency'),
            ("alias={path='deps/a'}", 'must equal'),
            ("a={path='deps/a'}\na={path='deps/a'}", 'duplicate dependency'),
            ("bad-name={path='deps/a'}", 'identifier'),
            ("a={path='deps/a',version='1'}", 'dependencies require'),
            ("a='1.0'", 'exact x.y.z'),
            ("a={git='https://example.invalid/repo'}", 'dependencies require'),
            ("a={path='deps/a'}", 'dependency cycle'),
            ("a={path='deps/a'}\nb={path='deps/b'}", 'different packages'),
            ("a={path='deps/a'}", 'dependency cycle'),
            ("no_entry={path='deps/no_entry'}", 'needs build.src/lib.aeth'),
            ("no_manifest={path='deps/no_manifest'}", 'cannot read Jxz.toml'),
        ]
        capture, environment = self.capturing_compiler()
        for index, (declaration, diagnostic) in enumerate(cases):
            with self.subTest(declaration=declaration,index=index):
                (a/'Jxz.toml').write_text("[package]\nname='a'\n[dependencies]\n" + ("program={path='../..'}" if index==7 else "common={path='../common1'}" if index==8 else "b={path='../b'}" if index==9 else ''))
                (b/'Jxz.toml').write_text("[package]\nname='b'\n[dependencies]\n" + ("common={path='../common2'}" if index==8 else "a={path='../a'}" if index==9 else ''))
                self.manifest()
                self.build_settings('[dependencies]\n'+declaration)
                result = self.run_jxz('build', expected=1, env=environment)
                self.assertIn(diagnostic,result.stdout+result.stderr)
                self.assertFalse(capture.exists())
                self.assertFalse((self.root/'target').exists())

    def test_local_path_dependency_record_recovers_kill_and_preserves_unknown_paths(self):
        library = self.local_library('lib','dependency')
        self.manifest()
        self.build_settings("[dependencies]\ndependency={path='lib'}")
        self.source(text='use dependency::value;fn main()->i32{value()}')
        self.run_jxz('build')
        output = self.root/'target/program'
        before = output.read_bytes()
        (library/'src/lib.aeth').write_text('pub fn value()->i32{4}')
        self.run_jxz('build',expected=-signal.SIGKILL,env=transaction_fault('kill-before-dependency-record'))
        stage = self.root/'target/.jxz-dependencies.tmp'
        self.assertTrue((stage/'owner').is_symlink())
        self.assertTrue((stage/'record').is_file())
        self.assertEqual(output.read_bytes(),before)
        self.run_jxz('run',expected=4)
        self.assertFalse(stage.exists())
        unrelated = self.root/'unrelated'
        unrelated.mkdir()
        (unrelated/'keep').write_text('USER DATA')
        stage.symlink_to(unrelated,target_is_directory=True)
        for command in ('build','clean'):
            self.run_jxz(command,expected=1)
            self.assertTrue(stage.is_symlink())
            self.assertEqual((unrelated/'keep').read_text(),'USER DATA')
        stage.unlink()
        # The former unowned file layout is not mistaken for a recoverable stage.
        stage.write_text('USER FILE')
        self.run_jxz('build',expected=1)
        self.run_jxz('clean',expected=1)
        self.assertEqual(stage.read_text(),'USER FILE')
        stage.unlink()
        stage.mkdir()
        (stage/'keep').write_text('USER CONTENTS')
        self.run_jxz('build',expected=1)
        self.assertEqual((stage/'keep').read_text(),'USER CONTENTS')
        (stage/'keep').unlink()
        # An empty pre-marker directory is safely recoverable.
        self.run_jxz('build')
        self.assertFalse(stage.exists())
        self.run_jxz('build',expected=-signal.SIGKILL,env=transaction_fault('kill-before-dependency-record'))
        self.run_jxz('clean')
        self.assertFalse(stage.exists())
        self.assertFalse(output.exists())
        self.assertTrue((library/'src/lib.aeth').is_file())

    def test_dependency_final_record_ownership_protects_all_three_entrypoints(self):
        self.local_library('lib','dependency')
        self.source()
        target = self.root/'target'
        target.mkdir()
        record = target/'.jxz-dependencies'
        owner = target/'.jxz-dependencies-owner'
        user = self.root/'user-data'
        user.write_text('KEEP USER DATA')
        for kind in ('file','empty-directory','directory','link','dangling-link','owner-file','owner-directory','owner-link','owned-directory','owned-link'):
            with self.subTest(kind=kind):
                if kind=='file': record.write_text('KEEP RECORD FILE')
                if kind in ('empty-directory','directory','owned-directory'):
                    record.mkdir()
                    if kind=='directory': (record/'keep').write_text('KEEP CONTENTS')
                if kind in ('link','owned-link'): record.symlink_to(user)
                if kind=='dangling-link': record.symlink_to('missing-user-target')
                if kind=='owner-file': owner.write_text('KEEP OWNER FILE')
                if kind=='owner-directory': owner.mkdir()
                if kind=='owner-link': owner.symlink_to('UNKNOWN-OWNER')
                if kind.startswith('owned-'): owner.symlink_to('JXZ-PATH-DEPS-RECORD-1')
                for mode in ('without-dependencies','with-dependencies','clean'):
                    self.manifest()
                    if mode=='with-dependencies': self.build_settings("[dependencies]\ndependency={path='lib'}")
                    self.run_jxz('clean' if mode=='clean' else 'build',expected=1)
                    self.assertEqual(user.read_text(),'KEEP USER DATA')
                    if kind=='file': self.assertEqual(record.read_text(),'KEEP RECORD FILE')
                    if kind in ('empty-directory','directory','owned-directory'): self.assertTrue(record.is_dir())
                    if kind=='directory': self.assertEqual((record/'keep').read_text(),'KEEP CONTENTS')
                    if kind in ('link','dangling-link','owned-link'): self.assertTrue(record.is_symlink())
                    if kind=='owner-file': self.assertEqual(owner.read_text(),'KEEP OWNER FILE')
                    if kind=='owner-directory': self.assertTrue(owner.is_dir())
                    if kind in ('owner-link','owned-directory','owned-link'): self.assertTrue(owner.is_symlink())
                if record.is_symlink() or record.is_file(): record.unlink()
                elif record.exists():
                    if (record/'keep').exists(): (record/'keep').unlink()
                    record.rmdir()
                if owner.is_symlink() or owner.is_file(): owner.unlink()
                elif owner.exists(): owner.rmdir()
        # Registration is atomic even if killed before the first record exists.
        self.manifest()
        self.build_settings("[dependencies]\ndependency={path='lib'}")
        self.run_jxz('build',expected=-signal.SIGKILL,env=transaction_fault('kill-after-dependency-owner'))
        self.assertTrue(owner.is_symlink())
        self.assertFalse(record.exists())
        self.run_jxz('build')
        self.assertTrue(record.is_file())
        self.run_jxz('clean')
        self.assertFalse(owner.is_symlink())
        self.assertFalse(record.exists())
        # A normal dependency-free build removes only its previously owned record.
        self.run_jxz('build')
        self.assertTrue(owner.is_symlink())
        self.manifest()
        self.run_jxz('build')
        self.assertFalse(record.exists())
        self.assertFalse(owner.is_symlink())
        self.run_jxz('clean')

    def test_local_path_dependencies_reject_module_collisions(self):
        self.local_library('lib', 'dependency')
        self.manifest()
        self.build_settings("[dependencies]\ndependency={path='lib'}")
        self.source(text='use dependency::value;fn main()->i32{value()}')
        self.source('src/dependency.aeth','pub fn value()->i32{19}')
        self.run_jxz('build',expected=1)
        self.assertFalse((self.root/'target/program').exists())
        (self.root/'src/dependency.aeth').unlink()
        self.source(text='mod dependency {pub fn value()->i32{19}}fn main()->i32{dependency::value()}')
        self.run_jxz('build',expected=1)
        self.assertFalse((self.root/'target/program').exists())

    def test_all_dependency_manifest_forms_are_rejected(self):
        self.source()
        declarations = [
            '[dependencies]\nmissing = "1.0"\n',
            '[dependencies.missing]\npath = "/does/not/exist"\n',
            '["dependencies".missing]\npath = "/does/not/exist"\n',
            "['dependencies'.missing]\npath = '/does/not/exist'\n",
            '[target.unix.dependencies]\nmissing = "1.0"\n',
            '[[dependencies]]\nname = "missing"\n',
        ]
        for declaration in declarations:
            with self.subTest(declaration=declaration):
                (self.root / 'Jxz.toml').write_text('[package]\nname = "sample"\n' + declaration)
                self.run_jxz('build', expected=1)
        for declaration in ('dependencies = { missing = "1.0" }', 'dependencies.missing = "1.0"'):
            (self.root / 'Jxz.toml').write_text(declaration + '\n[package]\nname = "sample"\n')
            self.run_jxz('build', expected=1)
        self.assertFalse((self.root / 'target').exists())

    def test_clean_tracks_every_successful_output_and_legacy_records(self):
        self.source()
        for name in ('first', 'second', 'second'):
            self.manifest(name=name)
            self.run_jxz('build')
        (self.root / 'target/keep-me').write_text('user data')
        (self.root / 'target/legacy-program').write_text('old JXZ output')
        (self.root / 'target/.jxz-output-name').write_text('legacy-program')
        self.assertEqual((self.root / 'target/.jxz-outputs').read_text(), 'first\nsecond\n')
        self.run_jxz('clean')
        self.assertEqual({p.name for p in (self.root / 'target').iterdir()}, {'keep-me'})
        self.run_jxz('clean')

    def test_output_record_write_failure_preserves_previous_collection(self):
        self.source()
        self.manifest(name='first')
        self.run_jxz('build')
        record = self.root / 'target/.jxz-outputs'
        before = record.read_bytes()
        self.manifest(name='second')
        # Stub only the compiler subprocess so the file limit targets the
        # ownership transaction, not the already-covered native compiler.
        compiler = self.root / 'compiler-success'
        compiler.write_text('#!/bin/sh\nexit 0\n')
        compiler.chmod(0o755)
        def fail_writes():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (1, 1))
        result = subprocess.run([JXZ, 'build'], cwd=self.root, capture_output=True,
                                text=True, timeout=20, preexec_fn=fail_writes,
                                env={**ENV, 'AETHC': str(compiler)})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(record.read_bytes(), before)
        self.assertFalse((self.root / 'target/.jxz-outputs.tmp').exists())
        self.run_jxz('clean')
        self.assertFalse((self.root / 'target/first').exists())

    def test_publication_failures_restore_artifact_and_records(self):
        self.manifest(name='first')
        self.source(text='fn main() -> i32 { return 7; }')
        faults = ('record-open', 'record-write', 'record-close', 'binary-rename', 'record-rename')
        for fault in faults:
            with self.subTest(output='initial', fault=fault):
                self.run_jxz('build', expected=1, env=transaction_fault(fault))
                self.assertFalse((self.root / 'target/first').exists())
                self.assertFalse((self.root / 'target/.jxz-outputs').exists())
                self.assertFalse((self.root / 'target/.jxz-build').exists())
        self.run_jxz('build')
        output = self.root / 'target/first'
        record = self.root / 'target/.jxz-outputs'
        before, records_before = output.read_bytes(), record.read_bytes()
        self.source(text='fn main() -> i32 { return 8; }')
        legacy_temporary = self.root / 'target/.jxz-outputs.tmp'
        legacy_temporary.write_bytes(b'INCOMPLETE PREVIOUS RECORD')
        self.manifest(name='second')
        self.run_jxz('build', expected=1)
        self.assertEqual(output.read_bytes(), before)
        self.assertEqual(record.read_bytes(), records_before)
        self.assertFalse((self.root / 'target/second').exists())
        self.assertEqual(legacy_temporary.read_bytes(), b'INCOMPLETE PREVIOUS RECORD')
        legacy_temporary.unlink()
        for name in ('first', 'second'):
            self.manifest(name=name)
            for fault in faults:
                with self.subTest(output=name, fault=fault):
                    self.run_jxz('build', expected=1, env=transaction_fault(fault))
                    self.assertEqual(output.read_bytes(), before)
                    self.assertEqual(record.read_bytes(), records_before)
                    self.assertFalse((self.root / 'target/second').exists())
                    self.assertFalse((self.root / 'target/.jxz-build').exists())
        self.run_jxz('build')
        self.assertEqual(record.read_text(), 'first\nsecond\n')
        self.run_jxz('clean')
        self.assertFalse(output.exists())
        self.assertFalse((self.root / 'target/second').exists())

    def test_interrupted_publication_and_failed_rollback_are_recoverable(self):
        self.manifest()
        self.source(text='fn main() -> i32 { return 7; }')
        for fault in ('kill-before-record', 'kill-before-settled'):
            self.run_jxz('build', expected=-signal.SIGKILL, env=transaction_fault(fault))
            self.assertTrue((self.root / 'target/.jxz-build').is_dir())
            self.run_jxz('clean')
            self.assertFalse((self.root / 'target').exists())
        self.run_jxz('build')
        output = self.root / 'target/program'
        record = self.root / 'target/.jxz-outputs'
        before, records_before = output.read_bytes(), record.read_bytes()
        self.source(text='fn main() -> i32 { return 8; }')
        failures = [(name, -signal.SIGKILL) for name in ('kill-before-owner', 'kill-after-owner', 'kill-before-ready',
                                                      'kill-before-record', 'kill-before-settled')]
        failures.append(('rollback-failure', 1))
        for fault, expected in failures:
            with self.subTest(fault=fault):
                self.run_jxz('build', expected=expected, env=transaction_fault(fault))
                transaction = self.root / 'target/.jxz-build'
                self.assertTrue(transaction.is_dir())
                if (transaction / 'old-output').exists():
                    self.assertEqual((transaction / 'old-output').read_bytes(), before)
                else:
                    self.assertEqual(output.read_bytes(), before)
                # The next invocation restores the old pair before attempting
                # its deliberately unavailable compiler; no stale lock remains.
                self.run_jxz('build', expected=127, env={'AETHC': '/no/such/aethc'})
                self.assertEqual(output.read_bytes(), before)
                self.assertEqual(record.read_bytes(), records_before)
                self.assertFalse(transaction.exists())
        self.run_jxz('build')
        self.assertEqual(subprocess.run([output]).returncode, 8)
        self.run_jxz('clean')

    def test_build_lock_excludes_clean_and_other_builds(self):
        self.manifest()
        self.source(text='fn main() -> i32 { return 7; }')
        self.run_jxz('build')
        output = self.root / 'target/program'
        before = output.read_bytes()
        self.source(text='fn main() -> i32 { return 8; }')
        compiler = self.root / 'waiting compiler'
        compiler.write_text('#!' + sys.executable + '\nimport os,pathlib,sys,time\npathlib.Path("compiler-started").touch()\n'
                            'deadline=time.monotonic()+20\nwhile not pathlib.Path("compiler-release").exists():\n'
                            '    if time.monotonic()>deadline: sys.exit(88)\n    time.sleep(0.01)\n'
                            'os.execv(os.environ["REAL_AETHC"],[os.environ["REAL_AETHC"],*sys.argv[1:]])\n')
        compiler.chmod(0o755)
        process = subprocess.Popen([JXZ, 'build'], cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, env={**ENV, 'AETHC': str(compiler), 'REAL_AETHC': AETHC})
        try:
            deadline = time.monotonic() + 10
            while not (self.root / 'compiler-started').exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue((self.root / 'compiler-started').exists())
            for command in ('build', 'clean'):
                result = self.run_jxz(command, expected=1)
                self.assertIn('busy or cannot be locked', result.stderr)
                self.assertEqual(output.read_bytes(), before)
        finally:
            (self.root / 'compiler-release').touch()
            stdout, stderr = process.communicate(timeout=30)
        self.assertEqual(process.returncode, 0, stdout + stderr)
        self.assertEqual(subprocess.run([output]).returncode, 8)
        self.run_jxz('clean')

    def test_killed_build_waits_for_its_live_compiler_before_recovery(self):
        self.manifest()
        self.source(text='fn main() -> i32 { return 7; }')
        self.run_jxz('build')
        output = self.root / 'target/program'
        record = self.root / 'target/.jxz-outputs'
        before, records_before = output.read_bytes(), record.read_bytes()
        self.source(text='fn main() -> i32 { return 8; }')
        compiler = self.root / 'orphaned compiler'
        compiler.write_text('#!' + sys.executable + '\nimport os,pathlib,sys,time\npathlib.Path("compiler-started").touch()\n'
                            'deadline=time.monotonic()+20\nwhile not pathlib.Path("compiler-release").exists():\n'
                            '    if time.monotonic()>deadline: sys.exit(88)\n    time.sleep(0.01)\n'
                            'os.execv(os.environ["REAL_AETHC"],[os.environ["REAL_AETHC"],*sys.argv[1:]])\n')
        compiler.chmod(0o755)
        process = subprocess.Popen([JXZ, 'build'], cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, env={**ENV, 'AETHC': str(compiler), 'REAL_AETHC': AETHC})
        try:
            deadline = time.monotonic() + 10
            while not (self.root / 'compiler-started').exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue((self.root / 'compiler-started').exists())
            process.kill()
            self.assertEqual(process.wait(timeout=5), -signal.SIGKILL)
            for command in ('build', 'clean'):
                result = self.run_jxz(command, expected=1)
                self.assertIn('busy or cannot be locked', result.stderr)
                self.assertEqual(output.read_bytes(), before)
                self.assertEqual(record.read_bytes(), records_before)
        finally:
            (self.root / 'compiler-release').touch()
            # The compiler inherits these pipes as well as the lock: EOF proves
            # it has exited before the next invocation attempts recovery.
            process.communicate(timeout=30)
        self.run_jxz('build', expected=127, env={'AETHC': '/no/such/aethc'})
        self.assertEqual(output.read_bytes(), before)
        self.assertEqual(record.read_bytes(), records_before)
        self.assertFalse((self.root / 'target/.jxz-build').exists())
        self.run_jxz('build')
        self.assertEqual(subprocess.run([output]).returncode, 8)
        self.run_jxz('clean')

    def test_killed_test_waits_for_its_live_discovery_writer(self):
        self.manifest()
        self.source()
        self.source('tests/test_good.aeth')
        tools = self.root / 'tools'
        tools.mkdir()
        finder = tools / 'find'
        finder.write_text('#!' + sys.executable + '\nimport pathlib,sys,time\npathlib.Path("find-started").touch()\n'
                          'deadline=time.monotonic()+20\nwhile not pathlib.Path("find-release").exists():\n'
                          '    if time.monotonic()>deadline: sys.exit(88)\n    time.sleep(0.01)\n'
                          'sys.stdout.buffer.write(b"tests/test_good.aeth\\0")\n')
        finder.chmod(0o755)
        environment = {**ENV, 'PATH': str(tools) + os.pathsep + ENV['PATH']}
        process = subprocess.Popen([JXZ, 'test'], cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, env=environment)
        try:
            deadline = time.monotonic() + 10
            while not (self.root / 'find-started').exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue((self.root / 'find-started').exists())
            process.kill()
            self.assertEqual(process.wait(timeout=5), -signal.SIGKILL)
            for command in ('clean', 'build', 'test'):
                result = self.run_jxz(command, expected=1)
                self.assertIn('busy or cannot be locked', result.stderr)
                self.assertTrue((self.root / 'target/.jxz-test-list').is_file())
        finally:
            (self.root / 'find-release').touch()
            # EOF also waits for the orphaned find to finish its last write.
            process.communicate(timeout=30)
        self.run_jxz('test')
        self.run_jxz('clean')

    def test_build_preserves_unregistered_files_and_input_aliases(self):
        self.manifest()
        self.source()
        target = self.root / 'target'
        target.mkdir()
        output = target / 'program'
        output.write_text('USER FILE')
        result = self.run_jxz('build', expected=1)
        self.assertIn('unregistered existing output', result.stdout)
        self.assertEqual(output.read_text(), 'USER FILE')
        output.unlink()
        output.symlink_to('missing-user-target')
        self.run_jxz('build', expected=1)
        self.assertTrue(output.is_symlink())
        output.unlink()
        transaction = target / '.jxz-build'
        transaction.mkdir()
        (transaction / 'user-data').write_text('USER TRANSACTION FILE')
        self.run_jxz('build', expected=1)
        self.run_jxz('clean', expected=1)
        self.assertEqual((transaction / 'user-data').read_text(), 'USER TRANSACTION FILE')
        (transaction / 'user-data').unlink()
        transaction.rmdir()
        self.manifest(name='main.aeth', target='src')
        before = (self.root / 'src/main.aeth').read_bytes()
        result = self.run_jxz('build', expected=1)
        self.assertIn('must not replace the input source', result.stdout)
        self.assertEqual((self.root / 'src/main.aeth').read_bytes(), before)

    def test_background_test_process_does_not_inherit_output_lock(self):
        self.manifest()
        self.source(path='tests/test_background.aeth', text='''extern "C" {
    fn fork() -> i32; fn getpid() -> i32; fn close(fd: i32) -> i32;
    fn access(path: *u8, mode: i32) -> i32; fn usleep(delay: u32) -> i32;
    fn fopen(path: *u8, mode: *u8) -> *void; fn fclose(file: *void) -> i32;
    fn fprintf(file: *void, format: *u8, ...) -> i32; fn _exit(code: i32);
}
fn main() -> i32 {
    let pid: i32 = fork();
    if pid < 0 { return 1; }
    if pid == 0 {
        close(0); close(1); close(2);
        let file: *void = fopen("background-pid" as *u8, "wb" as *u8);
        if file == (0 as *void) { _exit(2); return 2; }
        fprintf(file, "%d" as *u8, getpid()); fclose(file);
        let mut count: i32 = 0;
        while access("background-release" as *u8, 0) != 0 && count < 2000 {
            usleep(10000); count = count + 1;
        }
        _exit(0);
    }
    return 0;
}''')
        try:
            self.run_jxz('test')
            pidfile = self.root / 'background-pid'
            deadline = time.monotonic() + 5
            while not pidfile.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(pidfile.exists())
            os.kill(int(pidfile.read_text()), 0)
            self.run_jxz('clean')
        finally:
            (self.root / 'background-release').touch()

    def test_legacy_owned_output_can_be_upgraded(self):
        self.manifest()
        self.source()
        target = self.root / 'target'
        target.mkdir()
        (target / 'program').write_bytes(b'PREVIOUS OWNED OUTPUT')
        (target / '.jxz-output-name').write_text('program')
        self.run_jxz('build')
        self.assertEqual((target / '.jxz-outputs').read_text(), 'program\n')
        self.assertEqual(subprocess.run([target / 'program']).returncode, 0)
        self.run_jxz('clean')

    def test_clean_rejects_incomplete_or_corrupt_ownership_records(self):
        self.manifest()
        (self.root / 'target').mkdir()
        keep = self.root / 'target/keep-me'
        keep.write_text('user data')
        for marker, content in [('.jxz-outputs', b'keep-me'), ('.jxz-output-name', b'keep-me\x00junk')]:
            with self.subTest(marker=marker):
                record = self.root / 'target' / marker
                record.write_bytes(content)
                self.run_jxz('clean', expected=1)
                self.assertEqual(keep.read_text(), 'user data')
                record.unlink()

    def test_clean_does_not_delete_unowned_output(self):
        self.manifest(name='main.aeth', target='src')
        self.source()
        self.run_jxz('clean')
        self.assertTrue((self.root / 'src/main.aeth').is_file())

    def test_init_refuses_to_overwrite_source(self):
        self.source(text='// keep existing source')
        self.run_jxz('init', expected=1)
        self.assertEqual((self.root / 'src/main.aeth').read_text(), '// keep existing source')
        self.assertFalse((self.root / 'Jxz.toml').exists())

    def test_unimplemented_dependency_commands_fail(self):
        for command in ('add', 'remove', 'install'):
            self.run_jxz(command, 'anything', expected=2)
        self.assertEqual(list(self.root.iterdir()), [])


if __name__ == '__main__':
    unittest.main(argv=['integration.py', *REST])
