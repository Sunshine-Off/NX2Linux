"""nx2linux build on a synthetic package (engine/dm/tools/tests/nsp_fixture.py: random bytes, fake keys, made in a temporary folder). No game file or real key is read.
The full chain runs for real up to the build manifest (nx_extract, then one ELF module per NSO). The recompilation needs Remill: its command line is checked with the process stubbed."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'linux' / 'cli'))
TESTS = ROOT / 'engine' / 'dm' / 'tools' / 'tests'
sys.path.insert(0, str(TESTS)); sys.path.insert(0, str(ROOT / 'engine' / 'dm' / 'tools'))

import nx2linux
import nx2linux_build as nb

try:
    import nsp_fixture as fx
except ImportError:
    fx = None

WHY = None
if fx is None: WHY = 'engine/ is not synced (python3 tools/engine.py sync)'
elif not shutil.which('dotnet'): WHY = 'dotnet is not installed'
elif nx2linux.missing_worker_modules(nx2linux.worker_python()): WHY = 'the worker Python lacks capstone, unicorn or lz4 (tools/setup_toolchain.sh)'


def cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = nx2linux.main(list(argv))
    return rc, out.getvalue(), err.getvalue()


@unittest.skipIf(WHY, WHY)
class Pipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix='nx2linux-build-')); cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        cls.pkg = fx.make(cls.tmp / 'pkg', 'nsp')

    def args(self, out, *more): return ['build', str(self.pkg.path), '--keys', str(self.pkg.keys), '--out', str(out), '--skip-recompile', *more]

    def test_build_directory_and_manifest(self):
        out = self.tmp / 'a'
        rc, text, err = cli(*self.args(out))
        self.assertEqual(rc, 0, text + err)
        root = out / f'{fx.TITLE_ID:016x}'
        self.assertIn(f'build directory: {root}', text)
        b = json.loads((root / 'build.json').read_text())
        self.assertEqual((b['format'], b['title_id']), (nb.FORMAT, f'{fx.TITLE_ID:016x}'))
        self.assertEqual(sorted(b['modules']), ['main'])   # rtld is the host's, main.npdm is not a module
        self.assertTrue((root / 'RomFS.img').is_file() and (root / 'ExeFS' / 'main').is_file())
        self.assertTrue((root / 'modules' / b['modules']['main']['elf']).is_file())
        self.assertNotIn('recompile', b['steps'])

    def test_second_run_skips_every_step_and_force_redoes_them(self):
        out = self.tmp / 'b'
        cli(*self.args(out))
        rc, text, _ = cli(*self.args(out))
        self.assertEqual(rc, 0)
        self.assertIn('[extract] skipped (unchanged)', text); self.assertIn('[modules] skipped (unchanged)', text)
        rc, text, _ = cli(*self.args(out, '--force'))
        self.assertNotIn('skipped (unchanged)', text)

    def test_a_deleted_output_is_rebuilt(self):
        out = self.tmp / 'c'; cli(*self.args(out))
        root = out / f'{fx.TITLE_ID:016x}'; (root / 'modules' / 'main.manifest.json').unlink()
        rc, text, _ = cli(*self.args(out))
        self.assertEqual(rc, 0); self.assertIn('[modules] start', text); self.assertIn('[extract] skipped', text)

    def test_modules_of_another_converter_are_made_again(self):
        out = self.tmp / 'conv'; cli(*self.args(out))
        with patch.object(nb, 'converter_id', return_value='the engine moved on'):
            rc, text, _ = cli(*self.args(out))
        self.assertEqual(rc, 0); self.assertIn('[extract] skipped', text); self.assertIn('[modules] start', text)

    def test_the_converter_is_every_engine_module_a_conversion_runs(self):
        out = self.tmp / 'loaded'; cli(*self.args(out))
        code = ("import sys; from pathlib import Path; tools, nso, to = sys.argv[1:]; sys.path.insert(0, tools); import elf_module; elf_module.convert_nso(nso, to, 'main')\n"
                "print(*sorted(n for n, m in sys.modules.items() if n != '__main__' and getattr(m, '__file__', None) and Path(m.__file__).parent == Path(tools)))")
        done = nb.subprocess.run([nx2linux.worker_python(), '-I', '-c', code, str(nb.TOOLS), str(out / f'{fx.TITLE_ID:016x}' / 'ExeFS' / 'main'), str(out / 'again')], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.split(), sorted(nb.CONVERTER))

    def test_a_merged_package_builds_the_game_in_it(self):
        metas = (('Patch', fx.TITLE_ID | 0x800, 0x10000), ('Application', fx.TITLE_ID, 0), ('AddOnContent', fx.TITLE_ID + 0x1001, 0))
        pkg = fx.make(self.tmp / 'merged', metas=metas)
        rc, text, err = cli('build', str(pkg.path), '--keys', str(pkg.keys), '--out', str(self.tmp / 'm'), '--stop-after', 'extract')
        self.assertEqual(rc, 0, text + err)
        self.assertEqual([p.name for p in (self.tmp / 'm').iterdir()], [f'{fx.TITLE_ID:016x}'])
        self.assertEqual((self.tmp / 'm' / f'{fx.TITLE_ID:016x}' / 'ExeFS' / 'main').read_bytes(), pkg.exefs['main'])

    def test_several_games_in_a_package_the_lowest_is_built_and_the_others_named(self):
        other = fx.TITLE_ID + 0x2000
        pkg = fx.make(self.tmp / 'two', metas=(('Application', other, 0), ('Application', fx.TITLE_ID, 0)))
        rc, text, err = cli('build', str(pkg.path), '--keys', str(pkg.keys), '--out', str(self.tmp / 't'), '--stop-after', 'extract')
        self.assertEqual(rc, 0, text + err); self.assertIn(f'{fx.TITLE_ID:016x} is built and not {other:016x}', text)
        rc, text, err = cli('extract', str(pkg.path), '--keys', str(pkg.keys), '--out', str(self.tmp / 'x'))
        self.assertEqual(rc, 0, text + err); self.assertIn(f'{fx.TITLE_ID:016x} is extracted and not {other:016x}', err)

    def test_an_update_in_place_of_the_game_is_named(self):
        pkg = fx.make(self.tmp / 'upd', metas=(('Patch', fx.TITLE_ID | 0x800, 0x10000),))
        for command, step, more in (('build', '[extract] ', ['--skip-recompile']), ('extract', '', [])):
            with self.subTest(command):
                rc, text, err = cli(command, str(pkg.path), '--keys', str(pkg.keys), '--out', str(self.tmp / 'u'), *more)
                self.assertEqual(rc, 5, text + err)
                self.assertIn(f'{command}: {step}the package holds no game, only: Patch {fx.TITLE_ID | 0x800:016x}', err)
        self.assertFalse((self.tmp / 'u').exists())

    def test_a_package_that_cannot_be_read_says_why(self):
        bare = self.tmp / 'bare.nsp'; bare.write_bytes(fx.pfs0([('notes.txt', b'not an NCA' * 40)]))
        rc, text, err = cli('build', str(bare), '--keys', str(self.pkg.keys), '--out', str(self.tmp / 'n'), '--skip-recompile')
        self.assertEqual(rc, 5, text + err); self.assertIn('bare.nsp: no content meta', err); self.assertIn('--keys', err)

    def test_json_events(self):
        rc, text, _ = cli(*self.args(self.tmp / 'd', '--json'))
        events = [json.loads(l) for l in text.splitlines() if l.startswith('{')]
        self.assertEqual([e['step'] for e in events if e['status'] == 'done'], ['check', 'extract', 'modules', 'manifest'])

    def test_a_32_bit_program_is_refused(self):
        out = self.tmp / 'g32'
        pkg32 = fx.make(self.tmp / 'pkg32', 'nsp', npdm_flags=0x3e)   # the NPDM's 64-bit instruction flag clear
        rc, text, err = cli('build', str(pkg32.path), '--keys', str(pkg32.keys), '--out', str(out), '--skip-recompile')
        self.assertEqual(rc, 4, text + err); self.assertIn('32-bit ARM program', err)
        self.assertFalse((out / f'{fx.TITLE_ID:016x}' / 'modules').exists())

    def test_stop_after(self):
        out = self.tmp / 'e'
        rc, text, _ = cli('build', str(self.pkg.path), '--keys', str(self.pkg.keys), '--out', str(out), '--stop-after', 'extract')
        self.assertEqual(rc, 0)
        self.assertFalse((out / f'{fx.TITLE_ID:016x}' / 'modules').exists())

    def test_recompile_command_line(self):
        out = self.tmp / 'f'; fake = self.tmp / 'remill'; (fake / 'bin/lift').mkdir(parents=True, exist_ok=True); (fake / 'bin/lift/remill-lift-22').write_text('')
        seen = {}
        class P:
            stdout = iter(['lifted\n']); returncode = 0
            def wait(self): return 0
        def popen(cmd, **kw): seen['cmd'] = cmd; return P()
        real = nb.subprocess.Popen   # the extraction and conversion run for real: only the recompile call is stubbed
        def pick(cmd, **kw): return popen(cmd, **kw) if 'horizon_run.py' in ' '.join(map(str, cmd)) else real(cmd, **kw)
        with patch.dict(os.environ, {'REMILL_BUILD': str(fake)}), patch.object(nb.subprocess, 'Popen', side_effect=pick):
            rc, text, err = cli('build', str(self.pkg.path), '--keys', str(self.pkg.keys), '--out', str(out))
        self.assertEqual(rc, 0, text + err)
        cmd = seen['cmd']
        self.assertIn('--build-only', cmd); self.assertIn('--order', cmd); self.assertEqual(cmd[cmd.index('--title') + 1], f'{fx.TITLE_ID:016x}')
        self.assertNotIn('--jit', cmd)
        self.assertEqual(json.loads((out / f'{fx.TITLE_ID:016x}' / 'build.json').read_text())['steps']['recompile']['cache'].endswith('aot-cache'), True)


@unittest.skipUnless((nb.TOOLS / 'horizon_game.py').is_file(), 'engine/ is not synced (python3 tools/engine.py sync)')
class LoadOrder(unittest.TestCase):
    """The order of the modules a build is made for. The modules are manifests with made-up hashes, the profile is written by the test, the recompilation is stubbed"""
    TITLE = '0100ffff00010000'

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='nx2linux-order-')); self.addCleanup(shutil.rmtree, self.tmp, True)
        env = patch.dict(os.environ, {'DM_GAMES_DIR': str(self.tmp / 'games')}); env.start(); self.addCleanup(env.stop)

    def profile(self, modules):
        d = self.tmp / 'games' / self.TITLE.upper(); d.mkdir(parents=True, exist_ok=True)
        (d / 'game.tsv').write_text(f'title_id\t{self.TITLE}\nname\tA test\nmodules\t{modules}\n')

    def build(self, *modules, title=TITLE, state=None):
        """(events, the --order the recompilation got or None when it did not run, the state) of the last two steps over these extracted modules"""
        events, orders = [], []
        b = nb.Build(nb.Options(nsp=self.tmp / 'g.nsp', keys=self.tmp / 'prod.keys', cache=self.tmp / 'cache'), events.append)
        b.root = self.tmp / 'build'; (b.root / 'modules').mkdir(parents=True, exist_ok=True)
        for f in (b.root / 'modules').iterdir(): f.unlink()
        for m in modules: (b.root / 'modules' / f'{m}.manifest.json').write_text(json.dumps({'name': m, 'elf': f'{m}.elf', 'sha256': f'hash of {m}', 'build_id': m}))
        if state: b.state = state
        b.state['title_id'] = title; b.state['steps']['modules'] = {'inputs': {}, 'order': sorted(modules)}   # as run_modules writes it: the order of the files
        class P:
            stdout = iter(()); returncode = 0
            def wait(self): return 0
        real = nb.subprocess.Popen
        def popen(cmd, **kw):
            if '--build-only' not in cmd: return real(cmd, **kw)
            orders.append(cmd[cmd.index('--order') + 1]); return P()
        b.run_manifest()
        with patch.object(nb.subprocess, 'Popen', side_effect=popen): b.run_recompile()
        return events, orders[0] if orders else None, json.loads((b.root / 'build.json').read_text())

    @staticmethod
    def said(events): return ' '.join(e.get('note', '') for e in events if e['step'] == 'recompile' and e['status'] in ('done', 'skipped'))

    def test_the_order_is_the_profiles(self):
        self.profile('main subsdk0 sdk')
        events, order, state = self.build('main', 'sdk', 'subsdk0')
        self.assertEqual(order, 'main,subsdk0,sdk'); self.assertEqual(self.said(events), '')
        self.assertEqual(state['steps']['recompile']['inputs']['order'], ['main', 'subsdk0', 'sdk'])

    def test_a_game_of_the_engines_profiles(self):
        self.assertEqual(self.build('main', 'sdk', 'subsdk0', title='0100e95004038000')[1], 'main,subsdk0,sdk')

    @unittest.skipIf(nx2linux.missing_worker_modules(nx2linux.worker_python()), 'the worker Python lacks capstone, unicorn or lz4 (tools/setup_toolchain.sh)')
    def test_it_is_the_order_a_plain_run_takes(self):
        self.profile('main subsdk1 subsdk0 sdk')
        order = self.build('main', 'sdk', 'subsdk0', 'subsdk1')[1]
        run = nb.subprocess.run([nx2linux.worker_python(), '-I', str(nb.TOOLS / 'horizon_run.py'), '--modules', str(self.tmp / 'build' / 'modules'), '--title', self.TITLE, '--build-only', '--cache', str(self.tmp / 'c')],
                                capture_output=True, text=True, timeout=120)   # it stops at the made-up manifests, after it said the order
        self.assertIn(f'modules {order}\n', run.stdout, run.stderr); self.assertEqual(order, 'main,subsdk1,subsdk0,sdk')

    def test_a_module_the_profile_does_not_load_is_left_out_and_named(self):
        self.profile('main sdk')
        events, order, _ = self.build('main', 'sdk', 'subsdk0')
        self.assertEqual(order, 'main,sdk'); self.assertIn('not compiled: subsdk0', self.said(events)); self.assertNotIn('--order', self.said(events))

    def test_a_module_the_package_lacks_is_named_with_the_order_a_run_needs(self):
        self.profile('main subsdk0 sdk')
        events, order, _ = self.build('main', 'sdk')
        self.assertEqual(order, 'main,sdk'); self.assertIn('loads subsdk0 too', self.said(events)); self.assertIn('--order main,sdk', self.said(events))

    def test_without_a_profile_every_module_is_compiled_and_a_run_that_would_load_fewer_is_told(self):
        events, order, _ = self.build('main', 'sdk', 'subsdk0')
        self.assertEqual(order, 'main,sdk,subsdk0'); self.assertEqual(self.said(events), '')
        events, order, _ = self.build('main', 'sdk', 'subsdk0', 'subsdk1', 'subsdk2')
        self.assertEqual(order, 'main,sdk,subsdk0,subsdk1,subsdk2')
        self.assertIn('--order main,sdk,subsdk0,subsdk1,subsdk2', self.said(events)); self.assertIn('a run loads main, sdk, subsdk0 by itself', self.said(events))

    def test_a_profile_without_modules_leaves_nothing_out(self):
        self.profile('')
        events, order, _ = self.build('main', 'sdk')
        self.assertEqual(order, 'main,sdk'); self.assertIn('--order main,sdk', self.said(events))

    def test_a_build_for_another_order_is_not_up_to_date(self):
        def before_the_fix(state): state['steps']['recompile']['inputs'].pop('order', None); return state
        self.profile('main subsdk0 sdk')
        modules = ('main', 'sdk', 'subsdk0')
        state = self.build(*modules)[2]
        events, order, state = self.build(*modules, state=state)
        self.assertIsNone(order); self.assertEqual(events[-1]['status'], 'skipped')
        self.assertEqual(self.build(*modules, state=before_the_fix(state))[1], 'main,subsdk0,sdk')   # it was made for main,sdk,subsdk0
        self.profile('main sdk subsdk0')   # the profile changed
        _, order, state = self.build(*modules, state=json.loads((self.tmp / 'build' / 'build.json').read_text()))
        self.assertEqual(order, 'main,sdk,subsdk0')
        self.assertIsNone(self.build(*modules, state=before_the_fix(state))[1])                      # made for the right one: still good

    def test_a_profile_that_cannot_be_read_stops_the_build(self):
        self.profile('main'); (self.tmp / 'games' / self.TITLE.upper() / 'game.tsv').write_text('title_id\tnot a number\n')
        with self.assertRaises(nb.BuildError) as e: self.build('main')
        self.assertIn('load order', str(e.exception)); self.assertEqual(e.exception.step, 'recompile')


class Failures(unittest.TestCase):
    def test_no_package(self):
        rc, _, err = cli('build'); self.assertEqual(rc, 2); self.assertIn('build-host', err)

    def test_no_keys_option(self):
        rc, _, err = cli('build', 'x.nsp'); self.assertEqual(rc, 2); self.assertIn('--keys is required', err)

    def test_missing_package_and_keys_files(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'g.nsp').write_bytes(b'x')
            rc, _, err = cli('build', str(Path(d) / 'g.nsp'), '--keys', str(Path(d) / 'nope.keys'), '--out', d + '/o')
            self.assertEqual(rc, 3); self.assertIn('keys: no keys file at', err); self.assertIn('--keys', err)
            rc, _, err = cli('build', str(Path(d) / 'absent.nsp'), '--keys', d, '--out', d + '/o')
            self.assertEqual(rc, 2); self.assertIn('game package not found', err)

    def test_missing_remill_is_named(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'g.nsp').write_bytes(b'x'); (Path(d) / 'prod.keys').write_text('')
            env = {k: v for k, v in os.environ.items() if k not in ('REMILL_BUILD', 'DYNARMIC_DIR')}
            with patch.dict(os.environ, env, clear=True):
                rc, _, err = cli('build', str(Path(d) / 'g.nsp'), '--keys', d, '--out', d + '/o')
        self.assertEqual(rc, 3, err); self.assertIn('remill: REMILL_BUILD is not set', err); self.assertIn('setup_toolchain.sh', err)

    def test_jit_needs_dynarmic(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'g.nsp').write_bytes(b'x'); (Path(d) / 'prod.keys').write_text('')
            lift = Path(d) / 'r/bin/lift'; lift.mkdir(parents=True); (lift / 'remill-lift-22').write_text('')
            env = {k: v for k, v in os.environ.items() if k != 'DYNARMIC_DIR'}; env['REMILL_BUILD'] = str(Path(d) / 'r')
            with patch.dict(os.environ, env, clear=True):
                rc, _, err = cli('build', str(Path(d) / 'g.nsp'), '--keys', d, '--out', d + '/o', '--jit')
        self.assertEqual(rc, 3, err); self.assertIn('dynarmic: DYNARMIC_DIR is not set', err)

    def test_output_inside_the_repository_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'g.nsp').write_bytes(b'x'); (Path(d) / 'prod.keys').write_text('')
            rc, _, err = cli('build', str(Path(d) / 'g.nsp'), '--keys', d, '--out', str(ROOT / 'build' / 'game'), '--skip-recompile')
        self.assertEqual(rc, 2); self.assertIn('inside the repository', err)

    def test_doctor_reports_the_same_gaps(self):
        env = {k: v for k, v in os.environ.items() if k not in ('REMILL_BUILD', 'DYNARMIC_DIR')}
        with patch.dict(os.environ, env, clear=True):
            report = nx2linux.doctor_report()
            checks = {c.name: c for c in nb.prerequisites()}
        for name in ('remill', 'dynarmic'):
            self.assertFalse(report[name]['ok']); self.assertFalse(checks[name].ok)
            self.assertIn(checks[name].detail, report[name]['detail'])
        self.assertEqual(report['dotnet']['ok'], checks['dotnet'].ok)


if __name__ == '__main__':
    unittest.main()
