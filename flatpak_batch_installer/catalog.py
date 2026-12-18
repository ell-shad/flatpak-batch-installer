"""Catalog parsing, filtering, pagination and selection persistence."""

import json
import math
import os
import re
import tempfile

from .models import App

# Valid Flatpak app-ID pattern: starts with an alphanumeric character, then
# allows alphanumeric, dot, underscore, or hyphen characters.
_APP_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*$')

#: Maximum accepted length of one app ID.
MAX_APP_ID_LENGTH = 255

#: Maximum accepted selection file size (bytes) and entry count.
MAX_SELECTION_BYTES = 1024 * 1024
MAX_SELECTION_ENTRIES = 10000

#: Map of app-ID prefixes to human-readable category names.
#: NOTE: prefix guessing is legacy behaviour kept for Python parity; the
#: Rust rewrite uses authoritative AppStream categories.
CATEGORY_MAP: dict[str, str] = {
    "org.gnome.": "GNOME",
    "org.kde.": "KDE",
    "com.valvesoftware.": "Gaming",
    "org.libreoffice.": "Office",
    "org.mozilla.": "Internet",
    "com.google.": "Internet",
    "org.gimp.": "Graphics",
    "org.inkscape.": "Graphics",
    "org.audacityteam.": "Audio",
    "net.lutris.": "Gaming",
}


def is_valid_app_id(app_id: str) -> bool:
    """Return True when ``app_id`` is an acceptable Flatpak app ID."""
    if not isinstance(app_id, str) or not app_id:
        return False
    if len(app_id) > MAX_APP_ID_LENGTH:
        return False
    return bool(_APP_ID_RE.match(app_id))


def _categorize(app_id: str) -> str:
    """Return a category name for an app ID, or 'Other'."""
    for prefix, category in CATEGORY_MAP.items():
        if app_id.startswith(prefix):
            return category
    return "Other"


def parse_remote_ls(output: str) -> list[App]:
    """Parse ``flatpak remote-ls --columns=application,name,description``.

    Rows with invalid app IDs are skipped (same validation as selection
    import and command builders).
    """
    rows = []
    for line in output.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t", 2)
        if len(parts) < 2:
            continue
        app_id = parts[0].strip()
        name = parts[1].strip() if len(parts) > 1 else ""
        summary = parts[2].strip() if len(parts) > 2 else ""
        if is_valid_app_id(app_id):
            rows.append(App(app_id=app_id, name=name, summary=summary,
                            category=_categorize(app_id)))
    return rows


def filter_rows(
    rows: list[App],
    query: str,
    installed: set[str] | None = None,
    status_filter: str = "all",
    selected: set[str] | None = None,
    category: str | None = None,
) -> list[App]:
    """Filter catalog rows.

    ``status_filter`` is one of ``all`` | ``installed`` | ``not-installed``
    | ``selected``. ``installed``/``selected`` are sets of app IDs.
    ``category`` when set to a non-None string filters to that category only.
    """
    query = (query or "")[:200]
    out = []
    for app in rows:
        if status_filter == "installed" and (
                installed is None or app.app_id not in installed):
            continue
        if status_filter == "not-installed" and (
                installed is not None and app.app_id in installed):
            continue
        if status_filter == "selected" and (
                selected is None or app.app_id not in selected):
            continue
        if category is not None and app.category != category:
            continue
        if not app.matches(query):
            continue
        out.append(app)
    return out


def paginate(
    items: list,
    page: int,
    page_size: int,
) -> tuple[list, int, int]:
    """Slice items into pages. Returns ``(page_items, total_pages, page)``.

    Out-of-range pages are clamped to the nearest valid page.
    """
    size = max(1, int(page_size or 1))
    items = list(items)
    if not items:
        return [], 0, 0
    total_pages = math.ceil(len(items) / size)
    clamped = max(0, min(int(page), total_pages - 1))
    start = clamped * size
    return items[start:start + size], total_pages, clamped


def _atomic_write(path: str, text: str) -> None:
    """Write ``text`` to ``path`` atomically (temp file + replace)."""
    directory = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".fbi-", suffix=".tmp",
                                    dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def save_selection(app_ids: list[str], path: str) -> None:
    """Save app IDs atomically to a file (plain text or JSON array).

    If *path* ends with ``.json``, writes a JSON array; otherwise writes
    plain text (one ID per line). Blank/whitespace-only entries and
    duplicates are skipped; first-occurrence order is preserved.
    """
    seen: set[str] = set()
    unique: list[str] = []
    for app_id in app_ids:
        stripped = (app_id or "").strip()
        if stripped and stripped not in seen:
            seen.add(stripped)
            unique.append(stripped)

    if path.lower().endswith(".json"):
        text = json.dumps(unique, indent=2) + "\n"
    else:
        text = "".join(app_id + "\n" for app_id in unique)
    _atomic_write(path, text)


def load_selection(path: str) -> tuple[list[str], int]:
    """Load app IDs from a file (plain text or JSON).

    JSON files may contain the legacy array of strings or a versioned
    object ``{"schema": 1, "apps": [...]}``. Every non-string entry is
    counted as skipped. Malformed JSON and wrong root types raise
    ``ValueError`` with a readable message.

    For plain-text files blank lines and ``#`` comments are ignored.

    Duplicates are removed, order is kept. Entries that do not match the
    Flatpak app-ID pattern are dropped and counted in ``skipped``.

    Returns a ``(ids, skipped_count)`` tuple.
    """
    try:
        size = os.path.getsize(path)
    except OSError:
        raise
    if size > MAX_SELECTION_BYTES:
        raise ValueError(
            f"Selection file is too large ({size} bytes; limit "
            f"{MAX_SELECTION_BYTES}).")

    skipped = 0
    if path.lower().endswith(".json"):
        with open(path, "r", encoding="utf-8") as fh:
            try:
                data = json.loads(fh.read())
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"Invalid JSON selection file: {exc.msg} "
                    f"(line {exc.lineno}, column {exc.colno})") from exc
        if isinstance(data, list):
            items = data
        elif (isinstance(data, dict) and isinstance(data.get("apps"), list)
              and data.get("schema") == 1):
            items = data["apps"]
        else:
            raise ValueError(
                "JSON selection file must contain an array of app IDs or "
                "an object {\"schema\": 1, \"apps\": [...]}.")
        raw: list[str] = []
        for item in items:
            if isinstance(item, str):
                raw.append(item)
            else:
                skipped += 1
    else:
        with open(path, "r", encoding="utf-8") as fh:
            raw = [ln.strip() for ln in fh
                   if ln.strip() and not ln.startswith("#")]

    seen: set[str] = set()
    unique: list[str] = []
    entries_seen = 0
    for app_id in raw:
        entries_seen += 1
        if entries_seen > MAX_SELECTION_ENTRIES:
            raise ValueError(
                f"Selection file has more than {MAX_SELECTION_ENTRIES} "
                "entries.")
        app_id = app_id.strip()
        if not app_id or not is_valid_app_id(app_id):
            skipped += 1
            continue
        if app_id not in seen:
            seen.add(app_id)
            unique.append(app_id)
    return unique, skipped


__all__ = [
    "CATEGORY_MAP",
    "MAX_APP_ID_LENGTH",
    "MAX_SELECTION_BYTES",
    "MAX_SELECTION_ENTRIES",
    "filter_rows",
    "is_valid_app_id",
    "load_selection",
    "paginate",
    "parse_remote_ls",
    "save_selection",
]
