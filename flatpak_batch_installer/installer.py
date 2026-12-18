"""Batch runner with live streamed output, timeout and cancellation."""

import os
import signal
import subprocess
import threading
import time


def _terminate_process_group(proc, grace: float = 5.0) -> None:
    """Terminate the child process group: SIGTERM, wait, then SIGKILL."""
    def _signal(sig):
        try:
            os.killpg(os.getpgid(proc.pid), sig)
        except (OSError, ProcessLookupError, PermissionError):
            try:
                proc.terminate() if sig != signal.SIGKILL else proc.kill()
            except OSError:
                pass

    _signal(signal.SIGTERM)
    deadline = time.monotonic() + max(0.0, grace)
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.05)
    _signal(signal.SIGKILL)


def stream_command(cmd: list, on_line, timeout: float | None = None,
                   cancel_event: threading.Event | None = None,
                   grace: float = 5.0) -> int:
    """Run ``cmd``, calling ``on_line(str)`` live for each output line.

    stdout and stderr are merged (Flatpak progress goes to stdout) and
    delivered while the command is still running. Output is not buffered
    in memory.

    ``timeout`` is a hard limit in seconds (``None`` = no hard limit;
    installs/updates are cancellation-driven). When the deadline passes,
    the process group gets SIGTERM, a ``grace`` second wait, then SIGKILL.
    ``cancel_event`` requests the same termination immediately.

    Returns the process exit code; 127 if the executable is missing;
    124 on timeout; 130 when cancelled.
    """
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            start_new_session=True,
        )
    except FileNotFoundError:
        on_line("ERROR: flatpak executable not found.")
        return 127

    def _reader():
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    on_line(line.rstrip("\r\n"))
        except (OSError, ValueError):
            pass

    reader = threading.Thread(target=_reader, daemon=True)
    reader.start()

    timed_out = False
    cancelled = False
    deadline = (time.monotonic() + timeout) if timeout is not None else None

    while proc.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break
        if deadline is not None and time.monotonic() >= deadline:
            timed_out = True
            break
        time.sleep(0.05)

    if timed_out or cancelled:
        _terminate_process_group(proc, grace)
        try:
            proc.wait(timeout=max(0.1, grace) + 1.0)
        except subprocess.TimeoutExpired:
            pass

    reader.join(timeout=max(0.1, grace) + 2.0)
    try:
        if proc.stdout is not None:
            proc.stdout.close()
    except (OSError, ValueError):
        pass

    if timed_out:
        on_line(f"ERROR: command timed out after {timeout}s.")
        return 124
    if cancelled:
        on_line("Cancelled by user.")
        return 130
    code = proc.returncode
    return code if code is not None else 1


__all__ = ["stream_command"]
