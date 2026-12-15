"""Turn a command's recorded terminal output into the lines a reader would have seen.

The recorder keeps the bytes as the program wrote them: colors, carriage returns that
redraw a progress bar, cursor moves. This replays them onto lines that never scroll
and never wrap, so a long line stays one line and nothing leaves off the top.
"""

import re

FULL_SCREEN = "[a full-screen program ran here; its screen is not kept]"
# Private modes that switch to the screen full-screen programs draw on.
ALTERNATE = {"47", "1047", "1049"}
STRING_END = "\x1b\\"
CANCEL = ("\x18", "\x1a")
# No sequence moves the cursor further than this, or right of this column: a real
# screen stops it at its edge, and a number in the output must not size the page.
REACH = 4096

TOKEN = re.compile(
    r"\x1b\[([0-?]*)[ -/]*([@-~])"  # control sequence: its parameters and its letter
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # operating system command (titles, marks)
    r"|(\x1b[PX^_])"  # the start of another string addressed to the terminal
    r"|\x1b[ -/]*[0-~]"  # two-character escapes
    r"|([\x00-\x1f\x7f])"
    r"|([^\x00-\x1f\x7f]+)",
    re.DOTALL,
)
# zsh ends an output that has no final newline with a marked `%` and a line of spaces,
# before it runs the hook that marks the command's end.
PROMPT_SP = re.compile(
    r"(?:(?:\x1b\[[0-9;]*m)+[^\x1b\r\n](?:\x1b\[[0-9;]*m)+)? {4,}\r \r\Z"
)


class Page:
    """Lines that only grow downwards, and a cursor on them."""

    def __init__(self) -> None:
        self.lines = [""]
        self.row = 0
        self.col = 0
        # Text put at the end of the cursor's line waits here and is joined once,
        # so that a long line built from many pieces is not copied for each.
        self.added: list[str] = []
        self.width = 0

    def line(self) -> str:
        if self.added:
            self.lines[self.row] += "".join(self.added)
            self.added = []
        return self.lines[self.row]

    def set(self, line: str) -> None:
        self.lines[self.row] = line
        self.width = len(line)

    def go(self, row: int) -> None:
        self.line()
        self.row = max(0, row)
        while len(self.lines) <= self.row:
            self.lines.append("")
        self.width = len(self.lines[self.row])

    def put(self, text: str) -> None:
        if self.col == self.width:
            self.added.append(text)
            self.width += len(text)
        else:
            line = self.line().ljust(self.col)
            self.set(line[: self.col] + text + line[self.col + len(text) :])
        self.col += len(text)

    def fresh_line(self) -> None:
        """Where a jump to a fixed screen position lands: below everything so far."""
        self.go(len(self.lines) - 1)
        if self.lines[-1].strip():
            self.go(len(self.lines))
        self.col = 0

    def control(self, char: str) -> None:
        if char == "\n":
            self.go(self.row + 1)
        elif char == "\r":
            self.col = 0
        elif char == "\b":
            self.col = max(0, self.col - 1)
        elif char == "\t":
            self.col = min((self.col // 8 + 1) * 8, max(REACH, self.width))

    def sequence(self, params: str, letter: str) -> None:
        first = params.split(";")[0]
        # More digits than any count has; int() refuses a few thousand of them.
        given = int(first.lstrip("0")[:9] or 0) if first.isdigit() else None
        count = min(given or 1, REACH)
        if letter in "AF":
            self.go(self.row - count)
        elif letter in "BE":
            # Down stops at the last line, as it does at the bottom of a screen:
            # only a newline makes a new one.
            self.go(min(self.row + count, len(self.lines) - 1))
        elif letter == "C":
            self.col = min(self.col + count, max(REACH, self.width))
        elif letter == "D":
            self.col = max(0, self.col - count)
        elif letter == "G":
            self.col = count - 1
        elif letter in "Hfd":
            self.fresh_line()
        elif letter == "K":
            line = self.line()
            if not given:
                self.set(line[: self.col])
            elif given == 1:
                self.set(" " * min(self.col + 1, len(line)) + line[self.col + 1 :])
            else:
                self.set("")
        elif letter == "J" and not given:
            self.set(self.line()[: self.col])
            del self.lines[self.row + 1 :]
        elif letter == "P":
            line = self.line()
            self.set(line[: self.col] + line[self.col + count :])
        elif letter == "X":
            line = self.line().ljust(self.col)
            self.set(line[: self.col] + " " * count + line[self.col + count :])
        elif letter == "@":
            line = self.line().ljust(self.col)
            self.set(line[: self.col] + " " * count + line[self.col :])
        if letter in "EF":
            self.col = 0

    def text(self) -> list[str]:
        self.line()
        lines = [line.rstrip() for line in self.lines]
        while lines and not lines[-1]:
            lines.pop()
        return lines


def render(raw: bytes) -> list[str]:
    text = PROMPT_SP.sub("", raw.decode("utf-8", "replace"))
    page = Page()
    full_screen = False
    in_string = False
    for token in TOKEN.finditer(text):
        params, letter, string, control, plain = token.groups()
        if in_string:
            # Its payload is for the terminal, however long. It ends at its terminator,
            # at a cancel, or, as terminals do, at any other escape sequence, which
            # then counts as usual: a stray string start doesn't eat the rest.
            if token.group() == STRING_END or control in CANCEL:
                in_string = False
                continue
            if not token.group().startswith("\x1b"):
                continue
            in_string = False
        if string:
            in_string = True
            continue
        if letter in ("h", "l") and params.startswith("?"):
            if ALTERNATE & set(params[1:].split(";")):
                if letter == "l" and not full_screen:
                    # The recording starts inside the program: what came before the
                    # exit is its drawing, not output.
                    page = Page()
                if letter == "h" or not full_screen:
                    page.fresh_line()
                    page.put(FULL_SCREEN)
                    page.go(page.row + 1)
                    page.col = 0
                full_screen = letter == "h"
            continue
        if full_screen:
            continue
        if plain:
            page.put(plain)
        elif control:
            page.control(control)
        elif letter:
            page.sequence(params, letter)
    return page.text()
