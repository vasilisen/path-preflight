"""End-to-end acceptance tests for the command-line behaviour."""

import ast
import csv
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from helpers import (
    FIXTURE_L,
    REPO,
    Outcome,
    TempTreeTest,
    make_junction,
    operation,
    run_cli,
)

from path_preflight import fsutil

APPLICATION = sorted((REPO / "path_preflight").glob("*.py"))


def run_in_copy(test: unittest.TestCase, commands: list[list[str]]) -> list[Outcome]:
    """Run commands in a bare copy of the project, without site packages or installation."""
    folder = tempfile.mkdtemp(prefix="pp-clone-")
    test.addCleanup(shutil.rmtree, folder)
    for name in ("path_preflight", "examples"):
        shutil.copytree(
            REPO / name, os.path.join(folder, name), ignore=shutil.ignore_patterns("__pycache__")
        )
    environment = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    outcomes = []
    for arguments in commands:
        done = subprocess.run(
            [sys.executable, "-S", *arguments],
            check=False,
            cwd=folder,
            env=environment,
            capture_output=True,
            text=True,
            timeout=60,
        )
        outcomes.append(Outcome(done.returncode, done.stdout, done.stderr))
    return outcomes


class Criterion01Help(unittest.TestCase):
    def test_help_from_fresh_copy(self) -> None:
        (result,) = run_in_copy(self, [["-m", "path_preflight", "--help"]])
        self.assertEqual(result.code, 0, result.err)
        for command in ("scan", "plan", "apply", "undo"):
            self.assertRegex(result.out, rf"(?m)^\s+{command}\s")


class Criterion02StandardLibraryOnly(unittest.TestCase):
    def test_application_imports(self) -> None:
        for source in APPLICATION:
            for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    modules = [node.module or ""]
                else:
                    continue
                for module in modules:
                    self.assertIn(module.split(".")[0], sys.stdlib_module_names, source.name)


class ListTest(TempTreeTest):
    def listing(self, text: str, name: str = "list.txt") -> str:
        return self.scratch(name, text)


class Criterion03ScanFixture(ListTest):
    def test_fixture_l(self) -> None:
        result = run_cli("scan", "--from-list", self.listing(FIXTURE_L))
        self.assertEqual(result.code, 1)
        lines = result.out.splitlines()
        self.assertEqual(lines[-1], "entries=8 findings=5")
        codes = sorted(line.split()[0] for line in lines[:-1])
        self.assertEqual(codes, ["PP001", "PP003", "PP005", "PP008", "PP008"])

    def test_example_file_is_fixture_l(self) -> None:
        example = REPO / "examples" / "messy-list.txt"
        self.assertEqual(example.read_bytes().replace(b"\r\n", b"\n"), FIXTURE_L.encode())

    def test_clean_list(self) -> None:
        result = run_cli("scan", "--from-list", self.listing("ok/file.txt\n"))
        self.assertEqual(result.code, 0)
        self.assertEqual(result.out.splitlines(), ["entries=2 findings=0"])


class Criterion04Profiles(ListTest):
    def codes(self, profile: str) -> list[str]:
        path = self.listing(" lead.txt\n~$draft.docx\nCOM0.log\n", f"{profile}.txt")
        report = self.scratch(f"{profile}.json")
        run_cli("scan", "--from-list", path, "--profile", profile, "--report", report)
        with open(report, encoding="utf-8") as handle:
            return [f"{item['code']} {item['path']}" for item in json.load(handle)["findings"]]

    def test_windows(self) -> None:
        self.assertEqual(self.codes("windows"), [])

    def test_sharepoint(self) -> None:
        self.assertEqual(
            self.codes("sharepoint"),
            ["PP004  lead.txt", "PP005 COM0.log", "PP009 ~$draft.docx"],
        )

    def test_portable(self) -> None:
        self.assertEqual(self.codes("portable"), ["PP004  lead.txt"])


