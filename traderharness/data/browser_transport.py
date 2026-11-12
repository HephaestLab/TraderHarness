"""Optional Chrome transport for the same public Sina observations.

This is client compatibility, never a second data source or an access-denial
fallback. Every request/retry is still reserved by the caller's shared gate.
Chrome owns a fresh, disposable context in one child process. The parent bounds
the complete operation, including launch and response body, and kills only that
owned process tree on deadline. No user profile or browser installation is used.
"""

from __future__ import annotations

import importlib.util
import multiprocessing
import os
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import httpx

SINA_PATH = "/cn/api/json_v2.php/CN_MarketData.getKLineData"


def _windows_owned_job(process_handle):
    """Kill this worker and all its children when its non-inherited job closes."""
    import ctypes
    from ctypes import wintypes

    class BasicLimit(ctypes.Structure):
        _fields_ = [
            ("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong),
            ("flags", wintypes.DWORD), ("minimum_ws", ctypes.c_size_t), ("maximum_ws", ctypes.c_size_t),
            ("active_processes", wintypes.DWORD), ("affinity", ctypes.c_size_t),
            ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD),
        ]

    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in ("read", "write", "other", "read_b", "write_b", "other_b")]

    class ExtendedLimit(ctypes.Structure):
        _fields_ = [
            ("basic", BasicLimit), ("io", IoCounters), ("process_memory", ctypes.c_size_t),
            ("job_memory", ctypes.c_size_t), ("peak_process_memory", ctypes.c_size_t),
            ("peak_job_memory", ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    limits = ExtendedLimit()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)) or not (
        kernel.AssignProcessToJobObject(handle, process_handle)
    ):
        error = ctypes.WinError(ctypes.get_last_error())
        kernel.CloseHandle(handle)
        raise error
    return lambda: kernel.CloseHandle(handle)


class BrowserTransportUnavailable(RuntimeError):  # noqa: N818 - capability, not supplier failure
    """Capability failed before any source navigation was attempted."""


def _allowed_target(method, url):
    target = httpx.URL(url)
    if (
        method.upper() != "GET" or target.scheme != "https" or target.host != "quotes.sina.cn"
        or target.path != SINA_PATH or target.username or target.password or target.port not in (None, 443)
    ):
        raise ValueError("Isolated Chrome transport only supports the public HTTPS Sina K-line GET endpoint")


def _timeout_seconds(value):
    if isinstance(value, httpx.Timeout):
        values = [v for v in (value.connect, value.read, value.write, value.pool) if v is not None]
        return min(values) if values else 12.0
    return max(0.01, float(12 if value is None else value))


def _browser_worker(connection, folder, max_bytes):
    # One process owns every Playwright object. There is no thread-affine object
    # crossing pipeline workers or main-thread source cleanup.
    if os.name != "nt":
        os.setsid()
    pw = browser = context = None
    try:
        # Wait until the parent has attached its kill-on-close process group.
        # Thus Chrome cannot escape if startup or a later IPC call fails.
        first_command = connection.recv()
        try:
            from playwright.sync_api import sync_playwright

            pw = sync_playwright().start()
            browser = pw.chromium.launch(channel="chrome", headless=True, timeout=10000)
            context = browser.new_context(java_script_enabled=False, accept_downloads=False, service_workers="block")
            page = context.new_page()
        except Exception as exc:
            connection.send({"error": str(exc)[:2000], "kind": "unavailable"})
            return
        state = {"target": None, "sent": 0, "received": 0, "too_large": False, "finished": False}

        def finished(request):
            if request.url == state["target"]:
                state["finished"] = True

        page.on("requestfinished", finished)

        def route_request(route):
            request = route.request
            if request.is_navigation_request() and request.url == state["target"] and state["sent"] == 0:
                state["sent"] += 1
                route.continue_()
            else:
                route.abort()

        context.route("**/*", route_request)
        cdp = context.new_cdp_session(page)
        cdp.send("Network.enable")

        def received(event):
            state["received"] += event.get("dataLength", 0)
            if state["received"] > max_bytes:
                state["too_large"] = True
                page.close()

        cdp.on("Network.dataReceived", received)
        while True:
            command = first_command if first_command is not None else connection.recv()
            first_command = None
            if command["op"] == "close":
                context.close()
                browser.close()
                pw.stop()
                context = browser = pw = None
                connection.send({"closed": True})
                return
            state.update(target=command["url"], sent=0, received=0, too_large=False, finished=False)
            try:
                remaining = max(0.01, command["deadline"] - time.monotonic())
                headers = command.get("headers", {})
                referer = headers.get("referer") or headers.get("Referer")
                response = page.goto(
                    state["target"], wait_until="commit", timeout=remaining * 1000, referer=referer,
                )
                if response is None:
                    raise ValueError("Browser navigation returned no provider response")
                # Playwright has already decompressed this exact provider body.
                response_headers = {
                    key: value for key, value in response.headers.items()
                    if key.lower() in {"content-type", "retry-after", "date", "etag", "last-modified"}
                }
                if response.status in (403, 429):
                    # A hung/oversized denial body must never erase the status
                    # and evade the caller's persistent shared cooldown.
                    Path(folder, "response.body").write_bytes(b"")
                    connection.send({
                        "status": response.status, "headers": response_headers, "url": response.url,
                        "bytes": 0, "navigation_requests": state["sent"], "version": browser.version,
                    })
                    return
                if int(response.headers.get("content-length", 0)) > max_bytes:
                    raise ValueError("Browser response exceeds payload limit")
                if not state["finished"]:
                    page.wait_for_event(
                        "requestfinished", predicate=lambda request: request.url == state["target"],
                        timeout=max(0.01, command["deadline"] - time.monotonic()) * 1000,
                    )
                body = response.body()
                if state["too_large"] or len(body) > max_bytes:
                    raise ValueError("Browser response exceeds payload limit")
                Path(folder, "response.body").write_bytes(body)
                connection.send({
                    "status": response.status, "headers": response_headers, "url": response.url,
                    "bytes": len(body), "navigation_requests": state["sent"], "version": browser.version,
                })
            except Exception as exc:
                connection.send({"error": str(exc)[:2000], "kind": "transport", "navigation_requests": state["sent"]})
                return
    except (EOFError, BrokenPipeError):
        pass
    finally:
        for resource in (context, browser):
            if resource is not None:
                try:
                    resource.close()
                except Exception:
                    pass
        if pw is not None:
            pw.stop()
        connection.close()


