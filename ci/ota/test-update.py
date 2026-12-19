"""Exercise the actual offline writer against disposable regular files."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


class OfflineUpdate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        script = Path(__file__).with_name("apply.sh").read_text()
        # Replace only the device preflight and block-device cache flush.
        funcs = script[script.index("verify()"):script.index("umask 077")]
        steps = script[script.index("read -r system_hash"):]
        self.script = (
            'set -eu\nsystem=system.test\nboot=boot.test\n'
            'blockdev() { :; }\nsync() { :; }\n' +
            funcs.replace('"0:$2"', f'"{os.getuid()}:$2"') +
            steps.replace("3758096384", "2097152").replace("57671680", "1048576")
        )
        self.assertNotIn("/dev/", self.script)
        self.system = b"S" * 2097152
        self.boot = b"B" * 1048576
        for path, data in [("ubuntu.img", self.system), ("boot.img", self.boot),
                           ("system.test", b"old system"), ("boot.test", b"old boot")]:
            (self.root / path).write_bytes(data)
        (self.root / "hashes").write_text(" ".join(
            hashlib.sha256(data).hexdigest() for data in (self.system, self.boot)) + "\n")
        (self.root / "pending").touch()

    def apply(self, script=None):
        return subprocess.run(["sh", "-s"], cwd=self.root, text=True,
                              input=script or self.script, capture_output=True)

    def test_bad_boot_aborts_before_system(self):
        (self.root / "boot.img").write_bytes(b"X" * len(self.boot))
        self.assertNotEqual(self.apply().returncode, 0)
        self.assertEqual((self.root / "system.test").read_bytes(), b"old system")
        self.assertTrue((self.root / "pending").exists())

    def test_failed_readback_preserves_boot_and_retry(self):
        result = self.apply(self.script.replace("blockdev() { :;", 'blockdev() { echo bad > "$2";'))
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.root / "applying").exists())
        self.assertEqual((self.root / "boot.test").read_bytes(), b"old boot")
        result = self.apply()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "system.test").read_bytes(), self.system)
        self.assertEqual((self.root / "boot.test").read_bytes(), self.boot)
        self.assertTrue((self.root / "complete").exists())
        self.assertFalse((self.root / "ubuntu.img").exists())


if __name__ == "__main__":
    unittest.main()
