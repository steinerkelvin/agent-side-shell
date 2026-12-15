# agent-side-shell

`side` opens a watched shell beside a coding agent's terminal. Commands you run there
are reported to the agent: a failed one at once, quiet ones with your next prompt.

Status: the code is being moved here from a private workspace. Nothing is installable
yet.

## Development

`nix develop` gives the tools the tests use (tmux, kitty, a virtual display).