class Criterion05PathLength(ListTest):
    def scan(self, name: str, profile: str) -> Outcome:
        path = self.listing(name + "\n", f"{name}-{profile}.txt")
        return run_cli(
            "scan", "--from-list", path, "--dest-prefix", "p" * 250, "--profile", profile
        )

    def test_boundary(self) -> None:
        self.assertEqual(self.scan("abcdefgh", "windows").code, 0)
        over = self.scan("abcdefghi", "windows")
        self.assertEqual(over.code, 1)
        self.assertIn('PP007 file "abcdefghi"', over.out)
        self.assertIn("260", over.out)
        self.assertEqual(self.scan("abcdefgh", "sharepoint").code, 0)
        self.assertEqual(self.scan("abcdefghi", "sharepoint").code, 0)

    def test_unresolved_in_plan(self) -> None:
        path = self.listing("abcdefghi\n")
        out = self.scratch("plan.json")
        result = run_cli("plan", "--from-list", path, "--dest-prefix", "p" * 250, "--out", out)
        self.assertEqual(result.code, 1)
        with open(out, encoding="utf-8") as handle:
            unresolved = json.load(handle)["unresolved"]
        self.assertEqual([(i["path"], i["code"]) for i in unresolved], [("abcdefghi", "PP007")])


class Criterion06LongNames(ListTest):
    def plan_names(self, name: str, profile: str) -> tuple[list[str], list[str]]:
        path = self.listing(name + "\n", f"{profile}.txt")
        report, out = self.scratch(f"{profile}.json"), self.scratch(f"{profile}-plan.json")
        run_cli("scan", "--from-list", path, "--profile", profile, "--report", report)
        run_cli("plan", "--from-list", path, "--profile", profile, "--out", out)
        with open(report, encoding="utf-8") as handle:
            codes = [item["code"] for item in json.load(handle)["findings"]]
        with open(out, encoding="utf-8") as handle:
            new = [item["new"] for item in json.load(handle)["operations"]]
        return codes, new

    def test_utf16_limit(self) -> None:
        codes, new = self.plan_names("x" * 252 + ".txt", "windows")
        self.assertIn("PP006", codes)
        self.assertEqual(new, ["x" * 251 + ".txt"])

    def test_utf8_limit_only_in_portable(self) -> None:
        name = "\u00e9" * 130 + ".txt"
        codes, new = self.plan_names(name, "windows")
        self.assertNotIn("PP006", codes)
        self.assertEqual(new, [])
        codes, new = self.plan_names(name, "portable")
        self.assertIn("PP006", codes)
        self.assertEqual(new, ["\u00e9" * 125 + ".txt"])


class Criterion07Normalization(ListTest):
    def test_nfc_and_nfd(self) -> None:
        nfc, nfd = "caf\u00e9.txt", "cafe\u0301.txt"
        path = self.listing(f"{nfc}\n{nfd}\n")
        scan = run_cli("scan", "--from-list", path)
        self.assertEqual(scan.out.count("PP008"), 2)
        self.assertTrue(scan.out.endswith("entries=2 findings=2\n"))
        out = self.scratch("plan.json")
        self.assertEqual(run_cli("plan", "--from-list", path, "--out", out).code, 0)
        with open(out, encoding="utf-8") as handle:
            operations = json.load(handle)["operations"]
        self.assertEqual([(o["old"], o["new"]) for o in operations], [(nfc, "caf\u00e9_2.txt")])


class Criterion08FixturePlan(ListTest):
    def test_exact_plan_deterministic_and_not_applicable(self) -> None:
        path = self.listing(FIXTURE_L)
        first, second = self.scratch("one.json"), self.scratch("two.json")
        self.assertEqual(run_cli("plan", "--from-list", path, "--out", first).code, 0)
        self.assertEqual(run_cli("plan", "--from-list", path, "--out", second).code, 0)
        with open(first, "rb") as one, open(second, "rb") as two:
            content = one.read()
            self.assertEqual(content, two.read())
        plan = json.loads(content)
        self.assertEqual(
            [(o["parent"], o["old"], o["new"]) for o in plan["operations"]],
            [
                (["Docs"], "CON.txt", "CON_.txt"),
                (["Docs"], "a:b.txt", "a_b_2.txt"),
                (["Docs"], "notes. ", "notes"),
                (["Docs"], "report.txt", "report_3.txt"),
            ],
        )
        self.assertEqual(plan["unresolved"], [])
        self.assertIsNone(plan["root"])
        for extra in ([], ["--yes"]):
            result = run_cli("apply", first, *extra)
            self.assertEqual(result.code, 2)
            self.assertIn("null root", result.err)


