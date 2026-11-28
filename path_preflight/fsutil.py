"""Filesystem helpers: literal Windows paths, link detection and safe output files."""

import os
import stat
from typing import Literal, get_args

from . import InputError

Kind = Literal["file", "dir", "link"]
KINDS: tuple[Kind, ...] = get_args(Kind)
WINDOWS = os.name == "nt"

_PREFIX = "\\\\?\\"
_UNC_PREFIX = "\\\\?\\UNC\\"
_DEVICE_PREFIX = "\\\\.\\"


def extended(path: str) -> str:
    """Prefix an absolute path so that Windows takes it literally, with no length cap."""
    if not WINDOWS or path.startswith((_PREFIX, _DEVICE_PREFIX)):
        return path
    if path.startswith("\\\\"):
        return _UNC_PREFIX + path[2:]
    return _PREFIX + path


def resolve_root(path: str) -> str:
    """Return the absolute, unprefixed form of a user-supplied root folder."""
    if not path or "\0" in path:
        raise InputError("folder path is empty or contains a NUL character")
    if WINDOWS:
        if path.startswith(_UNC_PREFIX):
            path = "\\\\" + path.removeprefix(_UNC_PREFIX)
        elif path.startswith(_PREFIX) and path[5:6] == ":":
            path = path.removeprefix(_PREFIX)
        # abspath() silently drops trailing dots and spaces, even from prefixed paths,
        # which could select a different folder from the one that was named.
        parts = path.replace("/", "\\").split("\\")
        if any(part not in (".", "..") and part.endswith((".", " ")) for part in parts):
            raise InputError(
                f"folder path has a part ending in a dot or space, which Windows may "
                f"silently change; use the parent folder instead: {path}"
            )
    resolved = os.path.abspath(path)
    if WINDOWS and resolved.startswith(_DEVICE_PREFIX):
        raise InputError(f"path refers to a device, not a folder: {path}")
    return resolved


def join(base: str, *names: str) -> str:
    """Append child names with os.sep. Names are never normalised, so none are altered."""
    if not names:
        return base
    return base.removesuffix(os.sep) + os.sep + os.sep.join(names)


def entry_kind(path: str) -> Kind:
    """Classify a path without following it. Junctions count as links."""
    mode = os.lstat(path).st_mode
    if stat.S_ISLNK(mode) or os.path.isjunction(path):
        return "link"
    return "dir" if stat.S_ISDIR(mode) else "file"


def is_inside(path: str, folder: str) -> bool:
    """True when a file created at path would land inside folder, even through a link."""
    parent = os.path.dirname(extended(os.path.abspath(path)))
    for candidate in (parent, os.path.realpath(parent)):
        while True:
            try:
                if os.path.samefile(candidate, folder):
                    return True
            except FileNotFoundError:
                pass  # A missing ancestor cannot be the folder; keep walking upwards.
            above = os.path.dirname(candidate)
            if above == candidate:
                break
            candidate = above
    return False


def write_output(
    path: str, text: str, force: bool, encoding: str = "utf-8", errors: str = "strict"
) -> None:
    """Write a report or plan. An existing file is replaced only when force is set."""
    try:
        with open(path, "w" if force else "x", encoding=encoding, errors=errors, newline="") as out:
            out.write(text)
    except FileExistsError as error:
        raise InputError(f"{path} already exists (use --force to overwrite)") from error
    except OSError as error:
        raise InputError(f"cannot write {path}: {error.strerror}") from error
