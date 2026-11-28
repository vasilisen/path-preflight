import json
import os
import unittest
from unittest import mock

from helpers import TempTreeTest, make_junction, operation

from path_preflight import InputError, executor, fsutil
from path_preflight.executor import (
    apply_plan,
    check_journal_path,
    check_preconditions,
    load_journal,
    load_plan,
    undo_journal,
)
from path_preflight.fsutil import WINDOWS


class ExecutorTest(TempTreeTest):
    def load(self, *operations: dict[str, object], **changes: object):
        return load_plan(self.write_plan(list(operations), **changes))

    def apply(self, *operations: dict[str, object]):
        plan = self.load(*operations)
        self.assertEqual(check_preconditions(plan), [])
        self.journal = self.scratch(f"journal-{len(os.listdir(self.base))}.jsonl")
        return apply_plan(plan, self.journal)

    def journal_records(self) -> list[dict[str, object]]:
        with open(self.journal, encoding="ascii") as handle:
            return [json.loads(line) for line in handle]

    def write_journal(self, *lines: object, tail: bytes = b"") -> str:
        body = b"".join(
            (line if isinstance(line, bytes) else json.dumps(line).encode()) + b"\n"
            for line in lines
        )
        return self.scratch(f"made-{len(os.listdir(self.base))}.jsonl", body + tail)

    def header(self) -> dict[str, object]:
        return {"type": "header", "version": 1, "root": self.root}

    def intent(self, seq: int, old: str, new: str, kind: str = "file", *parent: str):
        return {"type": "intent", "seq": seq, **operation(old, new, kind, *parent)}


class PlanValidationTests(ExecutorTest):
    def rejected(self, pattern: str, *operations: dict[str, object], **changes: object) -> None:
        with self.assertRaisesRegex(InputError, pattern):
            self.load(*operations, **changes)

    def test_schema(self) -> None:
        for changes in ({"version": 2}, {"version": True}, {"version": "1"}):
            self.rejected("version 1", **changes)
        for profile in ("mac", None, ["windows"]):
            self.rejected("unknown profile", profile=profile)
        self.rejected("'root'", root=5)
        self.rejected("lists", operations={})
        self.rejected("lists", unresolved=None)
        self.rejected("absolute", root="relative/folder")
        self.rejected("absolute", root="")

    def test_unreadable_or_malformed_files(self) -> None:
        cases = [b"", b"{", b"[1]", b"\xff\xfe{}", b"[" * 100_000]
        for number, content in enumerate(cases):
            with self.subTest(number), self.assertRaises(InputError):
                load_plan(self.scratch(f"bad{number}.json", content))
        with self.assertRaisesRegex(InputError, "cannot read plan"):
            load_plan(self.scratch("missing.json"))

    def test_missing_root_key(self) -> None:
        path = self.scratch(
            "p.json", '{"version":1,"profile":"windows","operations":[],"unresolved":[]}'
        )
        with self.assertRaisesRegex(InputError, "'root'"):
            load_plan(path)

    def test_utf8_bom_from_an_editor_is_accepted(self) -> None:
        with open(self.write_plan([]), "rb") as handle:
            path = self.scratch("bom.json", b"\xef\xbb\xbf" + handle.read())
        self.assertEqual(load_plan(path).operations, ())

    def test_unsafe_segments(self) -> None:
        for bad in ("", ".", "..", "a/b", "a\0b", 5, None):
            self.rejected("unsafe path segment", operation(bad, "x"))
            self.rejected("unsafe path segment", operation("x", bad))
            self.rejected("unsafe path segment", operation("x", "y", "file", bad))

    @unittest.skipUnless(WINDOWS, "backslash separates paths only on Windows")
    def test_backslash_segments(self) -> None:
        self.rejected("unsafe", operation("a\\..\\..\\b", "x"))
        self.rejected("unsafe", operation("x", "y", "file", "a\\b"))

    def test_operation_shape(self) -> None:
        self.rejected("parent", {"old": "a", "new": "b", "kind": "file"})
        self.rejected("parent", {"parent": "a", "old": "a", "new": "b", "kind": "file"})
        self.rejected("parent", "text")
        self.rejected("'kind'", operation("a", "b", "socket"))
        self.rejected("'codes'", {**operation("a", "b"), "codes": "PP001"})
        self.rejected("identical", operation("a", "a"))

    def test_new_name_must_pass_the_profile(self) -> None:
        for new in ("NUL", "con.txt", "a:b", "tab\there", "dot.", "x" * 256, "s\udc80"):
            self.rejected("new name", operation("a", new))
        self.load(operation("a", " lead"))
        self.rejected("PP004", operation("a", " lead"), profile="sharepoint")
        self.load(operation("a", "desktop.ini"), profile="sharepoint")  # PP009 is allowed

    def test_duplicates(self) -> None:
        self.rejected("duplicate source", operation("a", "b"), operation("a", "c"))
        self.rejected("same target", operation("a", "c"), operation("b", "C"))
        self.load(operation("a", "c"), operation("b", "c", "file", "folder"))

    @unittest.skipUnless(WINDOWS, "Windows trims trailing dots from folder paths")
    def test_root_that_windows_would_redirect_is_refused(self) -> None:
        # Without the refusal, "tree." would silently mean the sibling folder "tree".
        self.rejected("dot or space", root=self.root + ".")
        journal = self.write_journal({**self.header(), "root": self.root + " "})
        with self.assertRaisesRegex(InputError, "dot or space"):
            load_journal(journal)

    def write_journal(self, header: dict[str, object]) -> str:
        return self.scratch("redirect.jsonl", json.dumps(header) + "\n")

    def test_apply_refuses_a_null_root(self) -> None:
        plan = self.load(root=None)
        with self.assertRaisesRegex(InputError, "null root"):
            check_preconditions(plan)
        with self.assertRaisesRegex(InputError, "null root"):
            apply_plan(plan, self.scratch("j.jsonl"))


