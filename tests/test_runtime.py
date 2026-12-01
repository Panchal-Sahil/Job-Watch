"""Ctrl+C handling and atomic writes (offline, stdlib only).

os._exit is mocked throughout — the real one would take the test runner with it.
"""

import io
import os
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import runtime


class BrokenPipe(io.StringIO):
    def write(self, *_):
        raise BrokenPipeError

    def flush(self):
        raise BrokenPipeError


def interrupted():
    raise KeyboardInterrupt


class TestRunCli(unittest.TestCase):
    def setUp(self):
        # run_cli ignores SIGINT on the way out; don't leave the test runner deaf to it.
        self.addCleanup(signal.signal, signal.SIGINT, signal.getsignal(signal.SIGINT))

    def _run(self, main, out=None, err=None):
        """Returns (os._exit mock, stderr text)."""
        err = err or io.StringIO()
        with mock.patch("os._exit") as exit_, \
                mock.patch("sys.stdout", out or io.StringIO()), \
                mock.patch("sys.stderr", err):
            runtime.run_cli(main)
        return exit_, err.getvalue()

    def test_interrupt_exits_130_with_a_message(self):
        exit_, err = self._run(interrupted)
        exit_.assert_called_once_with(130)
        self.assertIn("Interrupted.", err)

    def test_second_interrupt_is_ignored(self):
        self._run(interrupted)
        self.assertEqual(signal.getsignal(signal.SIGINT), signal.SIG_IGN)

    def test_closed_pipes_dont_stop_the_exit(self):
        exit_, _ = self._run(interrupted, out=BrokenPipe(), err=BrokenPipe())
        exit_.assert_called_once_with(130)

    def test_closed_stdout_still_prints_the_message(self):
        _, err = self._run(interrupted, out=BrokenPipe())
        self.assertIn("Interrupted.", err)

    def test_normal_return_does_not_force_exit(self):
        exit_, err = self._run(lambda: None)
        exit_.assert_not_called()
        self.assertEqual(err, "")

    def test_other_exceptions_pass_through(self):
        for exc in (ValueError, SystemExit):
            def main():
                raise exc
            with self.subTest(exc=exc), mock.patch("os._exit") as exit_:
                with self.assertRaises(exc):
                    runtime.run_cli(main)
                exit_.assert_not_called()


class TestWriteAtomic(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.path = self.dir / "state.json"
        self.path.write_text("old")

    def test_replaces_content(self):
        runtime.write_atomic(self.path, "new")
        self.assertEqual(self.path.read_text(), "new")
        self.assertEqual(os.listdir(self.dir), ["state.json"])

    def test_creates_a_missing_file(self):
        self.path.unlink()
        runtime.write_atomic(self.path, "new")
        self.assertEqual(self.path.read_text(), "new")

    def test_interrupt_leaves_the_original_and_no_temp_file(self):
        with mock.patch("os.replace", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                runtime.write_atomic(self.path, "new")
        self.assertEqual(self.path.read_text(), "old")
        self.assertEqual(os.listdir(self.dir), ["state.json"])


if __name__ == "__main__":
    unittest.main()