class Criterion09Reports(ListTest):
    def test_formula_guard_raw_json_and_force(self) -> None:
        path = self.listing("=a?.txt\n")
        sheet, data = self.scratch("r.csv"), self.scratch("r.json")
        self.assertEqual(run_cli("scan", "--from-list", path, "--report", sheet).code, 1)
        self.assertEqual(run_cli("scan", "--from-list", path, "--report", data).code, 1)
        with open(sheet, "rb") as handle:
            self.assertTrue(handle.read().startswith(b"\xef\xbb\xbfpath,kind,code,rule,detail"))
        with open(sheet, encoding="utf-8-sig", newline="") as handle:
            self.assertEqual([row["path"] for row in csv.DictReader(handle)], ["'=a?.txt"])
        with open(data, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["findings"][0]["path"], "=a?.txt")
        for report in (sheet, data):
            repeat = run_cli("scan", "--from-list", path, "--report", report)
            self.assertEqual(repeat.code, 2)
            self.assertIn("--force", repeat.err)


class RealTreeTest(TempTreeTest):
    """A tree with trailing dots that only literal paths can reach."""

    def setUp(self) -> None:
        super().setUp()
        self.make("bad./inner./file.", "one")
        self.make("bad./report", "two")
        self.make("bad./report.", "three")
        self.original = self.snapshot()
        self.plan = self.scratch("plan.json")
        self.journal = self.scratch("journal.jsonl")
        self.assertEqual(run_cli("plan", self.root, "--out", self.plan).code, 0)

    def apply(self, *extra: str) -> Outcome:
        return run_cli("apply", self.plan, "--journal", self.journal, *extra)


FIXED_TREE = {
    "bad": "<dir>",
    "bad/inner": "<dir>",
    "bad/inner/file": "one",
    "bad/report": "two",
    "bad/report_2": "three",
}


class Criterion10RealRename(RealTreeTest):
    def test_plan_dry_run_apply_and_rescan(self) -> None:
        with open(self.plan, encoding="utf-8") as handle:
            self.assertEqual(len(json.load(handle)["operations"]), 4)
        dry = self.apply()
        self.assertEqual(dry.code, 0, dry.err)
        self.assertIn("dry run", dry.out)
        self.assertEqual(self.snapshot(), self.original)
        self.assertFalse(os.path.exists(self.journal))
        done = self.apply("--yes")
        self.assertEqual(done.code, 0, done.err)
        self.assertIn("renamed=4 planned=4", done.out)
        self.assertEqual(self.snapshot(), FIXED_TREE)
        self.assertEqual(run_cli("scan", self.root).code, 0)


class Criterion11Undo(RealTreeTest):
    def test_undo_restores_and_is_repeatable(self) -> None:
        self.assertEqual(self.apply("--yes").code, 0)
        dry = run_cli("undo", self.journal)
        self.assertEqual(dry.code, 0)
        self.assertEqual(self.snapshot(), FIXED_TREE)
        first = run_cli("undo", self.journal, "--yes")
        self.assertEqual(first.code, 0, first.err)
        self.assertIn("restored=4 already_restored=0", first.out)
        self.assertEqual(self.snapshot(), self.original)
        second = run_cli("undo", self.journal, "--yes")
        self.assertEqual(second.code, 0, second.err)
        self.assertIn("restored=0 already_restored=4", second.out)
        self.assertEqual(self.snapshot(), self.original)


class Criterion12BlockingTarget(RealTreeTest):
    def test_blocked_target_changes_nothing(self) -> None:
        self.make("bad./report_2", "blocker")
        before = self.snapshot()
        result = self.apply("--yes")
        self.assertEqual(result.code, 3)
        self.assertIn("collides", result.err)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(os.path.exists(self.journal))


