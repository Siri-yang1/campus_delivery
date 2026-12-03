"""生成演示数据库：2 号 schema + 一份可现场演示的种子数据。

为什么不用 2 号 sample.sql：
  sample.sql 只有 1 笔已经完成的样例订单，用于 SQL 对账；
  录屏需要"看板一打开就有数据、现场再走一单"，所以这里额外生成
  12 笔 08:00–10:30 的历史完成订单，把 11:00 之后留给现场操作。

种子数据完全遵守 schema 的约束：库存流水与订单明细对得上，
daily_stock.available 是"基础库存 − 已售"，不存在负库存或凭空多出的库存。

用法：python seed.py [--keep-clock]
"""

from __future__ import annotations

import argparse
import os
import sqlite3
from datetime import datetime, timedelta

from config import (
    CLOCK_FILE,
    CROSS_CAMPUS_FEE,
    DB_PATH,
    DEMO_START,
    PACKAGING_FEE,
    SAME_CAMPUS_FEE,
    SCHEMA_PATH,
)

FMT = "%Y-%m-%d %H:%M:%S"

CAMPUSES = [("E", "East Campus"), ("W", "West Campus")]

USERS = [
    ("S1001", "Zhang Wei", "STUDENT", "E"),
    ("S1002", "Li Na", "STUDENT", "W"),
    ("S1003", "Wang Lei", "STUDENT", "E"),
    ("U2001", "East Canteen Manager", "MERCHANT", "E"),
    ("U2003", "Sichuan Kitchen Manager", "MERCHANT", "W"),
    ("U2005", "Green Bowl Manager", "MERCHANT", "W"),
    ("C3001", "Courier Chen", "COURIER", "E"),
    ("C3007", "Courier Zhou", "COURIER", "W"),
    ("C3008", "Courier Wu", "COURIER", "W"),
    ("A9001", "Ops Admin", "ADMIN", "E"),
]

MERCHANTS = [
    ("M2001", "East Canteen", "E", "U2001"),
    ("M2003", "Sichuan Kitchen", "W", "U2003"),
    ("M2005", "Green Bowl", "W", "U2005"),
]

# (dish_id, merchant_id, name, price_cents, 基础库存)
DISHES = [
    ("D11", "M2001", "Two Meat One Veg Set", 1500, 120),
    ("D12", "M2001", "Braised Beef Noodles", 1200, 100),
    ("D13", "M2001", "Fresh Soy Milk", 300, 150),
    ("D01", "M2003", "Kung Pao Chicken", 2800, 100),
    ("D02", "M2003", "Steamed Rice", 200, 200),
    ("D03", "M2003", "Cola", 600, 120),
    ("D21", "M2005", "Chicken Breast Salad", 2200, 80),
    ("D22", "M2005", "Fresh Juice", 800, 80),
]

ADDRESS = {"E": "Dorm 3, East Campus", "W": "West Gate, West Campus Library"}

# 12 笔历史订单：(学生, 商家, [(菜品, 数量)])
HISTORY = [
    ("S1001", "M2001", [("D11", 1), ("D13", 1)]),
    ("S1003", "M2001", [("D12", 1)]),
    ("S1002", "M2003", [("D01", 1), ("D02", 2), ("D03", 1)]),
    ("S1001", "M2003", [("D01", 1), ("D02", 1)]),
    ("S1003", "M2005", [("D21", 1), ("D22", 1)]),
    ("S1002", "M2005", [("D21", 1)]),
    ("S1001", "M2001", [("D11", 2), ("D13", 2)]),
    ("S1003", "M2003", [("D01", 2), ("D03", 2)]),
    ("S1002", "M2003", [("D01", 1), ("D02", 1), ("D03", 1)]),
    ("S1001", "M2005", [("D21", 1), ("D22", 1)]),
    ("S1003", "M2001", [("D12", 2)]),
    ("S1002", "M2005", [("D21", 1), ("D22", 2)]),
]

DELIVERY_SPREAD = [10, 14, 19]  # 取餐→送达分钟：10/14 准点，19 延误（承诺 15）

USER_CAMPUS = {u[0]: u[3] for u in USERS}
MERCHANT_CAMPUS = {m[0]: m[2] for m in MERCHANTS}
MERCHANT_MANAGER = {m[0]: m[3] for m in MERCHANTS}
DISH_PRICE = {d[0]: d[3] for d in DISHES}
DISH_NAME = {d[0]: d[2] for d in DISHES}


def _ts(base: datetime, minutes: int = 0) -> str:
    return (base + timedelta(minutes=minutes)).strftime(FMT)