class PreconditionTests(ExecutorTest):
    def failures(self, *operations: dict[str, object]) -> list[str]:
        before = self.snapshot()
        found = check_preconditions(self.load(*operations))
        self.assertEqual(self.snapshot(), before)
        return found

    def test_every_failure_is_listed(self) -> None:
        self.make("file")
        self.make("folder/")
        self.make("taken")
        found = self.failures(
            operation("missing", "m2"),
            operation("folder", "f2", "file"),
            operation("file", "TAKEN"),
            operation("x", "y", "file", "nowhere"),
            operation("x", "y", "file", "file"),
        )
        self.assertEqual(len(found), 5, found)
        text = "\n".join(found)
        for part in ("source not found", "is a dir", "collides", "not found", "not a folder"):
            self.assertIn(part, text)

    def test_names_must_match_exactly(self) -> None:
        self.make("Folder/File")
        found = self.failures(
            operation("file", "new", "file", "Folder"),
            operation("File", "new2", "file", "FOLDER"),
        )
        self.assertEqual(len(found), 2, found)

    def test_collision_by_normalization(self) -> None:
        self.make("a")
        self.make("cafe\u0301")
        self.assertIn("collides", self.failures(operation("a", "CAF\u00c9"))[0])

    def test_swap_and_chain_are_refused(self) -> None:
        self.make("a")
        self.make("b")
        self.assertEqual(len(self.failures(operation("a", "b"), operation("b", "c"))), 1)
        self.assertEqual(len(self.failures(operation("a", "b"), operation("b", "a"))), 2)

    def test_missing_root(self) -> None:
        plan = self.load(root=self.scratch("gone"))
        self.assertIn("root folder not found", check_preconditions(plan)[0])

    def test_unreadable_folder_is_a_failure(self) -> None:
        self.make("a")
        plan = self.load(operation("a", "b"))
        with mock.patch("os.listdir", side_effect=PermissionError(13, "denied")):
            self.assertIn("denied", check_preconditions(plan)[0])

    @unittest.skipUnless(WINDOWS, "junctions exist only on Windows")
    def test_junction_parent_is_refused_and_junction_itself_can_be_renamed(self) -> None:
        outside = self.scratch("outside")
        os.mkdir(outside)
        with open(os.path.join(outside, "precious"), "x"):
            pass
        make_junction(outside, os.path.join(self.root, "portal"))
        found = self.failures(operation("precious", "moved", "file", "portal"))
        self.assertIn("is a link", found[0])
        self.assertIn("is a link", self.failures(operation("portal", "p2", "dir"))[0])
        self.assertIsNone(self.apply(operation("portal", "p2", "link")).failure)
        self.assertEqual(self.snapshot(), {"p2": "<link>"})
        self.assertEqual(os.listdir(outside), ["precious"])
        self.assertIsNone(undo_journal(load_journal(self.journal)).failure)
        self.assertEqual(self.snapshot(), {"portal": "<link>"})

    @unittest.skipUnless(WINDOWS, "junctions exist only on Windows")
    def test_undo_will_not_pass_through_a_junction(self) -> None:
        outside = self.scratch("outside")
        os.mkdir(outside)
        with open(os.path.join(outside, "new"), "x"):
            pass
        make_junction(outside, os.path.join(self.root, "portal"))
        path = self.write_journal(self.header(), self.intent(1, "old", "new", "file", "portal"))
        result = undo_journal(load_journal(path))
        self.assertIn("is a link", result.failure or "")
        self.assertEqual(os.listdir(outside), ["new"])


