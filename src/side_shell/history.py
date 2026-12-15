"""Cut each command's output out of a side shell's history.

This is what `side output` falls back on for a command the recorder kept nothing of
(recorder.py): a shell opened before the recorder existed, or a recording already
dropped to make room.

The zsh hook logs every command with `start` and `end`: line numbers in `hc read`'s text
taken as the command ended, and `anchor`, the text of the line it was typed on (the line
just above `start`). The history keeps a bounded number of lines, so old ones leave from
the top and every line moves up by the same amount. Finding the anchor gives that amount.
"""

from dataclasses import dataclass
from pathlib import Path

INCOMPLETE = "[hc] incomplete:"
# Old lines have left the top; what is left keeps its order, which `locate` handles. Any
# other reason (hc gives only the screen while a full-screen program is busy) means the
# lines are not the history the hook counted.
DROPPED = "[hc] incomplete: older output"


class PartialHistory(Exception):
    pass


def split_history(text: str) -> list[str]:
    """`hc read`'s text as lines, as the hook splits it: blank lines count, hc's note doesn't.

    Raises PartialHistory when hc says the text is not the whole history for a reason
    other than old lines dropping off.
    """
    lines = text.rstrip("\n").split("\n")
    if lines and lines[-1].startswith(INCOMPLETE):
        note = lines.pop()
        if not note.startswith(DROPPED):
            raise PartialHistory(note)
    return lines


@dataclass
class Located:
    record: dict
    # None when the output has left the history, or was never placed.
    lines: list[str] | None
    # The start has left the history; `lines` holds what is still there.
    cut: bool = False
    # The recorder's file, when the lines come from it and not from the screen.
    capture: Path | None = None


def positions(record: dict) -> tuple[int, int, str] | None:
    start, end, anchor = record.get("start"), record.get("end"), record.get("anchor")
    if (
        isinstance(start, int)
        and isinstance(end, int)
        and not isinstance(start, bool)
        and not isinstance(end, bool)
        and isinstance(anchor, str)
        and 0 <= start <= end
    ):
        return start, end, anchor
    return None


def locate(lines: list[str], records: list[dict]) -> list[Located]:
    """Each record's output, oldest first; `records` is in the order the shell ran them.

    Newest first: a command's anchor sits above the next one's, so each search starts
    above the anchor found for the command after it, and a repeated command line can't
    be taken for a later run of itself.
    """
    found: list[Located] = []
    # The newer command's anchor index: nothing of this command is at or after it.
    ceiling = len(lines)
    shift: int | None = None  # how far the newer command's lines moved up
    for record in reversed(records):
        place = positions(record)
        if place is None:
            found.append(Located(record, None))
            continue
        start, end, anchor = place
        # start == 0: the hook already lost the anchor while the output was printing.
        at = None
        if start > 0:
            for i in range(min(start - 1, ceiling - 1), -1, -1):
                if lines[i] == anchor:
                    at = i
                    break
        if at is not None:
            shift = start - 1 - at
            stop = min(end - shift, ceiling)
            found.append(Located(record, lines[at + 1 : max(stop, at + 1)]))
            ceiling = at
        elif shift is not None or record.get("cut") is True:
            # The anchor is gone off the top. Older lines moved at least as far as the
            # newer command's, so its shift bounds what is left of this output. With no
            # newer command placed, take the lines as the hook counted them.
            stop = min(end - (shift or 0), ceiling)
            found.append(
                Located(record, lines[:stop] if stop > 0 else None, cut=stop > 0)
            )
            ceiling = 0
        else:
            found.append(Located(record, None))
            ceiling = 0
    found.reverse()
    return found
