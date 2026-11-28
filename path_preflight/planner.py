"""Turn scanned entries into findings and a collision-free rename plan. Pure logic."""

import json
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass
from itertools import count

from .fsutil import Kind
from .rules import (
    CONTROL_CHARACTERS,
    INVALID_CHARACTERS,
    NAME_LIMIT,
    UNRENAMABLE,
    Profile,
    check_name,
    collision_key,
    fits,
    has_surrogate,
    reserved_base,
    utf16_length,
)
from .scanner import Entry

_EXTENSION_LIMIT = 16  # characters, including the dot


@dataclass(frozen=True)
class Options:
    profile: Profile
    dest_prefix: str = ""
    max_path: int | None = None  # overrides the profile's limit


@dataclass(frozen=True)
class Finding:
    parts: tuple[str, ...]
    kind: Kind
    code: str
    detail: str
    fixable: bool

    @property
    def path(self) -> str:
        return "/".join(self.parts)


@dataclass(frozen=True)
class Operation:
    parent: tuple[str, ...]  # original names
    old: str
    new: str
    kind: Kind
    codes: tuple[str, ...] = ()

    @property
    def parts(self) -> tuple[str, ...]:
        return (*self.parent, self.old)


@dataclass(frozen=True)
class Plan:
    root: str | None  # None for a plan built from a listing
    profile: str
    operations: tuple[Operation, ...]
    unresolved: tuple[Finding, ...] = ()


def execution_order(operations: Iterable[Operation]) -> list[Operation]:
    """Deepest first, so that every parent path is still valid when it is used."""
    return sorted(operations, key=lambda op: (-len(op.parent), op.parts))


def _by_folder(entries: Iterable[Entry]) -> dict[tuple[str, ...], list[Entry]]:
    folders: dict[tuple[str, ...], list[Entry]] = {}
    for entry in entries:
        folders.setdefault(entry.parts[:-1], []).append(entry)
    return folders


def _collision_groups(siblings: Iterable[Entry]) -> dict[str, list[Entry]]:
    """Group the reported siblings by collision key, each group in code point order."""
    groups: dict[str, list[Entry]] = {}
    for entry in sorted(siblings, key=lambda item: item.name):
        if not entry.excluded:
            groups.setdefault(collision_key(entry.name), []).append(entry)
    return groups


def _length_problem(parts: Sequence[str], options: Options) -> str | None:
    prefix = options.dest_prefix.rstrip("/\\")
    length = utf16_length("/".join([prefix, *parts] if prefix else parts))
    limit = options.profile.max_path if options.max_path is None else options.max_path
    if length <= limit:
        return None
    return f"destination path is {length} UTF-16 units; limit is {limit}"


def audit(entries: Sequence[Entry], options: Options) -> list[Finding]:
    """Return every finding, sorted by path and then rule code."""
    findings: list[Finding] = []
    for parent, siblings in _by_folder(entries).items():
        below_surrogate = any(map(has_surrogate, parent))
        for group in _collision_groups(siblings).values():
            for entry in group:
                problems = check_name(entry.name, options.profile)
                if len(group) > 1:
                    others = ", ".join(f'"{other.name}"' for other in group if other is not entry)
                    problems.append(("PP008", f"collides with {others}"))
                fixable = not below_surrogate and not UNRENAMABLE & {code for code, _ in problems}
                findings.extend(
                    Finding(entry.parts, entry.kind, code, detail, fixable)
                    for code, detail in problems
                )
                if too_long := _length_problem(entry.parts, options):
                    findings.append(Finding(entry.parts, entry.kind, "PP007", too_long, False))
    return sorted(findings, key=lambda item: (item.path, item.code))


def _split_extension(name: str, kind: Kind) -> tuple[str, str]:
    dot = name.rfind(".")
    if kind != "dir" and dot > 0 and len(name) - dot <= _EXTENSION_LIMIT:
        return name[:dot], name[dot:]
    return name, ""


def _sanitize(name: str, profile: Profile, replacement: str) -> str:
    """Repair characters, edges and reserved names. Length is handled by _fit()."""
    invalid = INVALID_CHARACTERS | CONTROL_CHARACTERS
    text = "".join(replacement if char in invalid else char for char in name)
    if profile.forbids_leading_space:
        text = text.lstrip(" ")
    text = text.rstrip(". ") or replacement
    if (base := reserved_base(text, profile)) is not None:
        text = base + replacement + text[len(base) :]
    return text


