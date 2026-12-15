"""Notes and the digest follow the agent's session, not only its terminal (issue 1)."""

import contextlib
import io
import json
import os
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from side_shell import cli
from side_shell.backends.herdr import HerdrHost
from side_shell.backends.tmux import TmuxHost


def done(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout, "")


class AgentInFrontTests(unittest.TestCase):
    def test_the_agent_is_known_by_its_program(self):
        for argv in (
            ("claude",),
            ("/home/u/.local/bin/claude", "--resume", "x"),
            ("/home/u/.local/share/claude/versions/2.1.0",),
            ("/nix/store/h-claude-code/bin/.claude-wrapped",),
            ("node", "/nix/store/h-claude-code/lib/cli.js"),
            ("env", "CLAUDE_CONFIG_DIR=/p", "claude"),
            ("direnv", "exec", "/proj", "claude"),
        ):
            with self.subTest(argv):
                self.assertIs(cli.agent_in_front(argv), True)

    def test_a_shell_or_another_program_is_not_the_agent(self):
        for argv in (
            ("zsh",),
            ("-zsh",),
            ("/run/current-system/sw/bin/bash", "--login"),
            ("vim", "notes.md"),
            ("less", "-R", "log.txt"),
        ):
            with self.subTest(argv):
                self.assertIs(cli.agent_in_front(argv), False)

    def test_a_shell_with_options_that_take_a_value_is_still_at_its_prompt(self):
        for argv in (
            ("bash", "--rcfile", "/dev/null", "-i"),
            ("bash", "--init-file", "/x/claude.rc"),
            ("zsh", "-o", "vi", "-i"),
            ("bash", "+O", "extglob"),
            ("bash", "-iO", "extglob"),
            ("zsh", "--emulate", "sh", "-i"),
            ("bash", "-is", "--", "claude"),
            ("bash", "--"),
        ):
            with self.subTest(argv):
                self.assertIs(cli.agent_in_front(argv), False)

    def test_a_shell_running_a_command_may_hide_the_agent(self):
        self.assertIsNone(cli.agent_in_front(("sh", "-c", "exec launcher")))
        self.assertIsNone(cli.agent_in_front(("bash", "-lc", "launcher")))
        self.assertIs(cli.agent_in_front(("sh", "-c", "claude --resume")), True)

    def test_a_file_named_for_the_agent_does_not_make_its_reader_the_agent(self):
        for argv in (
            ("vim", "CLAUDE.md"),
            ("less", "/home/u/.claude/settings.json"),
            ("git", "diff", "claude/"),
        ):
            with self.subTest(argv):
                self.assertIs(cli.agent_in_front(argv), False)

    def test_a_wrapper_that_does_not_exec_is_still_the_agent(self):
        for argv in (
            ("/bin/sh", "/home/u/bin/claude-wrapper", "--flag"),
            ("python3", "/x/bin/launcher", "claude"),
            ("uv", "run", "claude"),
            ("nix", "run", "nixpkgs#claude-code"),
        ):
            with self.subTest(argv):
                self.assertIs(cli.agent_in_front(argv), True)

    def test_a_wrapper_that_hides_the_agent_is_not_proof_of_its_absence(self):
        for argv in (
            ("sh", "/home/u/bin/launcher", "--flag"),
            ("node", "server.js"),
            ("python3", "-m", "http.server"),
        ):
            with self.subTest(argv):
                self.assertIsNone(cli.agent_in_front(argv))

    def test_a_side_shell_recorder_in_front_says_nothing_about_the_agent(self):
        # A terminal that is itself a side shell: the Host sees only the recorder.
        argv = (
            "/x/bin/python3.13",
            "-I",
            "/x/side_shell/recorder.py",
            "/bin/zsh",
            "-i",
        )
        self.assertIsNone(cli.agent_in_front(argv))

    def test_an_interpreter_named_for_its_version_is_still_a_wrapper(self):
        self.assertIsNone(cli.agent_in_front(("python3.13", "/x/bin/launcher")))
        self.assertIs(
            cli.agent_in_front(("python3.13", "/x/bin/claude-launcher")), True
        )

    def test_one_word_is_only_trusted_when_it_is_a_shell(self):
        # tmux says just the process name, which may be a version number or an alias.
        for word in ("2.1.347", "node", "launcher", "vim"):
            with self.subTest(word):
                self.assertIsNone(cli.agent_in_front((word,)))

    def test_nothing_known_is_not_an_answer(self):
        self.assertIsNone(cli.agent_in_front(()))
        # tmux names only the program: a bare node may be Claude's own install.
        self.assertIsNone(cli.agent_in_front(("node",)))


