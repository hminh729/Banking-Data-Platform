"""Chuỗi ngẫu nhiên tái lập và biểu lãi suất thị trường, dùng chung cho API và bộ sinh dữ liệu.

Tách riêng để seed.py và db_writer.py đặt lãi suất cho khoản vay, tiền gửi BÁM THEO đúng biểu
lãi suất mà API /interest-rates công bố: cả hai cùng gọi các hàm ở đây, cùng API_SEED nên ra
cùng con số. (Ngoài đời ngân hàng cũng đặt lãi suất quanh mặt bằng thị trường.)

Mọi giá trị được tính từ (SEED, tên chuỗi, vị trí), không lưu gì ngoài bộ nhớ đệm.
"""

from __future__ import annotations

import math
import os
import random
import threading
from datetime import date

SEED = int(os.environ.get("API_SEED", "42"))
EPOCH = date(2020, 1, 1)        # dữ liệu bắt đầu từ ngày này

PATHS: dict[str, list[float]] = {}
# Request chạy trên nhiều thread; khóa này ngăn hai thread cùng kéo dài một chuỗi
# (nếu không, phần tử bị thêm hai lần và cả chuỗi lệch đi). RLock vì cpi() gọi inflation().
LOCK = threading.RLock()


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
    with LOCK:
        path = PATHS.setdefault(name, [start])
        while len(path) <= index:
            value = path[-1] + pull * (mean - path[-1]) + vol * shock(name, len(path))
            path.append(min(max(value, low), high))
        return path[index]


def month_index(year: int, month: int) -> int:
    """Số tháng kể từ EPOCH (tháng 1/2020 là 0)."""
    return (year - EPOCH.year) * 12 + month - 1


def policy_rate(index: int) -> float:
    """Lãi suất nền (kiểu lãi suất điều hành) của tháng thứ `index`.

    Đổi theo tháng, dao động quanh 4,5%; lãi suất tiền gửi và cho vay bám theo nó.
    """
    return mean_reverting("policy", index, 0.045, 0.045, 0.15, 0.0015, 0.02, 0.09)


def deposit_rate(index: int, term_months: int) -> float:
    """Lãi suất tiền gửi (một năm) của tháng `index` ở kỳ hạn `term_months`."""
    return round(max(policy_rate(index) - 0.01 + 0.002 * math.sqrt(term_months), 0.005), 4)


def loan_rate(index: int, term_months: int) -> float:
    """Lãi suất cho vay (một năm) của tháng `index` ở kỳ hạn `term_months`."""
    return round(policy_rate(index) + 0.03 + 0.0005 * term_months / 12, 4)
