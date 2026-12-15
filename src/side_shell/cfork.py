"""`cfork` is short for `side fork --tab`: a copy of the agent's Claude session in a new tab.

Another place flag (`--right`, `--down`, `--window`) takes the place of the tab.
`--no-window` and everything else are passed on as they are.
"""

import sys

from side_shell import cli


def main() -> int:
    # One place a call: a place flag given here takes the place of the tab. What
    # follows `--` is Claude's.
    ours = sys.argv[1:]
    ours = ours[: ours.index("--")] if "--" in ours else ours
    given = any(arg in cli.PLACE_FLAGS for arg in ours)
    place = [] if given else ["--tab"]
    sys.argv[1:] = ["fork", *place, *sys.argv[1:]]
    return cli.main()


if __name__ == "__main__":
    sys.exit(main())
