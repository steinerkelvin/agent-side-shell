"""The settings file, `${XDG_CONFIG_HOME:-~/.config}/side/config.toml`. It is optional.

Each setting is one key with the type it must have. An environment variable that
covers the same thing wins over the file; the code that reads a setting says which.
A key this version does not know is ignored, so a file written for a later `side`
still works here.

`side config` shows each setting in effect and where it comes from; `side config set`
and `side config unset` change the file one line at a time, so that its comments and
the rest of it stay as written (see `edited`).
"""

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
import contextlib
import fcntl
import os
from pathlib import Path
import tempfile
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


# `side config`: show and change the file.


def toml_value(value: object) -> str:
    """A value as TOML writes it: a string, true or false, or a list of strings."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        out = []
        for char in value:
            if char in ('"', "\\"):
                out.append("\\" + char)
            elif ord(char) < 0x20 or ord(char) == 0x7F:
                out.append(f"\\u{ord(char):04x}")
            else:
                out.append(char)
        return '"' + "".join(out) + '"'
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    raise TypeError(f"no TOML for {value!r}")


def from_word(key: str, word: str) -> object:
    """A value typed on the command line, as the file would hold it; ValueError (what
    the value must be) when it is not one. Lists are comma separated."""
    if key not in KEYS:
        raise KeyError(key)
    try:
        # Bytes that are not UTF-8 come in from the command line as lone surrogates,
        # which the file, UTF-8 as TOML says, cannot hold.
        word.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValueError("valid UTF-8") from error
    value: object = word
    if key == "open_window":
        value = {"true": True, "false": False}.get(word, word)
    elif key == "preferred_place":
        value = [item.strip() for item in word.split(",")] if word.strip() else []
    KEYS[key](value)
    return value


def statements(lines: list[str]) -> tuple[list[tuple[int, int, dict]], int]:
    """The top-level statements, as (first line, last line, what it defines), and the
    line the first table header is on (the number of lines when there is none).

    A statement is the fewest lines from where it starts that parse on their own: one
    line, or more for an array or string that spans lines. A blank or comment line is a
    statement that defines nothing. SideError when some lines never parse alone.
    """
    found: list[tuple[int, int, dict]] = []
    start = 0
    while start < len(lines):
        if lines[start].lstrip().startswith("["):
            return found, start
        for end in range(start, len(lines)):
            try:
                table = tomllib.loads("".join(lines[start : end + 1]))
            except tomllib.TOMLDecodeError:
                continue
            found.append((start, end, table))
            start = end + 1
            break
        else:
            raise SideError(f"cannot tell where the line {start + 1} statement ends")
    return found, len(lines)


def comments(old: list[str]) -> list[tuple[int, int]]:
    """Where the comments are in the lines of one statement: (line, column of its #).

    A # starts a comment when cutting the line there leaves the statement as it was;
    a # inside a string does not, as cutting it changes the string or breaks it.
    """
    whole = tomllib.loads("".join(old))
    found: list[tuple[int, int]] = []
    for number, line in enumerate(old):
        body = line.rstrip("\r\n")
        at = body.find("#")
        while at != -1:
            cut = [*old[:number], body[:at] + line[len(body) :], *old[number + 1 :]]
            try:
                if tomllib.loads("".join(cut)) == whole:
                    found.append((number, at))
                    break
            except tomllib.TOMLDecodeError:
                pass
            at = body.find("#", at + 1)
    return found


def lines_of(text: str) -> list[str]:
    """The text's lines, each with its end. Only a line feed ends a line, as in TOML:
    str.splitlines would also split at characters TOML allows in strings and comments
    (U+2028, U+0085, a lone carriage return)."""
    *ended, last = text.split("\n")
    return [line + "\n" for line in ended] + ([last] if last else [])


def edited(text: str, key: str, value: object | None) -> str:
    """The file's text with the top-level `key` set to `value`, or taken out for None.

    Only the lines of that statement change. A comment at the end of a one-line
    statement stays at the end of the new one (on a line of its own when the key is
    taken out). The comments inside an old value that spans lines are each kept as a
    line of their own, above it. A key set by several dotted-key lines
    (`key.a = 1`) is set on the first and taken off the others. A new key goes after
    the last top-level setting, or else above the first table and the comment lines
    right above that.
    """
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = lines_of(text)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += newline
    found, header = statements(lines)
    mine = [(start, end) for start, end, table in found if key in table]
    # From the last, so that the lines of the ones before do not move.
    for count, (start, end) in reversed(list(enumerate(mine))):
        old = lines[start : end + 1]
        kept: list[str] = []
        comment = ""
        for number, at in comments(old):
            body = old[number].rstrip("\r\n")
            if start == end:
                comment = body[len(body[:at].rstrip()) :]
            elif body[:at].strip():
                kept.append(body[at:] + newline)
            else:
                kept.append(old[number])
        if value is None or count > 0:
            new = kept + ([comment.lstrip() + newline] if comment else [])
        else:
            new = [*kept, f"{key} = {toml_value(value)}{comment}{newline}"]
        lines[start : end + 1] = new
    if not mine and value is not None:
        line = f"{key} = {toml_value(value)}{newline}"
        settings = [end for _, end, table in found if table]
        if settings:
            lines.insert(settings[-1] + 1, line)
        else:
            at = header
            while at > 0 and at < len(lines) and lines[at - 1].lstrip().startswith("#"):
                at -= 1
            gap = [newline] if at < len(lines) else []
            lines[at:at] = [line, *gap]
    return "".join(lines)


def write_file(where: Path, text: str) -> None:
    """Write the file whole: a new file of its own name in the same folder, renamed over
    it. A link in its place is replaced, not followed, so a link planted there cannot
    send the write elsewhere. The mode of the file it replaces is kept."""
    where.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode = where.lstat().st_mode & 0o7777 if not where.is_symlink() else None
    except FileNotFoundError:
        mode = None
    if mode is None:
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o666 & ~umask
    handle, name = tempfile.mkstemp(dir=where.parent, prefix=f".{where.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as out:
            out.write(text)
        os.chmod(name, mode)
        os.replace(name, where)
    except BaseException:
        # Whatever went wrong, no half-written file of ours is left in the folder.
        Path(name).unlink(missing_ok=True)
        raise


def change(environ: Mapping[str, str], key: str, word: str | None) -> str:
    """Set `key` from the typed word, or take it out for None; the line that says what
    was done. SideError, with nothing written, for a key or value that load() would
    not take, or an edit that would not give the value meant."""
    if key not in KEYS:
        raise SideError(f"unknown setting {key}. Settings: {', '.join(KEYS)}.")
    value = None
    if word is not None:
        try:
            value = from_word(key, word)
        except ValueError as error:
            raise SideError(f"`{key}` must be {error}") from error
    where = path(environ)
    if value is None and not where.parent.is_dir():
        return f"{key} is not set in {where}; nothing changed."
    # Read, edit and replace as one step: a second `side config` waits for this one,
    # so neither writes over what the other has just changed.
    with locked(where):
        return change_locked(where, key, value)


@contextlib.contextmanager
def locked(where: Path) -> Iterator[None]:
    """Hold the lock on the settings file's folder. The folder itself is locked, not
    the file, which each change replaces with a new one, and no lock file is left."""
    where.parent.mkdir(parents=True, exist_ok=True)
    try:
        lock = os.open(where.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError as error:
        raise SideError(
            f"{where}: cannot lock it: {error.strerror or error}; nothing changed"
        ) from error
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield
    finally:
        os.close(lock)


def change_locked(where: Path, key: str, value: object) -> str:
    """The edit itself, with the lock held (see change)."""
    try:
        text = where.read_bytes().decode("utf-8")
    except FileNotFoundError:
        text = ""
    except OSError as error:
        raise SideError(
            f"{where}: cannot read it: {error.strerror or error}"
        ) from error
    except UnicodeDecodeError as error:
        raise SideError(f"{where}: not valid TOML: {error}") from error
    try:
        old = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise SideError(f"{where}: not valid TOML: {error}; nothing changed") from error
    if value is None and key not in old:
        return f"{key} is not set in {where}; nothing changed."
    new_text = edited(text, key, value)
    try:
        new = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as error:
        raise SideError(
            f"{where}: the edit would not parse ({error}); nothing changed"
        ) from error
    others = {k: v for k, v in old.items() if k != key}
    if {k: v for k, v in new.items() if k != key} != others or (
        new.get(key) != value if value is not None else key in new
    ):
        raise SideError(f"{where}: the edit would not give that; nothing changed")
    settings_from(new, where)
    write_file(where, new_text)
    if value is None:
        return f"Removed {key} from {where}."
    return f"Set {key} = {toml_value(value)} in {where}."


def describe(environ: Mapping[str, str] = os.environ) -> list[str]:
    """The lines `side config` prints: the file, then each setting in effect and where
    it comes from. SideError when the file cannot be used."""
    where = path(environ)
    table = read_table(where)
    settings = Settings() if table is None else settings_from(table, where)
    table = table or {}

    def source(key: str) -> str:
        return "file" if key in table else "default"

    terminal, set_in = terminal_setting(settings, environ)
    shown = "(none)" if terminal is None else toml_value(terminal)
    if set_in not in ("file", "default"):
        set_in = f"environment, {set_in}"
    return [
        f"{where}{'' if table or where.exists() else ' (no file yet)'}",
        f"terminal = {shown}  ({set_in})",
        f"open_window = {toml_value(settings.open_window)}  ({source('open_window')})",
        f"preferred_place = {toml_value(settings.preferred_place)}"
        f"  ({source('preferred_place')})",
    ]
