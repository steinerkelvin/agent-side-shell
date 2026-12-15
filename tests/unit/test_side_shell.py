"""Exercise `side` with a fake hc and herdr-app; no Herdr window is needed."""

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from side_shell import backends, cfork
from side_shell import cli


def done(
    stdout: str = "", returncode: int = 0, stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def herdr_ls(address: str, pane: str | None) -> str:
    """The app's listing: the agent's terminal t2 in a pane, and `address`."""
    terminals = [{"terminal": "t2", "pane": "p0"}, {"terminal": address, "pane": pane}]
    return json.dumps({"spaces": [{"tabs": [{"terminals": terminals}]}]})


class FakeHerdr:
    """Answers `run`; `keep_failures` calls fail before the pane appears."""

    def __init__(
        self, keep_failures: int = 0, keep_works: bool = True, window: bool = True
    ):
        self.window = window
        self.keep_failures = keep_failures
        self.keep_works = keep_works
        self.pane = None
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *argv: str) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if argv[0] == "herdr-app" and not self.window:
            return done(returncode=2, stderr="herdr-app: no Herdr window at /x.sock")
        if argv[:2] == ("herdr-app", "ls"):
            return done(herdr_ls("t9", self.pane))
        if argv[:3] == ("herdr-app", "do", "terminal.keep"):
            if self.keep_failures:
                self.keep_failures -= 1
                return done(returncode=1)
            if self.keep_works:
                self.pane = "p1"
            return done()
        return done()

    def count(self, command: str) -> int:
        return sum(command in call for call in self.calls)


