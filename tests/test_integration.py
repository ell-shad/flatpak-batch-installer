"""End-to-end tests with a fake ``flatpak`` executable on PATH (headless)."""

import os
import stat
import tempfile
import unittest


FAKE_FLATPAK = r'''#!/usr/bin/env python3
import os
import sys

args = sys.argv[1:]
log = os.environ.get("FAKE_FLATPAK_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(" ".join(args) + "\n")

if "remote-ls" in args:
    print("org.gimp.GIMP\tGIMP\tImage editor")
    print("org.videolan.VLC\tVLC\tVideo player")
    print("--evil.Remote\tBad\tSkipped row")
elif "list" in args:
    if "--columns=application,name,version,origin,arch,branch" in " ".join(args):
        print("org.gimp.GIMP\tGIMP\t2.10\tflathub\tx86_64\tstable")
    else:
        print("org.gimp.GIMP")
else:
    print("ok")
'''


class FakeFlatpakTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        bin_dir = self.tmp.name
        self.log_path = os.path.join(bin_dir, "calls.log")
        fake = os.path.join(bin_dir, "flatpak")
        with open(fake, "w", encoding="utf-8") as fh:
            fh.write(FAKE_FLATPAK)
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
        self._old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = bin_dir + os.pathsep + self._old_path
        self._old_log = os.environ.get("FAKE_FLATPAK_LOG")
        os.environ["FAKE_FLATPAK_LOG"] = self.log_path

    def tearDown(self):
        os.environ["PATH"] = self._old_path
        if self._old_log is None:
            os.environ.pop("FAKE_FLATPAK_LOG", None)
        else:
            os.environ["FAKE_FLATPAK_LOG"] = self._old_log
        self.tmp.cleanup()

    def _calls(self):
        if not os.path.exists(self.log_path):
            return []
        with open(self.log_path, encoding="utf-8") as fh:
            return [line.strip() for line in fh if line.strip()]

    def test_catalog_parses_and_drops_invalid_rows(self):
        from flatpak_batch_installer.flatpak import load_catalog
        rows, err = load_catalog("user")
        self.assertIsNone(err)
        self.assertEqual([r.app_id for r in rows],
                         ["org.gimp.GIMP", "org.videolan.VLC"])
        calls = self._calls()
        self.assertTrue(calls)
        self.assertTrue(calls[0].startswith("--user remote-ls flathub"))

    def test_installed_details_include_scope_inputs(self):
        from flatpak_batch_installer.flatpak import get_installed_details
        rows, err = get_installed_details("system")
        self.assertIsNone(err)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["app_id"], "org.gimp.GIMP")
        self.assertEqual(rows[0]["arch"], "x86_64")
        self.assertEqual(rows[0]["branch"], "stable")
        self.assertIn("--system", self._calls()[0])

    def test_stream_command_runs_fake_flatpak(self):
        from flatpak_batch_installer.installer import stream_command
        lines = []
        rc = stream_command(["flatpak", "--user", "install",
                             "--assumeyes", "--noninteractive", "--",
                             "flathub", "org.gimp.GIMP"], lines.append)
        self.assertEqual(rc, 0)
        self.assertEqual(lines, ["ok"])

    def test_missing_executable_is_reported(self):
        from flatpak_batch_installer.flatpak import get_installed
        os.environ["PATH"] = self.tmp.name + "/empty"
        os.makedirs(os.environ["PATH"], exist_ok=True)
        ids, err = get_installed("user")
        self.assertEqual(ids, set())
        self.assertIsNotNone(err)
        self.assertIn("not found", err.lower())


if __name__ == "__main__":
    unittest.main()
