"""Command line interface: arguments, output and exit codes."""

import argparse
import io
import os
import shlex
import sys
from collections.abc import Sequence
from datetime import UTC, datetime

from . import InputError, __version__
from .executor import (
    apply_plan,
    check_journal_path,
    check_preconditions,
    describe,
    load_journal,
    load_plan,
    undo_journal,
)
from .fsutil import WINDOWS, resolve_root, write_output
from .planner import Finding, Options, audit, build_plan, execution_order, plan_to_json
from .report import report_format, safe_text, write_report
from .rules import PROFILES
from .scanner import ScanResult, read_list, scan_directory

OK, FINDINGS, BAD_INPUT, INCOMPLETE, INTERRUPTED = 0, 1, 2, 3, 130
SHOWN_LIMIT = 50


def _warn(message: str) -> None:
    print(safe_text(message), file=sys.stderr)


def _print_findings(findings: Sequence[Finding]) -> None:
    for item in findings[:SHOWN_LIMIT]:
        print(f'{item.code} {item.kind} "{safe_text(item.path)}": {safe_text(item.detail)}')
    if len(findings) > SHOWN_LIMIT:
        print(f"... {len(findings) - SHOWN_LIMIT} more")


def _load_source(args: argparse.Namespace) -> tuple[str | None, ScanResult, Options]:
    root: str | None = None
    if args.from_list is not None:
        result = read_list(args.from_list, args.exclude)
    else:
        root = resolve_root(args.directory)
        result = scan_directory(root, args.exclude)
    for message in result.errors:
        _warn(f"warning: {message}")
    if not args.dest_prefix:
        _warn("note: no --dest-prefix given; only the relative path length was measured")
    return root, result, Options(PROFILES[args.profile], args.dest_prefix, args.max_path)


def _protect_input(output: str, args: argparse.Namespace) -> None:
    source = args.from_list
    if source is not None and os.path.exists(output) and os.path.samefile(output, source):
        raise InputError(f"output would overwrite the input list: {output}")


def _scan(args: argparse.Namespace) -> int:
    if args.report is not None:
        report_format(args.report)  # reject a bad extension before a long scan
    _, result, options = _load_source(args)
    findings = audit(result.entries, options)
    entries = sum(not entry.excluded for entry in result.entries)
    if args.report is not None:
        _protect_input(args.report, args)
        write_report(args.report, args.profile, entries, findings, result.errors, args.force)
    _print_findings(findings)
    print(f"entries={entries} findings={len(findings)}")
    if result.errors:
        return INCOMPLETE
    return FINDINGS if findings else OK


def _plan(args: argparse.Namespace) -> int:
    root, result, options = _load_source(args)
    plan = build_plan(result.entries, root, options, args.replacement)
    _protect_input(args.out, args)
    write_output(args.out, plan_to_json(plan), args.force)
    _print_findings(plan.unresolved)
    print(f"operations={len(plan.operations)} unresolved={len(plan.unresolved)}")
    print(f"plan written: {safe_text(args.out)}")
    if result.errors:
        _warn("warning: scan incomplete; the plan covers only the folders that could be read")
        return INCOMPLETE
    return FINDINGS if plan.unresolved else OK


def _undo_hint(journal: str) -> str:
    if not WINDOWS:
        quoted = shlex.quote(journal)
    elif "$" in journal or "`" in journal:  # PowerShell expands these in double quotes
        quoted = "'" + journal.replace("'", "''") + "'"
    else:
        quoted = f'"{journal}"'
    return f"to undo: python -m path_preflight undo {quoted} --yes"


