"""The settings file, `${XDG_CONFIG_HOME:-~/.config}/side/config.toml`. It is optional.

Each setting is one key with the type it must have. An environment variable that
covers the same thing wins over the file; the code that reads a setting says which.
A key this version does not know is ignored, so a file written for a later `side`
still works here.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import os
from pathlib import Path
import tomllib
from typing import cast

from side_shell.backends import PLACES, Place, SideError


@dataclass(frozen=True)
class Settings:
    # The terminal program a plain terminal window is opened with; None when not set.
    terminal: str | None = None
    # Whether `side` may open a new OS window at all when no flag asks for one.
    open_window: bool = True
    # The places tried first, in this order, when no flag names one; the rest of the
    # built-in order follows.
    preferred_place: tuple[Place, ...] = ()


def check_terminal(value: object) -> str | None:
    if not isinstance(value, str):
        raise ValueError("a string")
    # An empty string sets nothing, as an empty variable does.
    return value if value.strip() else None


def check_open_window(value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError("true or false")
    return value


def check_preferred_place(value: object) -> tuple[Place, ...]:
    """A place, or a list of places; each one of PLACES."""
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list) or not all(
        isinstance(item, str) and item in PLACES for item in items
    ):
        raise ValueError(f"a place or a list of places ({', '.join(PLACES)})")
    return tuple(cast(list[Place], items))


# Key -> what checks a value and turns it into the setting; a ValueError says what the
# value must be.
KEYS: dict[str, Callable[[object], object]] = {
    "terminal": check_terminal,
    "open_window": check_open_window,
    "preferred_place": check_preferred_place,
}


def path(environ: Mapping[str, str] = os.environ) -> Path:
    """Where the file is; an XDG_CONFIG_HOME that is not absolute is ignored, as XDG says."""
    base = environ.get("XDG_CONFIG_HOME", "")
    if not os.path.isabs(base):
        home = environ.get("HOME") or str(Path.home())
        base = os.path.join(home, ".config")
    return Path(base) / "side" / "config.toml"


def read_table(where: Path) -> dict | None:
    """The file's table; None when there is no file. SideError when it cannot be read."""
    try:
        raw = where.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise SideError(
            f"{where}: cannot read it: {error.strerror or error}"
        ) from error
    try:
        return tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise SideError(f"{where}: not valid TOML: {error}") from error


def settings_from(table: Mapping[str, object], where: Path) -> Settings:
    """The settings a file's table holds; SideError naming the key of a wrong value."""
    found: dict[str, object] = {}
    for key, check in KEYS.items():
        if key not in table:
            continue
        try:
            found[key] = check(table[key])
        except ValueError as error:
            raise SideError(f"{where}: `{key}` must be {error}") from error
    return Settings(**found)  # type: ignore[arg-type]


def terminal_setting(
    settings: Settings, environ: Mapping[str, str] = os.environ
) -> tuple[str | None, str]:
    """The terminal program in effect, and where it is set: SIDE_TERMINAL, then
    `terminal` in the file ("file"), then TERMINAL; else None and "default".

    SIDE_TERMINAL wins over the file; TERMINAL does not, as other programs read it too.
    Set but empty is not set.
    """
    for value, source in (
        (environ.get("SIDE_TERMINAL"), "SIDE_TERMINAL"),
        (settings.terminal, "file"),
        (environ.get("TERMINAL"), "TERMINAL"),
    ):
        if value and value.strip():
            return value, source
    return None, "default"


def load(environ: Mapping[str, str] = os.environ) -> Settings:
    """The settings in the file; the defaults when there is none.

    A file that does not parse, or a known key with a value of the wrong type, is a
    SideError naming the file (and the key), so that nothing starts with a setting
    that was not meant.
    """
    where = path(environ)
    table = read_table(where)
    return Settings() if table is None else settings_from(table, where)
