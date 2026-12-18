"""Safe wrappers around the ``flatpak`` CLI.

All Flatpak interaction goes through this module so output parsing and
error diagnosis live in one place. Nothing here depends on the GUI, which
keeps these helpers usable from the CLI and unit-testable headless.
"""

import os
import subprocess

from .catalog import is_valid_app_id, parse_remote_ls
from .config import REMOTE
from .models import App


def _clean_env() -> dict:
    """Environment that keeps Flatpak output parseable and English."""
    env = dict(os.environ)
    env["LC_ALL"] = "C.UTF-8"
    return env


def scope_args(scope: str) -> list:
    """Return the flatpak scope flag list for ``"user"`` or ``"system"``.

    An explicit scope is required: when Flathub exists in both
    installations a bare ``flatpak remote-ls flathub`` prompts
    interactively instead of listing.
    """
    if scope == "user":
        return ["--user"]
    if scope == "system":
        return ["--system"]
    raise ValueError(f"unknown scope: {scope!r} (expected 'user' or 'system')")


def run_flatpak(args: list, timeout: int = 120):
    """Run a flatpak command, returning a CompletedProcess-like result.

    Never raises FileNotFoundError: a missing executable is reported as
    returncode 127 with an explanatory stderr.
    """
    try:
        return subprocess.run(
            ["flatpak", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_clean_env(),
        )
    except FileNotFoundError:
        return subprocess.CompletedProcess(
            args=["flatpak", *args],
            returncode=127,
            stdout="",
            stderr="flatpak executable not found. Install Flatpak first.",
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            args=["flatpak", *args],
            returncode=124,
            stdout="",
            stderr="flatpak command timed out.",
        )


def diagnose_catalog_error(stderr: str, scope: str, remote: str = REMOTE) -> str:
    """Map a failed ``remote-ls`` stderr to a user-friendly message."""
    err = (stderr or "").strip()
    low = err.lower()
    scope_flag = "--user " if scope == "user" else ""
    update_hint = f"flatpak {scope_flag}update --appstream {remote}".replace("  ", " ")
    if "not found" in low and "remote" in low:
        return (
            f"Remote '{remote}' not found for scope '{scope}'.\n"
            f"Add it with:\n  flatpak {scope_flag}remote-add --if-not-exists "
            f"{remote} https://dl.flathub.org/repo/flathub.flatpakrepo\n"
            f"Then refresh metadata:\n  {update_hint}\n"
            f"Details: {err}"
        )
    if "multiple installations" in low or "found in multiple" in low:
        return (
            "Flatpak found the remote in multiple installations.\n"
            "Pick an explicit scope (User or System) and reload.\n"
            f"Details: {err}"
        )
    if "no such" in low or "no remote" in low:
        return f"Remote error: {err}\nHint: run `{update_hint}` first."
    if "network" in low or "couldn't resolve" in low or "connection" in low:
        return f"Network error while loading catalog: {err}"
    if "permission" in low or "denied" in low:
        return (
            f"Permission denied: {err}\n"
            "Hint: switch Install scope to 'User' to avoid needing root."
        )
    base = err or "flatpak remote-ls failed with no error message."
    return (
        f"{base}\n"
        f"Hint: run `{update_hint}` first.\n"
        "For system metadata the update may need root/sudo."
    )


def load_catalog(scope: str, remote: str = REMOTE, timeout: int = 180):
    """Load catalog entries. Returns ``(list[App], error_message | None)``."""
    try:
        sargs = scope_args(scope)
    except ValueError as exc:
        return [], str(exc)
    result = run_flatpak(
        [*sargs, "remote-ls", remote, "--app",
         "--columns=application,name,description"],
        timeout=timeout,
    )
    if result.returncode != 0:
        return [], diagnose_catalog_error(result.stderr, scope, remote)
    rows = parse_remote_ls(result.stdout)
    if not rows:
        err = (result.stderr.strip() if result.stderr else "") or \
            "Catalog is empty. AppStream metadata may be missing.\n" \
            f"Try: flatpak {'--user ' if scope == 'user' else ''}" \
            f"update --appstream {remote}"
        return [], err
    return rows, None


def get_installed(scope: str, timeout: int = 60):
    """Return ``(set_of_app_ids, error | None)`` for one scope."""
    try:
        sargs = scope_args(scope)
    except ValueError as exc:
        return set(), str(exc)
    result = run_flatpak(
        [*sargs, "list", "--app", "--columns=application"], timeout=timeout)
    if result.returncode != 0:
        return set(), (result.stderr.strip() or "flatpak list failed.")
    ids = {ln.strip() for ln in result.stdout.splitlines()
           if is_valid_app_id(ln.strip())}
    return ids, None


def get_installed_union(timeout: int = 60):
    """Installed apps across both scopes. Returns ``(set, {scope: error})``."""
    installed = set()
    errors = {}
    for scope in ("user", "system"):
        ids, err = get_installed(scope, timeout=timeout)
        installed |= ids
        if err:
            errors[scope] = err
    return installed, errors


def build_install_cmd(scope: str, remote: str, app_ids: list) -> list:
    """Build a single batch ``flatpak install`` command.

    Every app ID is validated; invalid IDs raise ``ValueError``.
    Duplicates are removed (order kept); empty IDs are dropped.
    """
    if not is_valid_app_id(remote):
        raise ValueError(f"invalid remote name: {remote!r}")
    seen = set()
    unique = []
    for app_id in app_ids:
        if app_id == "":
            continue
        if not is_valid_app_id(app_id):
            raise ValueError(f"invalid app ID: {app_id!r}")
        if app_id not in seen:
            seen.add(app_id)
            unique.append(app_id)
    return [
        "flatpak", *scope_args(scope), "install",
        "--assumeyes", "--noninteractive", "--", remote, *unique,
    ]


def get_installed_details(
    scope: str, timeout: int = 60,
) -> tuple[list[dict], str | None]:
    """Return detailed installed-app rows for one scope.

    Calls ``flatpak list --app --columns=application,name,version,origin``
    and parses the tab-separated output into a list of dicts with keys
    ``app_id``, ``name``, ``version``, ``origin``.

    Returns ``(rows, None)`` on success and ``([], error_str)`` on failure.
    """
    try:
        sargs = scope_args(scope)
    except ValueError as exc:
        return [], str(exc)
    result = run_flatpak(
        [*sargs, "list", "--app",
         "--columns=application,name,version,origin,arch,branch"],
        timeout=timeout,
    )
    if result.returncode != 0:
        return [], (result.stderr.strip() or "flatpak list failed.")
    rows: list[dict] = []
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t", 5)
        app_id = parts[0].strip() if len(parts) > 0 else ""
        if not is_valid_app_id(app_id):
            continue
        rows.append({
            "app_id": app_id,
            "name":   parts[1].strip() if len(parts) > 1 else "",
            "version": parts[2].strip() if len(parts) > 2 else "",
            "origin":  parts[3].strip() if len(parts) > 3 else "",
            "arch":    parts[4].strip() if len(parts) > 4 else "",
            "branch":  parts[5].strip() if len(parts) > 5 else "",
        })
    return rows, None


def build_uninstall_cmd(scope: str, app_ids: list[str]) -> list[str]:
    """Build a batch ``flatpak uninstall`` command.

    Every app ID is validated; invalid IDs raise ``ValueError``.
    Duplicates are removed (order kept); empty IDs are dropped.
    App data is preserved: ``--delete-data`` is never added.
    """
    seen: set[str] = set()
    unique: list[str] = []
    for app_id in app_ids:
        if app_id == "":
            continue
        if not is_valid_app_id(app_id):
            raise ValueError(f"invalid app ID: {app_id!r}")
        if app_id not in seen:
            seen.add(app_id)
            unique.append(app_id)
    return [
        "flatpak", *scope_args(scope), "uninstall",
        "--assumeyes", "--noninteractive", "--", *unique,
    ]


def run_update_all(scope: str, on_line, timeout: float | None = None,
                   cancel_event=None) -> int:
    """Run ``flatpak update --noninteractive --assumeyes`` for *scope*.

    Streams output to ``on_line`` live and returns the exit code.
    No hard timeout by default; pass ``cancel_event`` to stop it.
    """
    from .installer import stream_command  # avoid circular at module level
    try:
        sargs = scope_args(scope)
    except ValueError as exc:
        on_line(f"ERROR: {exc}")
        return 1
    return stream_command(
        ["flatpak", *sargs, "update", "--noninteractive", "--assumeyes"],
        on_line,
        timeout=timeout,
        cancel_event=cancel_event,
    )


__all__ = [
    "App",
    "build_install_cmd",
    "build_uninstall_cmd",
    "diagnose_catalog_error",
    "get_installed",
    "get_installed_details",
    "get_installed_union",
    "load_catalog",
    "run_flatpak",
    "run_update_all",
    "scope_args",
]
