"""The side shell recorder: cutting commands out of the stream, and reading them back."""

import json
import os
from pathlib import Path
import pty
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from unittest import mock

from side_shell import cli
from side_shell.recorder import Capture
from side_shell.render import FULL_SCREEN, render

# The folder that holds the side_shell package, for the recorder run as a child.
PACKAGES = Path(cli.__file__).parents[1]


def start(command: str = "1.5") -> bytes:
    return f"\x1b]133;C;side={command}\x1b\\".encode()


def end(command: str = "1.5", code: int = 0) -> bytes:
    return f"\x1b]133;D;{code};side={command}\x1b\\".encode()


class CaptureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name, "out")

    def kept(self, command: str = "1.5") -> bytes:
        return (self.out / f"{command}.raw").read_bytes()

    def test_keeps_what_is_between_a_commands_marks(self):
        capture = Capture(self.out)
        capture.feed(b"prompt$ ls\r\n" + start() + b"a\r\nb\r\n" + end() + b"prompt$ ")
        self.assertEqual(self.kept(), b"a\r\nb\r\n")
        self.assertEqual([p.name for p in self.out.iterdir()], ["1.5.raw"])

    def test_a_mark_split_anywhere_is_still_found(self):
        stream = (
            b"x"
            + start()
            + b"one\x1b[0m\r\n"
            + end()
            + b"y"
            + start("2.5")
            + b"two"
            + end("2.5")
        )
        for size in range(1, len(stream)):
            with self.subTest(size):
                shutil.rmtree(self.out, ignore_errors=True)
                capture = Capture(self.out)
                for at in range(0, len(stream), size):
                    capture.feed(stream[at : at + size])
                self.assertEqual(self.kept(), b"one\x1b[0m\r\n")
                self.assertEqual(self.kept("2.5"), b"two")

    def test_another_programs_marks_are_output(self):
        # A remote shell with its own prompt marks, inside `ssh`.
        inner = b"\x1b]133;A\x07$ ls\r\n\x1b]133;C\x07f\r\n\x1b]133;D;0\x07"
        capture = Capture(self.out)
        capture.feed(start() + inner + end("9.9") + b"more" + end())
        self.assertEqual(self.kept(), inner + b"more")

    def test_only_marks_with_the_shells_word_count(self):
        # A program inside the command prints marks shaped like the shell's own.
        fake = start("2.5") + b"inner" + end("2.5")

        def ours(letter: str) -> bytes:
            return f"\x1b]133;{letter};side=1.5;rec=word\x1b\\".encode()

        capture = Capture(self.out, token="word")
        capture.feed(ours("C") + b"a" + fake + b"b" + ours("D;0"))
        self.assertEqual(self.kept(), b"a" + fake + b"b")
        self.assertFalse((self.out / "2.5.raw").exists())

    def test_an_id_that_is_not_a_number_is_not_ours(self):
        capture = Capture(self.out)
        capture.feed(b"\x1b]133;C;side=../../x\x1b\\secret" + end("../../x"))
        self.assertFalse(self.out.exists())

    def test_the_file_is_partial_until_the_command_ends(self):
        capture = Capture(self.out)
        capture.feed(start() + b"so far")
        self.assertEqual((self.out / "1.5.part").read_bytes(), b"so far")
        self.assertFalse((self.out / "1.5.raw").exists())
        capture.feed(end())
        self.assertEqual(self.kept(), b"so far")

    def test_a_command_that_never_ended_gives_way_to_the_next(self):
        capture = Capture(self.out)
        capture.feed(start() + b"killed" + start("2.5") + b"next" + end("2.5"))
        self.assertEqual(self.kept(), b"killed")
        self.assertEqual(self.kept("2.5"), b"next")

    def test_a_long_output_keeps_its_end(self):
        capture = Capture(self.out, cap=100)
        capture.feed(start())
        for number in range(100):
            capture.feed(f"line {number:03}\r\n".encode())
        capture.feed(end())
        kept = self.kept()
        self.assertTrue(kept.endswith(b"line 099\r\n"))
        self.assertLessEqual(len(kept), 200)
        self.assertNotIn(b"line 000", kept)
        self.assertTrue((self.out / "1.5.cut").exists())

    def test_old_commands_go_when_the_budget_is_spent(self):
        capture = Capture(self.out, budget=250)
        for number in range(1, 6):
            capture.feed(start(f"{number}.0") + b"x" * 100 + end(f"{number}.0"))
            os.utime(self.out / f"{number}.0.raw", (number, number))
        names = sorted(path.name for path in self.out.iterdir())
        self.assertEqual(names, ["3.0.raw", "4.0.raw", "5.0.raw"])

    def test_reading_an_old_command_does_not_keep_it_longer(self):
        capture = Capture(self.out, budget=250)
        for number in (1, 2):
            capture.feed(start(f"{number}.0") + b"x" * 100 + end(f"{number}.0"))
        # `side output` saved the first command's text after the second one ran.
        (self.out / "1.0.txt").write_text("x" * 100)
        capture.feed(start("3.0") + end("3.0"))
        names = sorted(path.name for path in self.out.iterdir())
        self.assertEqual(names, ["2.0.raw", "3.0.raw"])


