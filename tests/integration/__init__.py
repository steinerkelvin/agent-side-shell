"""Integration tests. `side` may look for kitty sockets where a real kitty keeps its own:
in this process it looks where none ever is, and the helpers in support.py point the
programs they start (SIDE_KITTY_SOCKETS) into their own temporary folders."""

from side_shell.backends import kitty

kitty.SOCKET_PATTERN = "/nonexistent/side-integration-tests/kitty-*"
