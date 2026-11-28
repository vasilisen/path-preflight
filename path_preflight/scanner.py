"""Collect entries from a directory tree or from a text listing."""

import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from fnmatch import fnmatchcase

from . import InputError
from .fsutil import Kind, extended, join

ENTRY_LIMIT = 500_000


@dataclass(frozen=True)
class Entry:
    parts: tuple[str, ...]  # path below the root, one name per item
    kind: Kind
    excluded: bool = False  # not reported or entered, but its name stays taken

    @property
    def name(self) -> str:
        return self.parts[-1]


@dataclass
class ScanResult:
    entries: list[Entry]
    errors: list[str] = field(default_factory=list)  # folders that could not be read


def _is_excluded(name: str, patterns: Sequence[str]) -> bool:
    return name == ".git" or any(fnmatchcase(name, pattern) for pattern in patterns)


def _check_limit(count: int) -> None:
    if count > ENTRY_LIMIT:
        raise InputError(f"more than {ENTRY_LIMIT} entries; scan a smaller part of the tree")


def _entry_kind(child: os.DirEntry[str]) -> Kind:
    # Junctions also report as directories, so links must be tested first.
    if child.is_symlink() or child.is_junction():
        return "link"
    return "dir" if child.is_dir(follow_symlinks=False) else "file"


def scan_directory(root: str, patterns: Sequence[str] = ()) -> ScanResult:
    """Walk a root from resolve_root() without following symlinks or junctions."""
    top = extended(root)
    if not os.path.isdir(top):
        raise InputError(f"not a directory: {root}")
    result = ScanResult([])
    pending: list[tuple[str, ...]] = [()]
    while pending:
        parts = pending.pop()
        try:
            with os.scandir(join(top, *parts)) as children:
                for child in children:
                    excluded = _is_excluded(child.name, patterns)
                    entry = Entry((*parts, child.name), _entry_kind(child), excluded)
                    result.entries.append(entry)
                    _check_limit(len(result.entries))
                    if entry.kind == "dir" and not excluded:
                        pending.append(entry.parts)
        except OSError as error:
            if not parts:
                raise InputError(f"cannot read directory {root}: {error.strerror}") from error
            result.errors.append(f"cannot read folder {'/'.join(parts)}: {error.strerror}")
    result.errors.sort()
    return result


def _add_line(
    found: dict[tuple[str, ...], Entry], line: str, number: int, patterns: Sequence[str]
) -> None:
    names = line.removesuffix("/").split("/")
    if line.startswith("/") or any(name in ("", ".", "..") for name in names):
        raise InputError(f"list line {number}: leading '/' or an empty, '.' or '..' segment")
    for depth, name in enumerate(names, start=1):
        parts = tuple(names[:depth])
        is_folder = depth < len(names) or line.endswith("/")
        excluded = _is_excluded(name, patterns)
        if is_folder or parts not in found:  # a path that is also a parent is a folder
            found[parts] = Entry(parts, "dir" if is_folder else "file", excluded)
            _check_limit(len(found))
        if excluded:
            break


def read_list(path: str, patterns: Sequence[str] = ()) -> ScanResult:
    """Parse one relative '/'-separated path per line, preserving every space."""
    found: dict[tuple[str, ...], Entry] = {}
    try:
        # newline="\n" splits on line feeds only; a lone carriage return stays in the name.
        with open(path, encoding="utf-8-sig", newline="\n") as handle:
            for number, raw in enumerate(handle, start=1):
                if line := raw.removesuffix("\n").removesuffix("\r"):
                    _add_line(found, line, number, patterns)
    except UnicodeDecodeError as error:
        raise InputError(f"list {path} is not valid UTF-8: {error.reason}") from error
    except OSError as error:
        raise InputError(f"cannot read list {path}: {error.strerror}") from error
    return ScanResult(list(found.values()))