class RenderTests(unittest.TestCase):
    def test_plain_lines(self):
        self.assertEqual(render(b"a\r\n\r\nb\r\n"), ["a", "", "b"])

    def test_colors_and_titles_are_dropped(self):
        raw = b"\x1b]0;title\x07\x1b[1;31mred\x1b[0m plain\r\n"
        self.assertEqual(render(raw), ["red plain"])

    def test_a_progress_bar_keeps_its_last_state(self):
        raw = b"\r 10%\r 50%\r100% done\r\nnext\r\n"
        self.assertEqual(render(raw), ["100% done", "next"])

    def test_a_shorter_rewrite_erases_the_rest(self):
        self.assertEqual(render(b"downloading...\r\x1b[Kdone\r\n"), ["done"])

    def test_a_block_redrawn_from_above(self):
        raw = b"a: wait\r\nb: wait\r\n\x1b[2A\x1b[Ja: ok\r\nb: ok\r\n"
        self.assertEqual(render(raw), ["a: ok", "b: ok"])

    def test_backspace_and_tab(self):
        self.assertEqual(render(b"abc\b\bX\r\na\tb\r\n"), ["aXc", "a       b"])

    def test_zshs_no_newline_mark_is_dropped(self):
        mark = b"\x1b[1m\x1b[7m%\x1b[27m\x1b[1m\x1b[0m" + b" " * 79 + b"\r \r"
        self.assertEqual(render(b"no newline" + mark), ["no newline"])
        self.assertEqual(render(b"line\r\n" + mark), ["line"])
        self.assertEqual(render(mark), [])

    def test_a_full_screen_program_leaves_a_note(self):
        raw = b"before\r\n\x1b[?1049h\x1b[2J\x1b[1;1Hdrawing\x1b[?1049lafter\r\n"
        self.assertEqual(render(raw), ["before", FULL_SCREEN, "after"])

    def test_a_recording_that_starts_inside_a_full_screen_program(self):
        self.assertEqual(
            render(b"\x1b[5;1Hdrawing\x1b[?1049lafter\r\n"), [FULL_SCREEN, "after"]
        )

    def test_a_number_in_the_output_does_not_size_the_page(self):
        lines = render(b"a\x1b[999999999B\x1b[999999999Cb\x1b[999999999X\r\n")
        self.assertEqual(len(lines), 1)
        self.assertLess(len(lines[0]), 10000)

    def test_a_number_too_long_to_be_a_count(self):
        self.assertEqual(render(b"a\x1b[" + b"9" * 5000 + b"Cb\r\n")[0][0], "a")

    def test_a_string_for_the_terminal_is_dropped_whole(self):
        image = b"\x1bPq" + b"~" * 10000 + b"\x1b\\"
        self.assertEqual(render(b"before" + image + b"after\r\n"), ["beforeafter"])

    def test_a_string_that_never_ends_stops_at_the_next_sequence(self):
        self.assertEqual(render(b"before\x1b^lost\x1b[0mAFTER\r\n"), ["beforeAFTER"])
        self.assertEqual(render(b"before\x1bPlost\x18AFTER\r\n"), ["beforeAFTER"])

    def test_a_count_with_leading_zeros(self):
        self.assertEqual(render(b"ab\r\x1b[0000000002Cz\r\n"), ["abz"])

    def test_many_unfinished_strings_are_quick(self):
        began = time.monotonic()
        render(b"\x1bPx" * 300_000)
        self.assertLess(time.monotonic() - began, 5)

    def test_a_long_line_of_many_pieces_is_quick(self):
        began = time.monotonic()
        lines = render(b"x\x1b[0m" * 500_000)
        self.assertEqual(lines, ["x" * 500_000])
        self.assertLess(time.monotonic() - began, 5)

    def test_clearing_the_screen_keeps_what_was_printed(self):
        self.assertEqual(render(b"one\r\n\x1b[H\x1b[2Jtwo\r\n"), ["one", "two"])


