import json
import argparse
import contextlib
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'linux' / 'cli'))

import nx2linux


class HostLibraries(unittest.TestCase):
    def test_the_c_side_and_the_python_side_name_the_same_interface(self):
        """A library of another version is refused by its number, so a change of the two sides raises both numbers. No library is needed to see that one was forgotten"""
        for source, function, module in (('gpu.c', 'nx2gpu_abi', 'horizon_gpu.py'), ('svcsync.c', 'nx2sync_abi', 'horizon_sync.py')):
            c = re.search(rf'^int {function}\(void\) {{ return (\d+); }}$', (ROOT / 'linux' / 'host' / source).read_text(), re.M)
            python = re.search(r'^ABI = (\d+)', (ROOT / 'engine' / 'dm' / 'tools' / module).read_text(), re.M)
            self.assertTrue(c and python, source)
            self.assertEqual(c.group(1), python.group(1), f'{source} and {module}')


@unittest.skipUnless(shutil.which('cmake'), 'cmake is not installed')
class BuildHostFolder(unittest.TestCase):
    """build-host in a folder that has a CMake cache already, with the real cmake on a project of one file"""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.top = Path(self.tmp.name).resolve(); self.out = self.top / 'the libraries'
        for name in ('one', 'two'): self.checkout(name)

    def checkout(self, name, project='nx2linux_host'):
        source = self.top / name / 'linux' / 'host'; source.mkdir(parents=True)
        (source / 'lib.txt').write_text(name)
        (source / 'CMakeLists.txt').write_text(f'cmake_minimum_required(VERSION 3.20)\nproject({project} LANGUAGES NONE)\nadd_custom_command(OUTPUT lib.txt COMMAND ${{CMAKE_COMMAND}} -E copy ${{CMAKE_CURRENT_SOURCE_DIR}}/lib.txt lib.txt)\nadd_custom_target(lib ALL DEPENDS lib.txt)\n')

    def build(self, name, *args, out=None):
        """The exit code, what build-host itself says, and the build type of the folder after it"""
        quiet = lambda command, **kwargs: subprocess.run(command, cwd=self.top, text=True, capture_output=True)
        with patch.object(nx2linux, 'ROOT', self.top / name), patch.object(nx2linux, 'run', quiet), contextlib.redirect_stderr(io.StringIO()) as said:
            code = nx2linux.main(['build-host', '--build-dir', str(out or self.out), *args])
        return code, said.getvalue(), nx2linux.cmake_cache(out or self.out).get('CMAKE_BUILD_TYPE')

    def snapshot(self, folder):
        """Every file and folder with its contents, mode and time"""
        return {p.relative_to(folder): (p.stat().st_mode, p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None) for p in [folder, *folder.rglob('*')]}

    def refused(self, name, *args, out=None):
        """What build-host says of a folder it cannot build in, which stays byte for byte as it was"""
        out = out or self.out; before = self.snapshot(out)
        code, said, _ = self.build(name, *args, out=out)
        self.assertEqual(code, 2); self.assertEqual(self.snapshot(out), before); self.assertIn('Nothing was changed', said)
        return said

    def test_a_folder_of_another_checkout_is_left_as_it_was_and_the_two_ways_out_work(self):
        cli = self.top / 'one/linux/cli/nx2linux.py'; cli.parent.mkdir(); cli.touch()
        self.assertEqual(self.build('one'), (0, '', 'Debug'))
        said = self.refused('two', '--config', 'Release')
        self.assertIn(f'by another checkout, for {self.top}/one/linux/host', said)
        self.assertIn(f"python3 {cli} build-host --build-dir '{self.out}'", said); self.assertIn(f'delete the folder {self.out} yourself', said)
        self.assertEqual(self.build('one'), (0, '', 'Debug'))
        shutil.rmtree(self.out); self.assertEqual(self.build('two'), (0, '', 'Debug')); self.assertEqual((self.out / 'lib.txt').read_text(), 'two')

    def test_a_sanitizer_folder_of_another_checkout_is_left_as_it_was(self):
        subprocess.run(['cmake', '-S', self.top / 'one/linux/host', '-B', self.out, '-DNX2LINUX_SANITIZE=address,undefined', '-DCMAKE_C_COMPILER=clang'], check=True, capture_output=True)
        for args in ((), ('--config', 'Debug')): self.refused('two', *args)
        self.assertEqual(nx2linux.cmake_cache(self.out)['NX2LINUX_SANITIZE'], 'address,undefined')

    def test_a_checkout_that_is_gone_is_not_a_way_out(self):
        self.build('one'); shutil.rmtree(self.top / 'one')
        said = self.refused('two'); self.assertNotIn('build from there', said); self.assertIn('delete the folder', said)

    def test_a_folder_that_was_moved_or_copied(self):
        self.build('one'); copy, moved = self.top / 'copy', self.top / 'moved'
        shutil.copytree(self.out, copy); self.assertIn(f'was configured as {self.out}', self.refused('one', out=copy))
        self.out.rename(moved); self.assertIn(f'was configured as {self.out}', self.refused('one', out=moved))

    def test_a_folder_and_a_checkout_by_another_name_are_the_same(self):
        (self.top / 'link').symlink_to(self.top / 'one'); (self.top / 'linked out').symlink_to(self.out); self.out.mkdir()
        subprocess.run(['cmake', '-S', self.top / 'link/linux/host', '-B', self.top / 'linked out'], check=True, capture_output=True)
        self.assertEqual(self.build('one')[:2], (0, '')); self.assertEqual(self.build('one', out=self.top / 'linked out')[:2], (0, ''))

    def test_a_folder_that_holds_more_than_a_build_is_not_to_be_deleted(self):
        inside = self.top / 'one/linux/host'
        subprocess.run(['cmake', '-S', inside, '-B', inside], check=True, capture_output=True)
        above = self.top / 'above'; (above / 'home').mkdir(parents=True); self.build('one', out=above)
        copy = self.top / 'copy'; shutil.copytree(inside, copy)
        for folder in (inside, copy, above):
            with patch.dict(os.environ, HOME=str(above / 'home')): said = self.refused('two', out=folder)
            self.assertNotIn('delete', said); self.assertIn('build in another folder', said)

    def test_the_build_type_of_the_folder_is_kept(self):
        self.assertEqual(self.build('one', '--config', 'Release')[2], 'Release')
        self.assertEqual(self.build('one')[2], 'Release')
        self.assertEqual(self.build('one', '--config', 'Debug')[2], 'Debug')
        plain = self.top / 'plain'; subprocess.run(['cmake', '-S', self.top / 'one/linux/host', '-B', plain, '-DCMAKE_BUILD_TYPE='], check=True, capture_output=True)
        self.assertEqual(nx2linux.cmake_cache(plain)['CMAKE_BUILD_TYPE'], ''); self.assertEqual(self.build('one', out=plain)[2], 'Debug')   # cmake by hand, without a type

    def test_the_folder_of_another_project_is_left_to_cmake(self):
        self.checkout('three', 'something_else'); self.build('three')
        code, said, _ = self.build('one')
        self.assertNotIn(code, (0, 2)); self.assertEqual(said, ''); self.assertEqual((self.out / 'lib.txt').read_text(), 'three')


