"""`python -m devtools`, which `./dev` runs."""

import sys

from devtools.cli import main

sys.exit(main(sys.argv[1:]))
