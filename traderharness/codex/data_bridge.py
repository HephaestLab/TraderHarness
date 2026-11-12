"""Use exactly the same persisted data jobs from Codex and the WebUI."""

from typing import Any

from traderharness.data.management import DataManagement
from traderharness.paths import dataset_dir


class DataOperations:
    def get_data_inventory(self) -> dict[str, Any]:
        return DataManagement(dataset_dir()).inventory()

    def check_data_coverage(
        self, *, datasets: list[str], start_date: str, end_date: str, codes: list[str] | None = None
    ) -> dict[str, Any]:
        return DataManagement(dataset_dir()).check(datasets, start_date, end_date, codes)

    def plan_data_pull(
        self, *, datasets: list[str], start_date: str, end_date: str, codes: list[str] | None = None
    ) -> dict[str, Any]:
        return DataManagement(dataset_dir()).plan(datasets, start_date, end_date, codes)

    def start_data_pull(
        self,
        *,
        datasets: list[str],
        start_date: str,
        end_date: str,
        codes: list[str] | None = None,
        request_id: str | None = None,
        ranges: dict[str, dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        return DataManagement(dataset_dir()).create(datasets, start_date, end_date, codes, request_id, ranges)

    def plan_latest_data_pull(
        self, *, datasets: list[str] | None = None, codes: list[str] | None = None
    ) -> dict[str, Any]:
        return DataManagement(dataset_dir()).plan_latest(datasets, codes)

    def list_data_jobs(self) -> dict[str, Any]:
        return {"jobs": DataManagement(dataset_dir()).list()}

    def get_data_job(self, *, job_id: str) -> dict[str, Any]:
        return DataManagement(dataset_dir()).get(job_id)

    def control_data_job(self, *, job_id: str, action: str) -> dict[str, Any]:
        manager = DataManagement(dataset_dir())
        if action == "cancel":
            return manager.cancel(job_id)
        if action == "retry":
            return manager.retry(job_id)
        raise ValueError("action 只能是 cancel 或 retry")
