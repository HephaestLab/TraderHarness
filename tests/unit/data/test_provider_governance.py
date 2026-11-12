from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from traderharness.data.governance import ProviderBudget, QuotaExceededError


def test_budget_persists_counts_failed_attempts_and_resets_on_shanghai_day(tmp_path):
    now = [1789516800.0]  # 2026-09-16 08:00 Shanghai
    budget = ProviderBudget("test", root=tmp_path, daily_limit=2, interval=0, clock=lambda: now[0])
    budget.reserve()
    ProviderBudget("test", root=tmp_path, daily_limit=2, interval=0, clock=lambda: now[0]).reserve()
    with pytest.raises(QuotaExceededError):
        budget.reserve()
    now[0] += 86400
    budget.reserve()
    assert budget.snapshot()["used"] == 1


def test_sessions_share_exclusive_lane_across_instances(tmp_path):
    first = ProviderBudget("baostock", root=tmp_path)
    second = ProviderBudget("baostock", root=tmp_path)
    entered, release = Event(), Event()

    def hold():
        with first.session():
            entered.set()
            assert release.wait(3)

    with ThreadPoolExecutor(2) as pool:
        pending = pool.submit(hold)
        assert entered.wait(2)
        with pytest.raises(TimeoutError):
            with second.session(timeout=0.05):
                pytest.fail("overlapping BaoStock sessions")
        release.set()
        pending.result()
    with second.session(timeout=0.05):
        pass


def test_baostock_cannot_enable_parallel_connections():
    from traderharness.data.update_providers import BaostockProvider

    assert BaostockProvider(frequency="5", workers=8).workers == 1


def test_corrupt_budget_fails_closed(tmp_path):
    budget = ProviderBudget("test", root=tmp_path, daily_limit=2, interval=0)
    budget.reserve()
    budget.path.write_text("{broken", encoding="utf-8")
    with pytest.raises(RuntimeError, match="配额"):
        budget.reserve()


def test_baostock_transport_counts_pagination_and_cannot_swallow_quota(tmp_path, monkeypatch):
    import baostock.util.socketutil as transport

    from traderharness.data.governance import baostock_session

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    monkeypatch.setenv("TRADERHARNESS_BAOSTOCK_DAILY_LIMIT", "2")
    monkeypatch.setenv("TRADERHARNESS_BAOSTOCK_RPS", "4")
    sent = []

    def original(message):
        sent.append(message)

    monkeypatch.setattr(transport, "send_msg", original)

    @baostock_session
    def query():
        for message in ["login", "first page", "next page", "logout"]:
            try:
                transport.send_msg(message)
            except QuotaExceededError:
                pass  # Upstream sometimes catches transport exceptions.

    with pytest.raises(QuotaExceededError):
        query()
    assert sent == ["login", "first page"]
    assert transport.send_msg is original
    assert ProviderBudget("baostock").snapshot()["used"] == 2


def test_baostock_closed_socket_is_an_error_not_an_infinite_receive_loop():
    from traderharness.data.governance import DeadlineSocket

    class ClosedSocket:
        def settimeout(self, value):
            assert value > 0

        def recv(self, size):
            return b""

    with pytest.raises(ConnectionError, match="关闭"):
        DeadlineSocket(ClosedSocket()).recv(8192)


def test_budget_lock_wait_is_bounded_by_request_deadline(tmp_path, monkeypatch):
    from traderharness.data import governance

    elapsed = [0.0]

    class BusyLease:
        def __init__(self, path):
            pass

        def acquire(self):
            raise RuntimeError("owned")

    monkeypatch.setattr(governance, "FileLease", BusyLease)
    monkeypatch.setattr(governance.time, "monotonic", lambda: elapsed[0])
    monkeypatch.setattr(governance.time, "sleep", lambda seconds: elapsed.__setitem__(0, elapsed[0] + seconds))
    with pytest.raises(TimeoutError):
        ProviderBudget("shared", root=tmp_path).reserve(deadline=0.05)
    assert elapsed[0] <= 0.071


def test_reservation_rechecks_cross_process_429_received_while_waiting(tmp_path, monkeypatch):
    from traderharness.data import governance

    now = [1789516800.0]
    first = ProviderBudget("shared", root=tmp_path, interval=1, clock=lambda: now[0])
    other = ProviderBudget("shared", root=tmp_path, interval=1, clock=lambda: now[0])
    first.reserve()

    def while_waiting(seconds):
        now[0] += seconds
        other.defer(60)  # Another in-flight request received Retry-After: 60.

    monkeypatch.setattr(governance.time, "sleep", while_waiting)
    with pytest.raises(governance.ProviderCooldownError):
        first.reserve()
    assert first.snapshot()["used"] == 2  # Reservations are never refunded.


@pytest.mark.parametrize("kind", ["quota", "cooldown"])
@pytest.mark.parametrize("sdk_raises", [False, True])
def test_baostock_preserves_transport_budget_error_when_sdk_swallows_it(tmp_path, monkeypatch, kind, sdk_raises):
    import baostock.common.context as context
    import baostock.util.socketutil as transport

    from traderharness.data import governance

    monkeypatch.setenv("TRADERHARNESS_HOME", str(tmp_path))
    error = (
        governance.QuotaExceededError("daily quota exhausted")
        if kind == "quota"
        else governance.ProviderCooldownError("baostock", 60)
    )

    def reject(self, **kwargs):
        raise error

    monkeypatch.setattr(governance.ProviderBudget, "reserve", reject)
    monkeypatch.setattr(context, "default_socket", None, raising=False)
    original = transport.send_msg

    @governance.baostock_session
    def query():
        try:
            transport.send_msg("page")
        except Exception:
            pass  # BaoStock converts transport exceptions into a network status.
        if sdk_raises:
            raise ConnectionError("BaoStock network receive error")
        return "network error status"

    with pytest.raises(type(error)) as caught:
        query()
    assert caught.value is error
    assert transport.send_msg is original
    assert context.default_socket is None