class CliTests(unittest.TestCase):
    def test_xdg_paths_use_environment(self):
        with patch.dict(os.environ, {'XDG_CONFIG_HOME': '/tmp/nx-config'}, clear=False):
            self.assertEqual(nx2linux.xdg_dir('config'), Path('/tmp/nx-config/nx2linux'))

    def test_relative_xdg_override_falls_back_like_the_gui(self):
        with patch.dict(os.environ, {'XDG_CONFIG_HOME': 'relative'}, clear=False):
            self.assertEqual(nx2linux.xdg_dir('config'), Path.home() / '.config/nx2linux')

    def test_doctor_json_is_serializable(self):
        report = nx2linux.doctor_report()
        json.dumps(report)
        self.assertIn('vulkan', report)
        self.assertIn('xdg-state', report)

    def test_worker_python_prefers_nx2_python_then_the_venv(self):
        with patch.dict(os.environ, {'NX2_PYTHON': '/opt/py/bin/python'}, clear=False):
            self.assertEqual(nx2linux.worker_python(), '/opt/py/bin/python')
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'bin').mkdir()
            (Path(tmp) / 'bin' / 'python').write_text('')
            env = {k: v for k, v in os.environ.items() if k != 'NX2_PYTHON'}
            with patch.dict(os.environ, dict(env, NX2_VENV=tmp), clear=True):
                self.assertEqual(nx2linux.worker_python(), str(Path(tmp) / 'bin' / 'python'))
            with patch.dict(os.environ, dict(env, NX2_VENV=str(Path(tmp) / 'none'), HOME=tmp), clear=True):
                self.assertEqual(nx2linux.worker_python(), sys.executable)

    def test_doctor_reports_the_worker_modules(self):
        with patch.object(nx2linux, 'missing_worker_modules', return_value=['capstone']):
            check = nx2linux.doctor_report()['worker-python']
        self.assertFalse(check['ok'])
        self.assertIn('capstone', check['detail'])
        self.assertIn('setup_toolchain.sh', check['detail'])
        with patch.object(nx2linux, 'missing_worker_modules', return_value=[]):
            self.assertTrue(nx2linux.doctor_report()['worker-python']['ok'])

    def test_build_dir_resolves_relative_to_repository(self):
        self.assertEqual(nx2linux.build_dir('build/test-cli'), ROOT / 'build' / 'test-cli')

    def test_parser_has_the_four_s5_commands(self):
        self.assertEqual(nx2linux.parser().parse_args(['doctor']).command, 'doctor')
        self.assertEqual(nx2linux.parser().parse_args(['build']).command, 'build')
        self.assertEqual(nx2linux.parser().parse_args(['run']).command, 'run')
        self.assertTrue(nx2linux.parser().parse_args(['verify', '--require-vulkan']).require_vulkan)


