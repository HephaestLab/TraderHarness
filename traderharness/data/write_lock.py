"""Serialize canonical commits without holding the lease during acquisition."""
import threading
import time
from pathlib import Path

from traderharness.core.lease import FileLease


class CanonicalWriteLock:
    def __init__(self, root, checkpoint):
        self.path = Path(root) / '.canonical-write.lock'
        self.checkpoint = checkpoint
        self.local = threading.Lock()
        self.owner = None

    def __enter__(self):
        while not self.local.acquire(timeout=0.2):
            self.checkpoint()
        owner = FileLease(self.path)
        try:
            while True:
                self.checkpoint()
                try:
                    owner.acquire()
                    break
                except RuntimeError:
                    time.sleep(0.05)
            self.checkpoint()
            self.owner = owner
        except BaseException:
            owner.release()
            self.local.release()
            raise
        return self

    def __exit__(self, *exc):
        try:
            self.owner.release()
        finally:
            self.owner = None
            self.local.release()
