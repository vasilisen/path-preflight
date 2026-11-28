"""Client reports (CSV and JSON) and safe text for the terminal."""

import csv
import io
import json
import os
from collections.abc import Sequence

from . import InputError
from .fsutil import write_output
from .planner import Finding
from .rules import RULE_TITLES

CSV_COLUMNS = ("path", "kind", "code", "rule", "detail", "fixable")
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def safe_text(text: str) -> str:
    """Escape control and unprintable characters so that names cannot corrupt output."""
    return "".join(
        char if char.isprintable() else char.encode("unicode_escape").decode("ascii")
        for char in text
    )


def _cell(value: str) -> str:
    """Stop a spreadsheet from treating a file name as a formula."""
    return "'" + value if value.startswith(_FORMULA_STARTS) else value


def _csv_text(findings: Sequence[Finding]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(CSV_COLUMNS)
    for item in findings:
        fixable = "yes" if item.fixable else "no"
        row = (item.path, item.kind, item.code, RULE_TITLES[item.code], item.detail, fixable)
        writer.writerow([_cell(value) for value in row])
    return buffer.getvalue()


def _json_text(
    profile: str, entries: int, findings: Sequence[Finding], scan_errors: Sequence[str]
) -> str:
    document = {
        "profile": profile,
        "entries": entries,
        "findings": [
            {
                "path": item.path,
                "kind": item.kind,
                "code": item.code,
                "rule": RULE_TITLES[item.code],
                "detail": item.detail,
                "fixable": item.fixable,
            }
            for item in findings
        ],
        "scan_errors": list(scan_errors),
    }
    return json.dumps(document, indent=2) + "\n"


def report_format(path: str) -> str:
    suffix = os.path.splitext(path)[1].lower()
    if suffix not in (".csv", ".json"):
        raise InputError(f"report must end in .csv or .json: {path}")
    return suffix


def write_report(
    path: str,
    profile: str,
    entries: int,
    findings: Sequence[Finding],
    scan_errors: Sequence[str],
    force: bool,
) -> None:
    if report_format(path) == ".csv":
        write_output(path, _csv_text(findings), force, "utf-8-sig", "backslashreplace")
    else:
        write_output(path, _json_text(profile, entries, findings, scan_errors), force)
