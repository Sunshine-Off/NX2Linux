"""linux_engine_tests.py: which engine tests linux.yml runs, and how a failure shows. A fixture tree, no engine needed."""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import linux_engine_tests as let  # noqa: E402

RUNNER = '''from pathlib import Path
def filter_bucket(files, bucket):
    return [f for f in files if 'clang' not in Path(f).read_text()]
'''
PASS = 'import unittest\nclass T(unittest.TestCase):\n    def test(self): pass\n'
FAIL = 'import unittest\nclass T(unittest.TestCase):\n    def test(self): self.fail("broken on purpose")\n'


def created(name, mode='new'):
    return f'diff --git a/{let.TESTS}/{name} b/{let.TESTS}/{name}\n{mode} file mode 100644\n'


class Tree(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.engine = self.root / 'engine'
        (self.engine / let.TESTS).mkdir(parents=True)
        (self.root / 'patches').mkdir()
        (self.engine / 'dm/tools/run_tool_tests.py').write_text(RUNNER)
        self.patches('common', {})
        self.patches('linux', {})
        included = mock.patch.object(let, 'INCLUDED', {})
        included.start()
        self.addCleanup(included.stop)

    def patches(self, cls, patches):
        (self.root / 'patches' / f'series.{cls}').write_text(''.join(n + '\n' for n in patches))
        for name, text in patches.items():
            (self.root / 'patches' / name).write_text(text)

    def add_test(self, name, text=PASS):
        (self.engine / let.TESTS / name).write_text(text)

    def test_union_keeps_a_fork_test_that_the_bucket_leaves_out(self):
        self.add_test('test_up.py')
        self.add_test('test_up_mac.py', PASS + '# clang\n')
        self.add_test('test_ours.py', PASS + '# clang\n')
        self.add_test('test_shared.py', PASS + '# clang\n')
        self.patches('common', {'1.patch': created('test_shared.py')})
        self.patches('linux', {'2.patch': created('test_ours.py')})
        tests, excluded = let.plan(self.root)
        self.assertEqual(tests, [('test_ours.py', True), ('test_shared.py', True), ('test_up.py', False)])
        self.assertEqual(excluded, {})

    def test_an_included_file_runs_as_upstream_and_a_missing_one_is_an_error(self):
        self.add_test('test_up_mac.py', PASS + '# clang\n')
        with mock.patch.object(let, 'INCLUDED', {'test_up_mac.py': 'why'}):
            self.assertEqual(let.plan(self.root)[0], [('test_up_mac.py', False)])
        with mock.patch.object(let, 'INCLUDED', {'test_renamed.py': 'why'}), self.assertRaisesRegex(SystemExit, 'test_renamed.py'):
            let.plan(self.root)

    def test_the_summary_counts_the_skips_and_names_the_files_skipped_entirely(self):
        head = 'import unittest\n'
        skip = head + "@unittest.skip('no Remill')\nclass T(unittest.TestCase):\n    def test_a(self): pass\n    def test_b(self): pass\n"
        setup = head + ("class T(unittest.TestCase):\n    @classmethod\n    def setUpClass(cls): raise unittest.SkipTest('x')\n"
                        "    def test_a(self): pass\n")
        part = setup + ("class U(unittest.TestCase):\n    def test_b(self): pass\n    @unittest.skip('y')\n    def test_c(self): pass\n"
                        "    def test_d(self):\n        with self.subTest(n=1): self.skipTest('z')\n")
        self.add_test('test_skip.py', skip)
        self.add_test('test_setup.py', setup)
        self.add_test('test_part.py', part)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = let.run([('test_skip.py', True), ('test_setup.py', False), ('test_part.py', True)], self.engine, gha=True)
        text = out.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn('  fork     test_skip.py', text)
        self.assertIn('  upstream test_setup.py', text)
        self.assertNotIn(' test_part.py', text)
        self.assertEqual(text.count('::notice::'), 1)
        self.assertIn('::notice::engine tests: 2 tests run, 6 skipped, 2 files entirely skipped (1 fork)', text)

    def test_a_changed_or_deleted_file_is_not_a_fork_test(self):
        changed = f'diff --git a/{let.TESTS}/test_up.py b/{let.TESTS}/test_up.py\nindex 1..2 100644\n'
        self.patches('linux', {'1.patch': changed + created('test_gone.py'), '2.patch': created('test_gone.py', 'deleted')})
        self.assertEqual(let.fork_tests(self.root), set())

    def test_a_fork_test_missing_from_the_engine_is_an_error(self):
        self.patches('linux', {'1.patch': created('test_lost.py')})
        with self.assertRaisesRegex(SystemExit, 'test_lost.py'):
            let.plan(self.root)

    def test_the_exclusion_table_is_printed_and_never_excludes_ours(self):
        self.add_test('test_apple.py')
        self.add_test('test_ours.py')
        self.patches('linux', {'1.patch': created('test_ours.py')})
        out = io.StringIO()
        with mock.patch.object(let, 'EXCLUDED', {'test_apple.py': 'Apple only', 'test_ours.py': 'no'}), \
                mock.patch.object(let, 'ROOT', self.root), contextlib.redirect_stdout(out):
            self.assertEqual(let.main(['list']), 0)
        self.assertIn('excluded: test_apple.py: Apple only', out.getvalue())
        self.assertIn(f'fork     {let.TESTS}/test_ours.py', out.getvalue())
        self.assertNotIn('excluded: test_ours.py', out.getvalue())

    def test_the_two_ways_to_start_a_file(self):
        with mock.patch.dict('os.environ', {}, clear=True):
            target, cwd, env = let.command('test_a.py', True, self.engine)
            self.assertEqual((target, cwd, env), ('test_a', self.engine / let.TESTS, {}))
            target, cwd, env = let.command('test_a.py', False, self.engine)
            self.assertEqual((target, cwd, env), (f'{let.TESTS}/test_a.py', self.engine, let.UPSTREAM_ENV))

    def test_a_failure_exits_1_with_the_log_tail_and_an_annotation(self):
        self.add_test('test_helper.py')
        self.add_test('test_ours.py', 'from test_helper import T\n')
        self.add_test('test_up.py', FAIL)
        logs = self.root / 'logs'
        logs.mkdir()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = let.run([('test_ours.py', True), ('test_up.py', False)], self.engine, logs, gha=True)
        self.assertEqual(rc, 1)
        self.assertIn('broken on purpose', out.getvalue())
        self.assertIn('::error::test_up.py failed', out.getvalue())
        self.assertNotIn('::error::test_ours.py', out.getvalue())
        self.assertTrue((logs / 'test_ours.py.log').is_file())


if __name__ == '__main__':
    unittest.main()
