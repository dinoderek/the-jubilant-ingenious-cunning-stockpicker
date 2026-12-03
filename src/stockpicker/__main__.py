"""`python -m stockpicker`, the same as `sp`."""

import sys

from stockpicker.cli import main

sys.exit(main(sys.argv[1:]))