class Criterion13UnsafePlans(TempTreeTest):
    def test_unsafe_operations_exit_2(self) -> None:
        self.make("a.txt")
        before = self.snapshot()
        cases = {
            "parent traversal": operation("a.txt", "b.txt", "file", ".."),
            "separator in new": operation("a.txt", "a/b"),
            "reserved new": operation("a.txt", "NUL"),
        }
        for label, unsafe in cases.items():
            # A valid operation listed first must not run either.
            plan = self.write_plan([operation("a.txt", "ok.txt"), unsafe])
            journal = self.scratch("j.jsonl")
            with self.subTest(label):
                result = run_cli("apply", plan, "--yes", "--journal", journal)
                self.assertEqual(result.code, 2, result.err)
                self.assertEqual(self.snapshot(), before)
                self.assertFalse(os.path.exists(journal))

    def test_journal_inside_root_exits_2(self) -> None:
        self.make("a.txt")
        self.make("sub/")
        before = self.snapshot()
        plan = self.write_plan([operation("a.txt", "b.txt")])
        for relative in ("j.jsonl", "sub/j.jsonl"):
            for extra in ([], ["--yes"]):
                journal = os.path.join(self.root, *relative.split("/"))
                result = run_cli("apply", plan, "--journal", journal, *extra)
                self.assertEqual(result.code, 2, result.err)
                self.assertIn("outside the root", result.err)
                self.assertEqual(self.snapshot(), before)


class Criterion14PartialFailure(RealTreeTest):
    def fail_second_rename(self) -> Outcome:
        real_rename, calls = os.rename, []

        def rename(source: str, target: str) -> None:
            calls.append(source)
            if len(calls) == 2:
                raise PermissionError(13, "file is locked")
            real_rename(source, target)

        with mock.patch("os.rename", rename):
            return self.apply("--yes")

    def test_failure_then_undo(self) -> None:
        result = self.fail_second_rename()
        self.assertEqual(result.code, 3)
        self.assertIn("renamed=1 planned=4", result.out)
        self.assertIn(f'undo "{self.journal}" --yes' if os.name == "nt" else "undo", result.err)
        self.assertNotEqual(self.snapshot(), self.original)
        undone = run_cli("undo", self.journal, "--yes")
        self.assertEqual(undone.code, 0, undone.err)
        self.assertEqual(self.snapshot(), self.original)

    def test_failure_with_partial_final_line(self) -> None:
        self.assertEqual(self.fail_second_rename().code, 3)
        with open(self.journal, "ab") as handle:
            handle.write(b'{"type": "intent", "seq": 3, "par')
        undone = run_cli("undo", self.journal, "--yes")
        self.assertEqual(undone.code, 0, undone.err)
        self.assertEqual(self.snapshot(), self.original)


class Criterion15BadInput(TempTreeTest):
    def assert_rejected(self, result: Outcome, *words: str) -> None:
        self.assertEqual(result.code, 2)
        self.assertTrue(result.err.splitlines()[-1].startswith("error: "), result.err)
        self.assertNotIn("Traceback", result.err)
        for word in words:
            self.assertIn(word, result.err)

    def test_missing_directory(self) -> None:
        missing = os.path.join(self.base, "missing")
        self.assert_rejected(run_cli("scan", missing), "not a directory")
        out = self.scratch("p.json")
        self.assert_rejected(run_cli("plan", missing, "--out", out), "not a directory")
        self.assertFalse(os.path.exists(out))

    def test_bad_segment_names_the_line(self) -> None:
        path = self.scratch("list.txt", "ok.txt\na/../b\n")
        self.assert_rejected(run_cli("scan", "--from-list", path), "line 2")

    def test_non_utf8_list(self) -> None:
        path = self.scratch("list.txt", b"caf\xe9.txt\n")
        self.assert_rejected(run_cli("scan", "--from-list", path), "UTF-8")

    def test_unreadable_subfolder(self) -> None:
        self.make("locked/hidden.txt")
        self.make("open/CON.txt")
        real_scandir = os.scandir

        def scandir(path: str):  # type: ignore[no-untyped-def]
            if path.endswith("locked"):
                raise PermissionError(13, "Access is denied")
            return real_scandir(path)

        with mock.patch("os.scandir", scandir):
            scan = run_cli("scan", self.root)
            out = self.scratch("p.json")
            plan = run_cli("plan", self.root, "--out", out)
        self.assertEqual(scan.code, 3)  # takes precedence over the finding's exit 1
        self.assertIn("warning: cannot read folder locked", scan.err)
        self.assertIn("PP005", scan.out)
        self.assertEqual(plan.code, 3)
        self.assertTrue(os.path.exists(out))


