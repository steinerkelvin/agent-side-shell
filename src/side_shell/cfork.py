"""`cfork` is `side fork` with a tab tried first: a copy of the agent's Claude session.

The tab is a preference, not a demand: where no tab can be opened (a plain terminal
window), the fork goes to the next place that works, with a line saying the tab was
passed over. A place flag (`--right`, `--down`, `--tab`, `--window`) is a demand, as it
is for `side fork`. `--no-window` and everything else are passed on as they are.
"""

import sys

from side_shell import cli


def main() -> int:
    sys.argv[1:] = ["fork", *sys.argv[1:]]
    cli.FORK_FIRST = "tab"
    try:
        return cli.main()
    finally:
        cli.FORK_FIRST = None


if __name__ == "__main__":
    sys.exit(main())
