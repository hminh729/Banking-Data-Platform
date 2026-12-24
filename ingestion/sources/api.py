"""LẤY DỮ LIỆU từ API: mỗi ngày hoặc mỗi tháng một lần gọi, lưu nguyên JSON nhận được.

runner.py gọi extract():
    periods()  tính các ngày (date) hoặc tháng (month) còn thiếu kể từ checkpoint
    fetch()    gọi API cho một kỳ; lỗi tạm thời thì chờ rồi thử lại

Kỳ nào lưu xong thì checkpoint = kỳ đó.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta, timezone

import httpx

from ingestion.common.config import Dataset
from ingestion.common.runner import Batch

log = logging.getLogger("ingestion")
MAX_WAIT_SECONDS = 60


def client(base_url: str, dataset: Dataset) -> httpx.Client:
    return httpx.Client(base_url=base_url, timeout=dataset.options["timeout_seconds"])


def extract(http: httpx.Client, dataset: Dataset, checkpoint: dict | None,
            today: date | None = None, sleep: Callable[[float], None] = time.sleep
            ) -> Iterator[Batch]:
    today = today or datetime.now(timezone.utc).date()
    last = (checkpoint or {}).get("last")
    for period, batch in _pull(http, dataset, periods(dataset, last, today), sleep):
        batch.checkpoint = {"last": period}
        yield batch


def backfill(http: httpx.Client, dataset: Dataset, start: date, end: date,
             today: date | None = None, sleep: Callable[[float], None] = time.sleep
             ) -> Iterator[Batch]:
    """Gọi lại API cho mọi ngày (hoặc tháng) trong [start, end]. Không đụng checkpoint."""
    end = min(end, today or datetime.now(timezone.utc).date())
    for _, batch in _pull(http, dataset, periods_between(dataset, start, end), sleep):
        yield batch


def _pull(http: httpx.Client, dataset: Dataset, wanted: list[str],
          sleep: Callable[[float], None]) -> Iterator[tuple[str, Batch]]:
    """Gọi từng kỳ; trả (kỳ, batch chưa có checkpoint)."""
    for period in wanted:
        # "{day}T00:00:00Z" -> "2026-12-24T00:00:00Z"; "{month}-01" -> "2026-12-01"
        value = dataset.options["value"].format(day=period, month=period)
        response = fetch(http, dataset, {dataset.options["param"]: value}, sleep)
        if response is None:        # chưa công bố: dừng
            log.info("%s: %s chưa công bố", dataset.id, period)
            return
        payload = response.json()
        rows = len(payload["rates"]) if "rates" in payload else 1
        # thư mục dt= là ngày của dữ liệu; kỳ theo tháng dùng ngày đầu tháng
        day = date.fromisoformat(period if len(period) == 10 else f"{period}-01")
        yield period, Batch(response.content, rows, "json", None, data_date=day)


def periods_between(dataset: Dataset, start: date, end: date) -> list[str]:
    """Các ngày, hoặc các tháng có ít nhất một ngày, trong [start, end]."""
    if start > end:
        return []
    if dataset.method == "month":
        first, last = start.year * 12 + start.month - 1, end.year * 12 + end.month - 1
        return [f"{m // 12:04d}-{m % 12 + 1:02d}" for m in range(first, last + 1)]
    return [(start + timedelta(days=n)).isoformat() for n in range((end - start).days + 1)]


def periods(dataset: Dataset, last: str | None, today: date) -> list[str]:
    """Các kỳ cần lấy. Chưa lấy lần nào thì bắt đầu từ history_months tháng trước.

    date  -> ["2026-12-23", "2026-12-24"]
    month -> ["2026-11", "2026-12"]"""
    start_month = today.year * 12 + today.month - 1 - dataset.options["history_months"]
    year, month = divmod(start_month, 12)
    if dataset.method == "month":
        end = today.year * 12 + today.month - 1
        if last:
            start_month = int(last[:4]) * 12 + int(last[5:])      # tháng sau tháng cuối
        return [f"{m // 12:04d}-{m % 12 + 1:02d}" for m in range(start_month, end + 1)]
    if last:
        start = date.fromisoformat(last) + timedelta(days=1)
    else:
        start = date(year, month + 1, min(today.day, 28))
    return [(start + timedelta(days=n)).isoformat() for n in range((today - start).days + 1)]


def fetch(http: httpx.Client, dataset: Dataset, params: dict,
          sleep: Callable[[float], None]) -> httpx.Response | None:
    """Gọi một lần, thử lại khi timeout, mất kết nối, 429 hoặc 5xx.

    Chờ tăng dần 1, 2, 4... giây cộng một chút ngẫu nhiên; máy chủ gửi Retry-After thì chờ ít
    nhất chừng đó. Trả None nếu 404 ở bộ dữ liệu có wait_on_404. Lỗi khác báo ngay."""
    attempts = dataset.options["max_attempts"]
    for attempt in range(1, attempts + 1):
        retry_after = 0.0
        try:
            response = http.get(dataset.options["endpoint"], params=params)
            if response.status_code == 404 and dataset.options.get("wait_on_404"):
                return None
            if response.status_code != 429 and response.status_code < 500:
                response.raise_for_status()
                return response
            problem = f"HTTP {response.status_code}"
            header = response.headers.get("Retry-After", "")
            retry_after = float(header) if header.isdigit() else 0.0
        except httpx.TransportError as error:      # gồm cả timeout
            response, problem = None, type(error).__name__
            if attempt == attempts:
                raise
        if attempt == attempts:
            response.raise_for_status()
        wait = max(retry_after, min(2 ** (attempt - 1), MAX_WAIT_SECONDS) + random.random())
        log.warning("%s: %s, thử lại lần %d sau %.1f giây",
                    dataset.id, problem, attempt + 1, wait)
        sleep(wait)
