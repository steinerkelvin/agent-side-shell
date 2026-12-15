"""The tmux backend with a fake `tmux`: the commands it builds, and digest-only mode."""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from side_shell import backends, cli, config
from side_shell.backends import SideError
from side_shell.backends.herdr import HerdrHost
from side_shell.backends.tmux import TmuxHost, TmuxViewer, literal


def done(
    stdout: str = "", returncode: int = 0, stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class FakeTmux:
    """Answers `tmux`; panes are (id, dead, name, start path) rows.

    `foreground` is what tmux says is in front in any pane: the agent, unless a test says not.
    """

    def __init__(
        self,
        panes=(),
        fail: set[str] | None = None,
        screen: str = "",
        foreground: str = "claude",
    ):
        self.foreground = foreground
        self.panes = list(panes)
        self.fail = fail or set()
        self.screen = screen
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *argv: str) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        verb = argv[1]
        if verb in self.fail:
            return done(returncode=1, stderr=f"{verb} failed")
        if verb in ("split-window", "new-window"):
            return done("%7\n")
        if verb == "list-panes":
            return done("".join("|".join(row) + "\n" for row in self.panes))
        if verb == "display-message":
            if argv[-1] == "#{pane_current_command}":
                return done(self.foreground + "\n")
            return done("@3\n")
        if verb == "capture-pane":
            return done(self.screen)
        return done()

    def verbs(self) -> list[str]:
        return [call[1] for call in self.calls]


SHELL = ("%4", "0", "side-%1", "/work")


class SelectionTests(unittest.TestCase):
    def test_tmux_is_detected_from_the_pane_variable(self):
        host = backends.select_host(done, {"TMUX_PANE": "%1"})
        self.assertIsInstance(host, TmuxHost)
        viewer = backends.select_viewer(host, done, {"TMUX_PANE": "%1"})
        self.assertIsInstance(viewer, TmuxViewer)
        self.assertIs(viewer.host, host)

    def test_herdr_wins_when_both_are_set_and_side_host_overrides(self):
        both = {"TMUX_PANE": "%1", "HC_TERMINAL_ID": "t2"}
        self.assertIsInstance(backends.select_host(done, both), HerdrHost)
        self.assertIsInstance(
            backends.select_host(done, {**both, "SIDE_HOST": "tmux"}), TmuxHost
        )
        self.assertIsInstance(
            backends.select_host(done, {"SIDE_HOST": "herdr", "TMUX_PANE": "%1"}),
            HerdrHost,
        )

    def test_the_tmux_viewer_works_only_with_the_tmux_host(self):
        with self.assertRaisesRegex(SideError, "needs the tmux host, not herdr"):
            TmuxViewer(HerdrHost(done), done)

    def test_it_cannot_hold_a_message_or_notify(self):
        capabilities = TmuxHost(done).capabilities
        self.assertFalse(capabilities.holds_while_draft)
        self.assertFalse(capabilities.can_notify)
        self.assertTrue(HerdrHost(done).capabilities.can_notify)


class TerminalTests(unittest.TestCase):
    def test_the_agent_is_the_own_pane_unless_a_side_shell_names_its_owner(self):
        host = TmuxHost(done)
        with mock.patch.dict(os.environ, {"TMUX_PANE": "%3", "SIDE_OWNER": ""}):
            self.assertEqual(host.own_terminal(), "%3")
            self.assertEqual(host.agent_terminal(), "%3")
        with mock.patch.dict(os.environ, {"TMUX_PANE": "%9", "SIDE_OWNER": "%3"}):
            self.assertEqual(host.own_terminal(), "%9")
            self.assertEqual(host.agent_terminal(), "%3")
        with mock.patch.dict(os.environ, {"SIDE_OWNER": ""}, clear=True):
            with self.assertRaisesRegex(SideError, "inside a tmux pane"):
                host.own_terminal()
            with self.assertRaisesRegex(SideError, "inside a tmux pane"):
                host.agent_terminal()


