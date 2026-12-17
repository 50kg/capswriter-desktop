"""The launcher keeps overlay/core and the runtime copy identical; the newer file wins."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT/'tools/sync-overlay.ps1'


@unittest.skipUnless(os.name == 'nt', 'Windows PowerShell only')
class OverlaySyncTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='overlay-sync-'))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.overlay = self.root/'overlay/core/client'
        self.runtime = self.root/'CapsWriter/CapsWriter-Offline/core/client'
        for folder in (self.overlay, self.runtime, self.root/'tools', self.root/'部署记录'):
            folder.mkdir(parents=True)
        shutil.copy(SCRIPT, self.root/'tools/sync-overlay.ps1')

    def write(self, path, text, age):
        path.write_text(text, encoding='utf-8')
        stamp = 1_700_000_000 - age
        os.utime(path, (stamp, stamp))

    def run_sync(self, *arguments):
        result = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                                 str(self.root/'tools/sync-overlay.ps1'), *arguments],
                                capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_newer_side_wins_in_both_directions(self):
        self.write(self.overlay/'edited_in_source.py', 'new = 1\n', age=10)
        self.write(self.runtime/'edited_in_source.py', 'old = 1\n', age=500)
        self.write(self.overlay/'edited_in_runtime.py', 'old = 2\n', age=500)
        self.write(self.runtime/'edited_in_runtime.py', 'new = 2\n', age=10)
        self.write(self.overlay/'only_in_source.py', 'added = 3\n', age=10)
        self.write(self.runtime/'upstream_only.py', 'upstream = 4\n', age=10)
        self.run_sync()
        for name, text in (('edited_in_source.py', 'new = 1\n'), ('edited_in_runtime.py', 'new = 2\n'),
                           ('only_in_source.py', 'added = 3\n')):
            self.assertEqual((self.overlay/name).read_text(encoding='utf-8'), text)
            self.assertEqual((self.runtime/name).read_text(encoding='utf-8'), text)
        self.assertFalse((self.overlay/'upstream_only.py').exists())
        self.assertEqual(len((self.root/'部署记录/overlay-sync.log').read_text(encoding='utf-8-sig').splitlines()), 3)

    def test_preview_changes_nothing(self):
        self.write(self.overlay/'a.py', 'new\n', age=10)
        self.write(self.runtime/'a.py', 'old\n', age=500)
        self.run_sync('-Preview')
        self.assertEqual((self.runtime/'a.py').read_text(encoding='utf-8'), 'old\n')

    def test_settings_outside_core_are_left_alone(self):
        (self.root/'overlay/config_client.py').write_text('public = True\n', encoding='utf-8')
        personal = self.root/'CapsWriter/CapsWriter-Offline/config_client.py'
        personal.write_text('personal = True\n', encoding='utf-8')
        self.run_sync()
        self.assertEqual(personal.read_text(encoding='utf-8'), 'personal = True\n')


if __name__ == '__main__':
    unittest.main()
