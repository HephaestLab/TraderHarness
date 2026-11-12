"""Data workbench endpoints. Mutations are same-origin and loopback only."""

from __future__ import annotations

from ipaddress import ip_address
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field


class DataRange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    datasets: list[str] = Field(min_length=1, max_length=12)
    start_date: str
    end_date: str
    codes: list[str] = Field(default_factory=list, max_length=6000)


class DataPull(DataRange):
    request_id: str | None = Field(default=None, max_length=80)
    ranges: dict[str, dict[str, str]] | None = None


class LatestPull(BaseModel):
    model_config = ConfigDict(extra="forbid")
    datasets: list[str] | None = Field(default=None, min_length=1, max_length=12)
    codes: list[str] = Field(default_factory=list, max_length=6000)


def local_write(request):
    host = request.client.host if request.client else ""
    try:
        local = host == "testclient" or ip_address(host).is_loopback
    except ValueError:
        local = False
    origin = request.headers.get("origin")
    if not local or (origin and urlsplit(origin).netloc != request.headers.get("host")):
        raise HTTPException(403, "数据修改仅允许本机页面或本机 Skill 调用")


def attach_data_api(app, manager):
    def call(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/data/inventory")
    def inventory():
        return call(manager.inventory)

    @app.post("/api/data/check")
    def check(payload: DataRange):
        return call(manager.check, **payload.model_dump())

    @app.post("/api/data/plan")
    def plan(payload: DataRange):
        return call(manager.plan, **payload.model_dump())

    @app.post("/api/data/latest-plan")
    def latest(payload: LatestPull):
        return call(manager.plan_latest, **payload.model_dump())

    @app.get("/api/data/jobs")
    def jobs():
        return call(manager.list)

    @app.post("/api/data/jobs")
    def create(payload: DataPull, request: Request):
        local_write(request)
        return call(manager.create, **payload.model_dump())

    @app.get("/api/data/jobs/{job_id}")
    def job(job_id: str):
        return call(manager.get, job_id)

    @app.post("/api/data/jobs/{job_id}/cancel")
    def cancel(job_id: str, request: Request):
        local_write(request)
        return call(manager.cancel, job_id)

    @app.post("/api/data/jobs/{job_id}/retry")
    def retry(job_id: str, request: Request):
        local_write(request)
        return call(manager.retry, job_id)