def build(reset: bool = True, keep_clock: bool = False) -> str:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    if reset and os.path.exists(DB_PATH):
        os.remove(DB_PATH)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    with open(SCHEMA_PATH, encoding="utf-8") as f:
        conn.executescript(f.read())

    conn.executemany("INSERT INTO campus VALUES (?, ?)", CAMPUSES)
    conn.executemany("INSERT INTO app_user VALUES (?, ?, ?, ?)", USERS)
    conn.executemany("INSERT INTO merchant VALUES (?, ?, ?, ?)", MERCHANTS)
    conn.executemany(
        "INSERT INTO dish(dish_id, merchant_id, name, price_cents, active) "
        "VALUES (?, ?, ?, ?, 1)",
        [(d[0], d[1], d[2], d[3]) for d in DISHES],
    )

    consumed: dict[str, int] = {d[0]: 0 for d in DISHES}
    stock_date = DEMO_START[:10]

    # 先落基础库存，inventory_event 的外键 (dish_id, stock_date) 要求它先存在；
    # 历史订单跑完后再把 available 调整为"基础库存 − 已售"。
    conn.executemany(
        "INSERT INTO daily_stock(dish_id, stock_date, available) VALUES (?, ?, ?)",
        [(d[0], stock_date, d[4]) for d in DISHES],
    )

    for i, (student, merchant, items) in enumerate(HISTORY):
        start = datetime.strptime(f"{stock_date} 08:00:00", FMT) + timedelta(minutes=i * 11)
        order_id = f"O{stock_date.replace('-', '')}-H{i + 1:02d}"
        campus = USER_CAMPUS[student]
        m_campus = MERCHANT_CAMPUS[merchant]
        cross = campus != m_campus

        created = _ts(start, 0)
        paid = _ts(start, 1)
        accepted = _ts(start, 3)
        assigned = _ts(start, 3)
        picked = _ts(start, 11)
        promised = _ts(start, 11 + 15)
        delivered = _ts(start, 11 + DELIVERY_SPREAD[i % 3])
        completed = _ts(start, 12 + DELIVERY_SPREAD[i % 3])

        conn.execute(
            "INSERT INTO orders(order_id, student_id, order_campus_id, merchant_id,"
            " address_snapshot, status, created_at, paid_at, accepted_at, completed_at,"
            " delivery_fee_cents, packaging_fee_cents)"
            " VALUES (?, ?, ?, ?, ?, 'COMPLETED', ?, ?, ?, ?, ?, ?)",
            (order_id, student, campus, merchant, ADDRESS[campus], created, paid,
             accepted, completed, CROSS_CAMPUS_FEE if cross else SAME_CAMPUS_FEE,
             PACKAGING_FEE),
        )

        for dish_id, qty in items:
            conn.execute(
                "INSERT INTO order_item VALUES (?, ?, ?, ?, ?, ?)",
                (order_id, dish_id, merchant, qty, DISH_PRICE[dish_id], DISH_NAME[dish_id]),
            )
            conn.execute(
                "INSERT INTO inventory_event(order_id, dish_id, stock_date, event_type,"
                " quantity_delta, occurred_at) VALUES (?, ?, ?, 'RESERVE', ?, ?)",
                (order_id, dish_id, stock_date, -qty, created),
            )
            consumed[dish_id] += qty

        courier = "C3001" if m_campus == "E" else ("C3007" if i % 2 == 0 else "C3008")
        conn.execute(
            "INSERT INTO delivery VALUES (?, ?, ?, ?, ?, ?)",
            (order_id, courier, assigned, picked, delivered, promised),
        )
        conn.execute(
            "INSERT INTO delivery_assignment(order_id, courier_id, assigned_at, ended_at)"
            " VALUES (?, ?, ?, ?)",
            (order_id, courier, assigned, delivered),
        )

        chain = [
            (None, "CREATED", created, student, "Order placed, stock reserved"),
            ("CREATED", "PAID", paid, student, "Payment received"),
            ("PAID", "ACCEPTED", accepted, MERCHANT_MANAGER[merchant], "Accepted by merchant"),
            ("ACCEPTED", "PICKED_UP", picked, courier, "Picked up; promised within 15 minutes"),
            ("PICKED_UP", "DELIVERED", delivered, courier, "Delivered to the pickup point"),
            ("DELIVERED", "COMPLETED", completed, student, "Receipt confirmed by student"),
        ]
        for from_s, to_s, at, actor, reason in chain:
            conn.execute(
                "INSERT INTO order_status_event(order_id, from_status, to_status,"
                " occurred_at, actor_id, reason) VALUES (?, ?, ?, ?, ?, ?)",
                (order_id, from_s, to_s, at, actor, reason),
            )

    conn.executemany(
        "UPDATE daily_stock SET available = available - ? "
        "WHERE dish_id = ? AND stock_date = ?",
        [(consumed[d[0]], d[0], stock_date) for d in DISHES],
    )

    conn.commit()
    conn.close()

    if not (keep_clock and os.path.exists(CLOCK_FILE)):
        with open(CLOCK_FILE, "w", encoding="utf-8") as f:
            f.write('{\n  "now": "%s"\n}\n' % DEMO_START)

    return DB_PATH


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep-clock", action="store_true")
    args = ap.parse_args()
    path = build(keep_clock=args.keep_clock)
    print("Demo database created:", path)
    print("Demo clock start:", DEMO_START)
    print("Next: run python run.py and open http://127.0.0.1:5000")
