"""The guarded send: a message for the agent is typed only while an agent is there."""

import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest

from side_shell.backends.herdr import HerdrHost

# A stand-in `hc`: logs each call, answers `get` with $FAKE_GET, and lets a send
# through only when its `--if` status is in $FAKE_OK (a plain send always passes).
FAKE_HC = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_LOG"
case $1 in
  get) printf '%s' "$FAKE_GET"; exit 0 ;;
  send)
    if [ "$2" = --if ]; then
      case " $FAKE_OK " in *" $3 "*) exit 0 ;; esac
      printf '%s\\n' "${FAKE_ERR-{\\"error\\":{\\"kind\\":\\"status_mismatch\\"}}}" >&2
      exit "${FAKE_CODE-10}"
    fi
    exit 0 ;;
esac
"""


class GuardedSendTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="side-guard-"))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.folder)]))
        fake = self.folder / "hc"
        fake.write_text(FAKE_HC)
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        self.log = self.folder / "log"

    def send(self, get: str, ok: str = "", agent: bool = False, **more: str):
        env = {
            "PATH": f"{self.folder}{os.pathsep}{os.environ['PATH']}",
            "FAKE_LOG": str(self.log),
            "FAKE_GET": get,
            "FAKE_OK": ok,
            **more,
        }
        done = subprocess.run(
            HerdrHost(None).tell_argv("t2", "two\nlines", agent=agent),
            env=env,
            capture_output=True,
            text=True,
        )
        calls = self.log.read_text().split("\n")[:-1] if self.log.exists() else []
        # The text has a line break: each send logs two lines, the second "lines".
        return done, [call for call in calls if call != "lines"]

    def test_an_idle_agent_gets_one_guarded_send(self):
        done, calls = self.send('{"status":{"state":"idle"}}', ok="idle")
        self.assertEqual(done.returncode, 0)
        self.assertEqual(calls, ["get t2 --json", "send --if idle t2 two"])

    def test_a_working_agent_gets_it_on_the_second_try(self):
        done, calls = self.send('{"status":{"state":"working"}}', ok="working")
        self.assertEqual(done.returncode, 0)
        self.assertEqual(
            calls[1:], ["send --if idle t2 two", "send --if working t2 two"]
        )

    def test_an_agent_that_left_gets_nothing_typed(self):
        done, calls = self.send('{"status":{"state":"idle"}}')
        self.assertEqual(done.returncode, 10)
        self.assertEqual(len(calls), 4)
        self.assertTrue(all("--if" in call for call in calls[1:]), calls)
        self.assertIn("not typed", done.stderr)

    def test_a_program_with_no_status_is_sent_to_as_before(self):
        done, calls = self.send('{"status":null}')
        self.assertEqual(done.returncode, 0)
        self.assertEqual(calls, ["get t2 --json", "send t2 two"])

    def test_an_agent_seen_in_front_and_gone_since_gets_nothing_typed(self):
        # No status, or a terminal hc no longer answers for: it quit after it was seen.
        for get in ('{"status":null}', ""):
            self.log.unlink(missing_ok=True)
            done, calls = self.send(get, agent=True)
            self.assertEqual(done.returncode, 10)
            self.assertEqual(calls, ["get t2 --json"])
            self.assertIn("not typed", done.stderr)

    def test_an_agent_seen_in_front_gets_the_guarded_send(self):
        done, calls = self.send('{"status":{"state":"idle"}}', ok="idle", agent=True)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(calls, ["get t2 --json", "send --if idle t2 two"])

    def test_an_hc_without_the_guard_gets_the_plain_send(self):
        done, calls = self.send(
            '{"status":{"state":"idle"}}',
            FAKE_ERR='{"error":{"kind":"usage"}}',
            FAKE_CODE="2",
        )
        self.assertEqual(done.returncode, 0)
        self.assertEqual(calls[1:], ["send --if idle t2 two", "send t2 two"])

    def test_another_failure_is_passed_on_without_a_retry(self):
        done, calls = self.send(
            '{"status":{"state":"idle"}}', FAKE_ERR="no such terminal", FAKE_CODE="3"
        )
        self.assertEqual(done.returncode, 3)
        self.assertEqual(len(calls), 2)
        self.assertIn("no such terminal", done.stderr)


if __name__ == "__main__":
    unittest.main()