class VerifyTests(unittest.TestCase):
    def verify_report(self, xml, *, code=0, require=True):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / 'nx2linux_vulkan_demo').touch()
            args = argparse.Namespace(build_dir=str(directory), build=False, jobs=0,
                                      require_vulkan=require)
            def ctest(command, **kwargs):
                self.assertIn('--no-tests=error', command)
                self.assertNotIn('capture', kwargs)
                report = Path(command[command.index('--output-junit') + 1])
                if xml is not None:
                    report.write_text(xml)
                return subprocess.CompletedProcess(command, code)
            with patch.object(nx2linux, 'run', side_effect=ctest), contextlib.redirect_stderr(io.StringIO()):
                return nx2linux.verify(args)

    def test_both_required_tests_ran(self):
        self.assertEqual(self.verify_report('<testsuite>'
            '<testcase name="nx2linux_sdl_host_smoke" status="run"/>'
            '<testcase name="nx2linux_vulkan_triangle" status="run"/>'
            '<testcase name="nx2linux_gl_on_vulkan" status="run"/>'
            '</testsuite>'), 0)

    def test_gl_on_vulkan_skipped_is_not_a_pass_when_vulkan_is_required(self):
        base = ('<testsuite><testcase name="nx2linux_sdl_host_smoke" status="run"/>'
                '<testcase name="nx2linux_vulkan_triangle" status="run"/>')
        self.assertNotEqual(self.verify_report(base + '<testcase name="nx2linux_gl_on_vulkan" status="run"><skipped/></testcase></testsuite>'), 0)
        self.assertNotEqual(self.verify_report(base + '</testsuite>'), 0)

    def test_empty_missing_and_malformed_reports_fail(self):
        for xml in [None, 'not XML', '<testsuite/>', '<testsuite><testcase/></testsuite>']:
            with self.subTest(xml=xml):
                self.assertNotEqual(self.verify_report(xml), 0)

    def test_vulkan_skipped_missing_or_failed_is_not_a_pass(self):
        for vulkan in ['', '<testcase name="nx2linux_vulkan_triangle" status="notrun"/>',
                       '<testcase name="nx2linux_vulkan_triangle" status="run"><skipped/></testcase>',
                       '<testcase name="nx2linux_vulkan_triangle" status="run"><failure/></testcase>']:
            with self.subTest(vulkan=vulkan):
                self.assertNotEqual(self.verify_report('<testsuite><testcase name="nx2linux_sdl_host_smoke" status="run"/>' + vulkan + '</testsuite>'), 0)

    def test_headless_mode_still_requires_sdl(self):
        self.assertEqual(self.verify_report('<testsuite><testcase name="nx2linux_sdl_host_smoke" status="run"/></testsuite>', require=False), 0)
        self.assertNotEqual(self.verify_report('<testsuite/>', require=False), 0)

    def test_ctest_failure_propagates(self):
        self.assertEqual(self.verify_report(None, code=8), 8)