class StateKeyTests(unittest.TestCase):
    """Pane ids repeat across servers and restarts: each server keeps its own spools."""

    def key(self, tmux: str | None) -> str | None:
        env = {"TMUX_PANE": "%0", "XDG_RUNTIME_DIR": "/run/u"}
        if tmux is not None:
            env["TMUX"] = tmux
        with mock.patch.dict(os.environ, env, clear=True):
            return TmuxHost(done).state_key()

    def test_the_server_and_its_run_are_named_from_tmux_alone(self):
        first = self.key("/tmp/tmux-1000/default,4242,0")
        assert first is not None
        self.assertRegex(first, r"^tmux-[0-9a-f]{12}-4242$")
        # Another session of the same server is the same server.
        self.assertEqual(self.key("/tmp/tmux-1000/default,4242,3"), first)
        # Another socket, or the same one after a restart, is not.
        self.assertNotEqual(self.key("/tmp/tmux-1000/other,4242,0"), first)
        self.assertNotEqual(self.key("/tmp/tmux-1000/default,4243,0"), first)
        # A comma in the socket's path is part of the path.
        self.assertNotEqual(self.key("/tmp/a,b,4242,0"), self.key("/tmp/a,4242,0"))

    def test_without_tmux_saying_which_server_it_is_one_folder(self):
        self.assertIsNone(self.key(None))
        self.assertIsNone(self.key("garbage"))

    def test_spools_and_what_a_side_shell_is_handed_are_the_servers(self):
        calls = []

        def fake(*argv: str):
            calls.append(argv)
            return done("%7\n")

        with tempfile.TemporaryDirectory() as tmp:
            env = {"XDG_RUNTIME_DIR": tmp, "TMUX_PANE": "%0", "TMUX": "/s/a,10,0"}
            with (
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch.object(cli, "run", fake),
                contextlib.chdir(tmp),
            ):
                key = TmuxHost(done).state_key()
                spool = cli.spool_dir("%0")
                self.assertEqual(spool, Path(tmp, "side-shell", str(key), "%0"))
                cli.start_shell("%0", 1)
                os.environ["TMUX"] = "/s/b,10,0"
                self.assertNotEqual(cli.spool_dir("%0"), spool)
        started = next(call for call in calls if call[1] == "split-window")
        handed = dict(
            arg.split("=", 1) for arg in started if arg.startswith("SIDE_STATE_DIR=")
        )
        self.assertEqual(handed["SIDE_STATE_DIR"], str(spool.parent))


class StartTests(unittest.TestCase):
    def test_a_shell_to_the_right_is_a_split_of_the_agents_pane_named_by_an_option(
        self,
    ):
        tmux = FakeTmux()
        pane = TmuxHost(tmux).start(
            "side-%1", ["zsh", "-i"], parent="%1", cwd="/work", env={"A": "b c"}
        )
        self.assertEqual(pane, "%7")
        self.assertEqual(
            tmux.calls[0],
            (
                "tmux", "split-window", "-h", "-d", "-t", "%1", "-c", "/work",
                "-P", "-F", "#{pane_id}", "--", "env", "A=b c", "zsh", "-i",
            ),
        )  # fmt: skip
        self.assertEqual(
            tmux.calls[1],
            ("tmux", "set-option", "-p", "-t", "%7", "@side_name", "side-%1"),
        )

    def test_down_is_a_split_below_the_agents_pane(self):
        tmux = FakeTmux()
        TmuxHost(tmux).start("x", ["sh"], parent="%1", cwd="/w", place="down")
        self.assertEqual(
            tmux.calls[0][:6], ("tmux", "split-window", "-v", "-d", "-t", "%1")
        )

    def test_a_tab_is_a_new_window_after_the_agents_and_not_selected(self):
        tmux = FakeTmux()
        TmuxHost(tmux).start("x", ["sh"], parent="%1", cwd="/w", place="tab")
        self.assertEqual(
            tmux.calls[0], ("tmux", "display-message", "-p", "-t", "%1", "#{window_id}")
        )
        self.assertEqual(
            tmux.calls[1][1:9],
            ("new-window", "-d", "-a", "-t", "@3", "-c", "/w", "-P"),
        )
        self.assertEqual(tmux.calls[1][-2:], ("--", "sh"))

    def test_a_tab_for_a_pane_that_is_not_there_is_an_error(self):
        with self.assertRaisesRegex(SideError, "display-message failed"):
            TmuxHost(FakeTmux(fail={"display-message"})).start(
                "x", ["sh"], parent="%1", cwd="/w", place="tab"
            )

    def test_notify_is_ignored_and_a_failed_start_says_why(self):
        tmux = FakeTmux()
        TmuxHost(tmux).start("x", ["sh"], parent="%1", cwd="/w", notify=True)
        self.assertEqual(tmux.verbs(), ["split-window", "set-option"])
        with self.assertRaisesRegex(SideError, "split-window failed"):
            TmuxHost(FakeTmux(fail={"split-window"})).start(
                "x", ["sh"], parent="%1", cwd="/w"
            )

    def test_only_an_answer_from_tmux_is_a_refusal_that_started_nothing(self):
        with self.assertRaises(backends.PlaceRefused):
            TmuxHost(FakeTmux(fail={"split-window"})).start(
                "x", ["sh"], parent="%1", cwd="/w"
            )

        # The client was killed (SIGTERM): the server may have made the pane, so this
        # is not a refusal, and no other place is tried after it.
        def killed(*argv: str) -> subprocess.CompletedProcess[str]:
            return done(returncode=-15)

        with self.assertRaisesRegex(SideError, "ended by signal 15") as caught:
            TmuxHost(killed).start("x", ["sh"], parent="%1", cwd="/w")
        self.assertNotIsInstance(caught.exception, backends.PlaceRefused)

    def test_a_pane_that_cannot_be_named_is_closed_again(self):
        tmux = FakeTmux(fail={"set-option"})
        with self.assertRaisesRegex(SideError, "set-option failed"):
            TmuxHost(tmux).start("x", ["sh"], parent="%1", cwd="/w")
        self.assertEqual(tmux.calls[-1], ("tmux", "kill-pane", "-t", "%7"))


