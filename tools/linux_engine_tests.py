#!/usr/bin/env python3
"""The engine tests that linux.yml runs, from engine/ (python3 tools/engine.py sync first).

  linux_engine_tests.py list                             print the test files and the excluded ones
  linux_engine_tests.py run [--logs DIR] [--gha]         run them, one process per file

The list is the union of upstream's portable bucket (engine/dm/tools/run_tool_tests.py) and every dm/tools/tests/test_*.py that a
patch of patches/series.common or series.linux creates. The bucket alone would skip ours: its detector reads a test's text and leaves
out any that mentions clang, nx_extract or darwin. INCLUDED adds upstream files of that left-out set that cover a module the Linux
chain imports. `run` ends with the tests run and skipped, and names the files where every test was skipped. Upstream's files start from engine/ by path, as upstream starts them. Ours start by
module name from their own folder, because they import each other by bare name."""
import argparse
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = 'dm/tools/tests'
UPSTREAM_ENV = {'DM_GAME': '010015100B514000'}   # the engine's tests.yml sets it for every job, test_uepak_v8 exits without it
# Upstream files of the portable bucket that cannot pass on Linux. Never one of ours.
EXCLUDED = {
    'test_build_seed_1818_1820.py': "NX2Apple test, Apple only: one case reads dm/games/<lower-case title ID> (needs macOS's "
                                    'case-insensitive disk), one builds a mac-app, which needs Apple silicon',
}
# Upstream files outside the portable bucket that test an engine module the Linux chain imports, and pass on Linux with no Remill and no macOS tool.
INCLUDED = {
    'test_native_c.py': 'native_c.py: the decompressor of nso.py (through decomp.py) is built with cc',
    'test_romfs_read.py': 'romfs_image.py: horizon_fs.py reads the RomFS image with it',
}


def fork_tests(root=ROOT):
    """the test files that the patches of the two Linux series create, less those a later patch deletes"""
    found = set()
    for cls in ('common', 'linux'):
        for name in (root / 'patches' / f'series.{cls}').read_text().split():
            text = (root / 'patches' / name).read_text(errors='replace')
            for path, what in re.findall(rf'^diff --git a/{TESTS}/(test_[^/\s]*\.py) b/\S+\n(new|deleted) file mode', text, re.M):
                (found.add if what == 'new' else found.discard)(path)
    return found


def portable_tests(engine):
    spec = importlib.util.spec_from_file_location('run_tool_tests', engine / 'dm' / 'tools' / 'run_tool_tests.py')
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    files = sorted(str(p) for p in (engine / TESTS).glob('test_*.py'))
    return {Path(f).name for f in runner.filter_bucket(files, 'portable')}


def plan(root=ROOT):
    """([(file name, is ours)], {excluded file name: reason}). A test that a patch creates or INCLUDED names and engine/ lacks is an error."""
    engine = root / 'engine'
    ours, portable = fork_tests(root), portable_tests(engine)
    missing = sorted(n for n in ours if not (engine / TESTS / n).is_file())
    if missing:
        raise SystemExit(f'created by a patch but not in engine/{TESTS} (run tools/engine.py sync): {", ".join(missing)}')
    gone = sorted(n for n in INCLUDED if not (engine / TESTS / n).is_file())
    if gone:
        raise SystemExit(f'in the INCLUDED table but not in engine/{TESTS} (renamed or removed upstream?): {", ".join(gone)}')
    excluded = {n: why for n, why in EXCLUDED.items() if n in portable - ours}
    return [(n, n in ours) for n in sorted((portable | ours | set(INCLUDED)) - set(excluded))], excluded


def command(name, is_ours, engine):
    """(arguments after `python -m unittest -v`, working folder, environment)"""
    if is_ours:
        return name[:-3], engine / TESTS, dict(os.environ)
    return f'{TESTS}/{name}', engine, {**UPSTREAM_ENV, **os.environ}


def counts(output):
    """(tests run, tests skipped, every test skipped) of one file, from the output of `python -m unittest -v`"""
    ran = list(re.finditer(r'^Ran (\d+) tests? in ', output, re.M))
    if not ran:
        return 0, 0, False
    total = int(ran[-1][1])
    found = re.search(r'^(?:OK|FAILED) \(.*?\bskipped=(\d+)', output[ran[-1].end():], re.M)
    skipped = int(found[1]) if found else 0
    # a skipped class or module setup and a skipped subtest (indented) count as skipped, but are not among the tests of "Ran N"
    extra = len(re.findall(r"^(?:(?:setUpClass|setUpModule) \(| {2}).*\.\.\. skipped ", output, re.M))
    executed = max(total - max(skipped - extra, 0), 0)
    return executed, skipped, bool(skipped) and not executed


def run(tests, engine, logs=None, gha=False):
    failed, whole = [], []
    executed = skipped = 0
    for name, is_ours in tests:
        target, cwd, env = command(name, is_ours, engine)
        r = subprocess.run([sys.executable, '-m', 'unittest', '-v', target], cwd=cwd, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')
        if logs:
            (logs / f'{name}.log').write_text(r.stdout)
        n, k, every = counts(r.stdout)
        executed, skipped = executed + n, skipped + k
        if every and not r.returncode:
            whole.append((name, is_ours))
        if r.returncode:
            failed.append(name)
            print('\n'.join(r.stdout.splitlines()[-40:]))
            print(f'::error::{name} failed' if gha else f'FAILED: {name}', flush=True)
    if whole:
        print(f'{len(whole)} files where every test was skipped:')
        for name, is_ours in whole:
            print(f'  {"fork    " if is_ours else "upstream"} {name}')
    totals = f'{executed} tests run, {skipped} skipped, {len(whole)} files entirely skipped ({sum(o for _, o in whole)} fork)'
    if gha:
        print(f'::notice::engine tests: {totals}')
    print(totals)
    print(f'{len(tests)} engine test files, {len(failed)} failed' + (f': {", ".join(failed)}' if failed else ''))
    return 1 if failed else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('command', choices=('list', 'run'))
    ap.add_argument('--logs', type=Path, help='folder for one log per test file')
    ap.add_argument('--gha', action='store_true', help='GitHub Actions error annotations')
    args = ap.parse_args(argv)
    tests, excluded = plan(ROOT)
    for name, why in excluded.items():
        print(f'excluded: {name}: {why}', flush=True)
    if args.command == 'list':
        for name, is_ours in tests:
            print(f'{"fork    " if is_ours else "upstream"} {TESTS}/{name}')
        return 0
    logs = args.logs.resolve() if args.logs else None
    if logs:
        logs.mkdir(parents=True, exist_ok=True)
    return run(tests, ROOT / 'engine', logs, args.gha)


if __name__ == '__main__':
    raise SystemExit(main())
