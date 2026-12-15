"""`side mods install`: put the bundled Herdr app mods where the Herdr app finds them.

Three mods ship with `side`: `side` (a key or palette entry that opens a side shell
beside the focused terminal), `side-shells` (a dialog listing an agent's side shells)
and `side-fork` (a key or palette entry that runs `side fork` for the focused terminal). Each is a folder of `main.js` and `mod.json`; the Herdr app loads a mod from
`$XDG_CONFIG_HOME/herdr-app/mods/<name>/` and reloads it when it changes.

Key bindings live in the user's own `keys.json`, which this leaves alone: it prints the
lines to add instead.
"""

from importlib import resources
import os
from pathlib import Path
import shutil
import sys

# Bundled mod -> the files of it that are copied.
MODS = {name: ("main.js", "mod.json") for name in ("side", "side-shells", "side-fork")}
# Optional bindings, for the "global" section of keys.json.
KEYS = {"side": "ctrl-shift-s", "side-shells": "ctrl-alt-s", "side-fork": "ctrl-alt-f"}


def config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def mods_dir() -> Path:
    return config_home() / "herdr-app" / "mods"


def install() -> list[Path]:
    """Copy each bundled mod's files over whatever is there; the folders written."""
    bundled = resources.files(__package__) / "herdr_mods"
    written = []
    for name, files in MODS.items():
        target = mods_dir() / name
        target.mkdir(parents=True, exist_ok=True)
        for file in files:
            with resources.as_file(bundled / name / file) as source:
                shutil.copyfile(source, target / file)
        written.append(target)
    return written


def keys_lines() -> list[str]:
    return [f'"{key}": "mod.open:{name}"' for name, key in KEYS.items()]


def main(args: list[str]) -> int:
    if args != ["install"]:
        asked = args in ([], ["-h"], ["--help"])
        print(
            "Usage: side mods install\n\n"
            "Copy the Herdr app mods `side`, `side-shells` and `side-fork` into\n"
            "${XDG_CONFIG_HOME:-~/.config}/herdr-app/mods/, then print the optional\n"
            "key bindings to add to keys.json by hand.",
            file=sys.stdout if asked else sys.stderr,
        )
        return 0 if asked else 2
    try:
        written = install()
    except OSError as error:
        print(f"side: could not install the Herdr app mods: {error}", file=sys.stderr)
        return 1
    for folder in written:
        print(f"Installed {folder}")
    keys = config_home() / "herdr-app" / "keys.json"
    lines = ",\n".join(f"    {line}" for line in keys_lines())
    print(
        '\nOptional: to open them with a key, add these lines to the "global" section'
        f" of {keys} (not changed here):\n{lines}"
    )
    return 0
