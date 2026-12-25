"""The macOS jobs that check a change run only when the repository variable MAC_CI is 1 (AGENTS.md, "No macOS CI in this fork").
The public pre-release engine-experimental is published only when PUBLISH_EXPERIMENTAL is 1 (AGENTS.md, "No experimental engine channel in this fork").
An update from NX2Apple can add a job or rewrite an if: this fails when a macOS job or that publication runs again without its switch."""
import re
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[2] / '.github/workflows'
SWITCH = "vars.MAC_CI == '1' &&"
PUBLISH_SWITCH = "vars.PUBLISH_EXPERIMENTAL == '1' &&"
NEEDS_A_SWITCHED_JOB = {('build-mac-app.yml', 'icon'), ('build-mac-app.yml', 'build')}   # skipped with icon-cache, which has the switch
NO_CHECK = {('build-qt.yml', 'shell-template'), ('sync-upstream.yml', 'sync')}   # a release build on a tag, the nightly engine bump


def jobs(text):
    """{job name: its lines} of a workflow, without a YAML parser: jobs are the keys with two spaces under `jobs:`"""
    out, name = {}, None
    for line in text.split('\njobs:\n', 1)[1].splitlines():
        if m := re.match(r'  ([\w-]+):', line): name = m[1]; out[name] = []
        elif name: out[name].append(line)
    return out


class MacCiSwitch(unittest.TestCase):
    def setUp(self):
        self.jobs = {(p.name, n): lines for p in sorted(WORKFLOWS.glob('*.yml')) for n, lines in jobs(p.read_text(encoding='utf-8')).items()}

    def condition(self, key):
        return next((line.strip() for line in self.jobs[key] if line.startswith('    if:')), '')

    def test_every_macos_job_that_checks_a_change_has_the_switch(self):
        mac = {k for k, lines in self.jobs.items() if any(re.match(r'    runs-on: (xcode|macos)', line) for line in lines)}
        self.assertLessEqual(NEEDS_A_SWITCHED_JOB | NO_CHECK, mac)
        for key in sorted(mac - NEEDS_A_SWITCHED_JOB - NO_CHECK):
            with self.subTest(job=key):
                self.assertRegex(self.condition(key), r"^if: \$\{\{ vars\.MAC_CI == '1' (&&|\}\})")

    def test_the_app_build_is_skipped_with_the_icon_cache(self):
        self.assertIn(SWITCH, self.condition(('build-mac-app.yml', 'icon-cache')))
        self.assertIn('    needs: icon-cache', self.jobs['build-mac-app.yml', 'icon'])
        self.assertNotRegex(self.condition(('build-mac-app.yml', 'icon')), r'always\(|cancelled\(|failure\(')   # so a skipped need skips it
        self.assertIn("needs.icon-cache.result == 'success'", self.condition(('build-mac-app.yml', 'build')))

    def test_the_linux_jobs_do_not_depend_on_the_switch(self):
        for key, lines in self.jobs.items():
            if key == ('build-mac-app.yml', 'icon-cache') or not any(line.startswith('    runs-on: ubuntu') for line in lines): continue
            with self.subTest(job=key): self.assertNotIn('MAC_CI', self.condition(key))

    def block_condition(self, key):
        """the whole if: of a job on one line, for a `>-` block too"""
        lines = self.jobs[key]
        start = next((i for i, line in enumerate(lines) if line.startswith('    if:')), None)
        if start is None: return ''
        parts = [lines[start].split('if:', 1)[1].strip().removeprefix('>-')]
        for line in lines[start + 1:]:
            if line.strip() and not line.startswith('      '): break
            parts.append(line.strip())
        return ' '.join(parts).strip()

    def test_the_experimental_engine_is_published_only_with_its_switch(self):
        publishers = {k for k, lines in self.jobs.items() if any('engine-experimental' in line or '--channel experimental' in line for line in lines)}
        self.assertIn(('sync-upstream.yml', 'publish-experimental'), publishers)
        for key in sorted(publishers):
            with self.subTest(job=key):
                condition = self.block_condition(key)
                self.assertTrue(condition.startswith(PUBLISH_SWITCH), condition)
                self.assertNotIn('MAC_CI', condition)
                while '(' in condition: condition, n = re.subn(r'\([^()]*\)', '', condition); self.assertTrue(n, 'unbalanced parentheses')
                self.assertNotIn('||', condition)   # a top-level || would get around the switch


if __name__ == '__main__':
    unittest.main()
