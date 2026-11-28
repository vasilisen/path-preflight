import os
import unittest

from helpers import TempTreeTest, make_junction

from path_preflight import InputError, fsutil
from path_preflight.fsutil import WINDOWS


@unittest.skipUnless(WINDOWS, "Windows path forms")
class WindowsPathTests(unittest.TestCase):
    def test_extended_prefixes(self) -> None:
        self.assertEqual(fsutil.extended("C:\\a\\b."), "\\\\?\\C:\\a\\b.")
        self.assertEqual(fsutil.extended("\\\\srv\\share\\x"), "\\\\?\\UNC\\srv\\share\\x")
        self.assertEqual(fsutil.extended("\\\\?\\C:\\a"), "\\\\?\\C:\\a")
        self.assertEqual(fsutil.extended("\\\\.\\NUL"), "\\\\.\\NUL")

    def test_join_never_doubles_the_separator_or_trims_names(self) -> None:
        self.assertEqual(fsutil.join("\\\\?\\C:\\", "a. "), "\\\\?\\C:\\a. ")
        self.assertEqual(fsutil.join("\\\\?\\C:\\x", "a.", "b "), "\\\\?\\C:\\x\\a.\\b ")
        self.assertEqual(fsutil.join("C:\\x"), "C:\\x")

    def test_root_is_stored_unprefixed(self) -> None:
        self.assertEqual(fsutil.resolve_root("\\\\?\\C:\\a\\b"), "C:\\a\\b")
        self.assertEqual(fsutil.resolve_root("\\\\?\\UNC\\srv\\share\\x"), "\\\\srv\\share\\x")

    def test_abspath_really_does_trim_so_such_roots_are_refused(self) -> None:
        # The reason for the refusal: abspath would silently select a sibling folder.
        self.assertEqual(os.path.abspath("C:\\x\\bad."), "C:\\x\\bad")
        self.assertEqual(os.path.abspath("\\\\?\\C:\\x\\bad "), "\\\\?\\C:\\x\\bad")
        for path in ("C:\\x\\bad.", "C:\\x\\bad ", "x./y", "\\\\?\\C:\\x\\bad.", "C:\\...\\a"):
            with self.subTest(path), self.assertRaisesRegex(InputError, "dot or space"):
                fsutil.resolve_root(path)
        for path in (".", "..", ".\\a", "..\\a", "C:\\"):
            fsutil.resolve_root(path)

    def test_device_names_are_refused(self) -> None:
        with self.assertRaisesRegex(InputError, "device"):
            fsutil.resolve_root("NUL")


class FilesystemTests(TempTreeTest):
    def test_empty_or_nul_root(self) -> None:
        for path in ("", "a\0b"):
            with self.assertRaises(InputError):
                fsutil.resolve_root(path)

    def test_entry_kind(self) -> None:
        self.make("d./f.")
        self.assertEqual(fsutil.entry_kind(self.real("d.")), "dir")
        self.assertEqual(fsutil.entry_kind(self.real("d./f.")), "file")
        with self.assertRaises(FileNotFoundError):
            fsutil.entry_kind(self.real("missing"))

    def test_is_inside(self) -> None:
        self.make("sub/")
        top = fsutil.extended(self.root)
        for inside in ("j", "sub/j", "missing/j", "sub/../j"):
            self.assertTrue(fsutil.is_inside(os.path.join(self.root, inside), top), inside)
        for outside in (self.scratch("j"), self.root, self.root + "-other.jsonl"):
            self.assertFalse(fsutil.is_inside(outside, top), outside)

    @unittest.skipUnless(WINDOWS, "case-insensitive filesystem and junctions")
    def test_is_inside_sees_through_case_and_junctions(self) -> None:
        self.make("sub/deeper/")
        top = fsutil.extended(self.root)
        self.assertTrue(fsutil.is_inside(os.path.join(self.root.upper(), "j"), top))
        portal = self.scratch("portal")
        make_junction(os.path.join(self.root, "sub", "deeper"), portal)
        self.assertTrue(fsutil.is_inside(os.path.join(portal, "j"), top))

    def test_write_output_never_overwrites_without_force(self) -> None:
        path = self.scratch("out.txt")
        fsutil.write_output(path, "one\n", force=False)
        with self.assertRaisesRegex(InputError, "already exists"):
            fsutil.write_output(path, "two\n", force=False)
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), b"one\n")
        fsutil.write_output(path, "two\n", force=True)
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), b"two\n")

    def test_write_output_unwritable(self) -> None:
        for path, force in ((self.scratch("no/such/folder"), False), (self.base, True)):
            with self.assertRaisesRegex(InputError, "cannot write"):
                fsutil.write_output(path, "x", force)


if __name__ == "__main__":
    unittest.main()