class ExtractAndSmokeTests(unittest.TestCase):
    def test_extract_refuses_an_output_folder_inside_the_repository(self):
        with tempfile.TemporaryDirectory() as temporary:
            nsp, keys = Path(temporary) / 'g.nsp', Path(temporary) / 'prod.keys'
            nsp.touch(); keys.touch()
            args = argparse.Namespace(nsp=str(nsp), keys=str(keys), out=str(ROOT / 'extracted'))
            with patch.object(nx2linux.shutil, 'which', return_value='/usr/bin/dotnet'), \
                    patch.object(nx2linux, 'NX_EXTRACT', ROOT / 'linux' / 'cli' / 'tests' / 'fake'), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                # nx_extract is checked before the output folder, so give it a project file that exists
                fake = ROOT / 'linux' / 'cli' / 'tests' / 'fake'
                fake.mkdir(exist_ok=True)
                (fake / 'nx_extract.csproj').touch()
                try:
                    code = nx2linux.extract(args)
                finally:
                    (fake / 'nx_extract.csproj').unlink()
                    fake.rmdir()
            self.assertEqual(code, 2)
            self.assertIn('inside the repository', err.getvalue())

    def test_extract_accepts_the_keys_folder_and_reports_a_missing_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            args = argparse.Namespace(nsp=str(Path(temporary) / 'missing.nsp'), keys=temporary, out=None)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(nx2linux.extract(args), 2)

    def smoke_args(self, script, runs=3):
        return argparse.Namespace(runs=runs, timeout=20, title_id='0100000000000000', game_version='1', profile='p',
                                  log_dir=None, command_line=[sys.executable, '-c', script])

    def test_smoke_passes_when_every_run_exits_cleanly_without_red(self):
        script = 'print("gpu: llvmpipe"); print("driver: lavapipe")'
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(nx2linux.smoke(self.smoke_args(script)), 0)
        report = json.loads(out.getvalue())
        self.assertEqual((report['gpu'], report['driver'], len(report['runs'])), ('llvmpipe', 'lavapipe', 3))

    def test_smoke_fails_on_a_red_line_or_a_bad_exit(self):
        for script in ('print("[RED] unexplained")', 'raise SystemExit(3)'):
            with self.subTest(script=script), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(nx2linux.smoke(self.smoke_args(script)), 1)

    def test_survey_hands_its_arguments_to_the_engine_script(self):
        with patch.object(nx2linux.subprocess, 'run', return_value=subprocess.CompletedProcess([], 3)) as run:
            code = nx2linux.main(['survey', '--', '--modules', 'm', '--title', '0100000000000000'])
        self.assertEqual(code, 3)
        self.assertEqual(run.call_args.args[0], [sys.executable, str(nx2linux.SURVEY), '--modules', 'm', '--title', '0100000000000000'])

    def test_smoke_without_a_command_is_a_usage_error(self):
        args = self.smoke_args('')
        args.command_line = []
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(nx2linux.smoke(args), 2)


