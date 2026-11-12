"""Process-shared supplier budgets and exclusive BaoStock connections.

BaoStock's published policy: https://www.baostock.com/blacklist
Daily 50,000 requests maximum; no concurrent connections. The lower local
budget leaves headroom and counts transport messages, including pagination.
"""

from __future__ import annotations

import json
import math
import os
import time
from contextlib import contextmanager
from datetime import datetime
from functools import wraps
from pathlib import Path
from zoneinfo import ZoneInfo

from traderharness.core.checkpoint import atomic_write, read_state_text
from traderharness.core.lease import FileLease
from traderharness.paths import get_home


class QuotaExceededError(RuntimeError):
    pass


class ProviderCooldownError(RuntimeError):
    def __init__(self, name, remaining):
        self.retry_after_seconds = remaining
        super().__init__(f"{name} 请求冷却尚余 {remaining:.1f} 秒，已停止发送")


class DeadlineSocket:
    """Bound the upstream SDK's receive loop, including an EOF without a delimiter."""

    def __init__(self, connection, timeout=20):
        self.connection = connection
        self.deadline = time.monotonic() + timeout
        self.received = 0

    def send(self, data):
        self.connection.sendall(data)
        return len(data)

    def recv(self, size):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0 or self.received >= 32 * 1024 * 1024:
            raise TimeoutError("BaoStock 响应超时或超过单条消息大小上限")
        self.connection.settimeout(remaining)
        data = self.connection.recv(size)
        if not data:
            raise ConnectionError("BaoStock 连接已关闭，未收到完整响应")
        self.received += len(data)
        return data


def atomic_json(path, value):
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"))


class ProviderBudget:
    def __init__(self, name, *, root=None, daily_limit=None, interval=0.5, clock=time.time):
        self.root = Path(root) if root is not None else get_home() / "provider_limits"
        self.name, self.clock, self.interval = name, clock, max(0, interval)
        self.limit = daily_limit
        if name == "baostock":
            self.limit = min(45000, int(daily_limit or os.environ.get("TRADERHARNESS_BAOSTOCK_DAILY_LIMIT", "45000")))
        self.path = self.root / f"{name}.json"

    @contextmanager
    def session(self, *, timeout=120, checkpoint=lambda: None, suffix="session"):
        owner = FileLease(self.root / f"{self.name}-{suffix}.lock")
        deadline = time.monotonic() + timeout
        while True:
            checkpoint()
            try:
                owner.acquire()
                break
            except RuntimeError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"等待 {self.name} 独占连接超时") from None
                time.sleep(0.02)
        try:
            yield self
        finally:
            owner.release()

    def _read(self):
        if not self.path.exists():
            return {}
        try:
            state = json.loads(read_state_text(self.path))
            if not isinstance(state.get("used"), int) or state["used"] < 0:
                raise ValueError("invalid counter")
            times = [state.get("next_at", 0), state.get("blocked_until", 0)]
            times.extend(state.get("scopes", {}).values())
            if not all(isinstance(t, (int, float)) and math.isfinite(t) and t >= 0 for t in times):
                raise ValueError("invalid cooldown")
            return state
        except (ValueError, OSError, TypeError) as exc:
            raise RuntimeError(f"{self.name} 配额记录损坏，已停止请求，请检查 {self.path}") from exc

    def snapshot(self):
        with self.session(suffix="budget"):
            state = self._read()
            day = datetime.fromtimestamp(self.clock(), ZoneInfo("Asia/Shanghai")).date().isoformat()
            if state.get("day") != day:
                state = {**state, "day": day, "used": 0}
            return dict(state, limit=self.limit)

    def defer(self, seconds, *, scope=None):
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError("invalid cooldown duration")
        with self.session(suffix="budget"):
            state = self._read()
            now = self.clock()
            state.setdefault("used", 0)
            state.setdefault("day", datetime.fromtimestamp(now, ZoneInfo("Asia/Shanghai")).date().isoformat())
            if scope is None:
                state["blocked_until"] = max(state.get("blocked_until", 0), now + seconds)
            else:
                scopes = state.setdefault("scopes", {})
                scopes[scope] = max(scopes.get(scope, 0), now + seconds)
            atomic_json(self.path, state)

    def reserve(self, *, deadline=None, scope=None):
        # Reserve and persist before sending, so errors and process crashes do
        # not refund already attempted requests or reset a provider cooldown.
        def lock_timeout():
            if deadline is None:
                return 120
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"{self.name} 请求等待超过当前窗口截止时间")
            return min(120, remaining)

        with self.session(suffix="budget", timeout=lock_timeout()):
            now = self.clock()
            day = datetime.fromtimestamp(now, ZoneInfo("Asia/Shanghai")).date().isoformat()
            state = self._read()
            if state.get("day") != day:
                state = {**state, "day": day, "used": 0, "next_at": state.get("next_at", 0)}
            blocked = max(state.get("blocked_until", 0), state.get("scopes", {}).get(scope, 0))
            if blocked > now:
                raise ProviderCooldownError(self.name, blocked - now)
            if self.limit is not None and state["used"] >= self.limit:
                raise QuotaExceededError(f"{self.name} 今日请求预算已用完（{self.limit}），已保存分片，可次日续传。")
            reserved = max(now, state.get("next_at", 0))
            if deadline is not None and time.monotonic() + max(0, reserved - now) >= deadline:
                raise TimeoutError(f"{self.name} 请求等待超过当前窗口截止时间")
            state.update(used=state["used"] + 1, next_at=reserved + self.interval)
            atomic_json(self.path, state)
        if reserved > now:
            time.sleep(reserved - now)
        # A different process may receive 429/403 while this reservation waits.
        # Re-read immediately before the caller can issue network traffic; never
        # let an already queued request bypass a newly persisted prohibition.
        with self.session(suffix="budget", timeout=lock_timeout()):
            state = self._read()
            blocked = max(state.get("blocked_until", 0), state.get("scopes", {}).get(scope, 0))
            if blocked > self.clock():
                raise ProviderCooldownError(self.name, blocked - self.clock())


def baostock_session(function):
    """Own the socket from before login through logout, even across processes."""

    @wraps(function)
    def wrapped(*args, **kwargs):
        import baostock.common.context as context
        import baostock.util.socketutil as transport

        interval = max(0.25, 1 / max(0.1, float(os.environ.get("TRADERHARNESS_BAOSTOCK_RPS", "2"))))
        budget = ProviderBudget("baostock", interval=interval)
        with budget.session():
            original = transport.send_msg
            exhausted = []

            def send(message):
                try:
                    budget.reserve()
                except (QuotaExceededError, ProviderCooldownError) as exc:
                    exhausted.append(exc)
                    raise
                connection = getattr(context, "default_socket", None)
                if connection is None:
                    return original(message)
                context.default_socket = DeadlineSocket(connection)
                try:
                    return original(message)
                finally:
                    context.default_socket = connection

            transport.send_msg = send
            try:
                try:
                    result = function(*args, **kwargs)
                except Exception as exc:
                    # The SDK may swallow a transport budget exception, return
                    # a network error code, then the provider raises a generic
                    # ConnectionError. Preserve the non-retryable root cause.
                    if exhausted and exhausted[0] is not exc:
                        raise exhausted[0] from exc
                    raise
                if exhausted:
                    raise exhausted[0]
                return result
            finally:
                transport.send_msg = original
                connection = getattr(context, "default_socket", None)
                if connection is not None:
                    try:
                        connection.close()
                    except OSError:
                        pass
                    context.default_socket = None

    return wrapped
