"""Process-level helpers shared by the jobwatch and probe entry points."""

import os
import signal
import sys


def run_cli(main):
    """Call main(); on Ctrl+C, say so and exit 130 immediately.

    os._exit rather than sys.exit: interpreter shutdown joins every pool thread, and
    one can be deep in a read timeout or a 30s Workday backoff. It skips atexit and
    buffer flushing, so streams are flushed here first.
    """
    try:
        main()
    except KeyboardInterrupt:
        try:
            signal.signal(signal.SIGINT, signal.SIG_IGN)  # a second Ctrl+C changes nothing
            # OSError: under `| tee`, Ctrl+C kills tee too and the pipe is gone.
            try:
                sys.stdout.flush()
            except OSError:
                pass
            try:
                print("\nInterrupted.", file=sys.stderr, flush=True)
            except OSError:
                pass
        finally:
            os._exit(130)


def write_atomic(path, text):
    """Replace `path` with `text` (UTF-8) in one step, so an interrupt leaves the old
    file or the new one, never a truncated one."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
