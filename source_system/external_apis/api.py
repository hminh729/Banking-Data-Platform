"""API dịch vụ bên ngoài giả lập: tỷ giá, lãi suất và chỉ số kinh tế.

Chạy:
    uv run uvicorn api:app --app-dir source_system/external_apis --port 8000
    # xem tài liệu tự sinh tại http://localhost:8000/docs

Cách sinh dữ liệu: API KHÔNG lưu gì và không có vòng lặp nền. Mỗi giá trị được
tính ra từ (seed, tên chuỗi, thời điểm), nên hỏi cùng một thời điểm luôn ra cùng
một kết quả. Nhờ vậy chạy lại (backfill) cho kết quả giống hệt lần trước.

Biến môi trường:
    API_SEED        hạt giống ngẫu nhiên, mặc định 42
    API_ERROR_RATE  tỷ lệ request bị lỗi giả (429 hoặc 500), mặc định 0.03
"""

from __future__ import annotations

import math
import os
import random
import threading
from datetime import date, datetime, timedelta, timezone

from fastapi import Depends, FastAPI, HTTPException, Query, Response
from pydantic import BaseModel

SEED = int(os.environ.get("API_SEED", "42"))
ERROR_RATE = float(os.environ.get("API_ERROR_RATE", "0.03"))
EPOCH = date(2020, 1, 1)        # dữ liệu bắt đầu từ ngày này
BASE_CURRENCY = "VND"

# Tỷ giá gốc (VND cho 1 đơn vị ngoại tệ), độ biến động mỗi ngày và chênh lệch mua bán.
CURRENCIES = {
    "USD": (25_400, 0.002, 0.004), "EUR": (29_500, 0.004, 0.006),
    "JPY": (165, 0.005, 0.008), "GBP": (34_500, 0.004, 0.006),
    "CNY": (3_500, 0.002, 0.008), "SGD": (19_000, 0.003, 0.006),
    "AUD": (16_500, 0.005, 0.007), "KRW": (18, 0.005, 0.010),
    "THB": (740, 0.004, 0.010),
}
DEPOSIT_TERMS = [1, 3, 6, 12, 24]
LOAN_TERMS = [12, 24, 36, 60, 120, 240]

app = FastAPI(title="FinBank external services (simulated)")


# ---------------------------------------------------------------- lỗi giả lập

def maybe_fail(response: Response) -> None:
    """Thỉnh thoảng trả lỗi 429 hoặc 500, để pipeline phải tập retry.

    Gắn vào mọi endpoint dữ liệu (trừ /health) như một dependency.
    """
    if random.random() >= ERROR_RATE:
        return
    if random.random() < 0.5:
        raise HTTPException(429, "rate limit exceeded", headers={"Retry-After": "2"})
    raise HTTPException(500, "internal error (simulated)")


# ------------------------------------------------- công cụ sinh chuỗi ngẫu nhiên

_paths: dict[str, list[float]] = {}
# Request chạy trên nhiều thread; khóa này ngăn hai thread cùng kéo dài một chuỗi
# (nếu không, phần tử bị thêm hai lần và cả chuỗi lệch đi). RLock vì cpi() gọi inflation().
_lock = threading.RLock()


def shock(name: str, index: int) -> float:
    """Số ngẫu nhiên chuẩn (trung bình 0) cho chuỗi `name` tại vị trí `index`.

    Cùng (SEED, name, index) luôn ra cùng một số: đây là nền tảng của tính
    tái lập.
    """
    return random.Random(f"{SEED}|{name}|{index}").gauss(0, 1)


def mean_reverting(name: str, index: int, start: float, mean: float, pull: float,
                   vol: float, low: float, high: float) -> float:
    """Giá trị của chuỗi `name` ở vị trí `index`: bước ngẫu nhiên bị kéo về `mean`.

    Mỗi bước: giá trị mới = giá trị cũ + pull * (mean - giá trị cũ) + vol * nhiễu.
    Kết quả được nhớ lại, nên lần gọi sau chỉ tính thêm các bước còn thiếu.
    """
    with _lock:
        path = _paths.setdefault(name, [start])
        while len(path) <= index:
            value = path[-1] + pull * (mean - path[-1]) + vol * shock(name, len(path))
            path.append(min(max(value, low), high))
        return path[index]