def _apply(args: argparse.Namespace) -> int:
    plan = load_plan(args.plan_file)
    if plan.root is None:
        raise InputError("plan has a null root (built from a list); it cannot be applied")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    journal = os.path.abspath(
        f"path-preflight-journal-{stamp}.jsonl" if args.journal is None else args.journal
    )
    if args.yes or args.journal is not None:
        check_journal_path(journal, plan.root)
    if failures := check_preconditions(plan):
        for failure in failures:
            _warn(f"error: precondition failed: {failure}")
        _warn("nothing was changed")
        return INCOMPLETE
    total = len(plan.operations)
    print(f"root: {safe_text(plan.root)}")
    if not args.yes:
        for op in execution_order(plan.operations):
            print(f"  [{op.kind}] {safe_text(describe(op))}")
        print(f"dry run: {total} operation(s); nothing changed. Add --yes to apply.")
        return OK
    try:
        outcome = apply_plan(plan, journal)
    except KeyboardInterrupt:
        if os.path.exists(journal):
            print(_undo_hint(journal), file=sys.stderr)
        raise
    print(f"renamed={outcome.renamed} planned={total}")
    print(f"journal: {journal}")
    if outcome.failure is not None:
        _warn(f"error: {outcome.failure}")
        print(_undo_hint(journal), file=sys.stderr)
        return INCOMPLETE
    print(_undo_hint(journal))
    return OK


def _undo(args: argparse.Namespace) -> int:
    journal = load_journal(args.journal)
    print(f"root: {safe_text(journal.root)}")
    if not args.yes:
        for op in reversed(journal.operations):
            current = "/".join((*op.parent, op.new))
            print(f"  [{op.kind}] " + safe_text(f'"{current}" -> "{op.old}"'))
        print(f"dry run: {len(journal.operations)} operation(s); nothing changed. Add --yes.")
        return OK
    result = undo_journal(journal)
    for label, operations in (("restored", result.restored), ("already restored", result.already)):
        for op in operations:
            print(f'{label}: "{safe_text("/".join(op.parts))}"')
    print(f"restored={len(result.restored)} already_restored={len(result.already)}")
    if result.failure is not None:
        _warn(f"error: {result.failure}")
        _warn("fix the problem, then run the same undo command again")
        return INCOMPLETE
    return OK


def positive_integer(text: str) -> int:
    if (value := int(text)) < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m path_preflight",
        description="Find names that will break at the destination and fix them reversibly.",
    )
    parser.add_argument("--version", action="version", version=f"path-preflight {__version__}")
    commands = parser.add_subparsers(required=True, metavar="COMMAND")

    source = argparse.ArgumentParser(add_help=False)
    where = source.add_mutually_exclusive_group(required=True)
    where.add_argument("directory", nargs="?", metavar="DIR", help="folder to examine")
    where.add_argument("--from-list", metavar="FILE", help="UTF-8 file, one path per line")
    source.add_argument("--profile", choices=list(PROFILES), default="windows")
    source.add_argument("--dest-prefix", default="", metavar="TEXT", help="destination folder")
    source.add_argument("--max-path", type=positive_integer, metavar="N", help="path limit")
    source.add_argument(
        "--exclude", action="append", default=[], metavar="GLOB", help="skip names (repeatable)"
    )

    scan = commands.add_parser("scan", parents=[source], help="report problem names")
    scan.add_argument("--report", metavar="FILE", help="write a .csv or .json report")
    scan.add_argument("--force", action="store_true", help="overwrite an existing report")
    scan.set_defaults(handler=_scan)

    plan = commands.add_parser("plan", parents=[source], help="propose renames")
    plan.add_argument("--out", required=True, metavar="FILE", help="plan file to write")
    plan.add_argument("--replacement", choices=["_", "-"], default="_")
    plan.add_argument("--force", action="store_true", help="overwrite an existing plan")
    plan.set_defaults(handler=_plan)

    apply = commands.add_parser("apply", help="carry out a plan (dry run without --yes)")
    apply.add_argument("plan_file", metavar="PLAN")
    apply.add_argument("--yes", action="store_true", help="really rename")
    apply.add_argument("--journal", metavar="FILE", help="new journal file outside the root")
    apply.set_defaults(handler=_apply)

    undo = commands.add_parser("undo", help="reverse a journal (dry run without --yes)")
    undo.add_argument("journal", metavar="JOURNAL")
    undo.add_argument("--yes", action="store_true", help="really rename back")
    undo.set_defaults(handler=_undo)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")
    args = build_parser().parse_args(argv)
    try:
        status: int = args.handler(args)
    except (InputError, OSError) as error:
        _warn(f"error: {error}")
        return BAD_INPUT
    except KeyboardInterrupt:
        _warn("interrupted")
        return INTERRUPTED
    return status