class ApplyTests(ExecutorTest):
    def test_deepest_first_regardless_of_file_order(self) -> None:
        self.make("a./b./c.")
        result = self.apply(
            operation("a.", "a", "dir"),
            operation("c.", "c", "file", "a.", "b."),
            operation("b.", "b", "dir", "a."),
        )
        self.assertEqual((result.renamed, result.failure), (3, None))
        self.assertEqual(sorted(self.snapshot()), ["a", "a/b", "a/b/c"])
        records = self.journal_records()
        self.assertEqual(records[0], self.header())
        self.assertEqual(
            [(r["type"], r["seq"]) for r in records[1:]],
            [(t, s) for s in (1, 2, 3) for t in ("intent", "done")],
        )
        self.assertEqual(records[1]["parent"], ["a.", "b."])

    def test_intent_is_on_disk_before_the_rename(self) -> None:
        self.make("a")
        events: list[str] = []
        real_fsync, real_rename = os.fsync, os.rename

        def fsync(number: int) -> None:
            with open(self.journal, "rb") as handle:
                events.append("fsync " + json.loads(handle.readlines()[-1])["type"])
            real_fsync(number)

        def rename(source: str, target: str) -> None:
            events.append("rename")
            real_rename(source, target)

        with mock.patch("os.fsync", fsync), mock.patch("os.rename", rename):
            self.apply(operation("a", "b"))
        self.assertEqual(events, ["fsync header", "fsync intent", "rename", "fsync done"])

    def test_never_overwrites_a_target_created_after_the_checks(self) -> None:
        self.make("a", "source")
        plan = self.load(operation("a", "b"))
        self.assertEqual(check_preconditions(plan), [])
        self.make("b", "precious")
        self.journal = self.scratch("j.jsonl")
        # os.rename is replaced to prove the guard acts even where rename would overwrite.
        with mock.patch("os.rename") as rename:
            result = apply_plan(plan, self.journal)
        rename.assert_not_called()
        self.assertIn("target already exists", result.failure or "")
        self.assertEqual(self.snapshot(), {"a": "source", "b": "precious"})
        self.assertEqual(self.journal_records()[-1]["type"], "failed")
        undone = undo_journal(load_journal(self.journal))
        self.assertEqual((undone.failure, undone.restored, undone.already), (None, [], []))
        self.assertEqual(self.snapshot(), {"a": "source", "b": "precious"})

    def test_existing_journal_is_never_overwritten(self) -> None:
        self.make("a")
        journal = self.scratch("j.jsonl", "keep me")
        with self.assertRaisesRegex(InputError, "already exists"):
            check_journal_path(journal, self.root)
        with self.assertRaisesRegex(InputError, "cannot create journal"):
            apply_plan(self.load(operation("a", "b")), journal)
        with open(journal, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "keep me")
        self.assertEqual(list(self.snapshot()), ["a"])

    def test_journal_must_be_a_regular_file(self) -> None:
        self.make("a")
        with self.assertRaisesRegex(InputError, "journal"):
            apply_plan(self.load(operation("a", "b")), os.devnull)
        self.assertEqual(list(self.snapshot()), ["a"])

    def test_header_write_failure_changes_nothing(self) -> None:
        self.make("a")
        plan = self.load(operation("a", "b"))
        full = mock.patch("os.fsync", side_effect=OSError(28, "disk full"))
        with full, self.assertRaisesRegex(InputError, "disk full"):
            apply_plan(plan, self.scratch("j.jsonl"))
        self.assertEqual(list(self.snapshot()), ["a"])

    def fail_fsync(self, failing_call: int):
        real_fsync, calls = os.fsync, []

        def fsync(number: int) -> None:
            calls.append(number)
            if len(calls) == failing_call:
                raise OSError(28, "disk full")
            real_fsync(number)

        return mock.patch("os.fsync", fsync)

    def test_unsynced_intent_means_no_rename(self) -> None:
        self.make("a")
        with self.fail_fsync(2):
            result = self.apply(operation("a", "b"))
        self.assertEqual(result.renamed, 0)
        self.assertIn("writing the journal failed", result.failure or "")
        self.assertEqual(list(self.snapshot()), ["a"])

    def test_unrecorded_completion_stops_and_can_be_undone(self) -> None:
        self.make("a")
        self.make("c")
        with self.fail_fsync(3):
            result = self.apply(operation("a", "b"), operation("c", "d"))
        self.assertEqual(result.renamed, 1)
        self.assertEqual(sorted(self.snapshot()), ["b", "c"])
        self.assertIsNone(undo_journal(load_journal(self.journal)).failure)
        self.assertEqual(sorted(self.snapshot()), ["a", "c"])

    def test_failed_rename_that_cannot_be_recorded(self) -> None:
        self.make("a")
        with self.fail_fsync(3), mock.patch("os.rename", side_effect=PermissionError("locked")):
            result = self.apply(operation("a", "b"))
        self.assertIn("locked", result.failure or "")
        self.assertIn("could not record", result.failure or "")

    def test_interrupt_between_rename_and_done_can_be_undone(self) -> None:
        self.make("a", "one")
        self.make("c", "two")
        real_rename = os.rename

        def rename(source: str, target: str) -> None:
            real_rename(source, target)
            raise KeyboardInterrupt

        with mock.patch("os.rename", rename), self.assertRaises(KeyboardInterrupt):
            self.apply(operation("a", "b"), operation("c", "d"))
        undone = undo_journal(load_journal(self.journal))
        self.assertEqual((undone.failure, len(undone.restored)), (None, 1))
        self.assertEqual(self.snapshot(), {"a": "one", "c": "two"})

    def test_case_only_change_applies_and_undoes(self) -> None:
        self.make("report", "text")
        self.assertIsNone(self.apply(operation("report", "Report")).failure)
        self.assertEqual(self.snapshot(), {"Report": "text"})
        self.assertIsNone(undo_journal(load_journal(self.journal)).failure)
        self.assertEqual(self.snapshot(), {"report": "text"})

    def test_hard_link_target_is_not_treated_as_free(self) -> None:
        self.make("a", "data")
        os.link(self.real("a"), self.real("b"))
        found = check_preconditions(self.load(operation("a", "b")))
        self.assertIn("collides", found[0])

    @unittest.skipUnless(WINDOWS, "NTFS accepts names containing lone surrogates")
    def test_surrogate_named_entries_are_left_alone(self) -> None:
        self.make("keep/")
        with open(self.real("keep") + "\\\udc80.", "x"):
            pass
        self.make("a.")
        self.assertIsNone(self.apply(operation("a.", "a")).failure)
        self.assertIn("keep/\udc80.", self.snapshot())

    @unittest.skipUnless(WINDOWS, "extended-length paths")
    def test_long_paths(self) -> None:
        folders = ["d" * 100] * 4
        self.make("/".join(folders) + "/f.")
        self.assertIsNone(self.apply(operation("f.", "f", "file", *folders)).failure)
        self.assertIn("/".join(folders) + "/f", self.snapshot())
        self.assertIsNone(undo_journal(load_journal(self.journal)).failure)
        self.assertIn("/".join(folders) + "/f.", self.snapshot())


