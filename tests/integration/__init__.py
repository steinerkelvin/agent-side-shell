"""Integration tests. `side` may look for kitty sockets where a real kitty keeps its own:
in this process it looks where none ever is, and the helpers in support.py point the
programs they start (SIDE_KITTY_SOCKETS) into their own temporary folders.

No window may open on a real screen either: the variables that name a display are
removed from this process, and only the helpers in support.py name a private one."""

import os

from side_shell.backends import kitty

kitty.SOCKET_PATTERN = "/nonexistent/side-integration-tests/kitty-*"
for name in ("DISPLAY", "WAYLAND_DISPLAY"):
    os.environ.pop(name, None)