class LookupTests(unittest.TestCase):
    def test_a_pane_is_found_by_name_or_by_id(self):
        tmux = FakeTmux([("%1", "0", "", "/a"), SHELL])
        host = TmuxHost(tmux)
        for key in ("side-%1", "%4"):
            found = host.lookup(key)
            assert found is not None
            self.assertEqual(
                (found.address, found.live, found.cwd), ("%4", True, "/work")
            )
        self.assertEqual(tmux.calls[0][:4], ("tmux", "list-panes", "-a", "-F"))

    def test_the_foreground_is_not_reported(self):
        # The pane's program is the recorder, whose folder never changes.
        found = TmuxHost(FakeTmux([SHELL])).lookup("side-%1")
        assert found is not None
        self.assertIsNone(found.foreground_cwd)
        self.assertEqual(found.foreground_argv, ())

    def test_a_dead_pane_is_not_live_and_a_missing_one_has_ended(self):
        host = TmuxHost(FakeTmux([("%4", "1", "side-%1", "")]))
        found = host.lookup("side-%1")
        assert found is not None
        self.assertFalse(found.live)
        self.assertIsNone(found.cwd)
        gone = TmuxHost(FakeTmux([SHELL])).lookup("side-%2")
        assert gone is not None
        self.assertEqual((gone.address, gone.live), (None, False))

    def test_a_server_that_does_not_answer_is_not_a_missing_pane(self):
        self.assertIsNone(TmuxHost(FakeTmux(fail={"list-panes"})).lookup("side-%1"))

        def broken(*argv: str):
            raise FileNotFoundError("tmux")

        self.assertIsNone(TmuxHost(broken).lookup("side-%1"))

    def test_an_empty_name_matches_nothing(self):
        found = TmuxHost(FakeTmux([("%1", "0", "", "/a")])).lookup("")
        assert found is not None
        self.assertIsNone(found.address)