def run_recorded(argv: list[str], spool: Path, typed: bytes = b"", timeout: float = 20):
    """Run `argv` under the recorder on a terminal; what the terminal showed, and the exit code."""
    master, slave = pty.openpty()
    env = os.environ | {"SIDE_SPOOL": str(spool), "PYTHONPATH": str(PACKAGES)}
    process = subprocess.Popen(
        [sys.executable, "-m", "side_shell.recorder", *argv],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env=env,
        start_new_session=True,
    )
    os.close(slave)
    os.set_blocking(master, False)
    shown = bytearray()
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            readable, writable, _ = select.select(
                [master], [master] if typed else [], [], 0.1
            )
            if writable:
                try:
                    typed = typed[os.write(master, typed[:4096]) :]
                except BlockingIOError:
                    pass
            if readable:
                try:
                    data = os.read(master, 65536)
                except OSError:
                    break
                if not data:
                    break
                shown += data
            elif process.poll() is not None:
                break
        return bytes(shown), process.wait(timeout=5)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        os.close(master)


class RecordTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.spool = Path(tmp.name)

    def test_output_passes_through_and_the_marked_part_is_kept(self):
        script = (
            r"mark() { printf '\033]133;%s;side=1.5;rec=%s\033\\' $1 $SIDE_RECORD; }; "
            "echo before; mark C; echo kept; mark 'D;0'; echo after; exit 7"
        )
        shown, code = run_recorded(["sh", "-c", script], self.spool)
        self.assertEqual(code, 7)
        self.assertIn(b"before\r\n", shown)
        self.assertIn(b"after\r\n", shown)
        self.assertEqual((self.spool / "out" / "1.5.raw").read_bytes(), b"kept\r\n")

    def test_marks_without_the_shells_word_record_nothing(self):
        script = r"printf '\033]133;C;side=1.5\033\\kept\n\033]133;D;0;side=1.5\033\\'"
        shown, code = run_recorded(["sh", "-c", script], self.spool)
        self.assertEqual(code, 0)
        self.assertIn(b"kept", shown)
        self.assertFalse((self.spool / "out").exists())

    def test_a_shell_killed_by_a_signal_exits_as_a_shell_reports_it(self):
        _, code = run_recorded(["sh", "-c", "kill -TERM $$"], self.spool)
        self.assertEqual(code, 128 + signal.SIGTERM)

    def test_all_of_a_fast_output_arrives(self):
        script = "seq 1 100000; echo the-end"
        shown, code = run_recorded(["sh", "-c", script], self.spool)
        self.assertEqual(code, 0)
        self.assertTrue(shown.startswith(b"1\r\n2\r\n"))
        self.assertTrue(shown.endswith(b"100000\r\nthe-end\r\n"))
        self.assertEqual(shown.count(b"\n"), 100001)

    def test_a_shell_that_ignores_the_hangup_does_not_keep_it(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        env = os.environ | {"SIDE_SPOOL": str(self.spool), "PYTHONPATH": str(PACKAGES)}
        script = "trap '' HUP; echo up; sleep 30"
        process = subprocess.Popen(
            [sys.executable, "-m", "side_shell.recorder", "sh", "-c", script],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=env,
            start_new_session=True,
        )
        shown = b""
        while b"up" not in shown:
            shown += os.read(master, 4096)
        process.send_signal(signal.SIGTERM)
        self.assertEqual(process.wait(timeout=10), 128 + signal.SIGKILL)

    def test_asked_to_end_it_leaves_the_terminal_as_it_found_it(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        before = termios.tcgetattr(slave)
        env = os.environ | {"SIDE_SPOOL": str(self.spool), "PYTHONPATH": str(PACKAGES)}
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "side_shell.recorder",
                "sh",
                "-c",
                "echo up; sleep 30",
            ],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=env,
            start_new_session=True,
        )
        self.addCleanup(os.close, slave)
        shown = b""
        while b"up" not in shown:
            shown += os.read(master, 4096)
        self.assertNotEqual(termios.tcgetattr(slave)[3], before[3])  # raw while it runs
        process.send_signal(signal.SIGTERM)
        process.wait(timeout=10)
        self.assertEqual(termios.tcgetattr(slave)[3], before[3])
        self.assertTrue(os.get_blocking(slave))

    def test_a_large_paste_gets_through(self):
        # More than either terminal buffers: both directions have to keep moving.
        lines = 4000
        typed = b"".join(b"%04d %s\n" % (n, b"x" * 60) for n in range(lines)) + b"\x04"
        script = "wc -l; echo counted"
        shown, code = run_recorded(["sh", "-c", script], self.spool, typed)
        self.assertEqual(code, 0)
        self.assertIn(f"{lines}\r\ncounted".encode(), shown)

    def test_the_shell_exiting_ends_it_while_a_job_holds_the_terminal(self):
        began = time.monotonic()
        shown, code = run_recorded(
            ["sh", "-c", "sleep 30 & echo bye; exit 3"], self.spool
        )
        self.assertEqual(code, 3)
        self.assertIn(b"bye", shown)
        self.assertLess(time.monotonic() - began, 10)

    @unittest.skipUnless(shutil.which("zsh") and shutil.which("jq"), "needs zsh and jq")
    def test_the_hook_marks_each_command(self):
        hook = Path(cli.__file__).parent / "zsh" / "hook.zsh"
        typed = f"source {hook}\necho hello; printf tail\n echo private\nfalse\nexit\n"
        env = {"HC_TERMINAL_ID": "", "SIDE_OWNER": ""}
        with mock.patch.dict(os.environ, env):
            run_recorded(["zsh", "-f", "-i"], self.spool, typed.encode())
        log = [
            json.loads(line)
            for line in (self.spool / "log.jsonl").read_text().splitlines()
        ]
        self.assertEqual(
            [entry["cmd"] for entry in log], ["echo hello; printf tail", "false"]
        )
        self.assertEqual([entry["exit"] for entry in log], [0, 1])
        kept = [
            render((self.spool / "out" / f"{entry['id']}.raw").read_bytes())
            for entry in log
        ]
        self.assertEqual(kept, [["hello", "tail"], []])
        # The private command left nothing; `exit` began and never ended.
        self.assertEqual(len(list((self.spool / "out").glob("*.raw"))), 2)
        self.assertEqual(len(list((self.spool / "out").glob("*.part"))), 1)

    @unittest.skipUnless(shutil.which("zsh") and shutil.which("jq"), "needs zsh and jq")
    def test_tell_asks_for_the_command_to_be_sent_once_it_has_ended(self):
        hook = Path(cli.__file__).parent / "zsh" / "hook.zsh"
        fake = self.spool / "bin"
        fake.mkdir()
        script = f'#!/bin/sh\nfor a; do printf "[%s]" "$a"; done >> {self.spool}/told\n'
        (fake / "side").write_text(script + f"echo >> {self.spool}/told\n")
        (fake / "side").chmod(0o755)
        typed = (
            f"source {hook}\necho hello && tell\ntell\n tell\necho quiet\n"
            "tell please commit\necho x; tell 'see; this'\ntell --help\ntell -x\nexit\n"
        )
        env = {
            "HC_TERMINAL_ID": "",
            "SIDE_OWNER": "",
            "SIDE_SLOT": "1",
            "PATH": f"{fake}:{os.environ['PATH']}",
        }
        with mock.patch.dict(os.environ, env):
            run_recorded(["zsh", "-f", "-i"], self.spool, typed.encode())
        told = (self.spool / "told").read_text().splitlines()
        self.assertEqual(
            told,
            [
                "[tell][--shell][1]",
                "[tell][--shell][1]",
                "[tell][--shell][1][--only-note=please commit]",
                "[tell][--shell][1][--note=see; this]",
                # `tell --help` asks `side` for help and sends nothing; other
                # words with a dash are still words.
                "[--help]",
                "[tell][--shell][1][--only-note=-x]",
                # Quiet commands ran, so quitting tells the agent of them.
                "[note][--shell][1][--closed]",
            ],
        )
        # `tell` alone, like a private command, is not logged as a command.
        log = (self.spool / "log.jsonl").read_text().splitlines()
        commands = [json.loads(line)["cmd"] for line in log]
        self.assertEqual(
            commands, ["echo hello && tell", "echo quiet", "echo x; tell 'see; this'"]
        )

    @unittest.skipUnless(shutil.which("zsh") and shutil.which("jq"), "needs zsh and jq")
    def test_a_failure_is_sent_and_sigpipe_is_not(self):
        hook = Path(cli.__file__).parent / "zsh" / "hook.zsh"
        fake = self.spool / "bin"
        fake.mkdir()
        script = f'#!/bin/sh\nfor a; do printf "[%s]" "$a"; done >> {self.spool}/told\n'
        (fake / "side").write_text(script + f"echo >> {self.spool}/told\n")
        (fake / "side").chmod(0o755)
        # A pager quit early ends git with SIGPIPE (141): not a failure.
        typed = f"source {hook}\nfalse\n(exit 141)\nexit\n"
        env = {
            "HC_TERMINAL_ID": "",
            "SIDE_OWNER": "",
            "SIDE_SLOT": "2",
            "PATH": f"{fake}:{os.environ['PATH']}",
        }
        with mock.patch.dict(os.environ, env):
            run_recorded(["zsh", "-f", "-i"], self.spool, typed.encode())
        told, closed = (self.spool / "told").read_text().splitlines()
        # The 141 is a quiet command, so quitting reports it.
        self.assertEqual(closed, "[note][--shell][2][--closed]")
        self.assertRegex(
            told,
            r"^\[note\]\[--shell\]\[2\]\[--failed\]\[exit=1 dur=\S+s cwd=\S+ cmd=false\]$",
        )

    @unittest.skipUnless(shutil.which("zsh") and shutil.which("jq"), "needs zsh and jq")
    def test_a_quit_with_nothing_pending_is_quiet(self):
        hook = Path(cli.__file__).parent / "zsh" / "hook.zsh"
        fake = self.spool / "bin"
        fake.mkdir()
        (fake / "side").write_text(f'#!/bin/sh\necho "$@" >> {self.spool}/told\n')
        (fake / "side").chmod(0o755)
        # A private command leaves no record, so nothing is pending at exit.
        typed = f"source {hook}\n true\nexit\n"
        env = {
            "HC_TERMINAL_ID": "",
            "SIDE_OWNER": "",
            "SIDE_SLOT": "1",
            "PATH": f"{fake}:{os.environ['PATH']}",
        }
        with mock.patch.dict(os.environ, env):
            run_recorded(["zsh", "-f", "-i"], self.spool, typed.encode())
        self.assertFalse((self.spool / "told").exists())

    @unittest.skipUnless(shutil.which("zsh") and shutil.which("jq"), "needs zsh and jq")
    def test_tell_editor_sends_what_was_written_and_nothing_when_left_empty(self):
        hook = Path(cli.__file__).parent / "zsh" / "hook.zsh"
        fake = self.spool / "bin"
        fake.mkdir()
        script = f'#!/bin/sh\nfor a; do printf "[%s]" "$a"; done >> {self.spool}/told\n'
        (fake / "side").write_text(script + f"echo >> {self.spool}/told\n")
        (fake / "side").chmod(0o755)
        # Each run of the editor takes the next step: append text, empty the file, or fail.
        steps = self.spool / "steps"
        steps.write_text("write\nwrite\nempty\nfail\n")
        editor = fake / "editor"
        editor.write_text(
            "#!/bin/sh\n"
            # It is given a quoted argument first, as `VISUAL` can hold one.
            '[ "$1" = "a b" ] || exit 3; shift; echo EDITOR-SCREEN\n'
            f"step=$(head -n1 {steps}); sed -i 1d {steps}\n"
            "case $step in\n"
            '  write) printf "two\\nlines\\n\\n" >> "$1" ;;\n'
            '  empty) : > "$1" ;;\n'
            "  fail) exit 1 ;;\n"
            "esac\n"
        )
        editor.chmod(0o755)
        typed = (
            f"source {hook}\ntell -e\necho hi && tell --editor see\n"
            "tell -e\ntell -e keep\nexit\n"
        )
        env = {
            "HC_TERMINAL_ID": "",
            "SIDE_OWNER": "",
            "SIDE_SLOT": "1",
            "VISUAL": f'{editor} "a b"',
            "PATH": f"{fake}:{os.environ['PATH']}",
        }
        with mock.patch.dict(os.environ, env):
            run_recorded(["zsh", "-f", "-i"], self.spool, typed.encode())
        told = (self.spool / "told").read_text().split("\n[")
        self.assertEqual(
            told,
            [
                "[tell][--shell][1][--only-note=two\nlines]",
                "tell][--shell][1][--note=see\ntwo\nlines]",
                "note][--shell][1][--closed]\n",
            ],
        )
        # Only the chained line is a command; the editor runs that sent nothing left
        # no trace in the log, and the failed one kept its draft.
        log = (self.spool / "log.jsonl").read_text().splitlines()
        commands = [json.loads(line)["cmd"] for line in log]
        self.assertEqual(commands, ["echo hi && tell --editor see"])
        # The editor runs after the command's end, so its screen is not its output.
        raw = self.spool / "out" / f"{json.loads(log[0])['id']}.raw"
        self.assertEqual(render(raw.read_bytes()), ["hi"])
        self.assertEqual(
            (self.spool / "tell-last.md").read_text(), "see\ntwo\nlines\n\n"
        )
        kept = list(self.spool.glob("tell-draft.*.md"))
        self.assertEqual([path.read_text() for path in kept], ["keep\n"])


if __name__ == "__main__":
    unittest.main()
