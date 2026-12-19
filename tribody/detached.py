"""Wait for a detached template process and release its task claim."""
from pathlib import Path
import subprocess
import sys


def supervise(data_dir, task_id, run_id, *argv):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from tribody.store import TriBodyStore

    store = TriBodyStore(Path(data_dir), initialize=False)
    outcome = "failed"
    try:
        code = subprocess.run(argv, stdin=subprocess.DEVNULL).returncode
        if code == 0:
            outcome = "done_unverified"
        return code
    finally:
        store._finish_run(task_id, run_id, outcome)
        store.upsert_session(run_id, "executor", outcome, status="done", task_id=task_id)
        store._record_event("executor", "hub", f"[{run_id}] {outcome}",
                              kind="receipt", status=outcome, task_id=task_id)


if __name__ == "__main__":
    sys.exit(supervise(*sys.argv[1:]))
