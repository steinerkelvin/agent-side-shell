"""`side ls`, `screen`, `output` and `send`, and how output is cut from the history."""

import contextlib
import io
import json
import stat
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from side_shell import backends, cli
from side_shell.history import PartialHistory, locate, split_history


def done(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout, "")


def entry(cmd: str, start: int | None, end: int | None, **fields) -> dict:
    record = {"cmd": cmd, "exit": 0, "dur": 0.1, "cwd": "/x", "since": 1.0, **fields}
    if start is not None:
        record |= {"start": start, "end": end, "anchor": f"$ {cmd}"}
    return record


class LocateTests(unittest.TestCase):
    def test_cuts_each_output_where_it_was_recorded(self):
        lines = ["$ a", "1", "2", "$ b", "$ c", "3"]
        found = locate(lines, [entry("a", 1, 3), entry("b", 4, 4), entry("c", 5, 6)])
        self.assertEqual([f.lines for f in found], [["1", "2"], [], ["3"]])

    def test_follows_lines_that_moved_up(self):
        # Two lines left the top after both commands were recorded.
        lines = ["$ a", "1", "$ b", "2"]
        found = locate(lines, [entry("a", 3, 4), entry("b", 5, 6)])
        self.assertEqual([f.lines for f in found], [["1"], ["2"]])

    def test_a_repeated_command_is_not_taken_for_its_later_run(self):
        lines = ["$ a", "old", "$ a", "new"]
        found = locate(lines, [entry("a", 1, 2), entry("a", 3, 4)])
        self.assertEqual([f.lines for f in found], [["old"], ["new"]])

    def test_an_output_whose_start_left_keeps_what_remains(self):
        # `a` printed 4 lines; its anchor and the first two left with one more line.
        lines = ["3", "4", "$ b", "5"]
        found = locate(lines, [entry("a", 1, 5), entry("b", 6, 7)])
        self.assertTrue(found[0].cut)
        self.assertEqual(found[0].lines, ["3", "4"])
        self.assertEqual(found[1].lines, ["5"])

    def test_an_output_that_left_entirely_is_none(self):
        lines = ["$ b", "5"]
        found = locate(lines, [entry("a", 1, 2), entry("b", 4, 5)])
        self.assertIsNone(found[0].lines)
        self.assertEqual(found[1].lines, ["5"])

    def test_a_record_without_positions_is_none(self):
        found = locate(["$ a", "1"], [entry("a", None, None), entry("a", 1, 2)])
        self.assertIsNone(found[0].lines)
        self.assertEqual(found[1].lines, ["1"])

    def test_the_hook_cut_with_nothing_newer_takes_the_counted_lines(self):
        found = locate(["7", "8", "$ prompt"], [entry("a", 0, 2, cut=True)])
        self.assertTrue(found[0].cut)
        self.assertEqual(found[0].lines, ["7", "8"])

    def test_split_refuses_a_screen_only_read(self):
        with self.assertRaises(PartialHistory):
            split_history("a\n[hc] incomplete: status is working\n")

    def test_split_keeps_blank_lines_and_drops_hcs_note(self):
        text = "a\n\nb\n[hc] incomplete: older output may be missing\n"
        self.assertEqual(split_history(text), ["a", "", "b"])


class FakeHc:
    """`hc get`, `hc read` and `hc send` for the shells named in `live`."""

    def __init__(self, live: dict[str, str]):
        self.live = live  # shell name -> its history text
        self.foreground: dict = {"cwd": "/home/x/now"}
        self.calls: list[tuple[str, ...]] = []
        self.claimed: list[Path] = []
        self.held = False  # hc send is waiting for a draft in the agent's input box

    def detachable(
        self,
        *argv: str,
        grace: float,
        failed: Path,
        what: str,
        claimed: list[Path] | None = None,
        noted: Path | None = None,
    ) -> subprocess.CompletedProcess[str] | None:
        self.claimed = list(claimed or [])
        self.noted = noted
        result = self(*argv)
        return None if self.held else result

    def __call__(self, *argv: str) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if argv[:2] == ("hc", "get"):
            if argv[2] not in self.live:
                return done(returncode=1)
            info = {
                "address": "t9",
                "state": "live",
                "cwd": "/home/x",
                "foreground": self.foreground,
            }
            return done(json.dumps(info))
        if argv[:2] == ("hc", "read"):
            if argv[2] not in self.live:
                return done(returncode=1)
            return done(self.live[argv[2]])
        return done()


class CommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name, "side-shell", "t2")
        self.root.mkdir(parents=True)
        env = {"XDG_RUNTIME_DIR": tmp.name, "HC_TERMINAL_ID": "t2"}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def spool(self, slot: int) -> Path:
        path = cli.spool_dir("t2", slot)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def log(self, slot: int, *records: dict) -> None:
        text = "".join(json.dumps(record) + "\n" for record in records)
        with (self.spool(slot) / "log.jsonl").open("a") as log:
            log.write(text)

    def capture(self, slot: int, command: str, raw: bytes) -> None:
        out = self.spool(slot) / "out"
        out.mkdir(exist_ok=True)
        (out / f"{command}.raw").write_bytes(raw)

    def side(self, fake: FakeHc, *args: str) -> tuple[int, str]:
        output = io.StringIO()
        with (
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(output),
            mock.patch.object(cli, "run", fake),
            mock.patch.object(cli, "run_detachable", fake.detachable),
        ):
            code = cli.run_tool(list(args))
        return code, output.getvalue()

    def test_unread_output_is_shown_once(self):
        self.log(1, entry("make", 1, 3))
        fake = FakeHc({"side-t2": "$ make\nok\ndone\n$ "})
        code, text = self.side(fake, "output", "--unread")
        self.assertEqual(code, 0)
        self.assertIn("$ make\nok\ndone", text)
        self.assertEqual(
            self.side(fake, "output", "--unread")[1].strip(),
            "No unread side shell output.",
        )
        self.log(1, entry("ls", 4, 5, since=2.0))
        fake.live["side-t2"] = "$ make\nok\ndone\n$ ls\nfile\n$ "
        text = self.side(fake, "output", "--unread")[1]
        self.assertIn("file", text)
        self.assertNotIn("done", text)

    def test_an_unsaved_read_mark_is_a_warning(self):
        self.log(1, entry("make", 1, 3))
        fake = FakeHc({"side-t2": "$ make\nok\ndone\n$ "})
        failing = mock.patch.object(
            cli, "write_cursor", side_effect=OSError(30, "Read-only file system")
        )
        with failing:
            code, text = self.side(fake, "output", "--unread")
        self.assertEqual(code, 0)
        self.assertIn("$ make\nok\ndone", text)
        self.assertIn("side shell 1 will show this output as unread again", text)
        self.assertIn(f"allow writes to {self.root.parent / 'read'}", text)
        self.assertIn("$ make", self.side(fake, "output", "--unread")[1])

    def test_read_marks_live_in_a_folder_of_their_own(self):
        # A sandbox can then let an agent write them and nothing else of the state.
        self.log(1, entry("make", 1, 3))
        self.log(2, entry("ls", 1, 2))
        fake = FakeHc({"side-t2": "$ make\nok\ndone\n$ ", "side-t2-2": "$ ls\nf\n$ "})
        self.side(fake, "output", "--unread")
        marks = self.root.parent / "read"
        self.assertEqual(sorted(p.name for p in marks.iterdir()), ["t2", "t2_2"])
        self.assertEqual(stat.S_IMODE(marks.stat().st_mode), 0o700)
        self.assertFalse((self.root / ".read").exists())

    def test_a_mark_left_in_the_spool_by_an_older_install_is_still_read(self):
        self.log(1, entry("a", 1, 2), entry("b", 3, 4, since=2.0))
        (self.root / ".read").write_text("1")
        self.assertEqual(cli.read_cursor(self.root), 1)
        cli.write_cursor(self.root, 2)
        self.assertEqual(cli.read_cursor(self.root), 2)
        cli.forget_cursor(self.root)
        self.assertEqual(cli.read_cursor(self.root), 0)

    def test_a_link_planted_beside_the_mark_is_not_written_through(self):
        # A sandboxed agent may write in the marks folder: a fixed temporary name
        # could be a link there to a file somewhere else.
        cli.write_cursor(self.root, 1)
        mark = cli.cursor_path(self.root)
        victim = self.root / "victim"
        victim.write_text("keep")
        (mark.parent / (mark.name + ".tmp")).symlink_to(victim)
        cli.write_cursor(self.root, 2)
        self.assertEqual(victim.read_text(), "keep")
        self.assertEqual(cli.read_cursor(self.root), 2)
        self.assertEqual(
            sorted(p.name for p in mark.parent.iterdir()),
            [mark.name, mark.name + ".tmp"],
        )

    def test_a_mark_that_is_not_a_plain_file_counts_as_none(self):
        # Left by a sandboxed agent: a link is not followed, a pipe is not waited on.
        mark = cli.cursor_path(self.root)
        cli.write_cursor(self.root, 3)
        elsewhere = self.root / "elsewhere"
        elsewhere.write_text("7")
        mark.unlink()
        mark.symlink_to(elsewhere)
        self.assertEqual(cli.read_cursor(self.root), 0)
        mark.unlink()
        os.mkfifo(mark)
        self.assertEqual(cli.read_cursor(self.root), 0)
        mark.unlink()
        mark.write_text("9" * 4096)
        self.assertLess(cli.read_cursor(self.root), 10**cli.MARK_BYTES)
        cli.write_cursor(self.root, 4)
        self.assertEqual(cli.read_cursor(self.root), 4)

    def test_unread_interleaves_shells_by_time(self):
        self.log(1, entry("one", 1, 2, since=5.0))
        self.log(2, entry("two", 1, 2, since=3.0))
        fake = FakeHc({"side-t2": "$ one\n1\n", "side-t2-2": "$ two\n2\n"})
        text = self.side(fake, "output", "--unread")[1]
        self.assertLess(text.index("$ two"), text.index("$ one"))
        self.assertIn("side shell 2", text)

    def test_last_marks_what_it_shows_as_read(self):
        self.log(1, entry("a", 1, 2))
        fake = FakeHc({"side-t2": "$ a\n1\n$ b\n2\n"})
        self.side(fake, "output", "--unread")
        self.log(1, entry("b", 3, 4, since=2.0))
        text = self.side(fake, "output")[1]
        self.assertIn("$ b\n2", text)
        self.assertNotIn("$ a", text)
        self.assertIn("No unread", self.side(fake, "output", "--unread")[1])

    def test_last_leaves_an_older_unread_command_unread(self):
        # `side output --shell N` shows the newest only: the one before it was never
        # shown, so it is not marked as read with it.
        self.log(1, entry("a", 1, 2), entry("b", 3, 4, since=2.0))
        fake = FakeHc({"side-t2": "$ a\n1\n$ b\n2\n"})
        text = self.side(fake, "output", "--shell", "1")[1]
        self.assertIn("$ b\n2", text)
        self.assertNotIn("$ a", text)
        unread = self.side(fake, "output", "--unread")[1]
        self.assertIn("$ a\n1", unread)
        self.assertIn("$ b\n2", unread)
        self.assertIn("No unread", self.side(fake, "output", "--unread")[1])

    def test_tell_sends_the_agent_the_result_and_the_output(self):
        self.log(1, entry("make", 1, 2, id="1.5", exit=0, dur=412.3))
        self.capture(1, "1.5", b"compiling\r\n" + b"x" * 400 + b"\r\nbuilt\r\n")
        fake = FakeHc({"side-t2": ""})
        code, text = self.side(fake, "tell")
        self.assertEqual(code, 0)
        sent = [call for call in fake.calls if call[3:4] == ("hc-send",)]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][4], "t2")
        message = sent[0][5]
        self.assertIn("with `tell`: exit=0 dur=412.3s cwd=/x cmd=make", message)
        self.assertIn("compiling\n", message)
        self.assertTrue(message.endswith("built"))
        self.assertIn("x" * cli.TELL_LINE_CHARS + " […]", message)
        self.assertNotIn("x" * (cli.TELL_LINE_CHARS + 1), message)
        self.assertEqual(cli.read_cursor(self.spool(1)), 0)

    def test_tell_carries_a_note_or_only_the_note(self):
        self.log(1, entry("make", 1, 2, id="1.5"))
        self.capture(1, "1.5", b"built\r\n")
        fake = FakeHc({"side-t2": ""})
        self.side(fake, "tell", "--note", "check the warnings")
        self.side(fake, "tell", "--only-note", "commit")
        with_note, only = [call[5] for call in fake.calls if call[3:4] == ("hc-send",)]
        self.assertIn("cmd=make\nNote: check the warnings\n", with_note)
        self.assertTrue(with_note.endswith("built"))
        self.assertEqual(only, "Said from the side shell with `tell`: commit")

    def test_tell_sends_the_persons_words_whole(self):
        fake = FakeHc({"side-t2": ""})
        words = "--not an option\n" + "long " * 100 + "\nlast line"
        code, _ = self.side(fake, "tell", f"--only-note={words}")
        self.assertEqual(code, 0)
        sent = [call[5] for call in fake.calls if call[3:4] == ("hc-send",)]
        self.assertEqual(sent, [f"Said from the side shell with `tell`: {words}"])

    def test_tell_after_a_noted_failure_sends_only_its_output(self):
        self.log(1, entry("make", 1, 2, id="1.5", exit=2))
        self.capture(1, "1.5", b"error: boom\r\n")
        (self.spool(1) / ".noted").write_text(json.dumps({"id": "1.5"}))
        fake = FakeHc({"side-t2": ""})
        code, _ = self.side(fake, "tell")
        self.assertEqual(code, 0)
        (message,) = self.sent(fake)
        self.assertTrue(
            message.startswith(
                "Output of the failure already sent from the side shell with `tell`: make\n"
            )
        )
        self.assertNotIn("exit=2", message)
        self.assertTrue(message.endswith("error: boom"))

    def test_tell_after_a_noted_failure_with_no_output_sends_nothing(self):
        self.log(1, entry("false", 1, 1, id="1.5", exit=1))
        self.capture(1, "1.5", b"")
        (self.spool(1) / ".noted").write_text(json.dumps({"id": "1.5"}))
        fake = FakeHc({"side-t2": ""})
        code, text = self.side(fake, "tell")
        self.assertEqual(code, 0)
        self.assertEqual(self.sent(fake), [])
        self.assertIn("already has this failure", text)

    def test_tell_after_a_noted_failure_sends_output_that_reads_like_none(self):
        self.log(1, entry("cat f", 1, 2, id="1.5", exit=1))
        self.capture(1, "1.5", b"[no output]\r\n")
        (self.spool(1) / ".noted").write_text(json.dumps({"id": "1.5"}))
        fake = FakeHc({"side-t2": ""})
        self.side(fake, "tell")
        (message,) = self.sent(fake)
        self.assertTrue(message.endswith("[no output]"))

    def test_a_failure_note_that_was_not_delivered_is_not_noted(self):
        noted = self.spool(1) / ".noted"
        noted.write_text(json.dumps({"id": "1.5"}))
        failed = self.spool(1) / "tell-failed.1"
        cli.run_detachable("false", grace=5.0, failed=failed, what="x", noted=noted)
        self.assertFalse(noted.exists())
        noted.write_text(json.dumps({"id": "1.5"}))
        cli.run_detachable("true", grace=5.0, failed=failed, what="x", noted=noted)
        self.assertTrue(noted.exists())

    def test_tell_sends_in_full_after_a_note_for_an_older_command(self):
        self.log(1, entry("false", 1, 1, id="1.5", exit=1))
        self.capture(1, "1.5", b"")
        (self.spool(1) / ".noted").write_text(json.dumps({"id": "0.5"}))
        fake = FakeHc({"side-t2": ""})
        self.side(fake, "tell")
        (message,) = self.sent(fake)
        self.assertIn("with `tell`: exit=1", message)

    def test_tell_with_nothing_finished_says_so(self):
        code, text = self.side(FakeHc({"side-t2": ""}), "tell")
        self.assertEqual(code, 1)
        self.assertIn("no finished command", text)
        self.assertIn("leading space", text)

    def test_tell_does_not_wait_for_a_message_hc_holds_back(self):
        fake = FakeHc({"side-t2": ""})
        fake.held = True
        code, text = self.side(fake, "tell", "--only-note", "commit")
        self.assertEqual(code, 0)
        self.assertIn("Queued for the agent in t2: commit\n", text)
        self.assertIn("input box there is empty", text)
        self.assertNotIn("Sent to the agent", text)

    def sent(self, fake: FakeHc) -> list[str]:
        return [call[5] for call in fake.calls if call[3:4] == ("hc-send",)]

    def test_a_failed_command_is_sent_to_the_agent(self):
        fake = FakeHc({"side-t2": ""})
        code, text = self.side(fake, "note", "--failed", "exit=1 dur=0.1s cmd=make")
        self.assertEqual((code, text), (0, ""))
        self.assertEqual(
            self.sent(fake),
            [
                "Failed in the side shell: exit=1 dur=0.1s cmd=make\n"
                "What it printed: `side output`."
            ],
        )
        self.assertEqual(fake.noted, self.spool(1) / ".noted")
        self.side(fake, "note", "--shell", "2", "--failed", "exit=2 cmd=x")
        self.assertIn("Failed in side shell 2: exit=2 cmd=x", self.sent(fake)[1])
        self.assertTrue(self.sent(fake)[1].endswith("`side output --shell 2`."))

    def test_closing_with_nothing_pending_sends_nothing(self):
        fake = FakeHc({"side-t2": ""})
        self.log(1, entry("make", 1, 2))
        code, text = self.side(fake, "note", "--closed")
        self.assertEqual((code, text), (0, ""))
        self.assertEqual(self.sent(fake), [])

    def test_closing_sends_the_commands_the_digest_has_not_shown(self):
        fake = FakeHc({"side-t2": ""})
        record = {"exit": 0, "dur": 1.0, "cwd": "/x", "cmd": "ls"}
        (self.spool(2) / "5.0.json").write_text(json.dumps(record))
        (self.spool(1) / "6.0.json").write_text(json.dumps(record | {"cmd": "pwd"}))
        code, _ = self.side(fake, "note", "--shell", "2", "--closed")
        self.assertEqual(code, 0)
        [message] = self.sent(fake)
        self.assertTrue(message.startswith("Side shell 2 was closed.\n"))
        self.assertIn("- shell=2 exit=0 dur=1.0s cwd=/x cmd=ls", message)
        self.assertNotIn("pwd", message)
        # Told once: the digest does not show them again; shell 1's stay for it.
        self.assertEqual(list(self.spool(2).glob("*.json")), [])
        self.assertEqual(len(list(self.spool(1).glob("*.json"))), 1)

    def test_a_close_note_claims_its_commands_until_delivered(self):
        fake = FakeHc({"side-t2": ""})
        record = {"exit": 0, "dur": 1.0, "cwd": "/x", "cmd": "ls"}
        (self.spool(1) / "5.0.json").write_text(json.dumps(record))
        self.side(fake, "note", "--closed")
        self.assertEqual(fake.claimed, [self.spool(1) / "5.0.json.claimed"])
        # Claimed, the digest leaves them to the note.
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            cli.digest()
        self.assertNotIn("cmd=ls", shown.getvalue())

    def test_claims_are_given_back_when_a_reader_fails_or_dies(self):
        record = {"exit": 0, "dur": 1.0, "cwd": "/x", "cmd": "ls"}
        (self.spool(1) / "5.0.json").write_text(json.dumps(record))
        failing = mock.patch.object(
            cli, "run_detachable", side_effect=OSError(11, "EAGAIN")
        )
        with failing, mock.patch.object(cli, "run", FakeHc({"side-t2": ""})):
            with self.assertRaises(OSError):
                cli.note(1, None)
        self.assertTrue((self.spool(1) / "5.0.json").exists())
        # A claim left by a reader that died is taken back once it is stale.
        stale = self.spool(1) / "6.0.json.digest"
        stale.write_text(json.dumps(record | {"cmd": "pwd"}))
        os.utime(stale, (0, 0))
        fresh = self.spool(1) / "7.0.json.claimed"
        fresh.write_text(json.dumps(record | {"cmd": "id"}))
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            cli.digest()
        self.assertIn("cmd=ls", shown.getvalue())
        self.assertIn("cmd=pwd", shown.getvalue())
        self.assertNotIn("cmd=id", shown.getvalue())
        self.assertEqual(
            [p.name for p in self.spool(1).iterdir()], ["7.0.json.claimed"]
        )

    def test_a_held_send_keeps_its_claims_fresh(self):
        # A claim that looks old is taken back by the digest: a send still held must
        # not look old, or its message would be shown and then typed as well.
        kept = self.spool(1) / "5.0.json.claimed"
        kept.write_text("{}")
        os.utime(kept, (0, 0))
        with mock.patch.dict(os.environ, {"SIDE_KEEP_SECONDS": "0.1"}):
            held = cli.run_detachable(
                "sleep", "1", grace=0.05, failed=self.spool(1) / "tell-failed.1",
                what="x", claimed=[kept],
            )  # fmt: skip
        self.assertIsNone(held)
        time.sleep(0.5)
        self.assertGreater(kept.stat().st_mtime, time.time() - 60)
        time.sleep(1)
        self.assertFalse(kept.exists())

    def test_undelivered_claimed_files_get_their_names_back(self):
        failed = self.spool(1) / "tell-failed.1"
        kept = self.spool(1) / "5.0.json.claimed"
        kept.write_text("{}")
        cli.run_detachable("false", grace=5, failed=failed, what="x", claimed=[kept])
        self.assertTrue((self.spool(1) / "5.0.json").exists())
        self.assertFalse(kept.exists())
        sent = self.spool(1) / "6.0.json.claimed"
        sent.write_text("{}")
        cli.run_detachable("true", grace=5, failed=failed, what="x", claimed=[sent])
        self.assertEqual(
            sorted(p.name for p in self.spool(1).iterdir()),
            ["5.0.json"],
        )

    def test_a_held_command_is_left_running_after_the_grace(self):
        failed = self.spool(1) / "tell-failed.1"
        started = time.monotonic()
        held = cli.run_detachable("sleep", "1", grace=0.05, failed=failed, what="x")
        self.assertIsNone(held)
        self.assertLess(time.monotonic() - started, 0.9)

    def test_a_quick_failure_returns_its_code_and_errors(self):
        failed = self.spool(1) / "tell-failed.1"
        script = "echo no >&2; exit 3"
        result = cli.run_detachable(
            "sh", "-c", script, grace=5, failed=failed, what="make"
        )
        self.assertEqual((result.returncode, result.stderr), (3, "no\n"))
        self.assertFalse(failed.exists())

    def test_a_quick_success_leaves_nothing(self):
        failed = self.spool(1) / "tell-failed.1"
        result = cli.run_detachable("true", grace=5, failed=failed, what="make")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(list(self.spool(1).iterdir()), [])

    def test_a_failure_after_the_grace_is_left_for_the_shell_to_show(self):
        failed = self.spool(1) / "tell-failed.1"
        script = "sleep 0.3; echo gone >&2; exit 4"
        held = cli.run_detachable(
            "sh", "-c", script, grace=0.05, failed=failed, what="make"
        )
        self.assertIsNone(held)
        deadline = time.monotonic() + 5
        while not failed.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(failed.read_text(), "make\ngone\n")

    def test_a_peek_leaves_the_output_unread(self):
        self.log(1, entry("make", 1, 3))
        fake = FakeHc({"side-t2": "$ make\nok\ndone\n$ "})
        self.assertIn("ok", self.side(fake, "output", "--peek")[1])
        self.assertIn("ok", self.side(fake, "output", "--unread", "--peek")[1])
        self.assertIn("ok", self.side(fake, "output", "--unread")[1])
        self.assertIn("No unread", self.side(fake, "output", "--unread")[1])

    def test_long_output_keeps_its_end(self):
        body = "\n".join(str(n) for n in range(cli.OUTPUT_LINES + 5))
        self.log(1, entry("seq", 1, cli.OUTPUT_LINES + 6))
        fake = FakeHc({"side-t2": f"$ seq\n{body}\n"})
        text = self.side(fake, "output")[1]
        self.assertIn("5 earlier lines not shown", text)
        self.assertNotIn("\n4\n", text)
        self.assertIn(f"\n{cli.OUTPUT_LINES + 4}", text)

    def test_ls_lists_opened_shells(self):
        self.log(1, entry("make", 1, 2))
        self.spool(3)
        fake = FakeHc({"side-t2": ""})
        code, text = self.side(fake, "ls", "--json")
        listed = json.loads(text)["shells"]
        self.assertEqual(
            [(s["shell"], s["state"], s["unread"]) for s in listed],
            [(1, "live", 1), (3, "gone", 0)],
        )
        self.assertEqual(listed[0]["last"]["cmd"], "make")
        self.assertEqual(listed[0]["cwd"], "/home/x/now")

    def test_a_recorded_shells_folder_comes_from_its_log(self):
        self.log(1, entry("cd /y", 1, 2, cwd="/y"))
        fake = FakeHc({"side-t2": ""})
        fake.foreground = {"cwd": "/home/x", "argv": ["python3", "-I", cli.RECORDER]}
        listed = json.loads(self.side(fake, "ls", "--json")[1])["shells"]
        self.assertEqual(listed[0]["cwd"], "/y")

    def test_a_recorder_from_another_install_is_known_too(self):
        self.assertTrue(cli.is_recorder(("python3", "-m", "side_shell.recorder")))
        self.assertTrue(cli.is_recorder(("python3", "/old/side_shell/recorder.py")))
        self.assertFalse(cli.is_recorder(("zsh", "-i")))

    def test_a_new_terminal_in_a_slot_starts_a_new_log(self):
        self.log(1, entry("old", 1, 2))
        cli.write_cursor(self.spool(1), 1)
        self.capture(1, "1.5", b"old")
        (self.spool(1) / ".last").write_text("{}")
        quiet = {"exit": 0, "dur": 0.1, "cwd": "/x", "cmd": "old"}
        (self.spool(1) / "7.json").write_text(json.dumps(quiet))
        (self.spool(1) / "8.json").write_text(json.dumps({"text": "hi"}))
        calls = []
        fake = lambda *argv: calls.append(argv) or done(json.dumps({"address": "t9"}))  # noqa: E731
        with (
            mock.patch.object(cli, "run", fake),
            mock.patch.object(cli, "write_zdotdir", lambda: Path("/z")),
        ):
            cli.start_shell("t2", 1)
        self.assertFalse((self.spool(1) / "log.jsonl").exists())
        self.assertEqual(cli.read_cursor(self.spool(1)), 0)
        self.assertFalse((self.spool(1) / "out").exists())
        self.assertFalse((self.spool(1) / ".last").exists())
        # A command still waiting for a digest stays, and is known to predate this shell.
        self.assertTrue(cli.output_gone(self.spool(1) / "7.json"))
        self.assertTrue(cli.output_gone(self.spool(1) / "7.json.claimed"))
        self.assertFalse(cli.output_gone(self.spool(1) / "99999999999.5.json"))
        # The shell runs under the recorder, run as a file by this interpreter.
        (run,) = [call for call in calls if call[:2] == ("hc", "run")]
        self.assertEqual(run[-4:-2], ("-I", cli.RECORDER))
        self.assertEqual(Path(run[-2]).name, "zsh")
        self.assertEqual(run[-1], "-i")

    def test_recorded_output_needs_no_screen(self):
        self.log(1, entry("make", 1, 3, id="1.5"))
        self.capture(1, "1.5", b"\x1b[32mok\x1b[0m\r\n 50%\r100%\r\n")
        fake = FakeHc({"side-t2": "$ make\nfrom the screen\n$ "})
        code, text = self.side(fake, "output", "--unread")
        self.assertEqual(code, 0)
        self.assertIn("$ make\nok\n100%", text)
        self.assertNotIn("from the screen", text)
        self.assertNotIn(("hc", "read"), [call[:2] for call in fake.calls])

    def test_a_command_the_recorder_missed_is_cut_from_the_screen(self):
        self.log(1, entry("a", 1, 2, id="1.5"), entry("b", 3, 4, id="2.5", since=2.0))
        self.capture(1, "2.5", b"recorded\r\n")
        fake = FakeHc({"side-t2": "$ a\nscreen a\n$ b\nscreen b\n"})
        text = self.side(fake, "output", "--last", "2")[1]
        self.assertIn("$ a\nscreen a", text)
        self.assertIn("$ b\nrecorded", text)
        self.assertNotIn("screen b", text)

    def test_a_closed_shell_on_a_host_that_still_names_it_keeps_what_was_recorded(
        self,
    ):
        # tmux answers for a pane that is gone with a terminal that has no address.
        class Gone:
            name = "gone"

            def agent_terminal(self):
                return "t2"

            def lookup(self, name):
                return backends.Terminal(address=None, live=False)

            def read(self, name, lines=None):
                raise cli.SideError("no such pane")

        self.log(1, entry("a", 1, 2, id="1.5"), entry("b", 3, 4, id="2.5", since=2.0))
        self.capture(1, "2.5", b"recorded\r\n")
        with mock.patch.object(cli, "current_host", lambda: Gone()):
            code, text = self.side(FakeHc({}), "output", "--last", "2", "--peek")
        self.assertEqual(code, 0, text)
        self.assertIn("$ b\nrecorded", text)

    def test_a_long_recorded_output_is_saved_whole(self):
        body = "".join(f"{n}\r\n" for n in range(cli.OUTPUT_LINES + 5))
        self.log(1, entry("seq", 1, 2, id="1.5"))
        self.capture(1, "1.5", body.encode())
        text = self.side(FakeHc({"side-t2": ""}), "output")[1]
        saved = self.spool(1) / "out" / "1.5.txt"
        self.assertIn(f"5 earlier lines not shown; all of it: {saved}", text)
        self.assertEqual(len(saved.read_text().splitlines()), cli.OUTPUT_LINES + 5)

    def test_a_recording_that_is_a_moment_late_is_waited_for(self):
        self.log(1, entry("make", 1, 2, id="1.5", since=time.time()))
        timer = threading.Timer(0.2, self.capture, (1, "1.5", b"recorded\r\n"))
        timer.start()
        self.addCleanup(timer.join)
        text = self.side(FakeHc({"side-t2": "$ make\nscreen\n"}), "output")[1]
        self.assertIn("recorded", text)

    def test_a_recording_that_lost_its_start_says_so(self):
        self.log(1, entry("big", 1, 2, id="1.5"))
        self.capture(1, "1.5", b"end\r\n")
        (self.spool(1) / "out" / "1.5.cut").touch()
        text = self.side(FakeHc({"side-t2": ""}), "output")[1]
        self.assertIn("its start is gone", text)

    def test_a_recording_that_cannot_be_replayed_falls_back_to_the_screen(self):
        self.log(1, entry("make", 1, 2, id="1.5"))
        self.capture(1, "1.5", b"recorded\r\n")
        fake = FakeHc({"side-t2": "$ make\nfrom the screen\n"})
        with mock.patch.object(cli, "render", side_effect=ValueError("bad")):
            text = self.side(fake, "output")[1]
        self.assertIn("from the screen", text)

    def test_screen_needs_a_choice_between_open_shells(self):
        self.spool(2)
        fake = FakeHc({"side-t2": "a", "side-t2-2": "b"})
        code, text = self.side(fake, "screen")
        self.assertEqual(code, 1)
        self.assertIn("--shell N", text)
        code, text = self.side(fake, "screen", "--shell", "2", "--lines", "5")
        self.assertEqual((code, text), (0, "b\n"))
        self.assertIn(("hc", "read", "side-t2-2", "--lines", "5"), fake.calls)

    def test_send_types_without_the_agents_mark(self):
        self.spool(1)
        fake = FakeHc({"side-t2": ""})
        code, text = self.side(fake, "send", "make test")
        self.assertEqual(code, 0)
        self.assertIn(
            ("env", "-u", "HC_TERMINAL_ID", "hc", "send", "side-t2", "make test"),
            fake.calls,
        )
        self.assertEqual(text, "Sent to side shell 1.\n")

    def test_send_names_the_command_already_running(self):
        running = {"since": 1.0, "cmd": "python"}
        (self.spool(1) / ".running").write_text(json.dumps(running))
        text = self.side(FakeHc({"side-t2": ""}), "send", "1+1")[1]
        self.assertIn("to the running command: python", text)