class DotnetFailureTests(unittest.TestCase):
    """application_ids with a fake `dotnet` first on PATH: no .NET and no network needed"""
    def message(self, output, code=1):
        with tempfile.TemporaryDirectory() as temporary:
            fake = Path(temporary) / 'dotnet'
            (Path(temporary) / 'output').write_text(output)
            fake.write_text(f'#!/bin/sh\ncat "{temporary}/output"\nexit {code}\n')
            fake.chmod(0o755)
            with patch.dict(os.environ, {'PATH': temporary + os.pathsep + os.environ['PATH']}), \
                    self.assertRaises(nx2linux.PackageError) as raised:
                nx2linux.application_ids(Path('prod.keys'), Path('game.nsp'))
        self.assertEqual(raised.exception.code, code)
        return str(raised.exception)

    def test_a_build_failure_shows_the_errors_and_does_not_blame_the_package(self):
        line = '/x/nx_extract.csproj : error NU1301: Unable to load the service index for source https://api.nuget.org/v3/index.json.'
        more = ''.join(f'/x/P.cs({n},1): error CS000{n}: broken [/x/nx_extract.csproj]\n' for n in range(1, 9))
        text = self.message(f'{line} [/x/nx_extract.csproj]\n{line}\n{more}\nThe build failed. Fix the build errors and run again.\n')
        self.assertIn('nx_extract could not be built, started or finished', text)
        self.assertEqual(text.count('error NU1301'), 1)
        self.assertEqual(sum('error ' in row for row in text.splitlines()), 5)
        self.assertIn('needs the network', text)
        self.assertNotIn('--keys', text)
        self.assertNotIn('cannot be read', text)

    def test_a_runtime_without_the_sdk_says_so_and_gives_no_network_hint(self):
        text = self.message("The command could not be loaded, possibly because:\n  * You intended to execute a .NET application:\n"
                            "      The application 'run' does not exist or is not a managed .dll or .exe.\n"
                            "  * You intended to execute a .NET SDK command:\n      No .NET SDKs were found.\n\nDownload a .NET SDK:\n"
                            "https://aka.ms/dotnet/download\n\nLearn about SDK resolution:\nhttps://aka.ms/dotnet/sdk-not-found\n", 155)
        self.assertIn('  No .NET SDKs were found.', text)
        self.assertNotIn('network', text)

    def test_a_missing_icu_library_says_so_and_gives_no_network_hint(self):
        text = self.message("Process terminated.\nCouldn't find a valid ICU package installed on the system. Please install libicu (or icu-libs) using your package "
                            "manager and try again.\n   at System.Environment.FailFast(System.String)\n   at Microsoft.DotNet.Cli.Program.Main(System.String[])\n", 134)
        self.assertIn('Please install libicu', text)
        self.assertNotIn('Program.Main', text)
        self.assertNotIn('network', text)

    def test_a_crash_of_nx_extract_shows_the_exception_and_gives_no_network_hint(self):
        text = self.message("Unhandled exception. System.UnauthorizedAccessException: Access to the path '/k/prod.keys' is denied.\n"
                            " ---> System.IO.IOException: Permission denied\n   --- End of inner exception stack trace ---\n"
                            "   at Interop.ThrowExceptionForIoErrno(ErrorInfo errorInfo, String path, Boolean isDirError)\n"
                            "   at P.Main(String[] a) in /x/nx_extract/Program.cs:line 51\n", 134)
        self.assertIn("Access to the path '/k/prod.keys' is denied.", text)
        self.assertNotIn('Program.cs', text)
        self.assertNotIn('network', text)

    def test_a_red_reason_is_kept_with_one_full_stop(self):
        text = self.message('[RED] the NSP is damaged: a broken download.\n', 3)
        self.assertIn('the package cannot be read: the NSP is damaged: a broken download. Check that --keys', text)
        self.assertNotIn('..', text)


if __name__ == '__main__':
    unittest.main()
