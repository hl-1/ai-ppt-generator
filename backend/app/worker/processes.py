"""POSIX tree cleanup includes descendants which started their own sessions."""

import os
import signal
import subprocess
import sys
from contextlib import suppress


def kill_tree(pid):
    # Freeze the job before enumeration, preventing new children during tree cleanup.
    # This runs outside the target group, including when invoked by the orphan watchdog.
    targets = {pid}
    try:
        with suppress(ProcessLookupError):
            os.killpg(pid, signal.SIGSTOP)
        while True:
            snapshot = subprocess.check_output(
                ["ps", "-e", "-o", "pid=", "-o", "ppid="], text=True, timeout=2
            )
            pairs = [tuple(map(int, line.split())) for line in snapshot.splitlines()]
            descendants = set(targets)
            while True:
                found = {
                    child
                    for child, parent in pairs
                    if parent in descendants and child != os.getpid()
                }
                if found <= descendants:
                    break
                descendants |= found
            new = descendants - targets
            for child in new:
                with suppress(ProcessLookupError):
                    os.kill(child, signal.SIGSTOP)
            targets |= new
            if not new:
                break
    finally:
        for child in targets - {pid}:
            with suppress(ProcessLookupError):
                os.kill(child, signal.SIGKILL)
        with suppress(ProcessLookupError):
            os.killpg(pid, signal.SIGKILL)


if __name__ == "__main__":
    kill_tree(int(sys.argv[1]))