def day_index(day: date) -> int:
    """Số ngày kể từ EPOCH."""
    return (day - EPOCH).days


def month_index(year: int, month: int) -> int:
    """Số tháng kể từ EPOCH (tháng 1/2020 là 0)."""
    return (year - EPOCH.year) * 12 + month - 1


def to_utc(value: datetime | None) -> datetime:
    """Đổi về UTC; không truyền thì lấy giờ hiện tại, thiếu múi giờ thì coi là UTC."""
    if value is None:
        return datetime.now(timezone.utc)
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def check_range(moment: datetime, what: str) -> None:
    """Từ chối thời điểm trước EPOCH hoặc ở tương lai (chưa có dữ liệu)."""
    if moment.date() < EPOCH:
        raise HTTPException(422, f"{what} must be on or after {EPOCH}")
    if moment > datetime.now(timezone.utc) + timedelta(minutes=1):
        raise HTTPException(422, f"{what} is in the future")


# ------------------------------------------------------------------- tỷ giá

class FxRate(BaseModel):
    """Tỷ giá của một ngoại tệ."""

    currency: str
    buy: float      # giá ngân hàng mua vào (VND)
    sell: float     # giá ngân hàng bán ra (VND)


class FxResponse(BaseModel):
    """Kết quả của /fx-rates: thời điểm, đồng tiền gốc và danh sách tỷ giá."""

    as_of: datetime
    base: str
    rates: list[FxRate]


def fx_mid(currency: str, moment: datetime) -> float:
    """Tỷ giá trung bình của một ngoại tệ tại một thời điểm.

    Giá cuối mỗi ngày là một bước đi ngẫu nhiên bị kéo về mức gốc. Trong ngày,
    giá nội suy giữa hôm nay và ngày mai, cộng thêm nhiễu nhỏ theo giờ.
    """
    base, vol, _ = CURRENCIES[currency]
    index = day_index(moment.date())

    def at_day(i: int) -> float:
        """Tỷ giá trung bình vào cuối ngày thứ `i` kể từ EPOCH."""
        return base * math.exp(mean_reverting(f"fx:{currency}", i, 0.0, 0.0, 0.01, vol, -0.15, 0.15))

    fraction = (moment.hour * 3600 + moment.minute * 60 + moment.second) / 86_400
    daily = at_day(index) * (1 - fraction) + at_day(index + 1) * fraction
    hourly_noise = shock(f"fxh:{currency}", index * 24 + moment.hour)
    return daily * math.exp(0.0005 * hourly_noise)


@app.get("/fx-rates", response_model=FxResponse, dependencies=[Depends(maybe_fail)])
def fx_rates(
    at: datetime | None = Query(None, description="Thời điểm cần tỷ giá (ISO 8601). Mặc định: bây giờ."),
    currency: str | None = Query(None, description="Chỉ lấy một ngoại tệ, ví dụ USD."),
) -> FxResponse:
    """Tỷ giá mua và bán của các ngoại tệ so với VND tại thời điểm `at`."""
    moment = to_utc(at)
    check_range(moment, "at")
    wanted = [currency.upper()] if currency else list(CURRENCIES)
    unknown = [c for c in wanted if c not in CURRENCIES]
    if unknown:
        raise HTTPException(404, f"unknown currency: {unknown[0]}")

    rates = []
    for code in wanted:
        mid, spread = fx_mid(code, moment), CURRENCIES[code][2]
        rates.append(FxRate(currency=code, buy=round(mid * (1 - spread / 2), 2),
                            sell=round(mid * (1 + spread / 2), 2)))
    return FxResponse(as_of=moment, base=BASE_CURRENCY, rates=rates)


# ------------------------------------------------------------------ lãi suất

class InterestRate(BaseModel):
    """Lãi suất của một sản phẩm ở một kỳ hạn."""

    product: str        # DEPOSIT (tiền gửi) hoặc LOAN (cho vay)
    term_months: int
    rate: float         # lãi suất một năm, 0.055 nghĩa là 5,5%


