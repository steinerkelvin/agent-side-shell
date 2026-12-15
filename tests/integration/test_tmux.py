"""`side` against a real, private tmux server: everything the tmux backend does.

The "agent" is a pane running `cat`, so whatever is typed into it shows on its screen.
The side shell is a real zsh with the real hook, under the real recorder; the `side`
it calls is this checkout's. Everything runs against the server in `private_tmux()`:
this process, and every pane's, has TMUX pointing at that server's own socket.
"""

import contextlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest import mock

from side_shell import cli, recorder
from tests.integration.support import (
    HERDR_VARS,
    XDG_VARS,
    PrivateTmux,
    private_tmux,
    wait_for,
    without,
)
from tests.integration.test_herdr import SRC, write_side_command

MISSING = [tool for tool in ("tmux", "zsh", "jq") if not shutil.which(tool)]
# Long enough for scrollback to matter, short enough to read.
ROWS = 24


@unittest.skipIf(MISSING, f"not installed: {', '.join(MISSING)}")
class TmuxSideShellTests(unittest.TestCase):
    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.tmux: PrivateTmux = stack.enter_context(private_tmux())
        root = self.tmux.root
        for name in ("home", "run", "bin"):
            (root / name).mkdir()
        (root / "run").chmod(0o700)
        write_side_command(root / "bin")
        # The server's environment is every pane's: the checkout's `side` first on
        # PATH, no real home folder, no Herdr, and its own runtime folder.
        env = without(self.tmux.env, HERDR_VARS + XDG_VARS)
        env.update(
            HOME=str(root / "home"),
            XDG_RUNTIME_DIR=str(root / "run"),
            PATH=f"{root / 'bin'}{os.pathsep}{env['PATH']}",
        )
        self.tmux.env.clear()
        self.tmux.env.update(env)
        self.tmux.run(
            "new-session", "-d", "-s", "agent", "-x", "200", "-y", str(ROWS), "cat"
        )
        self.agent = self.tmux.run(
            "list-panes", "-t", "agent", "-F", "#{pane_id}"
        ).strip()
        # From here on, this process is `side` typed in the agent's pane: what tmux
        # puts in a pane's environment, and nothing that could name another server.
        pid = self.tmux.run("display-message", "-p", "#{pid}").strip()
        self.environ = {
            **self.tmux.env,
            "TMUX": f"{self.tmux.socket},{pid},0",
            "TMUX_PANE": self.agent,
        }
        stack.enter_context(mock.patch.dict(os.environ, self.environ, clear=True))
        stack.enter_context(contextlib.chdir(root / "home"))
        socket = self.tmux.run("display-message", "-p", "#{socket_path}").strip()
        self.assertEqual(Path(socket), self.tmux.socket)
        self.assertEqual(
            subprocess.run(
                ["tmux", "display-message", "-p", "#{socket_path}"],
                capture_output=True,
                text=True,
                env=self.environ,
            ).stdout.strip(),
            str(self.tmux.socket),
        )

    # What `side` prints, and what the panes show.

    def side(self, call, *args) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            call(*args)
        return out.getvalue()

    def cli(self, *args: str, push: bool = False) -> subprocess.CompletedProcess[str]:
        """The real command line, as typed in the agent's pane."""
        shim = self.tmux.root / "bin" / "side"
        return subprocess.run(
            [str(shim), *args, *(["--push"] if push else [])],
            capture_output=True,
            text=True,
            env=self.environ,
            timeout=30,
        )

    def screen(self, pane: str, joined: bool = False) -> str:
        """The pane's text and history; with `joined`, a wrapped line is one line."""
        flags = ["-J"] if joined else []
        text = self.tmux.run("capture-pane", "-p", *flags, "-S", "-", "-t", pane)
        return text.rstrip("\n")

    def agent_screen(self) -> str:
        return self.screen(self.agent)

    def shell_pane(self, slot: int = 1) -> str:
        found = cli.live_address(cli.shell_name(self.agent, slot))
        assert found, f"no side shell {slot}"
        return found

    def open(self, **kwargs) -> str:
        with contextlib.redirect_stdout(io.StringIO()):
            cli.open_shell(**kwargs)
        return self.shell_pane()

    def type(self, line: str, shows: str, pane: str | None = None) -> str:
        """Type a line into the side shell; its screen once it shows `shows`."""
        pane = pane or self.shell_pane()
        cli.current_host().send(cli.shell_name(self.agent), line)
        screen = wait_for(lambda: shows in self.screen(pane) and self.screen(pane))
        if not screen:
            raise AssertionError(f"{shows!r} never showed in:\n{self.screen(pane)}")
        return screen

    def settle(self) -> None:
        """Once this returns, the hook has finished every command typed before it."""
        self.type("echo settled-$((3 + 4))", "settled-7")
        # Its output shows before the hook has logged it as finished.
        spool = cli.spool_dir(self.agent)
        self.assertTrue(
            wait_for(
                lambda: (
                    not cli.read_running(spool)
                    and any("settled" in e.get("cmd", "") for e in cli.read_log(spool))
                )
            )
        )

    def windows(self) -> list[tuple[str, str]]:
        rows = self.tmux.run("list-windows", "-F", "#{window_active} #{window_id}")
        return [tuple(row.split()) for row in rows.splitlines()]  # type: ignore[misc]

    def panes_of(self, window: str) -> list[str]:
        out = self.tmux.run("list-panes", "-t", window, "-F", "#{pane_id}")
        return out.split()

    # Where a side shell opens.

    def test_a_side_shell_opens_to_the_right_and_has_the_focus(self):
        out = self.side(cli.open_shell)
        shell = self.shell_pane()
        self.assertEqual(out, f"side shell 1 ({shell}) opened to the right in tmux.\n")
        self.assertNotEqual(shell, self.agent)
        # One window with the agent's pane and the shell's pane, side by side.
        self.assertEqual(len(self.windows()), 1)
        self.assertCountEqual(self.panes_of("agent"), [self.agent, shell])
        left = {
            pane: int(left)
            for pane, left in (
                row.split()
                for row in self.tmux.run(
                    "list-panes", "-t", "agent", "-F", "#{pane_id} #{pane_left}"
                ).splitlines()
            )
        }
        self.assertGreater(left[shell], left[self.agent])
        active = self.tmux.run("display-message", "-p", "-t", "agent", "#{pane_id}")
        self.assertEqual(active.strip(), shell)
        self.assertEqual(
            self.tmux.run(
                "show-options", "-p", "-t", shell, "-v", "@side_name"
            ).strip(),
            f"side-{self.agent}",
        )

    def test_a_side_shell_opens_as_a_tab_in_a_window_of_its_own(self):
        out = self.side(cli.open_shell, None, False, "tab")
        shell = self.shell_pane()
        self.assertEqual(
            out, f"side shell 1 ({shell}) opened in a new window in tmux.\n"
        )
        windows = self.windows()
        self.assertEqual(len(windows), 2)
        # The agent's window keeps its one pane; the shell is alone in the new window
        # and that window is the one in front.
        self.assertEqual(self.panes_of(self.agent), [self.agent])
        active = [window for flag, window in windows if flag == "1"]
        self.assertEqual(self.panes_of(active[0]), [shell])

    def pane_edges(self) -> dict[str, tuple[int, int, int, int]]:
        """Each pane of the agent's window: left, top, width, height."""
        rows = self.tmux.run(
            "list-panes",
            "-t",
            "agent",
            "-F",
            "#{pane_id} #{pane_left} #{pane_top} #{pane_width} #{pane_height}",
        )
        return {
            pane: (int(left), int(top), int(width), int(height))
            for pane, left, top, width, height in (r.split() for r in rows.splitlines())
        }

    def test_a_side_shell_opens_below(self):
        out = self.side(cli.open_shell, None, False, "down")
        shell = self.shell_pane()
        self.assertEqual(out, f"side shell 1 ({shell}) opened below in tmux.\n")
        edges = self.pane_edges()
        self.assertCountEqual(edges, [self.agent, shell])
        # The same columns, one above the other.
        self.assertEqual(edges[shell][0], edges[self.agent][0])
        self.assertEqual(edges[shell][2], edges[self.agent][2])
        self.assertGreater(edges[shell][1], edges[self.agent][1])
        self.type("echo DOWN-$((40 + 2))", "DOWN-42")

    def test_a_place_tmux_cannot_give_is_refused_and_starts_nothing(self):
        done = self.cli("--window")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(done.stdout, "")
        self.assertEqual(
            done.stderr,
            "side: --window not possible here (tmux cannot open a new OS window).\n",
        )
        self.assertEqual(self.panes_of("agent"), [self.agent])
        self.assertEqual(len(self.windows()), 1)
        self.assertIsNone(cli.live_address(cli.shell_name(self.agent)))
        # --bottom is no place at all.
        done = self.cli("--bottom")
        self.assertEqual(done.returncode, 2)
        self.assertEqual(
            done.stderr,
            "side: unknown option --bottom. Places are --right, --down, --tab,"
            " --window. See side --help.\n",
        )
        # Nothing names a place: the first one tmux can do, to the right.
        self.write_config('preferred_place = ["window", "down"]\n')
        done = self.cli()
        self.assertEqual(done.returncode, 0, done.stderr)
        shell = self.shell_pane()
        self.assertEqual(
            done.stdout,
            "window not possible here (tmux cannot open a new OS window).\n"
            f"side shell 1 ({shell}) opened below in tmux.\n",
        )

    def test_a_split_tmux_refuses_gives_way_to_the_next_place(self):
        # Two rows cannot be split one above the other; tmux says so only when asked.
        self.tmux.run("resize-window", "-t", "agent", "-x", "200", "-y", "2")
        self.write_config('preferred_place = ["down"]\n')
        done = self.cli()
        self.assertEqual(done.returncode, 0, done.stderr)
        first, second = done.stdout.splitlines()
        self.assertRegex(first, r"^down not possible here \(.+\)\.$")
        self.assertEqual(
            second, f"side shell 1 ({self.shell_pane()}) opened to the right in tmux."
        )
        # A flag is a demand: refused, and no pane is left behind.
        panes = len(self.panes_of("agent"))
        done = self.cli("new", "--down")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertEqual(len(self.panes_of("agent")), panes)

    def write_config(self, text: str) -> None:
        folder = Path(self.tmux.root / "home" / ".config" / "side")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "config.toml").write_text(text)

    def test_side_with_a_shell_already_open_only_focuses_it(self):
        shell = self.open()
        self.tmux.run("select-pane", "-t", self.agent)
        out = self.side(cli.open_shell)
        self.assertEqual(self.shell_pane(), shell)
        self.assertEqual(len(self.panes_of("agent")), 2)
        self.assertEqual(out, f"side shell 1 ({shell}) focused in tmux.\n")
        active = self.tmux.run("display-message", "-p", "-t", "agent", "#{pane_id}")
        self.assertEqual(active.strip(), shell)

    def test_the_real_command_line_opens_a_shell_and_a_second_process_finds_it(self):
        first = self.cli()
        self.assertEqual(first.returncode, 0, first.stderr)
        shell = self.shell_pane()
        self.assertIn(shell, first.stdout)
        # Found again from another process, by the name in the pane's option.
        again = self.cli()
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(len(self.panes_of("agent")), 2)
        listed = self.cli("ls")
        self.assertRegex(listed.stdout, r"^1  live ")

    # What the shell records.

    def test_a_command_is_recorded_and_output_returns_what_it_printed(self):
        self.open()
        self.type("echo recorded-$((40 + 2))", "recorded-42")
        spool = cli.spool_dir(self.agent)
        self.assertTrue(wait_for(lambda: list(spool.glob("*.json"))))
        # The digest record is written a moment before the command log is.
        out = wait_for(
            lambda: (
                "recorded" in (got := self.side(cli.output, 1, False, 1, True)) and got
            )
        )
        self.assertIn("$ echo recorded-$((40 + 2))", out or "")
        self.assertIn("exit=0", out)
        self.assertIn("recorded-42", out.split("\n", 2)[2])

    def test_output_is_cut_from_the_screen_with_scrollback_when_nothing_was_recorded(
        self,
    ):
        self.open()
        # Twice the pane's height: the start is in the history, above the screen.
        self.type("seq 1 150", "150")
        self.settle()
        spool = cli.spool_dir(self.agent)
        self.assertTrue(wait_for(lambda: list(recorder.out_dir(spool).glob("*.raw"))))
        shutil.rmtree(recorder.out_dir(spool))
        out = self.side(cli.output, 1, False, 2, True)
        self.assertIn("$ seq 1 150", out)
        block = out.split("$ seq 1 150\n", 1)[1].split("\n\n")[0]
        self.assertEqual(block.splitlines(), [str(n) for n in range(1, 151)])

    def test_ls_shows_where_the_shell_is_now_and_not_where_it_began(self):
        self.open()
        found = cli.current_host().lookup(cli.shell_name(self.agent))
        assert found is not None
        self.assertIsNone(found.foreground_cwd)
        self.assertEqual(found.foreground_argv, ())
        target = self.tmux.root / "run"
        self.type(f"cd {target}", f"cd {target}")
        self.settle()
        self.assertIn(str(target), self.side(cli.list_shells, False))

    def test_screen_and_send_work_on_the_shell(self):
        self.open()
        self.side(cli.send, 1, "echo sent-$((20 + 1))")
        self.assertTrue(wait_for(lambda: "sent-21" in self.screen(self.shell_pane())))
        self.assertIn("sent-21", self.side(cli.screen, 1, 20))
        # A line that ends in a semicolon is typed whole.
        self.side(cli.send, 1, "echo a;")
        self.assertTrue(wait_for(lambda: "\na\n" in self.screen(self.shell_pane())))

    # Notes to the agent.

    def test_digest_only_nothing_is_typed_after_a_failure_and_the_digest_reports_it(
        self,
    ):
        self.open()
        self.type("false", "false")
        self.settle()
        self.assertEqual(self.agent_screen(), "")
        digest = self.side(cli.digest, {})
        self.assertIn("exit=1", digest)
        self.assertIn("cmd=false", digest)
        self.assertIn("cmd=echo settled-$((3 + 4))", digest)
        # Handed over once.
        self.assertEqual(self.side(cli.digest, {}), "")
        self.assertEqual(self.agent_screen(), "")

    def test_digest_only_a_tell_waits_for_the_digest_and_says_so(self):
        self.open()
        self.type("tell hello from the side", "Kept for the agent's next prompt")
        self.assertIn(
            "`side digest` hands this over", self.screen(self.shell_pane(), True)
        )
        self.settle()
        self.assertEqual(self.agent_screen(), "")
        digest = self.side(cli.digest, {})
        self.assertIn(
            "Said from the side shell with `tell`: hello from the side", digest
        )

    def test_digest_only_tell_after_a_failure_sends_its_output_through_the_digest(self):
        self.open()
        self.type("sh -c 'echo boom-line; exit 3'", "boom-line")
        self.type("tell", "Kept for the agent's next prompt")
        self.settle()
        self.assertEqual(self.agent_screen(), "")
        digest = self.side(cli.digest, {})
        self.assertIn("exit=3", digest)
        self.assertIn("boom-line", digest)

    def test_with_push_a_failure_is_typed_into_the_agent(self):
        shim = self.cli("--push")
        self.assertEqual(shim.returncode, 0, shim.stderr)
        self.type("false", "false")
        typed = wait_for(lambda: "Failed in the side shell" in self.agent_screen())
        self.assertTrue(typed, self.agent_screen())
        # The agent pane is narrow, so a long line wraps: read it joined.
        self.assertIn("cmd=false", self.screen(self.agent, True))
        # Typed, so not also left for the digest.
        self.settle()
        self.assertNotIn("cmd=false", self.side(cli.digest, {}))

    def test_with_push_a_tell_is_typed_into_the_agent(self):
        self.assertEqual(self.cli("--push").returncode, 0)
        self.type("tell hello from the side", "hello from the side")
        self.assertTrue(
            wait_for(
                lambda: (
                    "Said from the side shell with `tell`: hello from the side"
                    in self.agent_screen()
                )
            ),
            self.agent_screen(),
        )

    def test_tell_dash_p_types_one_message_in_a_digest_only_shell(self):
        self.open()
        self.type("tell -p hello now", "hello now")
        said = "Said from the side shell with `tell`: hello now"
        self.assertTrue(
            wait_for(lambda: said in self.screen(self.agent, True)),
            self.agent_screen(),
        )
        # Options in any order, and `--` for words that start with a dash.
        self.type("tell --push -- -n dashed", "dashed")
        dashed = "Said from the side shell with `tell`: -n dashed"
        self.assertTrue(
            wait_for(lambda: dashed in self.screen(self.agent, True)),
            self.agent_screen(),
        )
        # The next one, without it, waits for the digest again.
        self.type("tell kept words", "Kept for the agent's next prompt")
        self.settle()
        self.assertNotIn("kept words", self.screen(self.agent, True))
        self.assertIn("kept words", self.side(cli.digest, {}))

    def test_the_variable_turns_push_on_for_every_shell(self):
        with mock.patch.dict(os.environ, {"SIDE_PUSH": "1"}):
            self.open()
        self.type("false", "false")
        self.assertTrue(
            wait_for(lambda: "Failed in the side shell" in self.agent_screen()),
            self.agent_screen(),
        )

    def test_push_is_kept_out_of_what_runs_in_the_shell_and_reaches_a_sibling(self):
        self.assertEqual(self.cli("--push").returncode, 0)
        # Programs run there do not see it, as with the owner...
        self.type(
            "print -r -- owner=${SIDE_OWNER-unset} push=${SIDE_PUSH-unset}",
            "owner=unset push=unset",
        )
        # ... but a `side new` typed there opens a sibling that pushes too.
        self.type("side new", "side shell 2 (")
        second = self.shell_pane(2)
        cli.current_host().send(cli.shell_name(self.agent, 2), "false")
        self.assertTrue(
            wait_for(lambda: "Failed in side shell 2" in self.agent_screen()),
            self.agent_screen() + "\n---\n" + self.screen(second),
        )

    def test_a_shell_that_ends_is_gone_to_the_host(self):
        self.open()
        name = cli.shell_name(self.agent)
        self.type("exit", "exit")
        self.assertTrue(wait_for(lambda: cli.live_address(name) is None))
        found = cli.current_host().lookup(name)
        assert found is not None
        self.assertFalse(found.live)

    def test_the_module_runs_as_a_program(self):
        done = subprocess.run(
            [sys.executable, "-m", "side_shell.cli", "ls"],
            capture_output=True,
            text=True,
            env={**self.environ, "PYTHONPATH": str(SRC)},
            timeout=30,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("No side shells", done.stdout)


def start_agent(
    tmux: PrivateTmux, runtime: Path, path: list[Path], only: bool = False
) -> tuple[str, dict[str, str]]:
    """Start a server whose first pane is the agent; the pane, and `side`'s environment.

    Every pane gets `runtime` as its runtime folder, and `path` in front of PATH; with
    `only`, as all of PATH.
    """
    home = tmux.root / "home"
    home.mkdir(exist_ok=True)
    env = without(tmux.env, HERDR_VARS + XDG_VARS)
    env.update(
        HOME=str(home),
        XDG_RUNTIME_DIR=str(runtime),
        PATH=os.pathsep.join([*map(str, path), *([] if only else [env["PATH"]])]),
    )
    tmux.env.clear()
    tmux.env.update(env)
    tmux.run("new-session", "-d", "-s", "agent", "-x", "200", "-y", str(ROWS), "cat")
    agent = tmux.run("list-panes", "-t", "agent", "-F", "#{pane_id}").strip()
    pid = tmux.run("display-message", "-p", "#{pid}").strip()
    return agent, {**env, "TMUX": f"{tmux.socket},{pid},0", "TMUX_PANE": agent}


@unittest.skipIf(MISSING, f"not installed: {', '.join(MISSING)}")
class TmuxServersTests(unittest.TestCase):
    """Two servers, one runtime folder: each agent pane is %0, and keeps its own spool."""

    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.first = stack.enter_context(private_tmux())
        self.second = stack.enter_context(private_tmux())
        runtime = self.first.root / "run"
        runtime.mkdir(mode=0o700)
        bin_dir = write_side_command(self.first.root / "bin")
        self.agents = {}
        for tmux in (self.first, self.second):
            self.agents[tmux.socket] = start_agent(tmux, runtime, [bin_dir])
        stack.enter_context(contextlib.chdir(self.first.root / "home"))

    @contextlib.contextmanager
    def on(self, tmux: PrivateTmux):
        """This process as `side` typed in that server's agent pane."""
        with mock.patch.dict(os.environ, self.agents[tmux.socket][1], clear=True):
            yield self.agents[tmux.socket][0]

    def screen(self, tmux: PrivateTmux, pane: str) -> str:
        return tmux.run("capture-pane", "-p", "-S", "-", "-t", pane)

    def test_the_same_pane_id_on_two_servers_keeps_two_spools(self):
        with self.on(self.first) as agent:
            self.assertEqual(agent, "%0")
            first_spool = cli.spool_dir(agent)
            with contextlib.redirect_stdout(io.StringIO()):
                cli.open_shell()
            shell = cli.live_address(cli.shell_name(agent))
            assert shell
            cli.current_host().send(cli.shell_name(agent), "echo from-a-$((1 + 1))")
            self.assertTrue(
                wait_for(lambda: "from-a-2" in self.screen(self.first, shell))
            )
            self.assertTrue(wait_for(lambda: list(first_spool.glob("*.json"))))
        with self.on(self.second) as agent:
            self.assertEqual(agent, "%0")
            second_spool = cli.spool_dir(agent)
            # Opening a shell here clears this server's spool, not the other's.
            with contextlib.redirect_stdout(io.StringIO()):
                cli.open_shell()
            self.assertTrue(cli.live_address(cli.shell_name(agent)))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                cli.digest({})
            self.assertNotIn("from-a", out.getvalue())
        self.assertNotEqual(first_spool, second_spool)
        self.assertEqual(first_spool.parent.parent, second_spool.parent.parent)
        self.assertIn("from-a", (first_spool / "log.jsonl").read_text())
        with self.on(self.first):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                cli.digest({})
            self.assertIn("cmd=echo from-a-$((1 + 1))", out.getvalue())


# What the shell, its hook and `side` run by name.
TOOLS = ("sh", "env", "zsh", "jq", "tmux", "base64", "cat", "mv", "rm", "mktemp", "sed")


@unittest.skipIf(MISSING, f"not installed: {', '.join(MISSING)}")
class SideNotOnPathTests(unittest.TestCase):
    """The server's PATH has no `side`: the shell runs the one that opened it."""

    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.tmux = stack.enter_context(private_tmux())
        runtime = self.tmux.root / "run"
        runtime.mkdir(mode=0o700)
        # PATH has the tools the shell and its hook use, and no `side`.
        tools = self.tmux.root / "tools"
        tools.mkdir()
        for tool in TOOLS:
            found = shutil.which(tool)
            assert found, tool
            (tools / tool).symlink_to(found)
        self.agent, environ = start_agent(self.tmux, runtime, [tools], only=True)
        stack.enter_context(mock.patch.dict(os.environ, environ, clear=True))
        stack.enter_context(contextlib.chdir(self.tmux.root / "home"))
        with contextlib.redirect_stdout(io.StringIO()):
            cli.open_shell()
        self.name = cli.shell_name(self.agent)
        self.pane = cli.live_address(self.name)
        assert self.pane

    def type(self, line: str, shows: str) -> str:
        cli.current_host().send(self.name, line)
        screen = wait_for(
            lambda: (
                shows in (text := self.tmux.run("capture-pane", "-p", "-J", "-S", "-",
                                                 "-t", str(self.pane)))
                and text
            )
        )  # fmt: skip
        if not screen:
            raise AssertionError(f"{shows!r} never showed")
        return screen

    def test_the_hook_and_a_typed_side_reach_this_install(self):
        self.type("whence -p side || echo no-side-$((1 + 1))", "no-side-2")
        # `side` typed here is this install.
        self.type("side ls", "1  live")
        # The hook's note for a failure ran, so the failure waits for the digest.
        self.type("false", "false")
        self.type("echo settled-$((3 + 4))", "settled-7")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.digest({})
        self.assertIn("cmd=false", out.getvalue())
        self.assertIn("exit=1", out.getvalue())


if __name__ == "__main__":
    unittest.main()
