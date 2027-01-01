"""fetch_worker.py — fetch boards with the code in one folder, for `snapshot.py --compare`.

    python3 fetch_worker.py <folder holding a copy of this repo's code>

A process per version, because two versions of `adapters` can't be imported into one.
It talks in JSON lines: the config comes in first and "ready" goes out; then each
{"n", "board"} in gets an {"n", "jobs", "error", "incomplete"} out, in any order. It
ends when its input does.
"""

import json
import os
import signal
import sys
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor


def main():
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C is the parent's to handle
    # Replies get stdout to themselves: anything the fetched code prints goes to stderr.
    replies, sys.stdout = sys.stdout, sys.stderr
    sys.path[0] = sys.argv[1]  # in place of this file's own folder
    import jobwatch

    config = json.loads(sys.stdin.readline())
    fetch = jobwatch.make_fetcher(config)
    lock = threading.Lock()

    def reply(message):
        with lock:
            print(json.dumps(message), file=replies, flush=True)

    def serve(request):
        try:
            result = fetch(request["board"])
            gap = result.shortfall
            reply({"n": request["n"], "jobs": result.jobs, "error": result.error,
                   "incomplete": jobwatch.gap_text(gap) if gap else None})
        except BaseException:
            # A failed fetch comes back in `error`, so this code can't be used at all. End
            # the process: a request left without a reply would keep the parent waiting.
            traceback.print_exc()
            sys.stderr.flush()
            os._exit(1)

    reply("ready")
    pool = ThreadPoolExecutor(config["max_workers"])
    for line in sys.stdin:
        pool.submit(serve, json.loads(line))
    os._exit(0)  # the parent is done or gone: don't wait for fetches nobody will read


if __name__ == "__main__":
    main()