def _fit(name: str, kind: Kind, suffix: str, profile: Profile, replacement: str) -> str:
    """Add a suffix and truncate on code point boundaries, keeping a file's extension."""
    stem, extension = _split_extension(name, kind)
    stem = stem[:NAME_LIMIT]
    while stem and not fits(stem + suffix + extension, profile):
        stem = stem[:-1]
    return (stem + suffix + extension).rstrip(". ") or replacement


def _free_name(entry: Entry, taken: set[str], profile: Profile, replacement: str) -> str | None:
    """Return a valid unused name, or None when no automatic name can be valid."""
    base = _sanitize(entry.name, profile, replacement)
    rejected = 0
    for number in count(1):
        suffix = "" if number == 1 else f"_{number}"
        candidate = _fit(base, entry.kind, suffix, profile, replacement)
        if check_name(candidate, profile):
            rejected += 1
            if rejected == 3:  # a suffix cannot cure this name (for example "_vti_")
                break
        elif collision_key(candidate) not in taken:
            return candidate
    return None


def _plan_folder(
    parent: tuple[str, ...], siblings: list[Entry], profile: Profile, replacement: str
) -> Iterator[Operation]:
    # Every original name stays taken (no swaps or chains), including excluded ones.
    taken = {collision_key(entry.name) for entry in siblings}
    groups = _collision_groups(siblings)
    codes = {
        entry.name: {code for code, _ in check_name(entry.name, profile)} for entry in siblings
    }
    # The first problem-free member of each group keeps its name. PP009 and PP010 ignore
    # case and normalization, so a group holding such a name has no problem-free member.
    keepers = {
        next((entry.name for entry in group if not codes[entry.name]), None)
        for group in groups.values()
    }
    for entry in sorted(siblings, key=lambda item: item.name):
        if entry.excluded or codes[entry.name] & UNRENAMABLE:
            continue
        collides = len(groups[collision_key(entry.name)]) > 1
        if not codes[entry.name] and (not collides or entry.name in keepers):
            continue
        new = _free_name(entry, taken, profile, replacement)
        if new is not None:
            taken.add(collision_key(new))
            reasons = codes[entry.name] | ({"PP008"} if collides else set())
            yield Operation(parent, entry.name, new, entry.kind, tuple(sorted(reasons)))


def _unresolved(
    entries: Sequence[Entry], operations: Sequence[Operation], options: Options
) -> list[Finding]:
    """Every finding that remains after the planned renames."""
    new_names = {op.parts: op.new for op in operations}
    kept = [entry for entry in entries if not entry.excluded]
    unchanged = Counter(
        (entry.parts[:-1], collision_key(entry.name))
        for entry in kept
        if entry.parts not in new_names
    )
    remaining = [
        finding
        for finding in audit(entries, options)
        if finding.code != "PP007"
        and finding.parts not in new_names
        # One unchanged member of a collision group is fine: the others moved away.
        and not (
            finding.code == "PP008"
            and unchanged[finding.parts[:-1], collision_key(finding.parts[-1])] < 2
        )
    ]
    for entry in kept:
        projected = [
            new_names.get(entry.parts[: index + 1], name) for index, name in enumerate(entry.parts)
        ]
        if too_long := _length_problem(projected, options):
            detail = f"{too_long} (after planned renames)"
            remaining.append(Finding(entry.parts, entry.kind, "PP007", detail, False))
    return sorted(remaining, key=lambda item: (item.path, item.code))


def build_plan(
    entries: Sequence[Entry], root: str | None, options: Options, replacement: str = "_"
) -> Plan:
    """Build a deterministic plan: identical input always gives an identical plan."""
    operations: list[Operation] = []
    for parent, siblings in _by_folder(entries).items():
        if not any(map(has_surrogate, parent)):  # nothing below such a folder is renamed
            operations.extend(_plan_folder(parent, siblings, options.profile, replacement))
    ordered = execution_order(operations)
    unresolved = _unresolved(entries, ordered, options)
    return Plan(root, options.profile.name, tuple(ordered), tuple(unresolved))


def plan_to_json(plan: Plan) -> str:
    document = {
        "version": 1,
        "root": plan.root,
        "profile": plan.profile,
        "operations": [asdict(op) for op in plan.operations],
        "unresolved": [
            {"path": item.path, "kind": item.kind, "code": item.code, "detail": item.detail}
            for item in plan.unresolved
        ],
    }
    return json.dumps(document, indent=2) + "\n"
