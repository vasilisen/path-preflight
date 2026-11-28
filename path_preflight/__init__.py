"""Path Preflight: audit file names before a migration and fix them reversibly."""

__version__ = "0.1.0"


class InputError(Exception):
    """Invalid argument, input file or output file. The CLI exits with code 2."""