class AttachTests(unittest.TestCase):
    def attach(self, fake: FakeHerdr, **kwargs) -> str:
        with (
            mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t2", "SIDE_OWNER": ""}),
            mock.patch.object(cli, "run", fake),
            mock.patch.object(cli, "ATTACH_DELAY_SECONDS", 0),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            cli.attach("t9", **kwargs)
        return out.getvalue()

    def test_focuses_a_terminal_that_already_has_a_pane(self):
        fake = FakeHerdr()
        fake.pane = "p1"
        said = self.attach(fake)
        self.assertEqual(fake.count("terminal.keep"), 0)
        self.assertEqual(fake.count("pane.focus"), 1)
        self.assertEqual(said, "side shell 1 (t9) focused in the Herdr app.\n")

    def test_live_terminal_without_a_pane_gets_one(self):
        fake = FakeHerdr()
        said = self.attach(fake)
        self.assertEqual(fake.count("terminal.keep"), 1)
        self.assertEqual(fake.count("pane.focus"), 1)
        self.assertEqual(
            said, "side shell 1 (t9) opened to the right in the Herdr app.\n"
        )

    def test_each_place_is_asked_for_by_name_and_said(self):
        for place, words in (
            ("right", "to the right"),
            ("down", "below"),
            ("tab", "in a new tab"),
        ):
            with self.subTest(place):
                fake = FakeHerdr()
                said = self.attach(
                    fake, choice=cli.Choice(place), started=True, what="side shell 3"
                )
                (keep,) = [call for call in fake.calls if "terminal.keep" in call]
                self.assertEqual(keep[keep.index("--place") + 1], place)
                self.assertEqual(
                    said, f"side shell 3 (t9) opened {words} in the Herdr app.\n"
                )

    def test_the_lines_of_skipped_places_come_first(self):
        fake = FakeHerdr()
        choice = cli.Choice("down", notes=("window not possible here (why).",))
        said = self.attach(fake, choice=choice, started=True)
        self.assertEqual(
            said,
            "window not possible here (why).\n"
            "side shell 1 (t9) opened below in the Herdr app.\n",
        )

    def test_retries_until_the_window_knows_the_terminal(self):
        fake = FakeHerdr(keep_failures=3)
        self.attach(fake)
        self.assertEqual(fake.count("terminal.keep"), 4)
        self.assertEqual(fake.count("pane.focus"), 1)

    def test_accepted_keep_is_not_repeated_while_the_pane_appears(self):
        fake = FakeHerdr(keep_works=False)
        with self.assertRaises(cli.SideError):
            self.attach(fake)
        self.assertEqual(fake.count("terminal.keep"), 1)
        self.assertEqual(fake.count("pane.focus"), 0)

    def test_without_an_app_window_it_says_how_to_attach(self):
        fake = FakeHerdr(window=False)
        said = self.attach(fake, started=True)
        self.assertEqual(
            said,
            "No Herdr app window to show it in.\n"
            "side shell 1 (t9) started with no window. Attach it with:\n"
            "hc attach t9\n",
        )
        self.assertEqual(fake.count("terminal.keep"), 0)
        self.assertEqual(fake.count("ls"), 1)
        # A shell that was already running: one line, with the command.
        said = self.attach(FakeHerdr(window=False))
        self.assertEqual(
            said,
            "side shell 1 is already running (t9). side did not open a window for it"
            " this time. To see it: hc attach t9\n",
        )


class UnknownOptionTests(unittest.TestCase):
    """One line for an option `side` does not know, never the whole usage text."""

    def main(self, *args: str) -> tuple[int, str]:
        with (
            mock.patch.object(sys, "argv", ["side", *args]),
            mock.patch.object(cli, "run", lambda *argv, **limits: done(returncode=1)),
            contextlib.redirect_stdout(io.StringIO()) as out,
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            code = cli.main()
        self.assertEqual(out.getvalue(), "")
        return code, err.getvalue()

    def test_a_place_like_one_gets_the_places(self):
        for args in (
            ("--bottom",),
            ("new", "--left"),
            ("2", "--up"),
            ("--split",),
            ("--new-tab",),
            ("fork", "--below"),
        ):
            with self.subTest(args):
                code, err = self.main(*args)
                self.assertEqual(code, 2)
                self.assertEqual(
                    err,
                    f"side: unknown option {args[-1]}. Places are --right, --down,"
                    " --tab, --window. See side --help.\n",
                )

    def test_any_other_gets_the_first_and_last_sentences(self):
        for args in (("--frob",), ("new", "-x"), ("fork", "--frob"), ("ls", "--frob")):
            with self.subTest(args):
                code, err = self.main(*args)
                self.assertEqual(code, 2)
                self.assertEqual(
                    err, f"side: unknown option {args[-1]}. See side --help.\n"
                )

    def test_an_option_is_written_out_in_full(self):
        code, err = self.main("fork", "--win")
        self.assertEqual(code, 2)
        self.assertIn("unknown option --win.", err)

    def test_help_is_printed_wherever_it_is_asked_for(self):
        for args in (("--help",), ("-h",), ("new", "--help")):
            with (
                self.subTest(args),
                mock.patch.object(sys, "argv", ["side", *args]),
                contextlib.redirect_stdout(io.StringIO()) as out,
            ):
                self.assertEqual(cli.main(), 0)
            self.assertEqual(out.getvalue(), cli.HELP)


class DigestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.spool = Path(tmp.name, "side-shell", "t2")
        self.spool.mkdir(parents=True)
        env = {"XDG_RUNTIME_DIR": tmp.name, "HC_TERMINAL_ID": "t2"}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def record(self, name: str, cmd: str) -> None:
        entry = {"exit": 0, "dur": 0.1, "cwd": "/x", "cmd": cmd}
        (self.spool / name).write_text(json.dumps(entry))

    def digest(self) -> str:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            cli.digest()
        return output.getvalue()

    def gone(self, name: str, cmd: str) -> None:
        # Written before the shell now in the slot started.
        self.record(name, cmd)
        (self.spool / ".started").write_text("1.5")

    def test_commands_of_a_replaced_shell_are_not_sent_to_read_their_output(self):
        self.gone("1.json", "earlier")
        shown = self.digest()
        self.assertIn("cmd=earlier (output not kept)", shown)
        self.assertNotIn("side output", shown)
        self.assertIn("was not kept", shown)

    def test_a_mix_says_which_output_is_gone(self):
        self.gone("1.json", "earlier")
        self.record("2.json", "later")
        (self.spool / "0.5.json").write_text(json.dumps({"text": "said before"}))
        shown = self.digest()
        self.assertNotIn("said before (output", shown)
        lines = shown.splitlines()
        self.assertTrue(lines[1].endswith("cmd=earlier (output not kept)"))
        self.assertTrue(lines[2].endswith("cmd=later"))
        self.assertIn("`side output --unread`, except those marked", lines[3])

    def test_reports_in_order_once(self):
        self.record("2.json", "second")
        self.record("1.json", "first")
        lines = self.digest().splitlines()
        self.assertIn("cmd=first", lines[1])
        self.assertIn("cmd=second", lines[2])
        self.assertEqual(self.digest(), "")

    def test_a_record_still_being_written_is_left_for_the_next_digest(self):
        self.record("1.json", "finished")
        partial = self.spool / ".123.tmp"
        partial.write_text('{"cmd":')
        self.assertIn("cmd=finished", self.digest())
        self.assertTrue(partial.exists())
        partial.rename(self.spool / "2.json")
        (self.spool / "2.json").write_text(
            json.dumps({"exit": 0, "dur": 0, "cwd": "/", "cmd": "late"})
        )
        self.assertIn("cmd=late", self.digest())

    def test_an_old_record_claimed_now_is_not_taken_for_an_abandoned_claim(self):
        # A shell closed with an hour-old unread command: its note is still being sent.
        self.record("1.json", "old")
        hours_ago = time.time() - 2 * 3600
        os.utime(self.spool / "1.json", (hours_ago, hours_ago))
        claimed = cli.claim(self.spool / "1.json", ".claimed")
        assert claimed is not None
        cli.recover_claims(self.spool)
        self.assertTrue(claimed.exists())
        self.assertEqual(self.digest(), "")
        # One that really was left that long goes back to the digest.
        os.utime(claimed, (hours_ago, hours_ago))
        self.assertIn("cmd=old", self.digest())

    def test_skips_a_corrupt_record(self):
        (self.spool / "1.json").write_text("not json")
        self.record("2.json", "good")
        self.assertIn("cmd=good", self.digest())

    def test_keeps_the_newest_commands(self):
        for i in range(cli.MAX_COMMANDS + 2):
            self.record(f"{i:03}.json", f"c{i}")
        text = self.digest()
        self.assertIn("(2 older omitted)", text)
        self.assertNotIn("cmd=c0\n", text)
        self.assertIn(f"cmd=c{cli.MAX_COMMANDS + 1}", text)

    def test_names_the_command_still_running(self):
        running = {"since": 0, "cwd": "/x", "cmd": "sleep 60"}
        (self.spool / ".running").write_text(json.dumps(running))
        text = self.digest()
        self.assertIn("cmd=sleep 60", text)
        self.assertIn("side wait", text)
        self.assertTrue((self.spool / ".running").exists())

    def test_a_malformed_running_marker_is_ignored(self):
        for since in ("soon", None, True):
            marker = {"since": since, "cwd": "/x", "cmd": "sleep 60"}
            (self.spool / ".running").write_text(json.dumps(marker))
            self.assertEqual(self.digest(), "")
        (self.spool / ".running").write_text("[1]")
        self.assertEqual(self.digest(), "")

    def test_a_marker_left_by_a_dead_shell_is_dropped(self):
        running = {"since": 0, "cwd": "/x", "cmd": "exec true"}
        (self.spool / ".running").write_text(json.dumps(running))
        gone = done(json.dumps({"state": "finished"}))
        with mock.patch.object(cli, "run", lambda *argv: gone):
            self.assertEqual(self.digest(), "")
        self.assertFalse((self.spool / ".running").exists())


class WaitTests(DigestTests):
    def mark(self, name: str, since: float, **fields) -> None:
        entry = {"since": since, "cwd": "/x", "cmd": "make", **fields}
        (self.spool / name).write_text(json.dumps(entry))

    def wait(self, timeout: float = 5, finish=None) -> tuple[int, str]:
        output = io.StringIO()
        with (
            contextlib.redirect_stdout(output),
            mock.patch.object(cli, "run", lambda *argv: done("screen\n")),
            mock.patch.object(cli.time, "sleep", finish or (lambda _: None)),
        ):
            code = cli.wait(timeout)
        return code, output.getvalue()

    def test_returns_the_result_once_the_command_ends(self):
        self.mark(".running", 7)

        def finish(_):
            self.mark(".last", 7, exit=2, dur=1.5)
            (self.spool / ".running").unlink()

        code, text = self.wait(finish=finish)
        self.assertEqual(code, 0)
        self.assertIn("finished: exit=2 dur=1.5s", text)
        self.assertIn("screen", text)

    def test_shows_the_recording_of_what_the_command_printed(self):
        self.mark(".running", 7)
        out = self.spool / "out"
        out.mkdir()
        body = "".join(f"line {n}\r\n" for n in range(cli.WAIT_OUTPUT_LINES + 3))

        def finish(_):
            (out / "1.5.raw").write_bytes(body.encode())
            self.mark(".last", 7, exit=0, dur=1, id="1.5")
            (self.spool / ".running").unlink()

        code, text = self.wait(finish=finish)
        self.assertEqual(code, 0)
        self.assertIn(f"all of it: {out / '1.5.txt'}", text)
        self.assertIn(f"\nline {cli.WAIT_OUTPUT_LINES + 2}\n", text)
        self.assertNotIn("\nline 2\n", text)
        self.assertNotIn("screen", text)

    def test_a_long_recording_that_lost_its_start_says_so(self):
        out = self.spool / "out"
        out.mkdir()
        body = "".join(f"line {n}\r\n" for n in range(cli.WAIT_OUTPUT_LINES + 3))
        (out / "1.5.raw").write_bytes(body.encode())
        (out / "1.5.cut").touch()
        self.mark(".last", 7, exit=0, dur=1, id="1.5")
        text = self.wait()[1]
        self.assertIn("what is kept of it:", text)
        self.assertIn("its start is gone", text)

    def test_a_newer_command_does_not_keep_it_waiting(self):
        self.mark(".running", 7)

        def finish(_):
            self.mark(".last", 7, exit=0, dur=1)
            self.mark(".running", 8, cmd="next")

        code, text = self.wait(finish=finish)
        self.assertIn("finished: exit=0", text)

    def test_a_later_result_is_not_passed_off_as_this_one(self):
        self.mark(".running", 7)

        def finish(_):
            self.mark(".last", 8, exit=0, dur=1, cmd="next")
            (self.spool / ".running").unlink()

        code, text = self.wait(finish=finish)
        self.assertIn("result not recorded: cmd=make", text)
        self.assertNotIn("exit=0", text)

    def test_stops_when_the_shell_is_gone(self):
        self.mark(".running", 7)
        output = io.StringIO()
        gone = done(json.dumps({"state": "finished"}))
        with (
            contextlib.redirect_stdout(output),
            mock.patch.object(cli, "run", lambda *argv: gone),
        ):
            code = cli.wait(5)
        self.assertEqual(code, 0)
        self.assertIn("Nothing is running", output.getvalue())

    def test_gives_up_after_the_timeout(self):
        self.mark(".running", 7)
        code, text = self.wait(timeout=0)
        self.assertEqual(code, 124)
        self.assertIn("Still running", text)

    def test_nothing_running_shows_the_last_result(self):
        self.mark(".last", 7, exit=0, dur=3)
        code, text = self.wait()
        self.assertEqual(code, 0)
        self.assertIn("Nothing is running", text)
        self.assertIn("exit=0 dur=3s", text)


class FakeCore(FakeHerdr):
    """A core where the named shells are live; `hc run` starts t9."""

    def __init__(self, live: set[str]):
        super().__init__()
        self.live = live

    def __call__(self, *argv: str) -> subprocess.CompletedProcess[str]:
        if argv[:2] == ("hc", "get"):
            self.calls.append(argv)
            if argv[2] not in self.live:
                return done(returncode=1)
            return done(json.dumps({"address": "t9", "state": "live"}))
        if argv[:2] == ("hc", "run"):
            self.calls.append(argv)
            return done(json.dumps({"address": "t9"}))
        return super().__call__(*argv)

    def started(self) -> list[str]:
        runs = [call for call in self.calls if call[:2] == ("hc", "run")]
        return [call[call.index("--name") + 1] for call in runs]


class OpenTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name, "side-shell")
        env = {"XDG_RUNTIME_DIR": tmp.name, "HC_TERMINAL_ID": "t2", "SIDE_OWNER": ""}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def open(self, live: set[str], *args, **kwargs) -> FakeCore:
        fake = FakeCore(live)
        with (
            mock.patch.object(cli, "run", fake),
            mock.patch.object(cli, "ATTACH_DELAY_SECONDS", 0),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            cli.open_shell(*args, **kwargs)
        return fake

    def test_the_first_shell_keeps_its_name_and_spool(self):
        fake = self.open(set())
        self.assertEqual(fake.started(), ["side-t2"])
        run = next(call for call in fake.calls if call[:2] == ("hc", "run"))
        self.assertIn(f"SIDE_SPOOL={self.state / 't2'}", run)

    def test_a_live_shell_is_focused_not_started_again(self):
        self.assertEqual(self.open({"side-t2"}).started(), [])

    def test_new_takes_the_lowest_free_number(self):
        fake = self.open({"side-t2"}, new=True)
        self.assertEqual(fake.started(), ["side-t2-2"])
        self.assertTrue((self.state / "t2" / "2").is_dir())
        # Shell 2 has ended; its number is free again.
        self.assertEqual(self.open({"side-t2"}, new=True).started(), ["side-t2-2"])
        both = {"side-t2", "side-t2-2"}
        self.assertEqual(self.open(both, new=True).started(), ["side-t2-3"])

    def test_a_number_opens_or_focuses_that_shell(self):
        self.assertEqual(self.open(set(), 3).started(), ["side-t2-3"])
        self.assertEqual(self.open({"side-t2-3"}, 3).started(), [])

    def test_no_argument_focuses_a_later_shell_when_the_first_is_gone(self):
        self.open(set(), 2)
        self.assertEqual(self.open({"side-t2-2"}).started(), [])

    def test_from_a_side_shell_it_acts_for_the_agent_terminal(self):
        env = {"HC_TERMINAL_ID": "t9", "SIDE_OWNER": "t2"}
        with mock.patch.dict(os.environ, env):
            fake = self.open({"side-t2"}, new=True)
        self.assertEqual(fake.started(), ["side-t2-2"])
        run = next(call for call in fake.calls if call[:2] == ("hc", "run"))
        self.assertEqual(run[run.index("--parent") + 1], "t2")

    def test_tab_opens_the_new_shell_in_a_tab(self):
        fake = self.open(set(), place="tab")
        keep = next(call for call in fake.calls if "terminal.keep" in call)
        self.assertEqual(keep[keep.index("--place") + 1], "tab")

    def test_main_passes_tab_with_new_or_a_number(self):
        for argv in (
            ["side", "--tab"],
            ["side", "new", "--tab"],
            ["side", "--tab", "3"],
        ):
            fake = FakeCore(set())
            with (
                mock.patch.object(cli, "run", fake),
                mock.patch.object(cli, "ATTACH_DELAY_SECONDS", 0),
                mock.patch.object(sys, "argv", argv),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(cli.main(), 0)
            keep = next(call for call in fake.calls if "terminal.keep" in call)
            self.assertEqual(keep[keep.index("--place") + 1], "tab")
        self.assertEqual(fake.started(), ["side-t2-3"])


class ForkTests(OpenTests):
    def setUp(self):
        super().setUp()
        project = tempfile.TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.project = project.name
        env = {"CLAUDE_PROJECT_DIR": self.project, "CLAUDE_CONFIG_DIR": "/profile"}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def prompt(self, session: str = "abc") -> None:
        """The hook as Claude runs it on a prompt, from a folder the session moved to."""
        hook = {"session_id": session, "cwd": "/elsewhere"}
        with (
            mock.patch.object(cli, "run", FakeCore(set())),
            mock.patch.object(sys, "argv", ["side", "digest"]),
            mock.patch.object(sys, "stdin", io.StringIO(json.dumps(hook))),
        ):
            self.assertEqual(cli.main(), 0)

    def fork(
        self, *args: str, live: frozenset[str] = frozenset(), direnv: bool = False
    ) -> tuple:
        fake = FakeCore(set(live))
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(cli, "run", fake),
            mock.patch.object(cli.shutil, "which", lambda name: f"/bin/{name}"),
            mock.patch.object(cli, "direnv_allowed", lambda *_: direnv),
            mock.patch.object(cli, "ATTACH_DELAY_SECONDS", 0),
            mock.patch.object(sys, "argv", ["side", "fork", *args]),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = cli.main()
        return fake, code, out.getvalue() + err.getvalue()

    def launched(self, fake: FakeCore) -> tuple[str, ...]:
        return next(call for call in fake.calls if call[:2] == ("hc", "run"))

    def test_resumes_a_copy_of_the_session_the_hook_saw(self):
        self.prompt()
        fake, code, said = self.fork()
        self.assertEqual(code, 0)
        self.assertIn("fork 1 (t9) opened to the right in the Herdr app.", said)
        run = self.launched(fake)
        self.assertEqual(run[run.index("--parent") + 1], "t2")
        self.assertEqual(run[run.index("--cwd") + 1], self.project)
        self.assertEqual(
            run[run.index("--") + 1 :],
            ("env", "CLAUDE_CONFIG_DIR=/profile")
            + ("/bin/claude", "--resume", "abc", "--fork-session"),
        )
        keep = next(call for call in fake.calls if "terminal.keep" in call)
        self.assertEqual(keep[keep.index("--place") + 1], "right")

    def test_the_newest_prompt_names_the_session(self):
        self.prompt("old")
        self.prompt("new")
        run = self.launched(self.fork()[0])
        self.assertEqual(run[run.index("--resume") + 1], "new")

    def test_a_folder_whose_direnv_is_allowed_starts_through_it(self):
        self.prompt()
        run = self.launched(self.fork(direnv=True)[0])
        start = run.index("--") + 1
        self.assertEqual(
            run[start : start + 4], ("/bin/direnv", "exec", self.project, "env")
        )

    def test_the_default_profile_is_named_too(self):
        with mock.patch.dict(os.environ, {"HOME": "/home/x"}):
            del os.environ["CLAUDE_CONFIG_DIR"]
            self.prompt()
        run = self.launched(self.fork(direnv=True)[0])
        self.assertIn("CLAUDE_CONFIG_DIR=/home/x/.claude", run)

    def test_prompt_and_claude_args_follow_the_resume(self):
        self.prompt()
        fake, code, _ = self.fork(
            "--tab", "try it the other way", "--", "--permission-mode", "default"
        )
        self.assertEqual(code, 0)
        run = self.launched(fake)
        self.assertEqual(
            run[run.index("--fork-session") + 1 :],
            ("--permission-mode", "default", "--", "try it the other way"),
        )
        keep = next(call for call in fake.calls if "terminal.keep" in call)
        self.assertEqual(keep[keep.index("--place") + 1], "tab")

    def test_herdr_notes_reach_the_agent_only_when_asked(self):
        self.prompt()
        self.assertIn("--no-notify", self.launched(self.fork()[0]))
        fake, code, _ = self.fork("--notify", "--tab")
        self.assertEqual(code, 0)
        self.assertNotIn("--no-notify", self.launched(fake))

    def test_each_fork_takes_the_lowest_free_number(self):
        self.prompt()
        fake, _, said = self.fork(live=frozenset({"fork-t2-1"}))
        self.assertEqual(fake.started(), ["fork-t2-2"])
        self.assertIn("fork 2 (t9) opened", said)

    def test_from_a_side_shell_it_forks_the_agent_session(self):
        self.prompt()
        with mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t9", "SIDE_OWNER": "t2"}):
            fake, code, _ = self.fork()
        self.assertEqual(code, 0)
        self.assertEqual(fake.started(), ["fork-t2-1"])

    def test_cfork_is_side_fork_in_a_tab(self):
        self.prompt()
        fake = FakeCore(set())
        with (
            mock.patch.object(cli, "run", fake),
            mock.patch.object(cli, "ATTACH_DELAY_SECONDS", 0),
            mock.patch.object(cli, "direnv_allowed", lambda *_: False),
            mock.patch.object(sys, "argv", ["cfork", "carry on"]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(cfork.main(), 0)
        run = self.launched(fake)
        self.assertEqual(run[-4:], ("abc", "--fork-session", "--", "carry on"))
        keep = next(call for call in fake.calls if "terminal.keep" in call)
        self.assertEqual(keep[keep.index("--place") + 1], "tab")

    def test_cfork_window_is_side_fork_window_not_both(self):
        with (
            mock.patch.object(cli, "main", return_value=0) as side,
            mock.patch.object(cli, "FORK_FIRST", None),
            mock.patch.object(sys, "argv", ["cfork", "--window", "carry on"]),
        ):
            self.assertEqual(cfork.main(), 0)
            self.assertEqual(sys.argv[1:], ["fork", "--window", "carry on"])
        side.assert_called_once()

    def test_the_tab_of_cfork_is_tried_first_and_is_not_a_demand(self):
        # Only a window can be opened: the tab is passed over with a line, not refused.
        viewer = mock.Mock(places=("window",))
        viewer.name = "a plain terminal window"
        seen: list[tuple] = []

        def choose(viewer, wanted, settings, no_window):
            seen.append((wanted, settings.preferred_place))
            raise cli.SideError("stop here")

        self.prompt()
        with (
            mock.patch.object(cli, "FORK_FIRST", None),
            mock.patch.object(cli, "current_viewer", lambda host: viewer),
            mock.patch.object(cli, "choose_place", choose),
            mock.patch.object(cli, "live_address", lambda name: None),
            mock.patch.object(sys, "argv", ["cfork"]),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(cfork.main(), 1)
        self.assertEqual(seen, [(None, ("tab",))])

    def test_a_place_refused_at_the_start_gives_way_to_the_next(self):
        # tmux and kitty put a terminal in its place as it starts, and can refuse then.
        host = mock.Mock(places_at_start=True)
        tried: list[str] = []

        def start(place: str) -> str:
            tried.append(place)
            if place != "tab":
                raise backends.PlaceRefused("No space for new pane.")
            return "%9"

        where = cli.Choice("down", rest=("right", "tab"))
        address, ended = cli.start_placed(host, where, start)
        self.assertEqual((address, tried), ("%9", ["down", "right", "tab"]))
        self.assertEqual(ended.place, "tab")
        self.assertEqual(
            ended.notes,
            (
                "down not possible here (no space for new pane).",
                "right not possible here (no space for new pane).",
            ),
        )

    def test_a_start_whose_outcome_is_not_known_is_not_tried_again(self):
        # kitty did not answer in time: the window may exist, so no second one.
        host = mock.Mock(places_at_start=True)
        start = mock.Mock(side_effect=cli.SideError("kitty did not answer in 5s"))
        with self.assertRaisesRegex(cli.SideError, "did not answer"):
            cli.start_placed(host, cli.Choice("right", rest=("down", "tab")), start)
        start.assert_called_once_with("right")

    def test_a_place_a_flag_demanded_is_not_replaced(self):
        host = mock.Mock(places_at_start=True)
        start = mock.Mock(side_effect=backends.PlaceRefused("No space for new pane."))
        where = cli.Choice("down", demanded=True)
        with self.assertRaisesRegex(cli.SideError, "No space"):
            cli.start_placed(host, where, start)
        start.assert_called_once_with("down")

    def test_a_host_that_starts_without_a_place_is_asked_once(self):
        # Herdr starts the terminal first and places it after: a start that fails
        # there has nothing to do with the place.
        host = mock.Mock(places_at_start=False)
        start = mock.Mock(side_effect=backends.PlaceRefused("hc run failed"))
        with self.assertRaisesRegex(cli.SideError, "hc run failed"):
            cli.start_placed(host, cli.Choice("right", rest=("down", "tab")), start)
        start.assert_called_once_with("right")

    def test_direnv_must_have_found_a_file_and_allow_it(self):
        def status(found: object) -> mock.Mock:
            reply = json.dumps({"state": {"foundRC": found}})
            return mock.Mock(return_value=done(reply))

        for found, allowed in (
            ({"allowed": 0}, True),
            ({"allowed": 1}, False),
            (None, False),
        ):
            with mock.patch.object(cli.subprocess, "run", status(found)):
                self.assertIs(cli.direnv_allowed("direnv", Path(self.project)), allowed)

    def test_without_a_session_it_says_so_and_starts_nothing(self):
        fake, code, said = self.fork()
        self.assertEqual(code, 1)
        self.assertIn("no Claude session seen", said)
        self.assertEqual(fake.started(), [])

    def test_the_session_file_is_not_taken_for_a_command_record(self):
        self.prompt()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            cli.digest()
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(cli.read_session("t2")["session_id"], "abc")


class SeveralShellsTests(WaitTests):
    """Shell 2's spool sits inside shell 1's."""

    def setUp(self):
        super().setUp()
        self.first = self.spool
        self.second = self.spool / "2"
        self.second.mkdir()

    def test_shell_1_alone_is_not_named(self):
        self.record("1.json", "one")
        self.assertIn("- exit=0", self.digest().splitlines()[1])

    def test_the_digest_interleaves_and_names_later_shells(self):
        self.record("1.json", "one")
        self.spool = self.second
        self.record("2.json", "two")
        lines = self.digest().splitlines()
        self.assertIn("- shell=1 exit=0", lines[1])
        self.assertIn("- shell=2 exit=0", lines[2])
        self.assertEqual(self.digest(), "")

    def test_two_running_commands_each_get_their_wait(self):
        self.mark(".running", 7)
        self.spool = self.second
        self.mark(".running", 8, cmd="serve")
        text = self.digest()
        self.assertIn("side wait --shell 1", text)
        self.assertIn("side wait --shell 2", text)
        code, text = self.wait()
        self.assertEqual(code, 2)
        self.assertIn("Several side shells", text)

    def test_wait_finds_the_one_shell_that_is_running(self):
        self.spool = self.second
        self.mark(".running", 7)

        def finish(_):
            self.mark(".last", 7, exit=0, dur=1)
            (self.second / ".running").unlink()

        code, text = self.wait(finish=finish)
        self.assertIn("finished: exit=0", text)

    def test_with_nothing_running_wait_shows_the_shell_that_finished_last(self):
        self.mark(".last", 100, exit=0, dur=200, cmd="long")
        self.spool = self.second
        self.mark(".last", 200, exit=0, dur=1, cmd="short")
        code, text = self.wait()
        self.assertIn("cmd=long", text)

    def test_wait_keeps_the_command_it_picked(self):
        self.mark(".running", 7)
        picked = cli.pick_slot("t2")
        self.mark(".last", 7, exit=0, dur=1)
        self.mark(".running", 8, cmd="next")
        with mock.patch.object(cli, "pick_slot", lambda _: picked):
            code, text = self.wait()
        self.assertIn("finished: exit=0", text)
        self.assertIn("cmd=make", text)

    def test_wait_can_name_its_shell(self):
        self.mark(".last", 9, exit=0, dur=1, cmd="newer")
        self.spool = self.second
        self.mark(".last", 7, exit=3, dur=1)
        output = io.StringIO()
        with (
            contextlib.redirect_stdout(output),
            mock.patch.object(cli, "run", lambda *argv: done("screen\n")),
            mock.patch.object(sys, "argv", ["side", "wait", "--shell", "2"]),
        ):
            self.assertEqual(cli.main(), 0)
        self.assertIn("side shell 2. Last finished: exit=3", output.getvalue())


class BundleTests(unittest.TestCase):
    def test_writes_the_zdotdir_from_package_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": tmp}):
                zdotdir = cli.write_zdotdir()
            self.assertIn("preexec_functions", (zdotdir / "hook.zsh").read_text())
            self.assertIn("hook.zsh", (zdotdir / ".zshrc").read_text())
            self.assertIn(".zshenv", (zdotdir / ".zshenv").read_text())


@unittest.skipUnless(shutil.which("zsh"), "needs zsh")
class ExitOneTests(unittest.TestCase):
    def is_answer(self, command: str) -> bool:
        hook = Path(cli.__file__).parent / "zsh" / "hook.zsh"
        script = 'source "$1"; _side_exit1_is_answer "$2"'
        args = ["zsh", "-f", "-c", script, "zsh", str(hook), command]
        return subprocess.run(args).returncode == 0

    def test_answers_from_the_last_stage_of_one_pipeline(self):
        for command in (
            "grep x f",
            "rg foo",
            "test -f x",
            "[ -f x ]",
            "git log | grep x",
            "foo |& grep x",
        ):
            with self.subTest(command):
                self.assertTrue(self.is_answer(command))

    def test_anything_else_is_a_failure(self):
        for command in (
            "ls",
            "grep x | head",
            "test -d / && false",
            "grep x /dev/null; false",
            "grep x f\nfalse",
            "false || grep x",
            "grep x f &",
            "(grep x f)",
            "{ grep x; }",
        ):
            with self.subTest(command):
                self.assertFalse(self.is_answer(command))


@unittest.skipUnless(shutil.which("zsh"), "needs zsh")
class TellStatusTests(unittest.TestCase):
    def test_tell_hands_back_the_status_it_was_called_with(self):
        hook = Path(cli.__file__).parent / "zsh" / "hook.zsh"
        script = (
            'source "$1"; _side_cmd="false; tell"; false; tell; print $? $_side_tell'
        )
        args = ["zsh", "-f", "-c", script, "zsh", str(hook)]
        done = subprocess.run(args, capture_output=True, text=True)
        self.assertEqual(done.stdout.strip(), "1 this")

    def test_tell_help_prints_help_and_sends_nothing(self):
        hook = Path(cli.__file__).parent / "zsh" / "hook.zsh"
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "side"
            fake.write_text(
                "#!/bin/sh\nprintf 'side send X\\n  types\\nside tell Y\\n  sends\\n\\nside note Z\\n'\n"
            )
            fake.chmod(0o755)
            for flag in ("-h", "--help"):
                script = (
                    f'source "$1"; PATH="$2:$PATH"; _side_cmd="false; tell {flag}"; '
                    f'false; tell {flag}; print "$? [$_side_tell]"; '
                    f'_side_cmd="tell {flag}"; tell {flag} >/dev/null; print "[$_side_tell]"'
                )
                args = ["zsh", "-f", "-c", script, "zsh", str(hook), tmp]
                done = subprocess.run(args, capture_output=True, text=True)
                self.assertEqual(done.stdout, "side tell Y\n  sends\n\n1 []\n[help]\n")


if __name__ == "__main__":
    unittest.main()