class IsolatedChromeBackend:
    """A serial, reusable owned browser process, with a hard total deadline."""

    def __init__(self, *, worker_target=None, max_bytes=2 * 1024 * 1024):
        self._worker_target = worker_target or _browser_worker
        self._max_bytes = max_bytes
        self._process = self._connection = self._folder = None
        self._job_close = None
        self._lock = threading.Lock()
        self.last_response = {}
        self._closed = False

    @property
    def worker_pid(self):
        return self._process.pid if self._process is not None else None

    def _start(self):
        if self._worker_target is _browser_worker and importlib.util.find_spec("playwright") is None:
            raise BrowserTransportUnavailable(
                "Optional playwright package is missing; install traderharness[browser-data]"
            )
        self._folder = tempfile.TemporaryDirectory(prefix="traderharness-chrome-")
        ctx = multiprocessing.get_context("spawn")
        self._connection, child = ctx.Pipe()
        self._process = ctx.Process(
            target=self._worker_target, args=(child, self._folder.name, self._max_bytes), daemon=True,
        )
        try:
            self._process.start()
            if os.name == "nt":
                self._job_close = _windows_owned_job(self._process.sentinel)
        except BaseException:
            if self._process.pid is None:
                self._process = None
            self._reap()
            raise
        finally:
            child.close()

    def _reap(self, *, force=False):
        process = self._process
        try:
            if process is not None:
                if force and self._job_close is not None:
                    self._job_close()
                    self._job_close = None
                try:
                    if force and process.is_alive():
                        if os.name == "nt":
                            # Exact PID belongs to our worker, never the user's browser.
                            subprocess.run(
                                ["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True,
                                timeout=3, creationflags=subprocess.CREATE_NO_WINDOW, check=False,
                            )
                        elif os.getpgid(process.pid) == process.pid:
                            os.killpg(process.pid, signal.SIGKILL)
                        else:
                            process.terminate()
                except (OSError, subprocess.TimeoutExpired):
                    # Cleanup must continue even if a platform reaper fails.
                    pass
                if process.is_alive():
                    process.kill()
                process.join(timeout=1)
                process.close()
        finally:
            if self._job_close is not None:
                self._job_close()
                self._job_close = None
            self._process = None
            if self._connection is not None:
                self._connection.close()
                self._connection = None
            if self._folder is not None:
                self._folder.cleanup()
                self._folder = None

    def request(self, method, url, **kwargs):
        _allowed_target(method, url)
        started = time.monotonic()
        timeout = _timeout_seconds(kwargs.get("timeout"))
        deadline = started + timeout
        request = httpx.Request(method, url, params=kwargs.get("params"))
        if not self._lock.acquire(timeout=timeout):
            raise httpx.TimeoutException("Chrome total deadline expired waiting for owned client", request=request)
        try:
            if self._closed:
                raise httpx.ConnectError("Chrome client is closed", request=request)
            if self._process is None:
                self._start()
            self._connection.send({
                "op": "request", "url": str(request.url), "headers": dict(kwargs.get("headers") or {}),
                "deadline": deadline,
            })
            if not self._connection.poll(max(0, deadline - time.monotonic())):
                self._reap(force=True)
                raise httpx.TimeoutException(
                    "Chrome total deadline expired; owned browser process tree reclaimed", request=request,
                )
            result = self._connection.recv()
            self.last_response = result
            if result.get("kind") == "unavailable":
                self._reap(force=True)
                raise BrowserTransportUnavailable(result["error"])
            if "error" in result:
                self._reap(force=True)
                raise httpx.ConnectError(result["error"], request=request)
            if result["status"] in (403, 429):
                # Preserve an observed rejection even if cleanup/body handoff
                # happens at the deadline. No market observation is accepted.
                response = httpx.Response(result["status"], headers=result["headers"], content=b"", request=request)
                self._reap(force=True)
                return response
            body = Path(self._folder.name, "response.body").read_bytes()
            if len(body) != result["bytes"] or len(body) > self._max_bytes:
                raise httpx.ConnectError("Browser response payload length mismatch or limit exceeded", request=request)
            if time.monotonic() > deadline:
                self._reap(force=True)
                raise httpx.TimeoutException("Chrome total deadline expired while receiving payload", request=request)
            return httpx.Response(result["status"], headers=result["headers"], content=body, request=request)
        except (EOFError, BrokenPipeError, OSError) as exc:
            self._reap(force=True)
            raise httpx.ConnectError(f"Owned Chrome worker failed: {exc}", request=request) from exc
        finally:
            self._lock.release()

    def close(self):
        with self._lock:
            self._closed = True
            if self._process is not None:
                try:
                    self._connection.send({"op": "close"})
                    if self._connection.poll(3):
                        self._connection.recv()
                except (EOFError, BrokenPipeError, OSError):
                    pass
            self._reap(force=True)


class HistoryHttpClient:
    """Select compatible transport only after a native transport failure.

    The first error is re-raised. Only a subsequent caller-reserved retry uses
    Chrome. HTTP statuses, including 403/429, never trigger that selection.
    A verified working transport is kept briefly within this client, avoiding
    a slow native probe for every security, without changing supplier limits.
    """

    def __init__(self, *, native=None, browser_factory=None, headers=None, timeout=12,
                 monotonic=time.monotonic, transport_ttl=300):
        self.native = native or httpx.Client(timeout=timeout, headers=headers)
        self._browser_factory = browser_factory or IsolatedChromeBackend
        self._browser = None
        self._browser_lock = threading.Lock()
        self._headers, self._timeout = dict(headers or {}), timeout
        self._clock, self._ttl = monotonic, transport_ttl
        self._browser_until = 0.0
        self._browser_disabled = False
        self._status = {
            "active_transport": "httpx", "native_requests": 0, "native_transport_errors": 0,
            "browser_attempts": 0, "browser_successes": 0, "browser_failures": 0,
            "browser_capability": "not_checked", "last_fallback_reason": None,
        }

    @property
    def transport_status(self):
        return dict(self._status)

    def request(self, method, url, **kwargs):
        started = time.monotonic()
        kwargs = dict(kwargs)
        kwargs["headers"] = {**self._headers, **dict(kwargs.get("headers") or {})}
        kwargs.setdefault("timeout", self._timeout)
        if not self._browser_disabled and self._clock() < self._browser_until:
            try:
                with self._browser_lock:
                    if self._browser is None:
                        self._browser = self._browser_factory()
                self._status["active_transport"] = "isolated_chrome"
                self._status["browser_attempts"] += 1
                response = self._browser.request(method, url, **kwargs)
                self._status.update(active_transport="isolated_chrome", browser_capability="available")
                if hasattr(self._browser, "last_response"):
                    self._status["last_browser_response"] = dict(self._browser.last_response)
                if 200 <= response.status_code < 300:
                    self._status["browser_successes"] += 1
                return response
            except BrowserTransportUnavailable as exc:
                self._browser_disabled = True
                self._status.update(browser_capability="unavailable", last_fallback_reason=str(exc))
                # This capability-only path has sent no source request. Keep
                # the caller's already reserved attempt for exactly one native
                # request, with only the time remaining after capability setup.
                # Navigation failures and HTTP denials never take this path.
                remaining = _timeout_seconds(kwargs["timeout"]) - (time.monotonic() - started)
                if remaining <= 0:
                    raise httpx.TimeoutException(
                        "Request deadline exhausted during optional browser capability check",
                        request=httpx.Request(method, url),
                    ) from exc
                kwargs["timeout"] = remaining
            except httpx.TransportError:
                self._status["browser_failures"] += 1
                raise
        self._status.update(active_transport="httpx")
        self._status["native_requests"] += 1
        try:
            response = self.native.request(method, url, **kwargs)
            self._browser_until = 0.0
            return response
        except httpx.TransportError as exc:
            self._status["native_transport_errors"] += 1
            self._status["last_fallback_reason"] = f"{type(exc).__name__}: {exc}"[:1000]
            if not self._browser_disabled:
                self._browser_until = self._clock() + self._ttl
            raise

    def close(self):
        try:
            self.native.close()
        finally:
            if self._browser is not None:
                self._browser.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
