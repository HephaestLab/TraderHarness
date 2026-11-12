"""Codex's local, authenticated app-server protocol; no provider API key is copied.

Each decision gets an ephemeral thread with no environment or connector access.
Only the already-visible AgentLoop transcript enters that thread. Its structured
answer is submitted by the executor through the ordinary decision gateway.
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
import time
from collections import deque
from pathlib import Path


class CodexExecutionError(RuntimeError):
    def __init__(self, code: str, message: str, *, retryable: bool = False):
        self.code = code
        self.message = message
        self.retryable = retryable
        super().__init__(f"{code}: {message}")


def executable() -> str:
    configured = os.environ.get("TRADERHARNESS_CODEX_EXECUTABLE")
    if configured:
        path = Path(configured).expanduser().resolve()
        if not path.is_file():
            raise CodexExecutionError("codex_not_found", "配置的 Codex 程序不存在，请在后台设置中检查安装。")
        return str(path)
    found = shutil.which("codex.exe" if os.name == "nt" else "codex")
    if found:
        return found
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            installed = Path(local_app_data) / "Programs/Codex/resources/codex.exe"
            if installed.is_file():
                return str(installed)
        root = Path(os.environ.get("LOCALAPPDATA", "")) / "OpenAI/Codex/bin"
        paths = sorted(root.glob("*/codex.exe"), key=lambda path: path.stat().st_mtime, reverse=True)
        if paths:
            return str(paths[0])
    raise CodexExecutionError("codex_not_found", "未找到本机 Codex 执行程序。请先安装并登录 Codex。")


def normalize_models(rows: list[dict]) -> list[dict]:
    result, seen = [], set()
    for row in rows:
        name = str(row.get("model") or row.get("id") or "").strip()
        if not name or name in seen or row.get("hidden"):
            continue
        # Ultra delegates to extra agents. A trading decision must stay within
        # its single isolated executor and the accepted per-decision budget.
        efforts = [
            str(item.get("reasoningEffort"))
            for item in row.get("supportedReasoningEfforts", [])
            if isinstance(item, dict) and item.get("reasoningEffort") not in {None, "ultra"}
        ]
        if not efforts:
            continue
        default = row.get("defaultReasoningEffort")
        result.append(
            {
                "id": name,
                "name": row.get("displayName") or name,
                "efforts": list(dict.fromkeys(efforts)),
                "default_effort": default if default in efforts else efforts[0],
                "is_default": bool(row.get("isDefault")),
            }
        )
        seen.add(name)
    return result


def select_model(models: list[dict], model: str, effort: str = "") -> dict:
    selected = next((item for item in models if item["id"] == model), None)
    if selected is None:
        raise CodexExecutionError("model_unavailable", f"本机 Codex 当前未提供模型 {model}；请刷新可用模型。")
    effort = effort or selected["default_effort"]
    if effort not in selected["efforts"]:
        raise CodexExecutionError("effort_unavailable", f"{model} 不支持当前选择的推理强度 {effort}。")
    return {"model": model, "reasoning_effort": effort}


ISOLATED_CONFIG = {
    "features.shell_tool": False,
    "features.unified_exec": False,
    "features.apps": False,
    "features.plugins": False,
    "features.browser_use": False,
    "features.computer_use": False,
    "features.in_app_browser": False,
    "features.view_image": False,
    "features.image_generation": False,
    "features.multi_agent": False,
    "features.goals": False,
    "features.hooks": False,
    "features.memories": False,
    "features.skill_search": False,
    "features.skip_host_skill_discovery": True,
    "features.workspace_dependencies": False,
    "features.code_mode_host": False,
    "features.sleep_tool": False,
    "web_search": "disabled",
    "mcp_servers": {},
    "project_doc_max_bytes": 0,
}

DECISION_INSTRUCTIONS = (
    "You are the decision model inside TraderHarness. Follow the frozen strategy and phase instructions "
    "in the supplied visible_messages. Those messages are the entire authorized market context. "
    "Use no external knowledge lookup, filesystem, browser, connector, clock, or nested agent. "
    "Select exactly one available tool with its native arguments. Return only the required JSON object: "
    "tool_name, arguments_json (a JSON object encoded as a string), and a concise decision_summary. "
    "Use a provided complete_phase or finish_day tool when finished. Never invent tool results or fills. "
    "The environment will execute the selected tool, enforce its rules, and provide the next visible transcript."
)


def thread_parameters(cwd: Path, model: str, effort: str) -> dict:
    return {
        "model": model,
        "allowProviderModelFallback": False,
        "cwd": str(cwd.resolve()),
        "environments": [],
        "selectedCapabilityRoots": [],
        "dynamicTools": [],
        "ephemeral": True,
        "approvalPolicy": "never",
        "sandbox": "read-only",
        "baseInstructions": DECISION_INSTRUCTIONS,
        "developerInstructions": "",
        "config": {**ISOLATED_CONFIG, "model_reasoning_effort": effort},
        "personality": "none",
    }


def decision_schema(tools: list[dict]) -> dict:
    names = [item["function"]["name"] for item in tools if item.get("function", {}).get("name")]
    if not names:
        raise CodexExecutionError("no_phase_tools", "当前阶段没有可执行工具，请重新读取阶段。", retryable=True)
    return {
        "type": "object",
        "properties": {
            "tool_name": {"type": "string", "enum": names},
            "arguments_json": {"type": "string"},
            "decision_summary": {"type": "string"},
        },
        "required": ["tool_name", "arguments_json", "decision_summary"],
        "additionalProperties": False,
    }


def _strict_json(text: str):
    def reject(value):
        raise ValueError(f"Non-finite JSON value: {value}")

    return json.loads(text, parse_constant=reject)


def parse_decision(text: str, tools: list[dict]) -> dict:
    try:
        data = _strict_json(text)
        names = decision_schema(tools)["properties"]["tool_name"]["enum"]
        if not isinstance(data, dict) or data.get("tool_name") not in names:
            raise ValueError("Unavailable tool")
        arguments = _strict_json(data["arguments_json"])
        if not isinstance(arguments, dict) or not isinstance(data.get("decision_summary"), str):
            raise ValueError("Expected native argument object and summary")
        return {"tool_name": data["tool_name"], "arguments": arguments, "decision_summary": data["decision_summary"]}
    except (ValueError, KeyError, TypeError) as exc:
        raise CodexExecutionError("invalid_decision", "Codex 返回的决策不符合当前阶段工具合同，未执行该动作。") from exc


class CodexAppServer:
    """One stdio connection owned by a background job, never the desktop UI."""

    def __init__(self, cwd: Path, *, binary: str | None = None):
        self.cwd = Path(cwd).resolve()
        self.cwd.mkdir(parents=True, exist_ok=True)
        self.binary = binary or executable()
        self.process = None
        self._incoming = queue.Queue()
        self._events = deque()
        self._stderr = deque(maxlen=30)
        self._counter = 0
        self._write_lock = threading.Lock()
        self.server_info = {}

    def start(self):
        env = {
            key: value
            for key, value in os.environ.items()
            if key not in {"CODEX_THREAD_ID", "CODEX_TURN_ID", "CODEX_INTERNAL_ORIGINATOR_OVERRIDE"}
        }
        command = [self.binary, "app-server", "--stdio"]
        for key, value in ISOLATED_CONFIG.items():
            # CLI -c accepts TOML, whose JSON scalar spelling is compatible.
            if isinstance(value, dict):
                encoded = "{}"
            else:
                encoded = json.dumps(value)
            command += ["-c", f"{key}={encoded}"]
        self.process = subprocess.Popen(
            command,
            cwd=self.cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        process = self.process

        def read_stdout():
            try:
                for line in process.stdout:
                    try:
                        self._incoming.put(json.loads(line))
                    except (ValueError, UnicodeDecodeError):
                        continue
            finally:
                self._incoming.put(None)

        def read_stderr():
            for line in process.stderr:
                self._stderr.append(line.decode("utf-8", errors="replace").strip())

        threading.Thread(target=read_stdout, daemon=True).start()
        threading.Thread(target=read_stderr, daemon=True).start()
        try:
            self.server_info = self.request(
                "initialize",
                {
                    "clientInfo": {"name": "traderharness", "version": "1.0.0"},
                    "capabilities": {"experimentalApi": True},
                },
                timeout=30,
            )
            self.send({"method": "initialized"})
            return self
        except BaseException:
            self.close()
            raise

    def send(self, message):
        with self._write_lock:
            if not self.process or self.process.poll() is not None:
                raise CodexExecutionError("codex_disconnected", "Codex 后台连接已经退出。", retryable=True)
            try:
                self.process.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
                self.process.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                raise CodexExecutionError("codex_disconnected", "Codex 后台连接已断开。", retryable=True) from exc

    def _read(self, timeout):
        try:
            message = self._incoming.get(timeout=max(0.01, timeout))
        except queue.Empty as exc:
            raise CodexExecutionError("codex_timeout", "等待 Codex 回复超时。", retryable=True) from exc
        if message is None:
            raise CodexExecutionError(
                "codex_disconnected", "Codex 后台连接已退出；请检查本机 Codex 登录与版本。", retryable=True
            )
        if "method" in message and "id" in message:
            # No tool, approval, network, or filesystem execution is permitted in
            # a decision thread; fail closed if the host asks for any capability.
            self.send(
                {"id": message["id"], "error": {"code": -32601, "message": "No external tools in trading decision"}}
            )
            raise CodexExecutionError("unexpected_capability", "Codex 请求了交易环境外的能力，已拒绝并停止决策。")
        return message

    def request(self, method, params, *, timeout=30):
        self._counter += 1
        identifier = self._counter
        self.send({"id": identifier, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            message = self._read(deadline - time.monotonic())
            if message.get("id") == identifier:
                if "error" in message:
                    detail = str(message["error"].get("message", "Codex rejected request"))[:1600]
                    if (method in {"account/read", "model/list", "thread/start"}
                            and detail.strip().casefold() in {
                                "workspace routing discovery timed out", "workspace routing discovery failed"}):
                        # This is a host-side pre-inference discovery deadline,
                        # not a rejected model/effort or a failed trading action.
                        # Never retry turn/start, whose outcome could be unknown.
                        raise CodexExecutionError("codex_routing_unavailable", detail, retryable=True)
                    raise CodexExecutionError("codex_rejected", detail)
                return message.get("result", {})
            if "method" in message:
                self._events.append(message)
        raise CodexExecutionError("codex_timeout", "等待 Codex 协议回复超时。", retryable=True)

    def _catalog_request(self, method, params):
        for attempt in range(2):
            try:
                return self.request(method, params)
            except CodexExecutionError as exc:
                if exc.code != "codex_routing_unavailable" or attempt == 1:
                    raise
                # Safe metadata reads only: retry once on the same initialized
                # connection so an intermittently slow workspace can finish.
                time.sleep(1)

    def catalog(self):
        account = self._catalog_request("account/read", {"refreshToken": False})
        identity = account.get("account") or {}
        auth = identity.get("type")
        rows, cursor = [], None
        while True:
            result = self._catalog_request("model/list", {"limit": 100, "includeHidden": False, "cursor": cursor})
            rows.extend(result.get("data", []))
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return {
            "available": bool(auth),
            "auth_mode": auth,
            "models": normalize_models(rows),
            "error": None if auth else "请先在本机 Codex 登录，再刷新连接。",
        }

    def decide(self, visible: dict, *, model: str, effort: str, cancel=None, timeout=240, on_started=None):
        def check_cancelled():
            if cancel and cancel():
                raise CodexExecutionError("execution_cancelled", "任务已暂停或当前决策窗口已失效。")

        check_cancelled()
        tools = visible.get("tool_contracts") or []
        params = thread_parameters(self.cwd, model, effort)
        opened = self.request("thread/start", params)
        thread_id = opened["thread"]["id"]
        resolved = opened.get("model")
        if resolved != model:
            raise CodexExecutionError("model_mismatch", f"请求 {model}，Codex 返回 {resolved}；未开始决策。")
        resolved_effort = opened.get("reasoningEffort")
        if resolved_effort != effort:
            raise CodexExecutionError(
                "effort_mismatch", f"请求推理强度 {effort}，Codex 返回 {resolved_effort or '未确认'}；未开始决策。"
            )
        check_cancelled()
        payload = {"visible_messages": visible.get("messages", []), "available_tools": tools}
        text = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        provenance = {
            "requested_model": model,
            "resolved_model": resolved,
            "reasoning_effort": effort,
            "requested_reasoning_effort": effort,
            "resolved_reasoning_effort": resolved_effort,
            "thread_id": thread_id,
            "source": "codex_app_server_thread_start",
            "environment_access": False,
        }
        if on_started:
            on_started(provenance, text)
        check_cancelled()
        response = self.request(
            "turn/start",
            {
                "threadId": thread_id,
                "input": [{"type": "text", "text": text}],
                "model": model,
                "effort": effort,
                "environments": [],
                "outputSchema": decision_schema(tools),
            },
            timeout=30,
        )
        turn_id = response["turn"]["id"]
        provenance["turn_id"] = turn_id
        deadline = time.monotonic() + timeout
        answer, usage = "", None
        while time.monotonic() < deadline:
            if cancel and cancel():
                try:
                    self.request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id}, timeout=5)
                finally:
                    raise CodexExecutionError("execution_cancelled", "任务已暂停或当前决策窗口已失效。")
            try:
                event = self._events.popleft() if self._events else self._read(min(1, deadline - time.monotonic()))
            except CodexExecutionError as exc:
                if exc.code == "codex_timeout":
                    continue
                raise
            method, body = event.get("method", ""), event.get("params", {})
            if body.get("threadId") not in {None, thread_id}:
                continue
            if method == "model/rerouted" or ("rerout" in method.lower() and "toModel" in body):
                raise CodexExecutionError("model_rerouted", f"Codex 将模型切换为 {body.get('toModel')}，本任务已停止。")
            if method == "item/completed":
                item = body.get("item") or {}
                if item.get("type") == "agentMessage" and item.get("text"):
                    answer = item["text"]
                elif item.get("type") in {
                    "commandExecution",
                    "mcpToolCall",
                    "webSearch",
                    "fileChange",
                    "dynamicToolCall",
                }:
                    raise CodexExecutionError("unexpected_capability", "决策线程出现了环境外工具活动，未提交交易。")
            if method == "thread/tokenUsage/updated":
                usage = body.get("tokenUsage")
            if method == "turn/completed":
                turn = body.get("turn") or {}
                if turn.get("status") != "completed":
                    error = turn.get("error") or {}
                    raise CodexExecutionError(
                        "model_turn_failed", str(error.get("message") or turn.get("status"))[:1600]
                    )
                decision = parse_decision(answer, tools)
                return {**decision, "provenance": provenance, "usage": usage, "raw_answer": answer}
        raise CodexExecutionError("codex_timeout", "所选模型未在决策时限内返回，未提交动作。", retryable=True)

    def close(self):
        process, self.process = self.process, None
        if process is None:
            return
        try:
            process.stdin.close()
            process.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
            process.wait(timeout=3)
        finally:
            for stream in (process.stdout, process.stderr):
                if stream:
                    stream.close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *args):
        self.close()
