import subprocess
import sys
import time

from traderharness.data.write_lock import CanonicalWriteLock


def test_commits_from_separate_processes_share_one_lease(tmp_path):
    waiting, entered = tmp_path / "waiting", tmp_path / "entered"
    child_code = """
import sys
from pathlib import Path
from traderharness.data.write_lock import CanonicalWriteLock
root = Path(sys.argv[1])
(root / 'waiting').touch()
with CanonicalWriteLock(root, lambda: None):
    (root / 'entered').touch()
"""
    child = None
    try:
        with CanonicalWriteLock(tmp_path, lambda: None):
            child = subprocess.Popen([sys.executable, "-c", child_code, str(tmp_path)],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            deadline = time.monotonic() + 10
            while not waiting.exists() and child.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            assert waiting.exists(), "The second process did not reach its commit boundary"
            assert child.poll() is None
            assert not entered.exists(), "A second process entered an owned canonical commit"
        stdout, stderr = child.communicate(timeout=10)
        assert child.returncode == 0, (stdout, stderr)
        assert entered.exists()
        # A completed commit must release the lease for the next job as well.
        with CanonicalWriteLock(tmp_path, lambda: None):
            pass
    finally:
        if child is not None and child.poll() is None:
            child.kill()
            child.communicate(timeout=5)
