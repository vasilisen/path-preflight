import json
import os
import subprocess
import sys
import unittest
from unittest import mock

from helpers import REPO, TempTreeTest, operation, run_cli

from path_preflight import cli
from path_preflight.fsutil import WINDOWS


class ArgumentTests(TempTreeTest):
    def test_usage_errors_exit_2(self) -> None:
        listing = self.scratch("l.txt", "a\n")
        cases = [
            [],
            ["scan"],
            ["scan", self.root, "--from-list", listing],
            ["scan", self.root, "--profile", "mac"],
            ["scan", self.root, "--max-path", "0"],
            ["scan", self.root, "--max-path", "many"],
            ["plan", self.root],
            ["plan", self.root, "--out", self.scratch("p.json"), "--replacement", "x"],
            ["scan", ""],
        ]
        for argv in cases:
            with self.subTest(argv):
                result = run_cli(*argv)
                self.assertEqual(result.code, 2)
                self.assertNotIn("Traceback", result.err)

    def test_dash_replacement_and_max_path(self) -> None:
        listing = self.scratch("l.txt", "a?\n")
        out = self.scratch("p.json")
        self.assertEqual(
            run_cli("plan", "--from-list", listing, "--out", out, "--replacement", "-").code, 0
        )
        with open(out, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["operations"][0]["new"], "a-")
        self.assertIn("PP007", run_cli("scan", "--from-list", listing, "--max-path", "1").out)

    def test_prefix_hint(self) -> None:
        listing = self.scratch("l.txt", "a\n")
        self.assertIn("relative path length", run_cli("scan", "--from-list", listing).err)
        with_prefix = run_cli("scan", "--from-list", listing, "--dest-prefix", "x")
        self.assertEqual(with_prefix.err, "")


class ScanAndPlanTests(TempTreeTest):
    def test_only_fifty_findings_are_printed_with_escapes(self) -> None:
        lines = "".join(f"bad\x1b{number:03d}\n" for number in range(53))
        result = run_cli("scan", "--from-list", self.scratch("l.txt", lines))
        shown = result.out.splitlines()
        self.assertEqual(len(shown), 52)
        self.assertEqual(shown[-2:], ["... 3 more", "entries=53 findings=53"])
        self.assertTrue(shown[0].startswith('PP002 file "bad\\x1b000"'))
        self.assertNotIn("\x1b", result.out)

    def test_report_errors(self) -> None:
        listing = self.scratch("l.txt", "a\n")
        for report in (self.scratch("r.txt"), self.scratch("no/r.csv")):
            result = run_cli("scan", "--from-list", listing, "--report", report)
            self.assertEqual(result.code, 2)
            self.assertIn("error: ", result.err)

    def test_force_overwrites_but_never_the_input_list(self) -> None:
        listing = self.scratch("l.csv", "a?\n")
        old = self.scratch("old.json", "old")
        self.assertEqual(
            run_cli("scan", "--from-list", listing, "--report", old, "--force").code, 1
        )
        self.assertEqual(run_cli("plan", "--from-list", listing, "--out", old).code, 2)
        self.assertEqual(run_cli("plan", "--from-list", listing, "--out", old, "--force").code, 0)
        for command, option in (("scan", "--report"), ("plan", "--out")):
            result = run_cli(command, "--from-list", listing, option, listing, "--force")
            self.assertEqual(result.code, 2)
            self.assertIn("input list", result.err)
        with open(listing, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "a?\n")

    def test_plan_with_unresolved_items_exits_1_and_lists_them(self) -> None:
        listing = self.scratch("l.txt", "~$a\n")
        result = run_cli(
            "plan", "--from-list", listing, "--profile", "sharepoint",
            "--out", self.scratch("p.json"),
        )  # fmt: skip
        self.assertEqual(result.code, 1)
        self.assertIn("PP009", result.out)
        self.assertIn("operations=0 unresolved=1", result.out)

    def test_root_is_absolute_and_unprefixed(self) -> None:
        self.make("a.")
        out = self.scratch("p.json")
        previous = os.getcwd()
        os.chdir(self.base)
        try:
            self.assertEqual(run_cli("plan", "tree", "--out", out).code, 0)
        finally:
            os.chdir(previous)
        with open(out, encoding="utf-8") as handle:
            root = json.load(handle)["root"]
        self.assertTrue(os.path.isabs(root))
        self.assertTrue(os.path.samefile(root, self.root))
        self.assertFalse(root.startswith("\\\\?\\"))

    @unittest.skipUnless(WINDOWS, "Windows trims trailing dots from folder arguments")
    def test_folder_argument_with_trailing_dot_is_refused(self) -> None:
        self.make("x/")
        self.make("x./CON")
        result = run_cli("scan", os.path.join(self.root, "x."))
        self.assertEqual(result.code, 2)
        self.assertIn("dot or space", result.err)

    def test_interrupt_exits_130(self) -> None:
        with mock.patch.object(cli, "scan_directory", side_effect=KeyboardInterrupt):
            result = run_cli("scan", self.root)
        self.assertEqual((result.code, result.err), (130, "interrupted\n"))

    def test_unexpected_os_error_has_no_traceback(self) -> None:
        with mock.patch.object(cli, "scan_directory", side_effect=OSError("boom")):
            result = run_cli("scan", self.root)
        self.assertEqual((result.code, result.err), (2, "error: boom\n"))


