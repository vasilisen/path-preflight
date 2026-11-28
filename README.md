# Path Preflight: File Migration Name Auditor and Reversible Fixer

![Language: Python](https://img.shields.io/badge/language-Python-3776AB)
![Tested on Windows 11 with Python 3.14.4](https://img.shields.io/badge/tested-Windows%2011%20%7C%20Python%203.14.4-informational)
![Status: version 0.1.0](https://img.shields.io/badge/status-v0.1.0-orange)

Find the file and folder names likely to break a migration to Windows, SharePoint/OneDrive or a
mixed-OS destination, then fix them with a reviewable plan that you can undo. An offline command line
tool, written in Python with the standard library only.

> **Verify the limits before client use.** The reserved names, forbidden characters, path and name
> lengths and SharePoint/OneDrive rules built into this tool come from background knowledge and have **not**
> been verified against current vendor documentation. Check them for your destination first. They
> are all in one place: `path_preflight/rules.py`. A clean scan does not guarantee that the
> destination will accept the files.

## The problem and the solution

A name that is legal where a file lives today can be rejected, or clash with another name, where the
file is going: a colon or question mark, a reserved device name such as `CON`, a trailing dot or
space, a path that is too long, or two names that differ only by letter case. Finding these after a
copy has failed means renaming by hand, with no dependable record of what changed.

Path Preflight moves that work to before the migration:

1. **Scan** a folder, or a text listing of one, and get every problem the selected rules detect.
2. **Report** the findings as CSV or JSON to share with whoever owns the files.
3. **Plan** the renames and review them before anything is touched.
4. **Apply** the plan, with every step written to a journal first.
5. **Undo** from that journal if the result is not what was wanted.

## Key features

- **Assess without access to the files.** Scan a plain list of relative paths with `--from-list`.
- **Three destination profiles:** `windows`, `sharepoint` and `portable`.
- **Shareable reports.** CSV or JSON; CSV cells that look like spreadsheet formulas are neutralised.
- **Renames that avoid new clashes.** In the sample listing, `a:b.txt` becomes `a_b_2.txt` because
  `a_b.txt` already exists.
- **A plan you control.** Plain JSON, the same bytes for the same input, editable before use.
- **Dry run by default.** `apply` and `undo` rename nothing without `--yes`.
- **No overwriting during renames.** The target is checked immediately before each rename.
- **Recoverable.** Each rename is recorded and flushed to disk before it happens, and `undo` is safe
  to run again.
- **Awkward Windows names.** Trailing dots and spaces, and paths over 260 characters, are handled
  (covered by tests on Windows 11).
- **Contained.** Symlinks and junctions are not followed during a scan. No network access and no
  third-party packages.

## Requirements and setup

- Python. The project declares Python 3.12 or later; it has been run only with Python 3.14.4 on
  Windows 11.
- No third-party packages, no installation and no configuration. Download or clone the project, open
  a terminal (PowerShell or Command Prompt) in its root folder, and run the commands below.
- No environment variables are read, so there is no `.env` file to create (see `.env.example`).
- `pyproject.toml` defines an optional `path-preflight` command through `pip install .`. That route
  is untested and may need to download a build backend.

Check that it starts:

```text
python -m path_preflight --help
```

## Quickstart

These commands use the sample listing in `examples/`. They rename nothing.

```text
python -m path_preflight --help
python -m path_preflight scan --from-list examples/messy-list.txt
python -m path_preflight scan --from-list examples/messy-list.txt --profile sharepoint --dest-prefix "sites/acme/Shared Documents" --report audit.csv
python -m path_preflight plan --from-list examples/messy-list.txt --out plan.json
```

Output of the second command (it exits with code 1, which means "findings exist"):

```text
note: no --dest-prefix given; only the relative path length was measured
PP005 file "Docs/CON.txt": reserved device name: CON
PP008 file "Docs/Report.txt": collides with "report.txt"
PP001 file "Docs/a:b.txt": forbidden character(s): :
PP003 file "Docs/notes. ": name ends with a dot or space
PP008 file "Docs/report.txt": collides with "Report.txt"
entries=8 findings=5
```

The third command prints the same findings without the note, also exits with code 1, and writes
`audit.csv`. The fourth exits with code 0:

```text
note: no --dest-prefix given; only the relative path length was measured
operations=4 unresolved=0
plan written: plan.json
```

The four renames in `plan.json`, all inside `Docs`:

| Current name | Planned name | Reason |
|--------------|--------------|--------|
| `CON.txt` | `CON_.txt` | Reserved device name |
| `a:b.txt` | `a_b_2.txt` | Forbidden character; `a_b.txt` is taken |
| `notes. ` (ends with a dot and a space) | `notes` | Trailing dot or space |
| `report.txt` | `report_3.txt` | Clashes with `Report.txt`; `report_2.txt` is taken |

`audit.csv` and `plan.json` are created in the current folder. To run the commands again, delete
those files or add `--force`. A plan built from a listing cannot be applied: to rename files, scan a
real folder (next section).

## Usage examples

**Stop sync clients (OneDrive, Dropbox, NAS sync and similar) and close programs that use the files
before you apply.** Keep a backup of anything you cannot afford to lose.

`D:\ClientShare` below is an example; use your own folder. The outputs are written to the folder
above the project, which keeps client file names out of the repository.

```text
python -m path_preflight scan D:\ClientShare --profile sharepoint --report ..\acme-audit.csv
python -m path_preflight plan D:\ClientShare --profile sharepoint --out ..\acme-plan.json
python -m path_preflight apply ..\acme-plan.json
python -m path_preflight apply ..\acme-plan.json --yes --journal ..\acme-journal.jsonl
python -m path_preflight undo ..\acme-journal.jsonl
python -m path_preflight undo ..\acme-journal.jsonl --yes
```

The third and fifth commands are dry runs: they show what would be renamed and change nothing. Add
`--dest-prefix` to `scan` and `plan` so that path lengths include the destination folder.

### Sample session

Observed on Windows 11 with a temporary test folder holding a folder `Reports.` (with the files
` notes.txt` and `Q3 summary.txt.`), plus `~$draft.docx` and `readme.txt`. The temporary location is
shown here as `D:\ClientShare`.

`plan` lists what it will not fix, and exits with code 1 because something is left for you:

```text
note: no --dest-prefix given; only the relative path length was measured
PP009 file "~$draft.docx": name is blocked by SharePoint; rename it by hand
operations=3 unresolved=1
plan written: ..\acme-plan.json
```

`apply` without `--yes`:

```text
root: D:\ClientShare
  [file] "Reports./ notes.txt" -> "notes.txt"
  [file] "Reports./Q3 summary.txt." -> "Q3 summary.txt"
  [dir] "Reports." -> "Reports"
dry run: 3 operation(s); nothing changed. Add --yes to apply.
```

`apply --yes` then prints `renamed=3 planned=3`, the journal path and the exact undo command.
`undo --yes` restores the original names:

```text
root: D:\ClientShare
restored: "Reports."
restored: "Reports./Q3 summary.txt."
restored: "Reports./ notes.txt"
restored=3 already_restored=0
```

### Scanning a listing

`--from-list` takes a UTF-8 file (a BOM is allowed) with one relative path per line:

```text
Projects/2024/Budget?.xlsx
Projects/2024/AUX.txt
Projects/Archive/
```

`/` is the only separator (a backslash is treated as part of a name), a trailing `/` marks a folder,
parent folders are implied, spaces are preserved, and empty lines and duplicates are ignored.

## Commands

Run `python -m path_preflight COMMAND --help` for the options of one command.

```text
python -m path_preflight scan  (DIR | --from-list FILE) [--report FILE.csv|FILE.json] [--force]
python -m path_preflight plan  (DIR | --from-list FILE) --out plan.json [--replacement _|-] [--force]
python -m path_preflight apply plan.json [--yes] [--journal FILE.jsonl]
python -m path_preflight undo  journal.jsonl [--yes]
```

Options shared by `scan` and `plan`:

| Option | Meaning |
|--------|---------|
| `--profile windows\|sharepoint\|portable` | Destination rules (default `windows`) |
| `--dest-prefix TEXT` | Destination folder, counted in the full path length |
| `--max-path N` | Override the profile's path length limit |
| `--exclude GLOB` | Skip names matching the pattern (repeatable, case-sensitive, matches single names). `.git` is always excluded |

### scan

Prints up to 50 findings sorted by path, then `entries=<n> findings=<n>`. Control and unprintable
characters are shown escaped. Without `--dest-prefix`, only the relative path length is measured.

- A directory is walked without following symlinks or junctions inside it; their names are still
  checked.
- Both sources are limited to 500,000 entries.

`--report` writes every finding. CSV (UTF-8 with BOM) has the columns
`path,kind,code,rule,detail,fixable`; cells that a spreadsheet could read as a formula get a leading
`'`. JSON holds `profile`, `entries`, `findings` (unaltered values) and `scan_errors`. An existing
report is replaced only with `--force`.

### plan

Writes a JSON plan: the same input and options give the same bytes. Review it before applying. You
may delete operations or edit a `new` name; `apply` validates names and clashes again, but does not
recheck path length (PP007) or the SharePoint blocked names (PP009). `unresolved` lists the findings
the plan leaves for you to handle by hand. An existing plan file is replaced only with `--force`.

How names are chosen, per folder: forbidden and control characters are replaced, leading spaces
(where the profile forbids them) and trailing dots and spaces are stripped, reserved names get the
replacement character, and long names are truncated, keeping a file extension of up to 16 characters
(including the dot). If the result clashes with another name, `_2`, `_3` and so on are added. In a
group of clashing names, the first name (in code point order) with no other problem is kept. A new
name never reuses the current name of any sibling, so renames do not depend on each other.

### apply

Without `--yes` it validates the plan against the folder and lists the renames. With `--yes` it
renames the deepest entries first and records each step in a JSON Lines journal, flushed to disk
before the rename happens. It does not replace an existing file or folder (see
[Limitations](#limitations) for programs writing at the same time).

- The journal must be a new file **outside** the folder being renamed. The default is
  `path-preflight-journal-<UTC time>.jsonl` in the current folder.
- An invalid or unsafe plan is rejected at the first problem (exit code 2). If the folder no longer
  matches the plan, every failed check is listed (exit code 3). In both cases no journal is created
  and nothing is renamed.
- If a rename fails part way (for example a locked file), it stops and prints the exact undo command.
- Treat a plan file from someone else with care: check the `root` it shows before using `--yes`.

### undo

Reverses a journal, newest rename first. **Keep the journal: it is the record `undo` needs to
restore the original names.**

- Without `--yes` it only lists the reverse operations; it does not check the folder.
- Entries already back under their original names are reported as `already restored`, so running undo
  twice is harmless. It is designed to recover after a crash or Ctrl+C part way through `apply`.
- If both or neither of the old and new names exist, the entry has changed type, or a rename fails,
  it stops and shows the path. Fix the cause and run the same command again.
- An incomplete last line left by a crash is ignored. Any other damaged line is reported by number.
- As with plans, check the `root` of a journal you did not create.

## Rules

| Code | Rule | windows | sharepoint | portable | Automatic fix |
|------|------|---------|------------|----------|---------------|
| PP001 | Any of `< > : " / \ ? *` or `\|` | yes | yes | yes | replace each |
| PP002 | Characters U+0000 to U+001F | yes | yes | yes | replace each |
| PP003 | Trailing dot or space | yes | yes | yes | strip |
| PP004 | Leading space | no | yes | yes | strip |
| PP005 | Reserved device name: `CON PRN AUX NUL COM1-COM9 LPT1-LPT9` and `COM`/`LPT` with superscript 1, 2, 3 (sharepoint adds `COM0`, `LPT0`) | yes | yes | yes | add the replacement after the base name |
| PP006 | Name over 255 UTF-16 units (portable: also over 255 UTF-8 bytes) | yes | yes | yes | truncate |
| PP007 | Full destination path too long, in UTF-16 units (limit shown per profile) | 259 | 400 | 259 | none |
| PP008 | Siblings that differ only by case or Unicode normalization | yes | yes | yes | numeric suffix |
| PP009 | Equals `.lock` or `desktop.ini`, starts with `~$`, or contains `_vti_` (any case) | no | yes | no | none |
| PP010 | Unpaired surrogate (undecodable name) | yes | yes | yes | none; nothing below it is renamed either |

The reserved-name check uses the text before the first dot, ignoring trailing spaces and case. A
finding stays unresolved when no valid new name can be generated.

## Exit codes

| Code | Meaning |
|------|---------|
| 0 | Success with nothing outstanding, including a valid dry run |
| 1 | `scan` found problems, or `plan` has unresolved items |
| 2 | Bad arguments or an invalid input or output file (including a missing folder, or an unsafe plan or journal location) |
| 3 | Scan incomplete (unreadable folder), or `apply`/`undo` refused or partly failed. Takes precedence over 1 |
| 130 | Interrupted with Ctrl+C |

## Architecture and project structure

About 1,030 non-blank lines of application code, standard library only.

```text
path-preflight/
  path_preflight/
    __init__.py       version and the input error type
    __main__.py       entry point for python -m path_preflight
    cli.py            arguments, output, exit codes
    rules.py          profiles, name checks, name comparison (no file access)
    scanner.py        folder walk and listing parser
    planner.py        findings, new names, plan JSON (no file access)
    executor.py       plan and journal validation, apply, undo
    report.py         CSV and JSON reports, safe terminal text
    fsutil.py         literal Windows paths, link detection, output files
  tests/              unittest suite
  examples/
    messy-list.txt    sample listing used by the Quickstart
  .env.example        states that no environment variables are needed
  .gitattributes      keeps the sample listing byte for byte
  .gitignore
  pyproject.toml
  README.md
```

Data flow:

```text
folder or listing -> scanner -> planner (using rules) -> findings -> terminal, CSV or JSON
                                                      -> plan.json -> you review it

plan.json     -> executor: validate, check the folder -> journal each step -> rename
journal.jsonl -> executor: compare with the folder    -> rename back
```

Plan and journal files are treated as untrusted input: path segments such as `..` or names containing
separators are rejected, and parent folders that are links are refused.

## Limitations

- **Tested environment:** Windows 11 with Python 3.14.4 only. Linux, macOS, Python 3.12, UNC network
  shares and `pip install` are untested.
- The naming limits and SharePoint/OneDrive rules are unverified against vendor documentation.
- Renames names only. It does not copy, move or upload anything, call any cloud service, read the
  contents of the files it audits, or repair links, shortcuts or references broken by a rename.
- Over-long total paths are reported (PP007) but not fixed.
- No protection against other programs changing the folder during `apply` or `undo`. Stop sync
  clients first. The code is written to check that the target is absent immediately before each
  rename, including on systems where a plain rename can replace a file (Linux and macOS, untested),
  but a program writing at that instant could still race it.
- `undo` matches entries by name and type, not by content. Do not rearrange the renamed files
  between `apply` and `undo`.
- Name comparison (NFC, then lower case) only approximates real destination file systems.
- PP009 and PP010 names must be fixed by hand.
- On Windows, a folder argument with a part ending in a dot or space is refused, because Windows can
  silently open a different folder. Scan its parent instead.
- Permissions, file size and file type restrictions at the destination are not checked.
- Renames are journaled durably, but the renames themselves are not forced to disk one by one. After a
  power failure, run `undo` (which reads the real state of the folder) or scan again.
- `--force` replaces whatever file is at the report or plan path (the input listing is protected), so
  check the path before using it.
- Plans, journals and reports contain file names, which can be confidential. `.gitignore` covers the
  names used in this document and every `.jsonl` file, not every name you might choose.

## Development

```text
python -m unittest discover -s tests
```

The suite has 163 tests. On the Windows 11 development machine, 162 pass and one is skipped: the
symbolic link test, because creating a symlink there needs a privilege the account does not have.
Filesystem tests work in their own temporary folders, and the suite needs no network.
