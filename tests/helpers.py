"""Shared test support. Every filesystem test works inside a fresh temporary folder."""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from path_preflight import cli, fsutil

FIXTURE_L_NAMES = (
    "Report.txt",
    "report.txt",
    "report_2.txt",
    "a:b.txt",
    "a_b.txt",
    "CON.txt",
    "notes. ",
)
FIXTURE_L = "".join(f"Docs/{name}\n" for name in FIXTURE_L_NAMES)


@dataclass(frozen=True)
class Outcome:
    code: int
    out: str
    err: str


def run_cli(*argv: str) -> Outcome:
    """Run the real CLI in-process and capture its exit code and output."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(list(argv))
        except SystemExit as stop:  # argparse usage errors and --help
            code = stop.code if isinstance(stop.code, int) else 1
    return Outcome(code, out.getvalue(), err.getvalue())


class TempTreeTest(unittest.TestCase):
    """Provides self.base (scratch folder) and self.root (the tree under test)."""

    def setUp(self) -> None:
        self.base = tempfile.mkdtemp(prefix="pp-test-")
        # The prefixed form is required to delete names with trailing dots on Windows.
        self.addCleanup(shutil.rmtree, fsutil.extended(self.base))
        self.root = os.path.join(self.base, "tree")
        os.mkdir(self.root)

    def real(self, relative: str) -> str:
        """Filesystem path of a '/'-separated path below the tree, taken literally."""
        return fsutil.join(fsutil.extended(self.root), *relative.split("/"))

    def make(self, relative: str, content: str | None = None) -> None:
        """Create a file (with content) or, with a trailing '/', a folder."""
        names = relative.rstrip("/").split("/")
        folders = names if relative.endswith("/") else names[:-1]
        for depth in range(1, len(folders) + 1):
            path = self.real("/".join(folders[:depth]))
            if not os.path.isdir(path):
                os.mkdir(path)
        if not relative.endswith("/"):
            with open(self.real(relative), "x", encoding="utf-8") as handle:
                handle.write(relative if content is None else content)

    def snapshot(self, folder: str = "") -> dict[str, str]:
        """Map every path below the tree to its content, '<dir>' or '<link>'."""
        found: dict[str, str] = {}
        with os.scandir(self.real(folder) if folder else fsutil.extended(self.root)) as children:
            for child in children:
                relative = f"{folder}/{child.name}" if folder else child.name
                if child.is_symlink() or child.is_junction():
                    found[relative] = "<link>"
                elif child.is_dir(follow_symlinks=False):
                    found[relative] = "<dir>"
                    found.update(self.snapshot(relative))
                else:
                    with open(self.real(relative), encoding="utf-8") as handle:
                        found[relative] = handle.read()
        return found

    def scratch(self, name: str, content: str | bytes | None = None) -> str:
        """Path of a file outside the tree, optionally created with content."""
        path = os.path.join(self.base, name)
        if content is not None:
            data = content.encode("utf-8") if isinstance(content, str) else content
            with open(path, "xb") as handle:
                handle.write(data)
        return path

    def write_plan(self, items: list[dict[str, object]], /, **changes: object) -> str:
        document: dict[str, object] = {
            "version": 1,
            "root": self.root,
            "profile": "windows",
            "operations": items,
            "unresolved": [],
        }
        document.update(changes)
        number = len(os.listdir(self.base))
        return self.scratch(f"plan-{number}.json", json.dumps(document))


def operation(old: str, new: str, kind: str = "file", *parent: str) -> dict[str, object]:
    return {"parent": list(parent), "old": old, "new": new, "kind": kind, "codes": []}


def make_junction(target: str, link: str) -> None:
    """Create a Windows directory junction (needs no special privilege)."""
    import _winapi

    _winapi.CreateJunction(target, link)
