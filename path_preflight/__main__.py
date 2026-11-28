"""Entry point for ``python -m path_preflight``."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
