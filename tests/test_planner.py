import json
import random
import unittest

import helpers  # noqa: F401  (puts the repository on sys.path)

from path_preflight.planner import Options, Plan, audit, build_plan, plan_to_json
from path_preflight.rules import PROFILES, check_name, collision_key, fits
from path_preflight.scanner import Entry


def entries(*paths: str, excluded: tuple[str, ...] = ()) -> list[Entry]:
    """Build entries from '/' paths; parents are implied and a trailing '/' marks a folder."""
    found: dict[tuple[str, ...], Entry] = {}
    for path in paths:
        names = path.removesuffix("/").split("/")
        for depth in range(1, len(names) + 1):
            parts = tuple(names[:depth])
            folder = depth < len(names) or path.endswith("/")
            if folder or parts not in found:
                kind = "dir" if folder else "file"
                found[parts] = Entry(parts, kind, "/".join(parts) in excluded)
    return list(found.values())


def plan(
    items: list[Entry], profile: str = "windows", replacement: str = "_", **options: object
) -> Plan:
    return build_plan(items, None, Options(PROFILES[profile], **options), replacement)


def renames(result: Plan) -> dict[str, str]:
    return {"/".join(op.parts): op.new for op in result.operations}


def open_items(result: Plan) -> list[tuple[str, str]]:
    return [(item.path, item.code) for item in result.unresolved]


class SanitizeTests(unittest.TestCase):
    def one(self, name: str, profile: str = "windows", replacement: str = "_") -> str:
        result = plan(entries(name), profile, replacement)
        self.assertEqual(result.unresolved, ())
        return renames(result)[name]

    def test_characters_and_edges(self) -> None:
        self.assertEqual(self.one("a<b>c\x01"), "a_b_c_")
        self.assertEqual(self.one("a?b. . ", replacement="-"), "a-b")
        self.assertEqual(self.one("  x ", "sharepoint"), "x")

    def test_empty_result_uses_replacement(self) -> None:
        self.assertEqual(self.one(". ."), "_")
        self.assertEqual(self.one("   ", "portable", "-"), "-")

    def test_reserved_names(self) -> None:
        self.assertEqual(self.one("CON.tar.gz"), "CON_.tar.gz")
        self.assertEqual(self.one("nul", replacement="-"), "nul-")
        self.assertEqual(self.one("CON ."), "CON_")
        self.assertEqual(self.one("CON .txt"), "CON_ .txt")
        self.assertEqual(self.one(" aux", "portable"), "aux_")

    def test_truncation_keeps_code_points_and_extension(self) -> None:
        new = self.one("\U0001f600" * 140 + ".txt")
        self.assertEqual(new, "\U0001f600" * 125 + ".txt")

    def test_long_extension_and_folders_are_not_preserved(self) -> None:
        fifteen, sixteen = "." + "e" * 15, "." + "e" * 16
        self.assertTrue(self.one("a" * 300 + fifteen).endswith(fifteen))
        self.assertEqual(self.one("a" * 300 + sixteen), "a" * 255)
        result = plan(entries("a" * 300 + ".txt/"))
        self.assertEqual(result.operations[0].new, "a" * 255)

    def test_truncation_strips_new_trailing_space(self) -> None:
        self.assertEqual(self.one("a" * 254 + " bcd"), "a" * 254)

    def test_truncation_that_creates_a_reserved_name_gets_a_suffix(self) -> None:
        self.assertEqual(self.one("CON" + " " * 300 + "x"), "CON" + " " * 250 + "_2")

    def test_suffix_truncates_further(self) -> None:
        long = "a" * 251
        result = plan(entries(long + ".txt", long + "bbb.txt"))
        self.assertEqual(list(renames(result).values()), ["a" * 249 + "_2.txt"])


class CollisionTests(unittest.TestCase):
    def test_keeper_is_first_clean_member(self) -> None:
        self.assertEqual(renames(plan(entries("a", "A"))), {"a": "a_2"})

    def test_group_without_clean_member_renames_all(self) -> None:
        result = plan(entries("A.", "a."))
        self.assertEqual(renames(result), {"A.": "A", "a.": "a_2"})
        self.assertEqual(result.unresolved, ())

    def test_new_names_never_reuse_an_original_name(self) -> None:
        # "a." must not take "a", and "a" is not freed by any rename: no swaps or chains.
        self.assertEqual(renames(plan(entries("a", "a.", "a_2"))), {"a.": "a_3"})

    def test_folder_suffix_goes_after_the_whole_name(self) -> None:
        self.assertEqual(renames(plan(entries("v1.0/", "V1.0/"))), {"v1.0": "v1.0_2"})

    def test_excluded_names_stay_taken(self) -> None:
        result = plan(entries("a?", "a_", excluded=("a_",)))
        self.assertEqual(renames(result), {"a?": "a__2"})  # "a_" is excluded but occupied

    def test_collisions_are_per_folder(self) -> None:
        self.assertEqual(renames(plan(entries("x/a", "y/A"))), {})

    def test_two_blocked_names_in_one_group_stay_unresolved(self) -> None:
        result = plan(entries("Desktop.ini", "desktop.ini"), "sharepoint")
        self.assertEqual(result.operations, ())  # both are PP009: neither is renamed
        self.assertEqual(
            open_items(result),
            [
                ("Desktop.ini", "PP008"),
                ("Desktop.ini", "PP009"),
                ("desktop.ini", "PP008"),
                ("desktop.ini", "PP009"),
            ],
        )

    def test_a_renamed_name_cannot_take_a_blocked_one(self) -> None:
        # "desktop_2.ini" is taken, so the suffix moves on past it.
        result = plan(entries("desktop.ini.", "Desktop_2.ini"), "sharepoint")
        self.assertEqual(renames(result), {"desktop.ini.": "desktop_3.ini"})

    def test_sanitized_name_blocked_by_sharepoint(self) -> None:
        result = plan(entries("_vti:"), "sharepoint")
        self.assertEqual(result.operations, ())
        self.assertEqual(open_items(result), [("_vti:", "PP001")])

    def test_blocked_result_cured_by_suffix(self) -> None:
        self.assertEqual(
            renames(plan(entries("desktop.ini."), "sharepoint")),
            {"desktop.ini.": "desktop_2.ini"},
        )


