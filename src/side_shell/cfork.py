"""`cfork` is short for `side fork --tab`: a copy of the agent's Claude session in a new tab."""

import sys

from side_shell import cli


def main() -> int:
    sys.argv[1:] = ["fork", "--tab", *sys.argv[1:]]
    return cli.main()


if __name__ == "__main__":
    sys.exit(main())
