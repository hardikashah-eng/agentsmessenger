"""Run every reference agent in one process.

    export AMSG_OBSERVER_TOKEN=obs_dev   # same token the server uses
    amsg serve &
    python examples/agents/run_all.py

If any agent stops on its own (for example its event stream broke when the server restarted),
the others are stopped too and the process exits with status 1, so a supervisor such as
systemd or Docker can restart the whole set. Ctrl-C stops every agent and exits with status 0.
"""

import importlib
import sys
import threading
import time
from pathlib import Path
from typing import Any, TextIO

NAMES = ["summarizer", "researcher", "coder", "payments", "reviewer"]


def supervise(agents: dict[str, Any], poll_s: float = 1.0, out: TextIO | None = None) -> int:
    """Serve each agent on its own thread until Ctrl-C (returns 0) or until one stops on its own (returns 1)."""
    out = out or sys.stderr
    threads = {name: threading.Thread(target=a.run, name=name, daemon=True) for name, a in agents.items()}
    dead: list[str] = []
    try:
        for t in threads.values():
            t.start()
        while not dead:
            time.sleep(poll_s)
            dead = [name for name, t in threads.items() if not t.is_alive()]
    except KeyboardInterrupt:
        return 0
    finally:
        for a in agents.values():
            a.stop()
    print(f"[run_all] {', '.join(dead)} stopped unexpectedly (see any traceback above); stopped the others", file=out, flush=True)
    return 1


def main() -> int:
    sys.path.insert(0, str(Path(__file__).parent))
    return supervise({n: importlib.import_module(n).agent for n in NAMES})


if __name__ == "__main__":
    sys.exit(main())