class InterestResponse(BaseModel):
    """Kết quả của /interest-rates: ngày áp dụng và biểu lãi suất."""

    date: date
    rates: list[InterestRate]


def policy_rate(index: int) -> float:
    """Lãi suất nền (kiểu lãi suất điều hành) của tháng thứ `index`.

    Đổi theo tháng, dao động quanh 4,5%; lãi suất tiền gửi và cho vay bám theo nó.
    """
    return mean_reverting("policy", index, 0.045, 0.045, 0.15, 0.0015, 0.02, 0.09)


@app.get("/interest-rates", response_model=InterestResponse, dependencies=[Depends(maybe_fail)])
def interest_rates(
    on: date | None = Query(None, alias="date", description="Ngày áp dụng (YYYY-MM-DD). Mặc định: hôm nay."),
) -> InterestResponse:
    """Biểu lãi suất tiền gửi và cho vay theo kỳ hạn, có hiệu lực trong tháng chứa `date`."""
    day = on or datetime.now(timezone.utc).date()
    check_range(datetime(day.year, day.month, day.day, tzinfo=timezone.utc), "date")
    base = policy_rate(month_index(day.year, day.month))

    rates = [InterestRate(product="DEPOSIT", term_months=term,
                          rate=round(max(base - 0.01 + 0.002 * math.sqrt(term), 0.005), 4))
             for term in DEPOSIT_TERMS]
    rates += [InterestRate(product="LOAN", term_months=term,
                           rate=round(base + 0.03 + 0.0005 * term / 12, 4))
              for term in LOAN_TERMS]
    return InterestResponse(date=day, rates=rates)


# -------------------------------------------------------------------- vĩ mô

class MacroResponse(BaseModel):
    """Kết quả của /macro-indicators. Các tỷ lệ đều là số thập phân (0.035 = 3,5%)."""

    month: str
    cpi: float                  # chỉ số giá tiêu dùng, tháng 1/2020 = 100
    cpi_yoy: float | None       # lạm phát so với cùng kỳ năm trước (null nếu chưa đủ 12 tháng)
    gdp_growth: float           # tăng trưởng GDP của quý chứa tháng này
    unemployment_rate: float


def inflation(index: int) -> float:
    """Lạm phát quy năm của tháng thứ `index`, dao động quanh 3,5%."""
    return mean_reverting("inflation", index, 0.035, 0.035, 0.1, 0.002, -0.01, 0.12)


def cpi(index: int) -> float:
    """Chỉ số CPI của tháng thứ `index`: tháng trước nhân với (1 + lạm phát / 12)."""
    with _lock:
        path = _paths.setdefault("cpi", [100.0])
        while len(path) <= index:
            path.append(path[-1] * (1 + inflation(len(path)) / 12))
        return path[index]


@app.get("/macro-indicators", response_model=MacroResponse, dependencies=[Depends(maybe_fail)])
def macro_indicators(
    month: str = Query(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$", description="Tháng cần lấy, dạng YYYY-MM."),
) -> MacroResponse:
    """Chỉ số kinh tế vĩ mô của một tháng.

    Chỉ số được công bố sau khi tháng kết thúc, nên tháng hiện tại và tương lai
    trả 404, giống dữ liệu thật.
    """
    year, number = int(month[:4]), int(month[5:])
    index = month_index(year, number)
    today = datetime.now(timezone.utc).date()
    if index < 0:
        raise HTTPException(422, f"month must be on or after {EPOCH:%Y-%m}")
    if index >= month_index(today.year, today.month):
        raise HTTPException(404, "not published yet")

    quarter = index // 3
    return MacroResponse(
        month=month,
        cpi=round(cpi(index), 2),
        cpi_yoy=round(cpi(index) / cpi(index - 12) - 1, 4) if index >= 12 else None,
        gdp_growth=round(mean_reverting("gdp", quarter, 0.06, 0.06, 0.3, 0.008, -0.02, 0.10), 4),
        unemployment_rate=round(mean_reverting("unemployment", index, 0.023, 0.023, 0.1, 0.0005, 0.01, 0.06), 4),
    )


@app.get("/health")
def health() -> dict[str, str]:
    """Kiểm tra API còn sống. Không bao giờ bị lỗi giả."""
    return {"status": "ok"}
