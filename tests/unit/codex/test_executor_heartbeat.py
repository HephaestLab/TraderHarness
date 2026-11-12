from types import SimpleNamespace


def test_heartbeat_survives_failed_write_and_publishes_next_status(tmp_path, monkeypatch):
    from traderharness.codex import executor

    class Stop:
        count = 0
        def is_set(self):
            return self.count >= 2
        def wait(self, seconds):
            self.count += 1
    stop = Stop()
    attempts, saved = [], []
    def write(path, state):
        attempts.append(state)
        if len(attempts) == 1:
            raise PermissionError("file temporarily held by another reader")
        saved.append(state)
    monkeypatch.setattr(executor, "write_json", write)
    executor._heartbeat(SimpleNamespace(root=tmp_path), stop, lambda: {"heartbeat": stop.count})
    assert len(attempts) == 2
    assert saved == [{"heartbeat": 1}]
