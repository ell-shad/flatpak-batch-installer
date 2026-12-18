"""Unit tests for flatpak_batch_installer.catalog (headless, stdlib unittest)."""

import os
import tempfile
import unittest

from flatpak_batch_installer.catalog import (
    MAX_SELECTION_BYTES,
    filter_rows,
    is_valid_app_id,
    load_selection,
    paginate,
    parse_remote_ls,
    save_selection,
)
from flatpak_batch_installer.models import App


def make_apps(n=450):
    return [App(app_id=f"org.example.App{i}", name=f"App{i}",
                summary=f"summary {i}") for i in range(n)]


class ParseTest(unittest.TestCase):
    def test_basic(self):
        rows = parse_remote_ls(
            "org.gimp.GIMP\tGIMP\tImage editor\n"
            "org.videolan.VLC\tVLC\tPlayer\n"
        )
        self.assertEqual(rows, [
            App("org.gimp.GIMP", "GIMP", "Image editor", "Graphics"),
            App("org.videolan.VLC", "VLC", "Player", "Other"),
        ])

    def test_skips_blank_and_malformed(self):
        rows = parse_remote_ls("\nbadline-without-tabs\norg.a.B\tB\tS\n")
        self.assertEqual(rows, [App("org.a.B", "B", "S", "Other")])

    def test_missing_summary(self):
        self.assertEqual(parse_remote_ls("org.a.B\tB"),
                         [App("org.a.B", "B", "", "Other")])

    def test_skips_invalid_ids(self):
        rows = parse_remote_ls(
            "--assumeyes\tBad\tS\n"
            "org.a B\tSpace\tS\n"
            "; rm -rf ~\tEvil\tS\n"
            "org.valid.App\tValid\tS\n"
        )
        self.assertEqual([r.app_id for r in rows], ["org.valid.App"])


class AppIdTest(unittest.TestCase):
    def test_valid_and_invalid(self):
        for good in ("org.gimp.GIMP", "io.github.flatpak-batch-installer",
                     "a", "app.1"):
            self.assertTrue(is_valid_app_id(good), good)
        for bad in ("", "--assumeyes", "; rm -rf ~", "-lead",
                    "has space", "org.a\nB", "a" * 256, "tab\tid"):
            self.assertFalse(is_valid_app_id(bad), repr(bad))


class FilterTest(unittest.TestCase):
    def setUp(self):
        self.rows = [App("org.gimp.GIMP", "GIMP", "editor"),
                     App("org.videolan.VLC", "VLC", "player")]

    def test_query_matches_all_fields(self):
        self.assertEqual(len(filter_rows(self.rows, "gimp", set())), 1)
        self.assertEqual(len(filter_rows(self.rows, "vlc", set())), 1)
        self.assertEqual(len(filter_rows(self.rows, "player", set())), 1)
        self.assertEqual(len(filter_rows(self.rows, "", set())), 2)

    def test_status_filters(self):
        installed = {"org.gimp.GIMP"}
        self.assertEqual(
            [a.app_id for a in filter_rows(self.rows, "", installed, "installed")],
            ["org.gimp.GIMP"])
        self.assertEqual(
            [a.app_id for a in filter_rows(self.rows, "", installed, "not-installed")],
            ["org.videolan.VLC"])
        self.assertEqual(
            [a.app_id for a in filter_rows(self.rows, "", installed,
                                           "selected", {"org.videolan.VLC"})],
            ["org.videolan.VLC"])

    def test_model_matches(self):
        self.assertTrue(App("a", "Alpha", "x").matches("ALPHA"))
        self.assertFalse(App("a", "Alpha", "x").matches("zzz"))


class PaginateTest(unittest.TestCase):
    def test_pages(self):
        items = make_apps(450)
        page, total, idx = paginate(items, 0, 200)
        self.assertEqual((len(page), total, idx), (200, 3, 0))
        page, total, idx = paginate(items, 2, 200)
        self.assertEqual(len(page), 50)
        self.assertEqual(page[0].app_id, "org.example.App400")

    def test_clamps(self):
        items = make_apps(450)
        self.assertEqual(paginate(items, 99, 200)[2], 2)
        self.assertEqual(paginate(items, -5, 200)[2], 0)

    def test_empty(self):
        self.assertEqual(paginate([], 0, 200), ([], 0, 0))