class ReadAndSendTests(unittest.TestCase):
    def test_read_takes_all_history_or_that_many_lines_above_the_screen(self):
        tmux = FakeTmux([SHELL], screen="one\ntwo\n\n\n")
        host = TmuxHost(tmux)
        # The blank rows under the cursor are not text.
        self.assertEqual(host.read("side-%1"), "one\ntwo\n")
        self.assertEqual(
            tmux.calls[-1], ("tmux", "capture-pane", "-p", "-t", "%4", "-S", "-")
        )
        host.read("side-%1", 30)
        self.assertEqual(tmux.calls[-1][-2:], ("-S", "-30"))
        host.read("%4", 0)
        self.assertEqual(tmux.calls[-1][-2:], ("-S", "0"))

    def test_an_empty_screen_is_empty_text_and_a_failure_is_an_error(self):
        self.assertEqual(TmuxHost(FakeTmux([SHELL], screen="\n\n")).read("%4"), "")
        with self.assertRaisesRegex(SideError, "capture-pane"):
            TmuxHost(FakeTmux([SHELL], fail={"capture-pane"})).read("%4")
        with self.assertRaisesRegex(SideError, "no tmux pane named side-%9"):
            TmuxHost(FakeTmux([SHELL])).read("side-%9")

    def test_send_types_the_text_literally_and_then_presses_enter(self):
        tmux = FakeTmux([SHELL])
        TmuxHost(tmux).send("side-%1", "echo -n hi")
        self.assertEqual(
            tmux.calls[-1],
            ("tmux", "send-keys", "-t", "%4", "-l", "--", "echo -n hi", ";",
             "send-keys", "-t", "%4", "Enter"),
        )  # fmt: skip
        TmuxHost(tmux).send("%4", "")
        self.assertEqual(tmux.calls[-1], ("tmux", "send-keys", "-t", "%4", "Enter"))
        with self.assertRaisesRegex(SideError, "send-keys failed"):
            TmuxHost(FakeTmux([SHELL], fail={"send-keys"})).send("%4", "x")

    def test_a_final_semicolon_is_escaped_so_tmux_keeps_it(self):
        self.assertEqual(literal("echo a;"), "echo a\\;")
        self.assertEqual(literal("a\\;"), "a\\\\;")
        self.assertEqual(literal("a;b"), "a;b")
        self.assertEqual(literal(";"), "\\;")

    def test_tell_types_into_the_agents_pane(self):
        argv = TmuxHost(done).tell_argv("%1", "line one\nline two")
        self.assertEqual(argv[:6], ["tmux", "send-keys", "-t", "%1", "-l", "--"])
        self.assertEqual(argv[6], "line one\nline two")
        self.assertEqual(argv[-3:], ["-t", "%1", "Enter"])

    def test_a_person_can_attach(self):
        host = TmuxHost(done)
        self.assertIn("%4", host.attach_argv("%4"))
        self.assertEqual(
            host.attach_hint("%4"),
            "tmux attach-session \\; select-window -t %4 \\; select-pane -t %4",
        )


class ViewerTests(unittest.TestCase):
    def viewer(self, tmux: FakeTmux) -> TmuxViewer:
        return TmuxViewer(TmuxHost(tmux), tmux)

    def test_find_pane_is_the_id_of_a_live_pane(self):
        viewer = self.viewer(FakeTmux([SHELL, ("%5", "1", "", "")]))
        self.assertEqual(viewer.find_pane("%4"), "%4")
        self.assertIsNone(viewer.find_pane("%5"))
        self.assertIsNone(viewer.find_pane("%6"))

    def test_show_only_says_whether_the_pane_is_there(self):
        viewer = self.viewer(FakeTmux([SHELL]))
        self.assertTrue(viewer.show("%4", "right"))
        self.assertTrue(viewer.show("%4", "tab"))
        self.assertFalse(viewer.show("%8", "tab"))

    def test_focus_selects_the_window_and_the_pane(self):
        tmux = FakeTmux()
        self.viewer(tmux).focus("%4")
        self.assertEqual(
            tmux.calls,
            [("tmux", "select-window", "-t", "%4", ";", "select-pane", "-t", "%4")],
        )

    def test_there_is_a_window_whenever_the_server_answers(self):
        self.assertFalse(self.viewer(FakeTmux()).no_window())
        down = self.viewer(FakeTmux(fail={"display-message"}))
        self.assertTrue(down.no_window())
        self.assertEqual(down.no_window_note(), "tmux did not answer.")
        self.assertEqual(down.shell_env(), {})

    def test_places_and_the_words_for_them(self):
        view = self.viewer(FakeTmux())
        self.assertEqual(view.places, ("right", "down", "tab"))
        self.assertEqual(view.opened("right"), "to the right in tmux")
        self.assertEqual(view.opened("down"), "below in tmux")
        # What --tab opens is a tmux window.
        self.assertEqual(view.opened("tab"), "in a new window in tmux")
        self.assertIsNone(view.place_problem("down"))


