import csv
import io
import json
import unittest

from helpers import TempTreeTest

from path_preflight import InputError
from path_preflight.planner import Finding
from path_preflight.report import report_format, safe_text, write_report


def finding(path: str, detail: str = "detail") -> Finding:
    return Finding(tuple(path.split("/")), "file", "PP001", detail, True)


class SafeTextTests(unittest.TestCase):
    def test_escapes_unprintable_characters_only(self) -> None:
        self.assertEqual(safe_text("caf\u00e9 \\ ok"), "caf\u00e9 \\ ok")
        self.assertEqual(
            safe_text("a\nb\tc\x1b[2J\x7f\u202e\udc80"),
            "a\\nb\\tc\\x1b[2J\\x7f\\u202e\\udc80",
        )


class ReportTests(TempTreeTest):
    def write(self, name: str, findings: list[Finding], errors: tuple[str, ...] = ()) -> bytes:
        path = self.scratch(name)
        write_report(path, "windows", 3, findings, list(errors), force=False)
        with open(path, "rb") as handle:
            return handle.read()

    def test_csv_columns_and_formula_guard(self) -> None:
        names = ["=1", "+1", "-1", "@1", "\t1", "\r1", "a=1", 'x,"y"\nz']
        data = self.write("r.csv", [finding(name, "=detail") for name in names])
        rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"), newline="")))
        self.assertEqual(rows[0], ["path", "kind", "code", "rule", "detail", "fixable"])
        self.assertEqual(
            [row[0] for row in rows[1:]],
            ["'=1", "'+1", "'-1", "'@1", "'\t1", "'\r1", "a=1", 'x,"y"\nz'],
        )
        self.assertEqual(rows[1][1:], ["file", "PP001", "Forbidden character", "'=detail", "yes"])

    def test_surrogates_are_escaped_in_both_formats(self) -> None:
        items = [finding("a\udc80/caf\u00e9")]
        self.assertIn(b"a\\udc80/caf\xc3\xa9", self.write("r.csv", items))
        data = self.write("r.json", items, ("cannot read folder x",))
        self.assertTrue(data.isascii())
        document = json.loads(data)
        self.assertEqual(list(document), ["profile", "entries", "findings", "scan_errors"])
        self.assertEqual(document["findings"][0]["path"], "a\udc80/caf\u00e9")
        self.assertEqual(document["scan_errors"], ["cannot read folder x"])
        self.assertEqual((document["profile"], document["entries"]), ("windows", 3))

    def test_extension(self) -> None:
        self.assertEqual(report_format("A.CSV"), ".csv")
        for path in ("a.txt", "a", "a.csv.bak"):
            with self.assertRaisesRegex(InputError, "csv or .json"):
                report_format(path)


if __name__ == "__main__":
    unittest.main()