class SlowHost:
    """A Host whose answer to "what is in front" never comes."""

    def __init__(self):
        self.release = threading.Event()

    def foreground_argv(self, terminal: str) -> tuple[str, ...]:
        self.release.wait()
        return ("zsh",)


class ForegroundTimeoutTests(unittest.TestCase):
    def test_a_host_that_hangs_does_not_hold_up_or_block_delivery(self):
        host = SlowHost()
        self.addCleanup(host.release.set)
        with mock.patch.object(cli, "FOREGROUND_TIMEOUT", 0.05):
            self.assertIsNone(cli.not_typed_because(host, "t2"))

    def test_a_host_that_fails_leaves_delivery_as_it_was(self):
        class Failing:
            def foreground_argv(self, terminal: str):
                raise cli.SideError("down")

        self.assertIsNone(cli.not_typed_because(Failing(), "t2"))


class FakeHerdrCore:
    """`hc get`, `hc send` and `hc read` for a core whose agent terminal t2 runs `argv`."""

    def __init__(self, argv: list[str] | None):
        self.argv = argv
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *argv: str) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if argv[:2] == ("hc", "get"):
            front = {"cwd": "/x"} | ({} if self.argv is None else {"argv": self.argv})
            info = {
                "address": argv[2],
                "state": "live",
                "cwd": "/x",
                "foreground": front,
            }
            return done(json.dumps(info))
        return done()

    def sent(self) -> list[str]:
        return [call[5] for call in self.calls if call[3:4] == ("hc-send",)]


class HostTests(unittest.TestCase):
    def test_herdr_reports_the_program_in_front(self):
        host = HerdrHost(FakeHerdrCore(["zsh"]))
        self.assertEqual(host.foreground_argv("t2"), ("zsh",))

    def test_herdr_without_an_answer_reports_nothing(self):
        self.assertEqual(HerdrHost(FakeHerdrCore(None)).foreground_argv("t2"), ())
        self.assertEqual(
            HerdrHost(lambda *a: done(returncode=1)).foreground_argv("t2"), ()
        )

    def test_tmux_reports_the_name_of_the_program_in_front(self):
        calls = []

        def tmux(*argv: str) -> subprocess.CompletedProcess[str]:
            calls.append(argv)
            return done("zsh\n")

        self.assertEqual(TmuxHost(tmux).foreground_argv("%1"), ("zsh",))
        self.assertEqual(
            calls,
            [("tmux", "display-message", "-p", "-t", "%1", "#{pane_current_command}")],
        )

    def test_tmux_without_an_answer_reports_nothing(self):
        self.assertEqual(
            TmuxHost(lambda *a: done(returncode=1)).foreground_argv("%1"), ()
        )
        self.assertEqual(TmuxHost(lambda *a: done("\n")).foreground_argv("%1"), ())

        def missing(*argv: str):
            raise FileNotFoundError("tmux")

        self.assertEqual(TmuxHost(missing).foreground_argv("%1"), ())