@unittest.skipUnless(shutil.which("zsh"), "needs zsh")
class FlatCommandTests(unittest.TestCase):
    def flat(self, command: str) -> str:
        hook = Path(cli.__file__).parent / "zsh" / "hook.zsh"
        script = 'source "$1"; _side_flat "$2"; print -rn -- "$REPLY"'
        args = ["zsh", "-f", "-c", script, "zsh", str(hook), command]
        return subprocess.run(args, capture_output=True, text=True).stdout

    def test_a_line_break_is_marked_not_turned_into_a_space(self):
        pasted = "rsync -aH a/ b/\n  mv a a.old && zfs set x=y pool\n"
        self.assertEqual(
            self.flat(pasted), "rsync -aH a/ b/ ⏎ mv a a.old && zfs set x=y pool"
        )

    def test_other_control_characters_become_a_space(self):
        self.assertEqual(self.flat("echo a\tb"), "echo a b")

    def test_one_line_stays_as_typed(self):
        self.assertEqual(self.flat("make  -j4"), "make  -j4")


@unittest.skipUnless(shutil.which("zsh"), "needs zsh")
class TellFailureTests(unittest.TestCase):
    def test_the_shell_says_once_what_was_not_sent(self):
        hook = Path(cli.__file__).parent / "zsh" / "hook.zsh"
        with tempfile.TemporaryDirectory() as spool:
            Path(spool, "tell-failed.7").write_text("make\nhc: t2 is gone\n")
            Path(spool, ".tell-failed.8.tmp").write_text("half")
            script = 'source "$1"; _side_tell_failures; _side_tell_failures'
            said = subprocess.run(
                ["zsh", "-f", "-c", script, "zsh", str(hook)],
                capture_output=True,
                text=True,
                env={**os.environ, "SIDE_SPOOL": spool},
            ).stdout
            left = sorted(path.name for path in Path(spool).iterdir())
        self.assertEqual(said, "side: not sent to the agent: make\nhc: t2 is gone\n")
        self.assertEqual(left, [".tell-failed.8.tmp"])


@unittest.skipUnless(shutil.which("zsh"), "needs zsh")
class FindAnchorTests(unittest.TestCase):
    def find(self, rows: list[str], anchor: str, start: int) -> str:
        hook = Path(cli.__file__).parent / "zsh" / "hook.zsh"
        script = (
            'source "$1"; shift; _side_anchor=$1; local at=$2; shift 2; _side_rows=("$@");'
            ' _side_find_anchor $at; print -r -- "$REPLY"'
        )
        args = ["zsh", "-f", "-c", script, "zsh", str(hook), anchor, str(start), *rows]
        return subprocess.run(args, capture_output=True, text=True).stdout.strip()

    def test_finds_the_anchor_where_it_moved(self):
        self.assertEqual(self.find(["x", "$ a", "1", "2"], "$ a", 4), "2")

    def test_empty_when_it_left(self):
        self.assertEqual(self.find(["1", "2"], "$ a", 2), "")


if __name__ == "__main__":
    unittest.main()
