"""Unit tests. `side` may look for kitty sockets where a real kitty keeps its own: no
test here may reach one, so the place it looks is one that never exists. A test of the
search names its own place.

Nor may a test open a window on a real screen: the plain terminal Viewer opens one
wherever a display is named, so the variables that name one are removed here. A test
that needs a display names a made-up one, and replaces what would start the terminal.
The config file read is one that never exists, unless a test names its own. A test
that clears the environment adds NO_CONFIG back, so that it does not read the real one.
"""

import os

from side_shell.backends import kitty

kitty.SOCKET_PATTERN = "/nonexistent/side-unit-tests/kitty-*"
for name in ("DISPLAY", "WAYLAND_DISPLAY", "SIDE_TERMINAL", "TERMINAL"):
    os.environ.pop(name, None)
NO_CONFIG = {"XDG_CONFIG_HOME": "/nonexistent/side-unit-tests/config"}
os.environ.update(NO_CONFIG)
