"""CLI entry-point tests that need no display and no Tkinter import."""

import subprocess
import sys
import unittest

from flatpak_batch_installer.app import run_cli


class CliTest(unittest.TestCase):
    def test_help_guide_runs_without_tkinter(self):
        """CLI mode must not import or need Tkinter (R-06)."""
        code = (
            "import sys\n"
            "sys.modules['tkinter'] = None\n"
            "from flatpak_batch_installer.app import run_cli\n"
            "rc = run_cli(['--help-guide'])\n"
            "raise SystemExit(rc)\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, timeout=30,
            cwd=__file__.rsplit("/tests/", 1)[0],
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("WHAT THIS APP DOES", proc.stdout)

    def test_install_rejects_invalid_id(self):
        import io
        from contextlib import redirect_stderr
        buf = io.StringIO()
        with redirect_stderr(buf):
            code = run_cli(["--install", "; rm -rf ~"])
        self.assertEqual(code, 2)
        self.assertIn("invalid app ID", buf.getvalue())

    def test_no_install_prints_help(self):
        import io
        from contextlib import redirect_stdout
        with redirect_stdout(io.StringIO()):
            self.assertEqual(run_cli([]), 0)


if __name__ == "__main__":
    unittest.main()
