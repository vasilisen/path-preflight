"""Validate, apply and undo rename plans. Plan and journal files are untrusted input."""

import errno
import json
import os
import stat
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from io import FileIO
from typing import cast

from . import InputError
from .fsutil import KINDS, WINDOWS, Kind, entry_kind, extended, is_inside, join, resolve_root
from .planner import Operation, Plan, execution_order
from .rules import PROFILES, Profile, check_name, collision_key

_SEPARATORS = "/\0\\" if WINDOWS else "/\0"


class _Blocked(Exception):
    """The current state of the filesystem does not permit a rename."""


@dataclass(frozen=True)
class ApplyResult:
    renamed: int
    failure: str | None = None


@dataclass(frozen=True)
class Journal:
    root: str
    operations: tuple[Operation, ...]  # journal order, without the failed ones


@dataclass
class UndoResult:
    restored: list[Operation] = field(default_factory=list)
    already: list[Operation] = field(default_factory=list)
    failure: str | None = None


def describe(operation: Operation) -> str:
    return f'"{"/".join(operation.parts)}" -> "{operation.new}"'


# Parsing untrusted files


def _absolute_root(root: str) -> str:
    if not os.path.isabs(root) or (WINDOWS and not os.path.splitdrive(root)[0]):
        raise InputError(f"root is not an absolute path: {root!r}")
    return resolve_root(root)


def _parse_operation(item: object, label: str) -> Operation:
    if not isinstance(item, dict) or not isinstance(item.get("parent"), list):
        raise InputError(f"{label}: expected an object with a 'parent' list")
    parent, old, new = item["parent"], item.get("old"), item.get("new")
    for name in (*parent, old, new):
        if (
            not isinstance(name, str)
            or name in ("", ".", "..")
            or any(char in name for char in _SEPARATORS)
        ):
            raise InputError(f"{label}: unsafe path segment {name!r}")
    kind, codes = item.get("kind"), item.get("codes", [])
    if kind not in KINDS:
        raise InputError(f"{label}: 'kind' must be one of {', '.join(KINDS)}")
    if not isinstance(codes, list) or not all(isinstance(code, str) for code in codes):
        raise InputError(f"{label}: 'codes' must be a list of text values")
    if old == new:
        raise InputError(f"{label}: 'old' and 'new' are identical")
    return Operation(tuple(parent), cast(str, old), cast(str, new), cast(Kind, kind), tuple(codes))


def _check_new_names(operations: tuple[Operation, ...], profile: Profile) -> None:
    sources: set[tuple[str, ...]] = set()
    targets: set[tuple[tuple[str, ...], str]] = set()
    for number, operation in enumerate(operations, start=1):
        # PP009 is advisory for a chosen name; every other per-name rule must pass.
        broken = {code for code, _ in check_name(operation.new, profile)} - {"PP009"}
        if broken:
            raise InputError(
                f"operation {number}: new name {operation.new!r} breaks {', '.join(sorted(broken))}"
            )
        target = (operation.parent, collision_key(operation.new))
        if operation.parts in sources:
            raise InputError(f"operation {number}: duplicate source")
        if target in targets:
            raise InputError(f"operation {number}: another operation has the same target")
        sources.add(operation.parts)
        targets.add(target)


