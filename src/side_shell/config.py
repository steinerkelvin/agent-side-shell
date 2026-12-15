"""The settings file, `${XDG_CONFIG_HOME:-~/.config}/side/config.toml`. It is optional.

Each setting is one key with the type it must have. An environment variable that
covers the same thing wins over the file; the code that reads a setting says which.
A key this version does not know is ignored, so a file written for a later `side`
still works here.
"""

from collections.abc import Mapping
from dataclasses import dataclass
import os
from pathlib import Path
import tomllib

from side_shell.backends import SideError


@dataclass(frozen=True)
class Settings:
    # The terminal program a plain terminal window is opened with; None when not set.
    terminal: str | None = None
    # Whether a plain terminal window is opened for a new side shell at all.
    open_window: bool = True


# Key -> (type it must have, how a wrong one is described).
KEYS: dict[str, tuple[type, str]] = {
    "terminal": (str, "a string"),
    "open_window": (bool, "true or false"),
}


def path(environ: Mapping[str, str] = os.environ) -> Path:
    """Where the file is; an XDG_CONFIG_HOME that is not absolute is ignored, as XDG says."""
    base = environ.get("XDG_CONFIG_HOME", "")
    if not os.path.isabs(base):
        home = environ.get("HOME") or str(Path.home())
        base = os.path.join(home, ".config")
    return Path(base) / "side" / "config.toml"


def load(environ: Mapping[str, str] = os.environ) -> Settings:
    """The settings in the file; the defaults when there is none.

    A file that does not parse, or a known key with a value of the wrong type, is a
    SideError naming the file (and the key), so that nothing starts with a setting
    that was not meant.
    """
    where = path(environ)
    try:
        raw = where.read_bytes()
    except FileNotFoundError:
        return Settings()
    except OSError as error:
        raise SideError(
            f"{where}: cannot read it: {error.strerror or error}"
        ) from error
    try:
        table = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise SideError(f"{where}: not valid TOML: {error}") from error
    found: dict[str, object] = {}
    for key, (kind, described) in KEYS.items():
        if key not in table:
            continue
        value = table[key]
        if not isinstance(value, kind):
            raise SideError(f"{where}: `{key}` must be {described}")
        found[key] = value
    terminal = found.get("terminal")
    return Settings(
        # An empty string sets nothing, as an empty variable does.
        terminal=terminal if isinstance(terminal, str) and terminal.strip() else None,
        open_window=bool(found.get("open_window", True)),
    )