class DigestOnlyTests(unittest.TestCase):
    """Under tmux nothing is typed into the agent's pane unless --push asks for it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {
            "XDG_RUNTIME_DIR": tmp.name,
            "SIDE_HOST": "tmux",
            "TMUX_PANE": "%1",
            "SIDE_OWNER": "%1",
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("SIDE_PUSH", None)
        self.tmux = FakeTmux([SHELL])
        patcher = mock.patch.object(cli, "run", self.tmux)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.spool = cli.spool_dir("%1")
        self.spool.mkdir(parents=True)

    def log_failure(self, command: str = "make test", folder: str = "/my proj") -> str:
        """What the hook leaves before it calls `side note --failed`."""
        entry = {"id": "5.5", "since": 5.5, "exit": 2, "dur": 1.2, "cwd": folder,
                 "cmd": command}  # fmt: skip
        with (self.spool / "log.jsonl").open("a") as log:
            log.write(json.dumps(entry) + "\n")
        (self.spool / ".noted").write_text(json.dumps({"id": "5.5"}))
        return f"exit=2 dur=1.2s cwd={folder} cmd={command}"

    def digest(self) -> str:
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            cli.digest()
        return shown.getvalue()

    def test_a_failed_command_is_not_typed_and_reaches_the_digest(self):
        line = self.log_failure()
        with mock.patch.object(cli, "run_detachable") as sent:
            self.assertEqual(cli.note(1, line), 0)
        sent.assert_not_called()
        self.assertNotIn("send-keys", self.tmux.verbs())
        shown = self.digest()
        self.assertIn("exit=2 dur=1.2s cwd=/my proj cmd=make test", shown)
        self.assertEqual(self.digest(), "")

    def test_the_record_falls_back_to_the_line_when_the_log_has_no_such_command(self):
        with mock.patch.object(cli, "run_detachable"):
            cli.note(1, "exit=3 dur=0.4s cwd=/x cmd=false")
            cli.note(1, "not in the usual form")
        shown = self.digest()
        self.assertIn("exit=3 dur=0.4s cwd=/x cmd=false", shown)
        self.assertIn("cmd=not in the usual form", shown)

    def test_a_failure_is_listed_however_many_quiet_commands_follow_it(self):
        line = self.log_failure()
        with mock.patch.object(cli, "run_detachable"):
            cli.note(1, line)
        start = time.time() + 1
        for n in range(cli.MAX_COMMANDS + 5):
            record = {"exit": 0, "dur": 0.1, "cwd": "/x", "cmd": f"echo {n}"}
            (self.spool / f"{start + n:.6f}.json").write_text(json.dumps(record))
        shown = self.digest()
        self.assertIn("exit=2 dur=1.2s cwd=/my proj cmd=make test", shown)
        # The quiet ones are still cut to the newest, and the cut says how many.
        self.assertNotIn("cmd=echo 4\n", shown)
        self.assertIn(f"cmd=echo {cli.MAX_COMMANDS + 4}", shown)
        self.assertIn("(5 older omitted)", shown)
        self.assertLess(shown.index("cmd=make test"), shown.index("cmd=echo 5"))
        self.assertEqual(self.digest(), "")

    def test_with_push_the_failure_is_typed_as_under_herdr(self):
        line = self.log_failure()
        with (
            mock.patch.dict(os.environ, {"SIDE_PUSH": "1"}),
            mock.patch.object(cli, "run_detachable") as sent,
        ):
            cli.note(1, line)
        argv = sent.call_args.args
        self.assertEqual(argv[:5], ("tmux", "send-keys", "-t", "%1", "-l"))
        self.assertIn("Failed in the side shell: " + line, argv[6])
        self.assertEqual(list(self.spool.glob("*.json")), [])

    def test_push_zero_is_off(self):
        line = self.log_failure()
        with (
            mock.patch.dict(os.environ, {"SIDE_PUSH": "0"}),
            mock.patch.object(cli, "run_detachable") as sent,
        ):
            cli.note(1, line)
        sent.assert_not_called()

    def test_closing_a_shell_leaves_its_quiet_commands_for_the_digest(self):
        record = {"exit": 0, "dur": 1.0, "cwd": "/x", "cmd": "ls"}
        (self.spool / "5.0.json").write_text(json.dumps(record))
        with mock.patch.object(cli, "run_detachable") as sent:
            self.assertEqual(cli.note(1, None), 0)
        sent.assert_not_called()
        self.assertIn("cmd=ls", self.digest())

    def test_a_typed_tell_waits_for_the_digest_and_says_so(self):
        with (
            mock.patch.object(cli, "run_detachable") as sent,
            contextlib.redirect_stdout(io.StringIO()) as printed,
        ):
            self.assertEqual(cli.tell(1, only_note="please look at the build"), 0)
        sent.assert_not_called()
        self.assertNotIn("send-keys", self.tmux.verbs())
        self.assertIn("next prompt", printed.getvalue())
        self.assertIn("side digest", printed.getvalue())
        self.assertIn("--push", printed.getvalue())
        shown = self.digest()
        self.assertIn(
            "Said from the side shell with `tell`: please look at the build", shown
        )
        self.assertEqual(self.digest(), "")

    def test_a_tell_of_a_command_is_kept_whole_beside_quiet_commands(self):
        line = self.log_failure()
        (self.spool / "5.0.json").write_text(
            json.dumps({"exit": 0, "dur": 1.0, "cwd": "/x", "cmd": "ls"})
        )
        with (
            mock.patch.object(cli, "run_detachable"),
            mock.patch.object(cli, "result_output", return_value="boom\nbang"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            cli.note(1, line)
            cli.tell(1)
        shown = self.digest()
        self.assertIn("cmd=ls", shown)
        self.assertIn("Output of the failure already queued from the side shell", shown)
        self.assertIn("boom\nbang", shown)

    def test_with_push_a_tell_is_typed_at_once(self):
        with (
            mock.patch.dict(os.environ, {"SIDE_PUSH": "1"}),
            mock.patch.object(cli, "run_detachable", return_value=done()) as sent,
            contextlib.redirect_stdout(io.StringIO()) as printed,
        ):
            cli.tell(1, only_note="hello")
        self.assertEqual(sent.call_args.args[:2], ("tmux", "send-keys"))
        self.assertIn("Sent to the agent in %1", printed.getvalue())
        self.assertEqual(list(self.spool.glob("*.json")), [])

    def test_tell_with_push_types_that_one_message_in_a_digest_only_shell(self):
        with (
            mock.patch.object(cli, "run_detachable", return_value=done()) as sent,
            contextlib.redirect_stdout(io.StringIO()) as printed,
        ):
            cli.tell(1, only_note="hello", push=True)
            typed = sent.call_count
            # The next one, without it, waits again.
            cli.tell(1, only_note="later")
        self.assertEqual(sent.call_args.args[:2], ("tmux", "send-keys"))
        self.assertEqual((typed, sent.call_count), (1, 1))
        self.assertIn("Sent to the agent in %1", printed.getvalue())
        self.assertIn("later", self.digest())

    def test_tell_push_is_an_option_of_the_command(self):
        with (
            mock.patch.object(cli, "tell", return_value=0) as told,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            cli.run_tool(["tell", "--shell", "1", "--push", "--only-note=-x"])
        told.assert_called_once_with(1, None, "-x", True)

    def test_a_record_of_messages_is_shown_with_the_closing_note_under_push(self):
        (self.spool / "6.0.json").write_text(json.dumps({"text": "kept words"}))
        (self.spool / "5.0.json").write_text(
            json.dumps({"exit": 0, "dur": 1.0, "cwd": "/x", "cmd": "ls"})
        )
        with (
            mock.patch.dict(os.environ, {"SIDE_PUSH": "1"}),
            mock.patch.object(cli, "run_detachable") as sent,
        ):
            cli.note(1, None)
        text = sent.call_args.args[6]
        self.assertIn("cmd=ls", text)
        self.assertIn("kept words", text)


class HelpTests(unittest.TestCase):
    def test_help_says_what_tmux_does_differently(self):
        for text in (
            "--push",
            "SIDE_PUSH=1",
            "nothing is ever typed into the agent's terminal",
            "tmux and kitty have no such notice",
            "Where nothing is typed (tmux or kitty without --push)",
        ):
            with self.subTest(text):
                self.assertIn(text, " ".join(cli.HELP.split()))

    def test_the_tell_excerpt_that_tell_dash_h_prints_covers_the_digest(self):
        start = cli.HELP.index("side tell ")
        excerpt = cli.HELP[start : cli.HELP.index("\n\n", start)]
        self.assertIn("`side digest` hands it over", " ".join(excerpt.split()))


class OpenAndForkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {"XDG_RUNTIME_DIR": tmp.name, "TMUX_PANE": "%1", "SIDE_OWNER": ""}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("SIDE_PUSH", None)
        os.environ.pop("SIDE_HOST", None)
        os.environ.pop("HC_TERMINAL_ID", None)
        # Run from a kitty window, these would pick kitty: tmux's pane is not this one.
        os.environ.pop("KITTY_WINDOW_ID", None)
        self.cwd = tempfile.TemporaryDirectory()
        self.addCleanup(self.cwd.cleanup)

    def listing(self) -> list[tuple[str, str, str, str]]:
        return [("%1", "0", "", "/w"), ("%7", "0", "side-%1", "/w")]

    def opening(self, tmux: FakeTmux, **kwargs) -> list[tuple[str, ...]]:
        """open_shell against the fake; a started shell then shows in the listing."""
        started: list[tuple[str, ...]] = []

        def answer(*argv: str):
            out = FakeTmux.__call__(tmux, *argv)
            if argv[1] in ("split-window", "new-window"):
                started.append(argv)
                tmux.panes = self.listing()
            return out

        with (
            mock.patch.object(cli, "run", answer),
            mock.patch.object(cli, "ATTACH_DELAY_SECONDS", 0),
            contextlib.redirect_stdout(io.StringIO()) as printed,
            contextlib.chdir(self.cwd.name),
        ):
            cli.open_shell(**kwargs)
        self.printed = printed.getvalue()
        return started

    def test_a_shell_opens_in_the_wanted_place_and_is_focused(self):
        for place, verb, words in (
            ("right", ("split-window", "-h"), "to the right in tmux"),
            ("down", ("split-window", "-v"), "below in tmux"),
            ("tab", ("new-window", "-d"), "in a new window in tmux"),
            (None, ("split-window", "-h"), "to the right in tmux"),
        ):
            with self.subTest(place):
                tmux = FakeTmux([("%1", "0", "", "/w")])
                started = self.opening(tmux, place=place)
                self.assertEqual([call[1:3] for call in started], [verb])
                self.assertEqual(tmux.verbs().count("select-window"), 1)
                self.assertEqual(self.printed, f"side shell 1 (%7) opened {words}.\n")

    def test_window_is_refused_before_anything_starts(self):
        tmux = FakeTmux([("%1", "0", "", "/w")])
        with self.assertRaisesRegex(
            SideError,
            r"^--window not possible here \(tmux cannot open a new OS window\)\.$",
        ):
            self.opening(tmux, place="window")
        self.assertNotIn("split-window", tmux.verbs())

    def test_preferred_place_is_tried_first_and_window_said_to_be_skipped(self):
        tmux = FakeTmux([("%1", "0", "", "/w")])
        settings = config.Settings(preferred_place=("window", "down"))
        with mock.patch.object(cli.config, "load", lambda *_: settings):
            started = self.opening(tmux)
        self.assertEqual([call[1:3] for call in started], [("split-window", "-v")])
        self.assertEqual(
            self.printed,
            "window not possible here (tmux cannot open a new OS window).\n"
            "side shell 1 (%7) opened below in tmux.\n",
        )

    def test_no_window_is_accepted_and_only_takes_window_out(self):
        tmux = FakeTmux([("%1", "0", "", "/w")])
        started = self.opening(tmux, no_window=True)
        self.assertEqual([call[1:3] for call in started], [("split-window", "-h")])

    def test_a_shell_that_is_open_is_only_focused_and_push_says_it_came_late(self):
        tmux = FakeTmux(self.listing())
        started = self.opening(tmux, push=True)
        self.assertEqual(started, [])
        self.assertIn("--push applies when a shell is opened", self.printed)
        self.assertEqual(tmux.verbs().count("select-window"), 1)

    def test_push_is_remembered_in_the_shells_environment(self):
        for push, wanted in ((True, "1"), (False, None)):
            with self.subTest(push=push):
                tmux = FakeTmux(self.listing())
                # The shell does not exist yet, so it is started.
                tmux.panes = [("%1", "0", "", "/w")]
                seen: dict[str, str] = {}

                def answer(*argv, tmux=tmux):
                    out = FakeTmux.__call__(tmux, *argv)
                    if argv[1] == "split-window":
                        after = list(argv[argv.index("--") + 2 :])
                        seen.update(a.split("=", 1) for a in after if "=" in a)
                        tmux.panes = self.listing()
                    return out

                with (
                    mock.patch.object(cli, "run", answer),
                    mock.patch.object(cli, "ATTACH_DELAY_SECONDS", 0),
                    contextlib.redirect_stdout(io.StringIO()),
                    contextlib.chdir(self.cwd.name),
                ):
                    cli.open_shell(push=push)
                self.assertEqual(seen.get("SIDE_PUSH"), wanted)
                self.assertEqual(seen["SIDE_HOST"], "tmux")
                self.assertEqual(seen["SIDE_VIEWER"], "tmux")
                self.assertEqual(seen["SIDE_OWNER"], "%1")

    def test_the_environment_variable_is_passed_on_to_the_shell(self):
        tmux = FakeTmux([("%1", "0", "", "/w")])
        seen: list[str] = []

        def answer(*argv):
            out = FakeTmux.__call__(tmux, *argv)
            if argv[1] == "split-window":
                seen.extend(argv)
                tmux.panes = self.listing()
            return out

        with (
            mock.patch.dict(os.environ, {"SIDE_PUSH": "1"}),
            mock.patch.object(cli, "run", answer),
            mock.patch.object(cli, "ATTACH_DELAY_SECONDS", 0),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.chdir(self.cwd.name),
        ):
            cli.open_shell()
        self.assertIn("SIDE_PUSH=1", seen)

    def test_main_reads_push_beside_tab_and_a_shell_number(self):
        for args, choice, expected in (
            (["--push"], None, dict(new=False, place=None, push=True)),
            (["new", "--push", "--tab"], None, dict(new=True, place="tab", push=True)),
            (["2", "--push", "--down"], 2, dict(new=False, place="down", push=True)),
            (["2"], 2, dict(new=False, place=None, push=False)),
        ):
            expected["no_window"] = False
            with self.subTest(args):
                with (
                    mock.patch("sys.argv", ["side", *args]),
                    mock.patch.object(cli, "open_shell") as opened,
                ):
                    self.assertEqual(cli.main(), 0)
                opened.assert_called_once_with(choice, **expected)

    def test_fork_notify_says_tmux_has_none_and_carries_on(self):
        session = {"session_id": "s1", "cwd": self.cwd.name, "config_dir": "/c"}
        tmux = FakeTmux([("%1", "0", "", "/w")])
        started: list[tuple[str, ...]] = []

        def answer(*argv):
            out = FakeTmux.__call__(tmux, *argv)
            if argv[1] in ("split-window", "new-window"):
                started.append(argv)
                tmux.panes = [*tmux.panes, ("%7", "0", "fork-%1-1", "/w")]
            return out

        with (
            mock.patch.object(cli, "run", answer),
            mock.patch.object(cli, "read_session", return_value=session),
            mock.patch.object(cli, "ATTACH_DELAY_SECONDS", 0),
            contextlib.redirect_stdout(io.StringIO()) as printed,
        ):
            code = cli.fork("hi", [], place="tab", notify=True)
        self.assertEqual(code, 0)
        self.assertIn(
            "tmux cannot tell the agent when the fork stops", printed.getvalue()
        )
        self.assertIn("without --notify", printed.getvalue())
        self.assertEqual(started[0][1], "new-window")
        self.assertIn("--fork-session", started[0])


if __name__ == "__main__":
    unittest.main()