class HerdrDeliveryTests(unittest.TestCase):
    """The agent has quit and its terminal is back at a shell: nothing is typed there."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {"XDG_RUNTIME_DIR": tmp.name, "HC_TERMINAL_ID": "t2", "SIDE_OWNER": ""}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.spool = cli.spool_dir("t2")
        self.spool.mkdir(parents=True)

    def detach(self, fake: FakeHerdrCore):
        def run(*argv, **_):
            fake(*argv)
            return done()

        return run

    def note(self, fake: FakeHerdrCore, failed: str | None) -> str:
        with (
            mock.patch.object(cli, "run", fake),
            mock.patch.object(cli, "run_detachable", self.detach(fake)),
            contextlib.redirect_stdout(io.StringIO()) as printed,
        ):
            self.assertEqual(cli.note(1, failed), 0)
        return printed.getvalue()

    def spooled(self) -> list[dict]:
        return [json.loads(p.read_text()) for p in sorted(self.spool.glob("*.json"))]

    def test_a_failure_is_not_typed_into_a_shell_and_waits_in_the_spool(self):
        fake = FakeHerdrCore(["zsh"])
        said = self.note(fake, "exit=2 dur=0.4s cwd=/x cmd=make")
        self.assertEqual(fake.sent(), [])
        self.assertIn("not typed", said)
        self.assertIn("zsh is in front in t2, not Claude", said)
        self.assertEqual(said.count("\n"), 1)
        (record,) = self.spooled()
        self.assertEqual((record["cmd"], record["failed"]), ("make", True))

    def test_a_failure_is_typed_while_the_agent_is_in_front(self):
        fake = FakeHerdrCore(["/home/u/.local/bin/claude"])
        self.note(fake, "exit=2 dur=0.4s cwd=/x cmd=make")
        self.assertEqual(len(fake.sent()), 1)
        self.assertEqual(self.spooled(), [])

    def test_a_host_that_cannot_tell_still_delivers(self):
        fake = FakeHerdrCore(None)
        self.note(fake, "exit=2 dur=0.4s cwd=/x cmd=make")
        self.assertEqual(len(fake.sent()), 1)

    def test_a_failure_on_its_way_is_kept_claimed_for_the_digest(self):
        # Delivery gives a claimed record its name back when the note is not typed,
        # as when the agent quit while hc held it: the digest then has the failure.
        fake = FakeHerdrCore(["claude"])
        self.note(fake, "exit=2 dur=0.4s cwd=/x cmd=make")
        (kept,) = self.spool.glob("*.json.claimed")
        record = json.loads(kept.read_text())
        self.assertEqual((record["cmd"], record["failed"]), ("make", True))
        cli.unclaim(kept)
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            cli.digest()
        self.assertIn("cmd=make", shown.getvalue())

    def test_the_send_is_told_whether_the_agent_was_seen(self):
        for front, mode in ((["claude"], ("agent",)), (None, ())):
            fake = FakeHerdrCore(front)
            self.note(fake, "exit=2 dur=0.4s cwd=/x cmd=make")
            (call,) = [c for c in fake.calls if c[3:4] == ("hc-send",)]
            self.assertEqual(call[6:], mode)

    def test_a_closing_note_leaves_its_commands_for_the_digest(self):
        record = {"exit": 0, "dur": 1.0, "cwd": "/x", "cmd": "ls"}
        (self.spool / "5.0.json").write_text(json.dumps(record))
        fake = FakeHerdrCore(["zsh"])
        said = self.note(fake, None)
        self.assertEqual(fake.sent(), [])
        self.assertIn("not typed", said)
        self.assertEqual(self.spooled(), [record])

    def test_a_closing_note_with_nothing_pending_stays_quiet(self):
        self.assertEqual(self.note(FakeHerdrCore(["zsh"]), None), "")

    def test_tell_keeps_its_words_and_says_so_in_one_line(self):
        fake = FakeHerdrCore(["zsh"])
        with (
            mock.patch.object(cli, "run", fake),
            mock.patch.object(cli, "run_detachable", self.detach(fake)),
            contextlib.redirect_stdout(io.StringIO()) as printed,
        ):
            self.assertEqual(cli.tell(1, only_note="look at the build"), 0)
        self.assertEqual(fake.sent(), [])
        said = printed.getvalue()
        self.assertTrue(
            said.startswith("Not typed: zsh is in front in t2, not Claude.")
        )
        self.assertEqual(said.count("\n"), 1)
        (kept,) = self.spooled()
        self.assertIn("look at the build", kept["text"])
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            cli.digest()
        self.assertIn("look at the build", shown.getvalue())

    def test_a_failure_kept_by_note_is_not_called_delivered_by_tell(self):
        fake = FakeHerdrCore(["zsh"])
        entry = {
            "id": "5.5",
            "since": 5.5,
            "exit": 2,
            "dur": 1.2,
            "cwd": "/x",
            "cmd": "make",
        }
        (self.spool / "log.jsonl").write_text(json.dumps(entry) + "\n")
        (self.spool / ".noted").write_text(json.dumps({"id": "5.5"}))
        self.note(fake, "exit=2 dur=1.2s cwd=/x cmd=make")
        with (
            mock.patch.object(cli, "run", fake),
            mock.patch.object(cli, "run_detachable", self.detach(fake)),
            mock.patch.object(cli, "result_output", return_value="boom"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            cli.tell(1)
        self.assertEqual(fake.sent(), [])
        texts = [r["text"] for r in self.spooled() if "text" in r]
        self.assertTrue(texts and "already queued" in texts[0])
        self.assertNotIn("already sent", texts[0])

    def test_tell_asks_what_is_in_front_after_collecting_the_output(self):
        # Collecting the output can wait on a recording; the agent quits meanwhile.
        fake = FakeHerdrCore(["claude"])
        entry = {
            "id": "5.5",
            "since": 5.5,
            "exit": 0,
            "dur": 1.2,
            "cwd": "/x",
            "cmd": "make",
        }
        (self.spool / "log.jsonl").write_text(json.dumps(entry) + "\n")

        def agent_quits(*_):
            fake.argv = ["zsh"]
            return "built"

        with (
            mock.patch.object(cli, "run", fake),
            mock.patch.object(cli, "run_detachable", self.detach(fake)),
            mock.patch.object(cli, "result_output", side_effect=agent_quits),
            contextlib.redirect_stdout(io.StringIO()) as printed,
        ):
            self.assertEqual(cli.tell(1), 0)
        self.assertEqual(fake.sent(), [])
        self.assertIn("Not typed: zsh is in front", printed.getvalue())
        (kept,) = [r for r in self.spooled() if "text" in r]
        self.assertIn("built", kept["text"])

    def test_tell_asks_after_the_second_read_of_a_noted_failure_too(self):
        # A failure the hook already sent is read from the recording once more, and
        # that read can wait as well.
        fake = FakeHerdrCore(["claude"])
        entry = {
            "id": "5.5",
            "since": 5.5,
            "exit": 2,
            "dur": 1.2,
            "cwd": "/x",
            "cmd": "make",
        }
        (self.spool / "log.jsonl").write_text(json.dumps(entry) + "\n")
        (self.spool / ".noted").write_text(json.dumps({"id": "5.5"}))

        def agent_quits(*_):
            fake.argv = ["zsh"]
            return None

        with (
            mock.patch.object(cli, "run", fake),
            mock.patch.object(cli, "run_detachable", self.detach(fake)),
            mock.patch.object(cli, "result_output", return_value="boom"),
            mock.patch.object(cli, "captured", side_effect=agent_quits),
            contextlib.redirect_stdout(io.StringIO()) as printed,
        ):
            self.assertEqual(cli.tell(1), 0)
        self.assertEqual(fake.sent(), [])
        self.assertIn("Not typed: zsh is in front", printed.getvalue())


class TmuxPushDeliveryTests(unittest.TestCase):
    """Under --push on tmux the same check keeps text out of a shell prompt."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {
            "XDG_RUNTIME_DIR": tmp.name,
            "SIDE_HOST": "tmux",
            "TMUX_PANE": "%1",
            "SIDE_OWNER": "%1",
            "SIDE_PUSH": "1",
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.spool = cli.spool_dir("%1")
        self.spool.mkdir(parents=True)

    def note_with(self, front: str) -> tuple[mock.Mock, str]:
        def tmux(*argv: str) -> subprocess.CompletedProcess[str]:
            return done(front + "\n" if argv[1:2] == ("display-message",) else "")

        with (
            mock.patch.object(cli, "run", tmux),
            mock.patch.object(cli, "run_detachable") as sent,
            contextlib.redirect_stdout(io.StringIO()) as printed,
        ):
            cli.note(1, "exit=1 dur=0.1s cwd=/x cmd=false")
        return sent, printed.getvalue()

    def test_a_shell_in_front_gets_nothing_typed(self):
        sent, said = self.note_with("zsh")
        sent.assert_not_called()
        self.assertIn("zsh is in front in %1, not Claude", said)
        self.assertEqual(len(list(self.spool.glob("*.json"))), 1)

    def test_the_agent_in_front_gets_it_typed(self):
        sent, _ = self.note_with("claude")
        sent.assert_called_once()
        self.assertEqual(list(self.spool.glob("*.json")), [])

    def test_a_bare_node_is_not_known_to_be_something_else(self):
        sent, _ = self.note_with("node")
        sent.assert_called_once()

    def test_a_process_name_that_is_a_version_number_still_gets_it_typed(self):
        sent, _ = self.note_with("2.1.347")
        sent.assert_called_once()


class SessionDigestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {"XDG_RUNTIME_DIR": tmp.name, "HC_TERMINAL_ID": "t2", "SIDE_OWNER": ""}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.spool = cli.spool_dir("t2")
        self.spool.mkdir(parents=True)

    def prompt(self, session: str | None) -> str:
        hook = {"cwd": "/p"} | ({"session_id": session} if session else {})
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            cli.digest(hook)
        return shown.getvalue()

    def record(self, name: str, cmd: str, **fields) -> None:
        entry = {"exit": 0, "dur": 0.1, "cwd": "/x", "cmd": cmd} | fields
        (self.spool / name).write_text(json.dumps(entry))

    def test_the_same_session_gets_its_commands_as_before(self):
        self.prompt("abc")
        self.record("1.json", "make")
        shown = self.prompt("abc")
        self.assertIn("cmd=make", shown)
        self.assertNotIn("earlier", shown)
        self.assertNotIn("new Claude session", shown)

    def test_a_different_session_is_told_what_it_was_not_there_for(self):
        self.prompt("abcdef123456")
        self.record("1.json", "make")
        self.record("2.json", "pytest", exit=1, failed=True)
        shown = self.prompt("zzzzzzzz9999")
        self.assertIn("A new Claude session started in this terminal", shown)
        self.assertIn("abcdef12", shown)
        self.assertNotIn("abcdef123456", shown)
        # Said before the commands, and nothing is dropped, a failure least of all.
        self.assertLess(shown.index("new Claude session"), shown.index("cmd=make"))
        self.assertIn("cmd=make", shown)
        self.assertIn("exit=1", shown)
        self.assertIn("cmd=pytest", shown)

    def test_the_notice_comes_once(self):
        self.prompt("one")
        self.record("1.json", "make")
        self.assertIn("new Claude session", self.prompt("two"))
        self.record("2.json", "later")
        again = self.prompt("two")
        self.assertIn("cmd=later", again)
        self.assertNotIn("new Claude session", again)

    def test_messages_kept_by_tell_are_covered_too(self):
        self.prompt("one")
        (self.spool / "1.json").write_text(json.dumps({"text": "kept words"}))
        shown = self.prompt("two")
        self.assertIn("new Claude session", shown)
        self.assertIn("kept words", shown)

    def test_a_different_session_with_nothing_pending_prints_nothing(self):
        self.prompt("one")
        self.assertEqual(self.prompt("two"), "")

    def test_the_first_session_seen_and_a_hand_typed_digest_have_no_notice(self):
        self.record("1.json", "make")
        self.assertNotIn("new Claude session", self.prompt("one"))
        self.record("2.json", "ls")
        shown = self.prompt(None)
        self.assertIn("cmd=ls", shown)
        self.assertNotIn("new Claude session", shown)

    def test_a_nested_run_does_not_make_the_agent_look_like_a_new_session(self):
        # `claude -p` from the agent's terminal runs the same hook with its own id.
        self.prompt("agentAAAA")
        self.prompt("nestedBBBB")
        self.record("1.json", "pytest", exit=1, failed=True)
        shown = self.prompt("agentAAAA")
        self.assertIn("cmd=pytest", shown)
        self.assertNotIn("new Claude session", shown)
        # The record still names the latest, which is what `side fork` reads.
        self.assertEqual(cli.read_session("t2")["session_id"], "agentAAAA")

    def test_a_session_never_seen_here_is_still_new_after_a_nested_run(self):
        self.prompt("agentAAAA")
        self.prompt("nestedBBBB")
        self.record("1.json", "make")
        self.assertIn("new Claude session", self.prompt("clearedCCCC"))

    def test_a_record_from_before_seen_was_kept_still_reads(self):
        (self.spool / cli.SESSION_FILE).write_text(
            json.dumps({"session_id": "old", "cwd": "/p", "config_dir": "/c"})
        )
        self.record("1.json", "make")
        self.assertNotIn("new Claude session", self.prompt("old"))

    def test_only_the_latest_sessions_are_remembered(self):
        for n in range(cli.SESSIONS_KEPT + 3):
            self.prompt(f"s{n}")
        seen = cli.sessions_seen(cli.read_record(self.spool / cli.SESSION_FILE))
        self.assertEqual(len(seen), cli.SESSIONS_KEPT)
        self.assertEqual(seen[-1], f"s{cli.SESSIONS_KEPT + 2}")

    def test_a_hand_typed_digest_keeps_the_recorded_session(self):
        self.prompt("one")
        self.prompt(None)
        self.assertEqual(cli.read_session("t2")["session_id"], "one")
        self.record("1.json", "make")
        self.assertNotIn("new Claude session", self.prompt("one"))


if __name__ == "__main__":
    unittest.main()
