"""Unit tests for flatpak_batch_installer.installer.stream_command.

These tests spawn real short-lived Python child processes instead of
mocking Popen, so streaming timing, timeout and cancellation are verified
against a real process group (no flatpak installation needed).
"""

import sys
import threading
import time
import unittest

from flatpak_batch_installer.installer import stream_command


PY = sys.executable


class StreamCommandTest(unittest.TestCase):
    def test_success_streams_each_line(self):
        lines = []
        rc = stream_command(
            [PY, "-u", "-c",
             "print('line1'); print('line2')"],
            on_line=lines.append,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(lines, ["line1", "line2"])

    def test_returns_child_exit_code(self):
        lines = []
        rc = stream_command(
            [PY, "-u", "-c", "print('out'); raise SystemExit(3)"],
            on_line=lines.append,
        )
        self.assertEqual(rc, 3)
        self.assertIn("out", lines)

    def test_output_arrives_before_process_exit(self):
        """stream_command must not buffer output until exit (B1/R-05)."""
        stamps = []

        def on_line(line):
            stamps.append((line, time.monotonic()))

        start = time.monotonic()
        rc = stream_command(
            [PY, "-u", "-c",
             "import time; print('first', flush=True); time.sleep(0.5); "
             "print('second', flush=True)"],
            on_line=on_line,
        )
        elapsed = time.monotonic() - start
        self.assertEqual(rc, 0)
        self.assertEqual([line for line, _ in stamps], ["first", "second"])
        first_at = stamps[0][1] - start
        self.assertLess(first_at, elapsed - 0.2,
                        f"first line arrived at {first_at:.3f}s of "
                        f"{elapsed:.3f}s total")

    def test_timeout_kills_child_and_returns_124(self):
        lines = []
        start = time.monotonic()
        rc = stream_command(
            [PY, "-u", "-c", "import time; time.sleep(10)"],
            on_line=lines.append,
            timeout=0.3,
            grace=0.2,
        )
        elapsed = time.monotonic() - start
        self.assertEqual(rc, 124)
        self.assertLess(elapsed, 4.0)
        self.assertTrue(any("timed out" in line.lower() for line in lines))

    def test_cancel_event_terminates_child_and_returns_130(self):
        lines = []
        cancel = threading.Event()
        threading.Timer(0.15, cancel.set).start()
        start = time.monotonic()
        rc = stream_command(
            [PY, "-u", "-c", "import time; time.sleep(10)"],
            on_line=lines.append,
            cancel_event=cancel,
            grace=0.2,
        )
        elapsed = time.monotonic() - start
        self.assertEqual(rc, 130)
        self.assertLess(elapsed, 4.0)
        self.assertTrue(any("cancelled" in line.lower() for line in lines))

    def test_nonexistent_executable_returns_127(self):
        lines = []
        rc = stream_command(
            ["/definitely/not/a/real/flatpak-binary"], on_line=lines.append)
        self.assertEqual(127, rc)
        self.assertTrue(any("not found" in line.lower() for line in lines))


if __name__ == "__main__":
    unittest.main()
