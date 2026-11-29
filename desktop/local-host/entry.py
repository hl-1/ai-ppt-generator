"""Bundled executable entry, with separate host and one-shot helper modes."""

import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).parent))
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend/app/modules/documents"))

if "--helper" in sys.argv:
    import os
    import threading
    import time

    parent_pid = os.getppid()

    def watch_parent():
        while True:
            time.sleep(0.25)
            if os.getppid() != parent_pid:
                os._exit(137)

    threading.Thread(target=watch_parent, daemon=True).start()
    from helper import main
else:
    from host import main

if __name__ == "__main__":
    main()
