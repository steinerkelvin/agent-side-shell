"""Unit tests. `side` may look for kitty sockets where a real kitty keeps its own: no
test here may reach one, so the place it looks is one that never exists. A test of the
search names its own place."""

from side_shell.backends import kitty

kitty.SOCKET_PATTERN = "/nonexistent/side-unit-tests/kitty-*"