class JournalTests(ExecutorTest):
    def test_failed_intents_are_skipped_and_order_is_kept(self) -> None:
        path = self.write_journal(
            self.header(),
            self.intent(1, "a", "b"),
            {"type": "done", "seq": 1},
            self.intent(2, "c", "d"),
            {"type": "failed", "seq": 2, "error": "x"},
            self.intent(3, "e", "f"),
        )
        self.assertEqual([op.old for op in load_journal(path).operations], ["a", "e"])

    def test_only_an_unterminated_final_line_is_forgiven(self) -> None:
        good = (self.header(), self.intent(1, "a", "b"))
        for tail in (b'{"type": "do', b"\xff\xfe", b"[" * 100_000):
            self.assertEqual(len(load_journal(self.write_journal(*good, tail=tail)).operations), 1)
        # Complete but unterminated lines still count.
        tail = json.dumps(self.intent(2, "c", "d")).encode()
        self.assertEqual(len(load_journal(self.write_journal(*good, tail=tail)).operations), 2)

    def test_malformed_lines_are_reported_by_number(self) -> None:
        bad_lines: list[object] = [
            b'{"type": "do',
            b"",
            b"[1]",
            {"type": "other", "seq": 1},
            {"type": "done", "seq": 9},
            {"type": "done", "seq": [1]},
            self.intent(1, "c", "d"),
            self.intent(True, "c", "d"),
            self.intent(2, "..", "d"),
            self.intent(2, "c", "a/b"),
            self.intent(2, "c", "c"),
            self.intent(2, "c", "d", "file", ".."),
            self.header(),
        ]
        for number, bad in enumerate(bad_lines):
            path = self.write_journal(self.header(), self.intent(1, "a", "b"), bad)
            with self.subTest(number), self.assertRaisesRegex(InputError, "journal line 3"):
                load_journal(path)
        # A broken last line that is newline-terminated was not cut short by a crash.
        with self.assertRaisesRegex(InputError, "journal line 2"):
            load_journal(self.write_journal(self.header(), b"{"))

    def test_header_is_required(self) -> None:
        cases = [
            [self.intent(1, "a", "b")],
            [{**self.header(), "version": 2}],
            [{"type": "header", "version": 1}],
            [{**self.header(), "root": "relative"}],
        ]
        for lines in cases:
            with self.assertRaisesRegex(InputError, "journal line 1"):
                load_journal(self.write_journal(*lines))
        for content in (b"", b'{"type": "hea'):
            with self.assertRaisesRegex(InputError, "no complete header"):
                load_journal(self.write_journal(tail=content))
        with self.assertRaisesRegex(InputError, "cannot read journal"):
            load_journal(self.scratch("missing"))