class ApplyAndUndoTests(TempTreeTest):
    def setUp(self) -> None:
        super().setUp()
        self.make("a.")
        self.plan = self.write_plan([operation("a.", "a")])
        previous = os.getcwd()
        self.addCleanup(os.chdir, previous)  # runs before the folder is removed
        os.chdir(self.base)

    def journals(self) -> list[str]:
        return [n for n in os.listdir(self.base) if n.startswith("path-preflight-journal-")]

    def test_dry_run_lists_operations_and_creates_nothing(self) -> None:
        result = run_cli("apply", self.plan)
        self.assertEqual(result.code, 0)
        self.assertIn(f"root: {self.root}", result.out)
        self.assertIn('"a." -> "a"', result.out)
        self.assertEqual((self.journals(), list(self.snapshot())), ([], ["a."]))

    def test_default_journal_in_current_folder(self) -> None:
        result = run_cli("apply", self.plan, "--yes")
        self.assertEqual(result.code, 0, result.err)
        (name,) = self.journals()
        self.assertRegex(name, r"^path-preflight-journal-\d{8}T\d+Z\.jsonl$")
        self.assertIn(os.path.join(os.getcwd(), name), result.out)
        self.assertIn("undo", result.out)
        dry = run_cli("undo", name)
        self.assertEqual(dry.code, 0)
        self.assertIn('"a" -> "a."', dry.out)
        self.assertEqual(list(self.snapshot()), ["a"])

    def test_default_journal_inside_root_is_refused(self) -> None:
        os.chdir(self.root)
        try:
            self.assertEqual(run_cli("apply", self.plan).code, 0)  # dry run writes nothing
            result = run_cli("apply", self.plan, "--yes")
        finally:
            os.chdir(self.base)
        self.assertEqual(result.code, 2)
        self.assertIn("--journal", result.err)
        self.assertEqual(list(self.snapshot()), ["a."])

    def test_existing_or_unusable_journal_exits_2(self) -> None:
        existing = self.scratch("old.jsonl", "old")
        for journal in (existing, os.devnull, self.scratch("no/such.jsonl"), ""):
            with self.subTest(journal):
                result = run_cli("apply", self.plan, "--yes", "--journal", journal)
                self.assertEqual(result.code, 2, result.err)
                self.assertEqual(list(self.snapshot()), ["a."])

    def test_interrupt_during_apply_prints_undo_command(self) -> None:
        with mock.patch("os.rename", side_effect=KeyboardInterrupt):
            result = run_cli("apply", self.plan, "--yes", "--journal", "j.jsonl")
        self.assertEqual(result.code, 130)
        self.assertIn("to undo: python -m path_preflight undo", result.err)
        self.assertEqual(run_cli("undo", "j.jsonl", "--yes").code, 0)

    def test_undo_failure_exits_3(self) -> None:
        self.assertEqual(run_cli("apply", self.plan, "--yes", "--journal", "j.jsonl").code, 0)
        os.remove(self.real("a"))
        result = run_cli("undo", "j.jsonl", "--yes")
        self.assertEqual(result.code, 3)
        self.assertIn("neither name exists", result.err)
        self.assertIn("run the same undo command again", result.err)

    def test_malformed_journal_exits_2(self) -> None:
        result = run_cli("undo", self.scratch("bad.jsonl", "nonsense\n"), "--yes")
        self.assertEqual(result.code, 2)
        self.assertIn("journal line 1", result.err)

    @unittest.skipUnless(WINDOWS, "Windows shell quoting")
    def test_undo_command_quoting(self) -> None:
        self.assertIn('undo "C:\\a b\\j.jsonl" --yes', cli._undo_hint("C:\\a b\\j.jsonl"))
        self.assertIn("undo 'C:\\$x''s\\j' --yes", cli._undo_hint("C:\\$x's\\j"))


class SubprocessTests(TempTreeTest):
    def run_module(self, *arguments: str) -> subprocess.CompletedProcess[bytes]:
        environment = {**os.environ, "PYTHONIOENCODING": "cp1252:strict"}
        return subprocess.run(
            [sys.executable, "-m", "path_preflight", *arguments],
            check=False,
            cwd=REPO,
            env=environment,
            capture_output=True,
            timeout=60,
        )

    def test_unencodable_names_do_not_crash_a_legacy_console(self) -> None:
        listing = self.scratch("l.txt", "\u4e2d\U0001f600?\n")
        done = self.run_module("scan", "--from-list", listing)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn(b"\\u4e2d\\U0001f600?", done.stdout)
        self.assertNotIn(b"Traceback", done.stderr)

    @unittest.skipUnless(WINDOWS, "NTFS accepts names containing lone surrogates")
    def test_real_surrogate_name(self) -> None:
        with open(self.real("x") + "\udc80", "x"):
            pass
        report = self.scratch("r.csv")
        done = self.run_module("scan", self.root, "--report", report)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn(b'PP010 file "x\\udc80"', done.stdout)


if __name__ == "__main__":
    unittest.main()