class SelectionFileTest(unittest.TestCase):
    def test_round_trip_dedupes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sel.txt")
            save_selection(["b", "a", "a", "  "], path)
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "b\na\n")
            ids, skipped = load_selection(path)
            self.assertEqual(ids, ["b", "a"])
            self.assertEqual(skipped, 0)

    def test_comments_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sel.txt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("# comment\norg.a.B\n\norg.c.D\n")
            ids, skipped = load_selection(path)
            self.assertEqual(ids, ["org.a.B", "org.c.D"])
            self.assertEqual(skipped, 0)

    def test_load_drops_malformed_ids(self):
        """Entries that look like shell-injection or flags are dropped."""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sel.txt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(
                    "--assumeyes\n"
                    "; rm -rf ~\n"
                    "\n"
                    "org.valid.App\n"
                    "another.valid.ID\n"
                )
            result, skipped = load_selection(path)
            self.assertNotIn("--assumeyes", result)
            self.assertNotIn("; rm -rf ~", result)
            self.assertEqual(result, ["org.valid.App", "another.valid.ID"])
            self.assertEqual(skipped, 2)

    def test_save_load_json_round_trip(self):
        """Saving to .json and loading it back returns identical IDs."""
        import json as _json
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sel.json")
            ids_in = ["org.a.B", "org.c.D"]
            save_selection(ids_in, path)
            # Confirm the file is valid JSON
            with open(path, encoding="utf-8") as fh:
                data = _json.loads(fh.read())
            self.assertIsInstance(data, list)
            ids_out, skipped = load_selection(path)
            self.assertEqual(ids_out, ids_in)
            self.assertEqual(skipped, 0)

    def test_load_json_drops_invalid(self):
        """JSON entries that fail ID validation are dropped."""
        import json as _json
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sel.json")
            with open(path, "w", encoding="utf-8") as fh:
                _json.dump(["org.a.B", "--bad", ""], fh)
            ids, skipped = load_selection(path)
            self.assertEqual(ids, ["org.a.B"])
            self.assertGreater(skipped, 0)
            self.assertNotIn("--bad", ids)
            self.assertNotIn("", ids)

    def test_load_json_counts_non_string_entries(self):
        import json as _json
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sel.json")
            with open(path, "w", encoding="utf-8") as fh:
                _json.dump(["org.a.B", 5, None, {"x": 1}, 3.5], fh)
            ids, skipped = load_selection(path)
            self.assertEqual(ids, ["org.a.B"])
            self.assertEqual(skipped, 4)

    def test_load_malformed_json_raises_readable_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "broken.json")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("[\"org.a.B\", \"org.c.D\"")
            with self.assertRaises(ValueError) as ctx:
                load_selection(path)
            self.assertIn("Invalid JSON", str(ctx.exception))
            self.assertIn("line", str(ctx.exception))

    def test_load_truncated_json_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "trunc.json")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("[\"org.a")
            with self.assertRaises(ValueError):
                load_selection(path)

    def test_load_wrong_root_type_raises(self):
        import json as _json
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "obj.json")
            with open(path, "w", encoding="utf-8") as fh:
                _json.dump({"not": "a list"}, fh)
            with self.assertRaises(ValueError):
                load_selection(path)

    def test_load_versioned_object(self):
        import json as _json
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sel.json")
            with open(path, "w", encoding="utf-8") as fh:
                _json.dump({"schema": 1, "apps": ["org.a.B", "org.c.D"]}, fh)
            ids, skipped = load_selection(path)
            self.assertEqual(ids, ["org.a.B", "org.c.D"])
            self.assertEqual(skipped, 0)

    def test_load_rejects_oversized_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "big.txt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("a" * (MAX_SELECTION_BYTES + 1))
            with self.assertRaises(ValueError):
                load_selection(path)

    def test_save_is_atomic_and_leaves_no_temp_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sel.json")
            save_selection(["org.a.B", "org.a.B"], path)
            self.assertEqual(sorted(os.listdir(tmp)), ["sel.json"])


if __name__ == "__main__":
    unittest.main()
