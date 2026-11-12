"""Local UI controls for the independent Codex executor."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field


class ModelSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(min_length=1, max_length=150)
    reasoning_effort: str = Field(min_length=1, max_length=20)


class BackgroundRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_ids: list[str] = Field(min_length=1, max_length=8)
    models: dict[str, ModelSelection]
    start_date: str
    end_date: str
    initial_cash: int = Field(default=1_000_000, gt=0)
    max_decision_calls: int = Field(default=150, ge=1, le=100_000)
    max_trading_days: int = Field(default=20, ge=1, le=2520)
    mask_dates: bool = True
    mask_entities: bool = True
    entity_mask_seed: int = 42
    request_id: str = Field(min_length=1, max_length=200)


class ToggleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool


class PaperRecoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


def attach_executor_api(app, manager, *, service=None):
    def local_request(request: Request):
        from traderharness.server.app import _require_loopback

        _require_loopback(request)
        origin = request.headers.get("origin")
        if origin is not None and origin != str(request.base_url).rstrip("/"):
            raise HTTPException(403, "请从本地工作台操作后台执行器")

    router = APIRouter(prefix="/api/executor", dependencies=[Depends(local_request)])

    def executor():
        if service is not None:
            return service
        if manager is None or not hasattr(manager, "executor"):
            raise HTTPException(409, "请通过 TraderHarness Skill 启动 Codex 工作台，再使用后台执行。")
        return manager.executor

    def invoke(method, *args, **kwargs):
        try:
            return method(*args, **kwargs)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except (RuntimeError, ValueError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.get("/models")
    def models(refresh: bool = False):
        return invoke(executor().models, refresh=refresh)

    @router.get("/status")
    def status():
        return invoke(executor().status)

    @router.get("/paper/{account_id}/recovery")
    def paper_recovery_preview(account_id: str):
        return invoke(executor().paper_recovery, account_id)

    @router.post("/paper/{account_id}/recovery")
    def accept_paper_recovery(account_id: str, request: PaperRecoveryRequest):
        return invoke(executor().paper_recovery, account_id, apply=True, expected_digest=request.expected_digest)

    @router.post("/backtests", status_code=202)
    def start_backtest(request: BackgroundRunRequest):
        return invoke(executor().start_backtest, **request.model_dump())

    @router.post("/jobs/{job_id}/{action}", status_code=202)
    def control(job_id: str, action: Literal["pause", "resume", "cancel"]):
        return invoke(executor().control, job_id, action)

    @router.post("/start", status_code=202)
    def start():
        return invoke(executor().launcher)

    @router.post("/stop", status_code=202)
    def stop():
        return invoke(executor().stop)

    @router.put("/startup")
    def startup(request: ToggleRequest):
        from traderharness.codex.background import configure_startup

        executor()
        return invoke(configure_startup, request.enabled)

    @router.put("/notifications/settings")
    def notification_settings(request: ToggleRequest):
        return invoke(executor().store.save_settings, desktop_notifications=request.enabled)

    @router.post("/notifications/{notice_id}/read")
    def read_notice(notice_id: str):
        invoke(executor().store.acknowledge, notice_id)
        return {"success": True}

    @router.post("/notifications/test")
    def test_notice():
        import uuid

        from traderharness.codex.system_notifications import notify

        notice = executor().store.notify(
            uuid.uuid4().hex,
            title="TraderHarness 通知测试",
            message="后台执行遇到中断时，会在这里提示你。",
            severity="info",
        )
        result = invoke(notify, notice["title"], notice["message"])
        return {"notice": notice, "delivery": result}

    app.include_router(router)