class UndoTests(ExecutorTest):
    def test_stops_on_conflict_and_a_rerun_continues(self) -> None:
        self.make("p./x.", "x")
        self.make("p./y.", "y")
        self.make("q.", "q")
        self.apply(
            operation("x.", "x", "file", "p."),
            operation("y.", "y", "file", "p."),
            operation("p.", "p", "dir"),
            operation("q.", "q", "file"),
        )
        self.make("p/y.", "intruder")  # blocks restoring "y"
        journal = load_journal(self.journal)
        first = undo_journal(journal)
        self.assertIn("both names exist", first.failure or "")
        self.assertIn("y", first.failure or "")
        os.remove(self.real("p./y."))
        second = undo_journal(journal)
        self.assertIsNone(second.failure)
        self.assertEqual(self.snapshot(), {"p.": "<dir>", "p./x.": "x", "p./y.": "y", "q.": "q"})

    def test_neither_name_exists(self) -> None:
        result = undo_journal(
            load_journal(self.write_journal(self.header(), self.intent(1, "a", "b")))
        )
        self.assertIn("neither name exists", result.failure or "")

    def test_kind_changed(self) -> None:
        self.make("b/")
        path = self.write_journal(self.header(), self.intent(1, "a", "b", "file"))
        self.assertIn("no longer a file", undo_journal(load_journal(path)).failure or "")
        self.assertEqual(list(self.snapshot()), ["b"])

    def test_failed_rename_stops(self) -> None:
        self.make("b")
        path = self.write_journal(self.header(), self.intent(1, "a", "b"))
        with mock.patch("os.rename", side_effect=PermissionError(13, "locked")):
            result = undo_journal(load_journal(path))
        self.assertIn("locked", result.failure or "")
        self.assertIn(os.path.join(self.root, "b"), result.failure or "")

    def test_never_overwrites(self) -> None:
        self.make("b", "renamed")
        path = self.write_journal(self.header(), self.intent(1, "a", "b"))
        # The listing is stale on purpose: the old name appears just before the rename.
        real_kind = executor.entry_kind

        def kind_then_intrude(target: str):
            self.make("a", "intruder")
            return real_kind(target)

        with mock.patch.object(executor, "entry_kind", kind_then_intrude):
            result = undo_journal(load_journal(path))
        self.assertIn("target already exists", result.failure or "")
        self.assertEqual(self.snapshot(), {"a": "intruder", "b": "renamed"})

    def test_missing_root(self) -> None:
        header = {**self.header(), "root": self.scratch("gone")}
        result = undo_journal(load_journal(self.write_journal(header)))
        self.assertIn("root folder not found", result.failure or "")

    def test_many_entries_in_one_folder(self) -> None:
        names = [f"f{number}." for number in range(400)]
        for name in names:
            self.make(name)
        self.apply(*(operation(name, name[:-1]) for name in names))
        result = undo_journal(load_journal(self.journal))
        self.assertEqual((result.failure, len(result.restored)), (None, 400))
        self.assertEqual(sorted(self.snapshot()), sorted(names))
        self.assertTrue(os.path.isdir(fsutil.extended(self.root)))


if __name__ == "__main__":
    unittest.main()