class Criterion16Exclusions(TempTreeTest):
    def paths(self, *extra: str) -> list[str]:
        report = self.scratch(f"report-{len(os.listdir(self.base))}.json")
        run_cli("scan", self.root, "--report", report, *extra)
        with open(report, encoding="utf-8") as handle:
            return [item["path"] for item in json.load(handle)["findings"]]

    def test_git_and_exclude(self) -> None:
        self.make(".git/CON.txt")
        self.make("skip_me/NUL.txt")
        self.make("AUX.tmp")
        self.make("kept/PRN.txt")
        self.assertEqual(self.paths("--exclude", "skip_*", "--exclude", "*.tmp"), ["kept/PRN.txt"])

    def outside_folder(self) -> str:
        """A folder beside the tree holding a name that would be reported if entered."""
        outside = os.path.join(self.base, "outside")
        os.mkdir(outside)
        with open(os.path.join(outside, "bad?name" if os.name != "nt" else "AUX.txt"), "x"):
            pass
        return outside

    def test_symlinked_folder_not_entered(self) -> None:
        outside = self.outside_folder()
        try:
            os.symlink(outside, os.path.join(self.root, "link"), target_is_directory=True)
        except OSError as error:
            self.skipTest(f"the OS refused to create a symbolic link: {error}")
        self.assertEqual(self.paths(), [])

    @unittest.skipUnless(fsutil.WINDOWS, "junctions exist only on Windows")
    def test_junction_not_entered(self) -> None:
        make_junction(self.outside_folder(), os.path.join(self.root, "NUL.link"))
        # The link's own name is checked; nothing behind it is.
        self.assertEqual(self.paths(), ["NUL.link"])


class Criterion17Speed(TempTreeTest):
    def test_fifty_thousand_lines(self) -> None:
        lines = (f"folder{i % 500}/sub{i % 7}/file {i}?.txt\n" for i in range(50_000))
        path = self.scratch("big.txt", "".join(lines))
        started = time.perf_counter()
        result = run_cli("scan", "--from-list", path)
        elapsed = time.perf_counter() - started
        self.assertEqual(result.code, 1)
        self.assertIn("findings=50000", result.out)
        self.assertLess(elapsed, 10.0)


class Criterion18Readme(unittest.TestCase):
    readme = (REPO / "README.md").read_text(encoding="utf-8")

    def test_required_content(self) -> None:
        for heading in ("Quickstart", "Commands", "Rules", "Exit codes", "Limitations"):
            self.assertIn(f"\n## {heading}\n", self.readme)
        for command in ("### scan", "### plan", "### apply", "### undo"):
            self.assertIn(command, self.readme)
        for code in range(1, 11):
            self.assertIn(f"| PP{code:03d} |", self.readme)
        self.assertIn("have **not**\n> been verified", self.readme)

    def test_quickstart_runs_as_written(self) -> None:
        section = self.readme.split("\n## Quickstart\n")[1].split("\n## ")[0]
        block = section.split("```text\n")[1].split("```")[0]
        commands = [shlex.split(line) for line in block.splitlines() if line]
        self.assertTrue(all(c[:3] == ["python", "-m", "path_preflight"] for c in commands))
        results = run_in_copy(self, [c[1:] for c in commands])
        self.assertEqual([r.code for r in results], [0, 1, 1, 0], [r.err for r in results])
        for scan in results[1:3]:
            self.assertEqual(scan.out.splitlines()[-1], "entries=8 findings=5")
        self.assertIn("operations=4 unresolved=0", results[3].out)


if __name__ == "__main__":
    unittest.main()
