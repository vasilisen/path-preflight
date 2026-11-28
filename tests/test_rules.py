import unittest

import helpers  # noqa: F401  (puts the repository on sys.path)

from path_preflight.rules import (
    PROFILES,
    RULE_TITLES,
    check_name,
    collision_key,
    utf16_length,
)

WINDOWS, SHAREPOINT, PORTABLE = (PROFILES[n] for n in ("windows", "sharepoint", "portable"))


def codes(name: str, profile=WINDOWS) -> list[str]:
    return [code for code, _ in check_name(name, profile)]


class NameRuleTests(unittest.TestCase):
    def test_forbidden_characters(self) -> None:
        for char in '<>:"/\\|?*':
            for profile in PROFILES.values():
                self.assertEqual(codes(f"a{char}b", profile), ["PP001"], char)

    def test_control_characters(self) -> None:
        for number in range(32):
            self.assertEqual(codes(f"a{chr(number)}b"), ["PP002"], number)
        self.assertEqual(codes("a\x7fb"), [])

    def test_edges(self) -> None:
        for name in ("a.", "a ", "a. . "):
            self.assertEqual(codes(name), ["PP003"], name)
        self.assertEqual(codes(" a"), [])
        self.assertEqual(codes(" a", SHAREPOINT), ["PP004"])
        self.assertEqual(codes(" a", PORTABLE), ["PP004"])

    def test_reserved_names(self) -> None:
        reserved = ["CON", "prn", "Aux.txt", "NUL.tar.gz", "COM1", "lpt9.log", "CON .txt"]
        reserved += [f"{port}{digit}" for port in ("COM", "LPT") for digit in "\u00b9\u00b2\u00b3"]
        for name in reserved:
            self.assertEqual(codes(name), ["PP005"], name)
        for name in ("CONSOLE", "COM10", "xCON", ".CON", "COM0", "LPT0"):
            self.assertEqual(codes(name), [], name)
        for name in ("COM0", "lpt0.txt"):
            self.assertEqual(codes(name, SHAREPOINT), ["PP005"], name)
            self.assertEqual(codes(name, PORTABLE), [], name)

    def test_name_length_in_utf16_units_and_utf8_bytes(self) -> None:
        self.assertEqual(codes("a" * 255, PORTABLE), [])
        self.assertEqual(codes("a" * 256), ["PP006"])
        astral = "\U0001f600" * 128  # 128 code points, 256 UTF-16 units
        self.assertEqual(utf16_length(astral), 256)
        self.assertEqual(codes(astral), ["PP006"])
        self.assertEqual(codes("\u4e2d" * 86), [])  # 258 bytes but only 86 units
        self.assertEqual(codes("\u4e2d" * 86, PORTABLE), ["PP006"])

    def test_sharepoint_blocked_names(self) -> None:
        for name in (".lock", ".LOCK", "Desktop.INI", "~$x.docx", "a_vti_b", "A_VTI_B"):
            self.assertEqual(codes(name, SHAREPOINT), ["PP009"], name)
            self.assertEqual(codes(name, WINDOWS), [], name)
            self.assertEqual(codes(name, PORTABLE), [], name)
        for name in ("a.lock", "x~$", "_vti"):
            self.assertEqual(codes(name, SHAREPOINT), [], name)

    def test_unpaired_surrogate(self) -> None:
        for profile in PROFILES.values():
            self.assertEqual(codes("a\udc80", profile), ["PP010"])
        self.assertEqual(codes("a\U0001f600"), [])

    def test_collision_key(self) -> None:
        self.assertEqual(collision_key("Caf\u00c9"), collision_key("cafe\u0301"))
        self.assertNotEqual(collision_key("a"), collision_key("a "))

    def test_profile_table(self) -> None:
        limits = {name: profile.max_path for name, profile in PROFILES.items()}
        self.assertEqual(limits, {"windows": 259, "sharepoint": 400, "portable": 259})
        self.assertEqual(sorted(RULE_TITLES), [f"PP{n:03d}" for n in range(1, 11)])


if __name__ == "__main__":
    unittest.main()
