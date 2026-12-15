"""`cfork` is short for `side fork --tab`: a copy of the agent's Claude session in a new tab.

`cfork --window` is `side fork --window`, a new OS window instead. `--no-window` is
passed on as it is.
"""

import sys

from side_shell import cli


def main() -> int:
    # --tab and --window cannot go together, so --window takes the place of the tab.
    place = [] if "--window" in sys.argv[1:] else ["--tab"]
    sys.argv[1:] = ["fork", *place, *sys.argv[1:]]
    return cli.main()


if __name__ == "__main__":
    sys.exit(main())