def load_plan(path: str) -> Plan:
    """Read a plan and run every check that does not need the target filesystem."""
    try:
        with open(path, encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except OSError as error:
        raise InputError(f"cannot read plan {path}: {error.strerror}") from error
    except (ValueError, RecursionError) as error:
        raise InputError(f"plan {path} is not valid UTF-8 JSON: {error}") from error
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise InputError("unsupported plan: expected a JSON object with version 1")
    name, root = data.get("profile"), data.get("root", 0)
    if not isinstance(name, str) or name not in PROFILES:
        raise InputError(f"plan has an unknown profile: {name!r}")
    if root is not None and not isinstance(root, str):
        raise InputError("plan 'root' must be a path or null")
    items = data.get("operations")
    if not isinstance(items, list) or not isinstance(data.get("unresolved"), list):
        raise InputError("plan needs 'operations' and 'unresolved' lists")
    operations = tuple(
        _parse_operation(item, f"operation {number}") for number, item in enumerate(items, start=1)
    )
    _check_new_names(operations, PROFILES[name])
    return Plan(None if root is None else _absolute_root(root), name, operations)


def _is_json(line: bytes) -> bool:
    try:
        json.loads(line)
    except (ValueError, RecursionError):
        return False
    return True


def load_journal(path: str) -> Journal:
    """Read a journal, ignoring only a final line that a crash cut short."""
    try:
        with open(path, "rb") as handle:
            lines = handle.read().split(b"\n")
    except OSError as error:
        raise InputError(f"cannot read journal {path}: {error.strerror}") from error
    # The last item is empty after a newline, otherwise an unterminated line.
    if not _is_json(lines[-1]):
        lines.pop()
    root: str | None = None
    intents: dict[int, Operation] = {}
    failed: set[int] = set()
    for number, line in enumerate(lines, start=1):
        label = f"journal line {number}"
        try:
            record = json.loads(line)
        except (ValueError, RecursionError) as error:
            raise InputError(f"{label}: not valid JSON") from error
        if not isinstance(record, dict):
            raise InputError(f"{label}: not a JSON object")
        kind, seq = record.get("type"), record.get("seq")
        if number == 1:
            if kind != "header" or record.get("version") != 1:
                raise InputError(f"{label}: expected a version 1 header")
            header_root = record.get("root")
            if not isinstance(header_root, str) or not os.path.isabs(header_root):
                raise InputError(f"{label}: header needs an absolute root path")
            root = _absolute_root(header_root)
        elif kind == "intent" and type(seq) is int and seq not in intents:
            intents[seq] = _parse_operation(record, label)
        elif kind in ("done", "failed") and type(seq) is int and seq in intents:
            if kind == "failed":
                failed.add(seq)
        else:
            raise InputError(f"{label}: unexpected or malformed record")
    if root is None:
        raise InputError(f"journal {path} has no complete header")
    return Journal(root, tuple(op for seq, op in intents.items() if seq not in failed))


# Filesystem checks and the single rename primitive


class _Tree:
    """Cached folder listings, so that names are matched exactly and not by alias."""

    def __init__(self, root: str) -> None:
        self.root = extended(root)
        self._names: dict[str, set[str]] = {}
        self._keys: dict[str, dict[str, list[str]]] = {}

    def names(self, folder: str) -> set[str]:
        if folder not in self._names:
            self._names[folder] = set(os.listdir(folder))
        return self._names[folder]

    def names_like(self, folder: str, name: str) -> list[str]:
        """Existing names in a folder that share a collision key with name."""
        if folder not in self._keys:
            keys: dict[str, list[str]] = {}
            for existing in self.names(folder):
                keys.setdefault(collision_key(existing), []).append(existing)
            self._keys[folder] = keys
        return self._keys[folder].get(collision_key(name), [])

    def folder(self, parent: tuple[str, ...]) -> str:
        """Locate a parent, requiring exact names and real folders (never links)."""
        path = self.root
        for depth, name in enumerate(parent, start=1):
            listed = name in self.names(path)
            path = join(path, name)
            shown = "/".join(parent[:depth])
            if not listed:
                raise _Blocked(f'parent folder "{shown}" not found')
            if entry_kind(path) != "dir":
                raise _Blocked(f'parent "{shown}" is a link or not a folder')
        return path

    def record_rename(self, folder: str, source: str, target: str) -> None:
        self.names(folder).discard(source)
        self.names(folder).add(target)
        stale = join(folder, source)
        for path in [p for p in self._names if p == stale or p.startswith(stale + os.sep)]:
            del self._names[path]


def _would_overwrite(
    folder: str, old: str, new: str, listing: Callable[[], Collection[str]]
) -> bool:
    try:
        found = os.lstat(join(folder, new))
    except FileNotFoundError:
        return False
    # A case-only change finds the source itself on a case-insensitive filesystem.
    return new in listing() or not os.path.samestat(os.lstat(join(folder, old)), found)


def _rename(folder: str, old: str, new: str) -> None:
    """Rename inside one folder, checking immediately beforehand that nothing is replaced."""
    if _would_overwrite(folder, old, new, lambda: os.listdir(folder)):
        raise FileExistsError(errno.EEXIST, "target already exists", join(folder, new))
    os.rename(join(folder, old), join(folder, new))


# Apply


def check_journal_path(journal: str, root: str) -> None:
    if is_inside(journal, extended(root)):
        raise InputError(f"journal must be outside the root folder (see --journal): {journal}")
    if os.path.lexists(journal):
        raise InputError(f"journal already exists: {journal}")


def _check_operation(tree: _Tree, operation: Operation) -> None:
    folder = tree.folder(operation.parent)
    names = tree.names(folder)
    if operation.old not in names:
        raise _Blocked("source not found")
    actual = entry_kind(join(folder, operation.old))
    if actual != operation.kind:
        raise _Blocked(f"source is a {actual}, but the plan says {operation.kind}")
    clashes = [n for n in tree.names_like(folder, operation.new) if n != operation.old]
    if clashes or _would_overwrite(folder, operation.old, operation.new, lambda: names):
        raise _Blocked("target collides with an existing name")


def check_preconditions(plan: Plan) -> list[str]:
    """List every reason the filesystem does not permit the plan (empty if it does)."""
    if plan.root is None:
        raise InputError("plan has a null root (built from a list); it cannot be applied")
    if not os.path.isdir(extended(plan.root)):
        return [f"root folder not found: {plan.root}"]
    tree = _Tree(plan.root)
    failures: list[str] = []
    for operation in execution_order(plan.operations):
        try:
            _check_operation(tree, operation)
        except (_Blocked, OSError) as error:
            failures.append(f"{describe(operation)}: {error}")
    return failures


def _create_journal(path: str) -> FileIO:
    try:
        journal = open(path, "xb", buffering=0)  # noqa: SIM115 - the caller closes it
    except OSError as error:
        raise InputError(f"cannot create journal {path}: {error.strerror}") from error
    if not stat.S_ISREG(os.fstat(journal.fileno()).st_mode):
        journal.close()
        raise InputError(f"journal is not a regular file: {path}")
    return journal


def _record(journal: FileIO, record: dict[str, object]) -> None:
    """Append one JSON line and force it to disk."""
    data = memoryview((json.dumps(record) + "\n").encode("ascii"))
    while data:
        data = data[journal.write(data) :]
    os.fsync(journal.fileno())


def apply_plan(plan: Plan, journal_path: str) -> ApplyResult:
    """Rename deepest first, journaling each intent durably before touching anything.

    Call check_journal_path() and check_preconditions() first.
    """
    if plan.root is None:
        raise InputError("plan has a null root; it cannot be applied")
    root = extended(plan.root)
    renamed = 0
    with _create_journal(journal_path) as journal:
        try:
            _record(journal, {"type": "header", "version": 1, "root": plan.root})
        except OSError as error:
            raise InputError(f"cannot write journal {journal_path}: {error}") from error
        for seq, op in enumerate(execution_order(plan.operations), start=1):
            step = "writing the journal"
            try:
                intent = {"parent": op.parent, "old": op.old, "new": op.new, "kind": op.kind}
                _record(journal, {"type": "intent", "seq": seq, **intent})
                step = "rename"
                _rename(join(root, *op.parent), op.old, op.new)
                renamed += 1
                step = "writing the journal"
                _record(journal, {"type": "done", "seq": seq})
            except OSError as error:
                failure = f"{step} failed at {describe(op)}: {error}"
                if step == "rename":
                    try:
                        _record(journal, {"type": "failed", "seq": seq, "error": str(error)})
                    except OSError as journal_error:
                        failure += f"; the journal could not record it: {journal_error}"
                return ApplyResult(renamed, failure)
    return ApplyResult(renamed)


# Undo


def undo_journal(journal: Journal) -> UndoResult:
    """Reverse the journaled renames, newest first, stopping at the first problem.

    State is read from the filesystem, so running this again is safe.
    """
    result = UndoResult()
    if not os.path.isdir(extended(journal.root)):
        result.failure = f"root folder not found: {journal.root}"
        return result
    tree = _Tree(journal.root)
    for op in reversed(journal.operations):
        try:
            folder = tree.folder(op.parent)
            has_old, has_new = op.old in tree.names(folder), op.new in tree.names(folder)
            if has_old == has_new:
                raise _Blocked("both names exist" if has_old else "neither name exists")
            if has_old:
                result.already.append(op)
                continue
            if entry_kind(join(folder, op.new)) != op.kind:
                raise _Blocked(f"the renamed entry is no longer a {op.kind}")
            _rename(folder, op.new, op.old)
            tree.record_rename(folder, op.new, op.old)
            result.restored.append(op)
        except (_Blocked, OSError, UnicodeError) as error:
            path = join(journal.root, *op.parent, op.new)
            result.failure = f'cannot restore "{path}" to "{op.old}": {error}'
            break
    return result
