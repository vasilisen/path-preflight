import os
import unittest
from unittest import mock

from helpers import TempTreeTest, make_junction

from path_preflight import InputError, scanner
from path_preflight.fsutil import WINDOWS


class ListParserTests(TempTreeTest):
    def parse(self, content: str | bytes, *patterns: str) -> dict[str, str]:
        path = self.scratch(f"list-{len(os.listdir(self.base))}.txt", content)
        result = scanner.read_list(path, patterns)
        return {
            "/".join(e.parts): ("excluded " if e.excluded else "") + e.kind for e in result.entries
        }

    def test_parents_folders_duplicates_and_blank_lines(self) -> None:
        found = self.parse("a/b/c\n\nd/\nx\nx/y\nx\na/b/c\ne/f/\n")
        self.assertEqual(
            found,
            {
                "a": "dir",
                "a/b": "dir",
                "a/b/c": "file",
                "d": "dir",
                "x": "dir",
                "x/y": "file",
                "e": "dir",
                "e/f": "dir",
            },
        )

    def test_bom_crlf_spaces_backslash_and_lone_carriage_return(self) -> None:
        found = self.parse(b"\xef\xbb\xbf lead \r\na\\b\r\nc\rd\r\nlast")
        self.assertEqual(sorted(found), sorted([" lead ", "a\\b", "c\rd", "last"]))

    def test_unicode_line_separators_are_part_of_the_name(self) -> None:
        self.assertEqual(list(self.parse("a\u2028b\x0cc\n")), ["a\u2028b\x0cc"])

    def test_invalid_segments_report_the_line(self) -> None:
        for bad in ("/abs", "a//b", "./a", "a/..", "..", "a//", "/"):
            with self.subTest(bad), self.assertRaisesRegex(InputError, "line 3:"):
                self.parse(f"ok\n\n{bad}\n")

    def test_exclusions_stop_at_the_excluded_name(self) -> None:
        found = self.parse(".git/config\nbuild/out/x\nkeep\n", "bu*")
        self.assertEqual(found, {".git": "excluded dir", "build": "excluded dir", "keep": "file"})

    def test_exclude_is_case_sensitive(self) -> None:
        self.assertEqual(self.parse("Build\n", "build"), {"Build": "file"})

    def test_entry_limit(self) -> None:
        with mock.patch.object(scanner, "ENTRY_LIMIT", 2):
            self.assertEqual(len(self.parse("a\nb\n")), 2)
            with self.assertRaisesRegex(InputError, "more than 2"):
                self.parse("a\nb\nc\n")

    def test_missing_and_unreadable_list(self) -> None:
        for path in (self.scratch("missing.txt"), self.base):
            with self.assertRaisesRegex(InputError, "cannot read list"):
                scanner.read_list(path)


class DirectoryTests(TempTreeTest):
    def scan(self, *patterns: str) -> dict[str, str]:
        result = scanner.scan_directory(self.root, patterns)
        self.assertEqual(result.errors, [])
        return {"/".join(e.parts): e.kind for e in result.entries if not e.excluded}

    def test_recursive_walk_with_awkward_names(self) -> None:
        self.make("a./b /c.")
        self.make("empty/")
        self.assertEqual(
            self.scan(), {"a.": "dir", "a./b ": "dir", "a./b /c.": "file", "empty": "dir"}
        )

    def test_excluded_entries_are_listed_but_not_entered(self) -> None:
        self.make(".git/x")
        entries = scanner.scan_directory(self.root).entries
        self.assertEqual([(e.parts, e.excluded) for e in entries], [((".git",), True)])

    def test_root_must_be_a_directory(self) -> None:
        self.make("file")
        for path in (self.real("file").removeprefix("\\\\?\\"), self.scratch("missing")):
            with self.assertRaisesRegex(InputError, "not a directory"):
                scanner.scan_directory(path)

    def test_unreadable_root_is_an_input_error(self) -> None:
        denied = mock.patch("os.scandir", side_effect=PermissionError(13, "denied"))
        with denied, self.assertRaisesRegex(InputError, "cannot read directory"):
            scanner.scan_directory(self.root)

    def test_entry_limit(self) -> None:
        self.make("a")
        self.make("b")
        limit = mock.patch.object(scanner, "ENTRY_LIMIT", 1)
        with limit, self.assertRaisesRegex(InputError, "more than 1"):
            scanner.scan_directory(self.root)

    def test_paths_longer_than_260_characters(self) -> None:
        deep = "/".join(["d" * 100] * 4) + "/file"
        self.make(deep)
        self.assertIn(deep, self.scan())

    @unittest.skipUnless(WINDOWS, "junctions exist only on Windows")
    def test_junction_kind(self) -> None:
        self.make("target/inside")
        make_junction(self.real("target").removeprefix("\\\\?\\"), self.real("junction"))
        found = scanner.scan_directory(self.root).entries
        kinds = {"/".join(e.parts): e.kind for e in found}
        self.assertEqual(kinds["junction"], "link")
        self.assertNotIn("junction/inside", kinds)


if __name__ == "__main__":
    unittest.main()