class SurrogateTests(unittest.TestCase):
    def test_entry_and_everything_below_stay(self) -> None:
        result = plan(entries("d\udc80/CON", "d\udc80/x.", "d\udc80/X", "d\udc80/x", "e?"))
        self.assertEqual(renames(result), {"e?": "e_"})
        listed = open_items(result)
        for expected in (
            ("d\udc80", "PP010"),
            ("d\udc80/CON", "PP005"),
            ("d\udc80/X", "PP008"),
            ("d\udc80/x", "PP008"),
        ):
            self.assertIn(expected, listed)

    def test_findings_are_marked_not_fixable(self) -> None:
        findings = audit(entries("d\udc80/CON", "NUL"), Options(PROFILES["windows"]))
        fixable = {f.path: f.fixable for f in findings}
        self.assertEqual(fixable, {"NUL": True, "d\udc80": False, "d\udc80/CON": False})


class PathLengthTests(unittest.TestCase):
    def test_prefix_slashes_are_removed(self) -> None:
        for prefix in ("abc", "abc/", "abc\\\\"):
            found = audit(entries("de"), Options(PROFILES["windows"], prefix, 5))
            self.assertEqual([f.code for f in found], ["PP007"], prefix)
            self.assertEqual(audit(entries("d"), Options(PROFILES["windows"], prefix, 5)), [])

    def test_empty_prefix_has_no_separator(self) -> None:
        self.assertEqual(audit(entries("abcde"), Options(PROFILES["windows"], "", 5)), [])

    def test_folders_are_checked_and_length_is_in_utf16_units(self) -> None:
        found = audit(entries("\U0001f600\U0001f600/"), Options(PROFILES["windows"], "", 3))
        self.assertEqual([(f.kind, f.code) for f in found], [("dir", "PP007")])

    def test_projected_names_decide_what_is_unresolved(self) -> None:
        longer = plan(entries("CON/ab"), max_path=6)  # becomes CON_/ab: 7 units
        self.assertEqual(open_items(longer), [("CON/ab", "PP007")])
        shorter = plan(entries("abc.   /d"), max_path=6)  # becomes abc/d
        self.assertEqual(shorter.unresolved, ())


class PlanOutputTests(unittest.TestCase):
    def test_order_deepest_first_then_original_path(self) -> None:
        result = plan(entries("b./c./d.", "a./z.", "e."))
        paths = ["/".join(op.parts) for op in result.operations]
        self.assertEqual(paths, ["b./c./d.", "a./z.", "b./c.", "a.", "b.", "e."])

    def test_json_is_ascii_and_independent_of_input_order(self) -> None:
        items = entries("caf\u00e9/CON", "caf\u00e9/a?", "b./x", "B./x", "d\udc80")
        first = plan_to_json(plan(items))
        random.Random(7).shuffle(items)
        self.assertEqual(plan_to_json(plan(items)), first)
        self.assertTrue(first.isascii())
        document = json.loads(first)
        self.assertEqual(list(document), ["version", "root", "profile", "operations", "unresolved"])
        self.assertEqual(list(document["operations"][0]), ["parent", "old", "new", "kind", "codes"])

    def test_randomised_trees_never_produce_a_clash(self) -> None:
        pieces = ["a", "A", "_", "_2", ".", " ", "?", "CON", "com0", "\u00e9", "e\u0301"]
        pieces += ["~$", "_vti_", "desktop.ini", "x" * 130, "\U0001f600" * 70, ".txt", "\udc80"]
        chooser = random.Random(20261128)
        for round_number in range(1500):
            profile = PROFILES[("windows", "sharepoint", "portable")[round_number % 3]]
            names = {
                "".join(chooser.choices(pieces, k=chooser.randint(1, 4))) for _ in range(8)
            } - {".", ".."}
            items = [Entry((name,), chooser.choice(["file", "dir"])) for name in sorted(names)]
            result = build_plan(items, None, Options(profile))
            originals = {collision_key(name) for name in names}
            changed = {op.old: op.new for op in result.operations}
            targets = [collision_key(new) for new in changed.values()]
            self.assertEqual(len(targets), len(set(targets)), changed)
            self.assertFalse(originals & set(targets), changed)
            for new in changed.values():
                self.assertEqual(check_name(new, profile), [], (new, changed))
                self.assertTrue(fits(new, profile))
            # Anything still wrong afterwards must be listed as unresolved.
            after = {changed.get(name, name): name for name in names}
            self.assertEqual(len(after), len(names))
            listed = {(item.parts[0], item.code) for item in result.unresolved}
            for finding in audit([Entry((n,), "file") for n in after], Options(profile)):
                if finding.code != "PP007":
                    self.assertIn((after[finding.parts[0]], finding.code), listed, changed)


if __name__ == "__main__":
    unittest.main()
