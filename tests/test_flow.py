"""服务层流程测试：不启 Web，直接在内存库上跑状态机。

    python -m unittest discover -s tests -v

覆盖：下单扣库存、库存不足回滚、取消恢复、接单建档、派单/改派、
取餐固化承诺、延误判定、送达后才能确认、支付超时自动取消。
"""

import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import SCHEMA_PATH  # noqa: E402
from core.delivery_service import DeliveryError, DeliveryService  # noqa: E402
from core.order_inventory_service import (  # noqa: E402
    InsufficientStockError,
    OrderInventoryService,
    OrderItemInput,
)

BASE = "2026-12-04 11:00:00"


def ts(minutes: int) -> str:
    from datetime import datetime, timedelta

    fmt = "%Y-%m-%d %H:%M:%S"
    return (datetime.strptime(BASE, fmt) + timedelta(minutes=minutes)).strftime(fmt)


class BaseCase(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        with open(SCHEMA_PATH, encoding="utf-8") as f:
            self.conn.executescript(f.read())
        self.conn.executescript(
            """
            INSERT INTO campus VALUES ('E','东校区'),('W','西校区');
            INSERT INTO app_user VALUES
                ('S1','学生甲','STUDENT','E'),
                ('U1','商家负责人','MERCHANT','W'),
                ('C1','骑手甲','COURIER','W'),
                ('C2','骑手乙','COURIER','E');
            INSERT INTO merchant VALUES ('M1','测试商家','W','U1');
            INSERT INTO dish VALUES ('D1','M1','招牌套餐',1000,1),('D2','M1','饮料',200,1);
            INSERT INTO daily_stock VALUES ('D1','2026-12-04',10),('D2','2026-12-04',10);
            """
        )
        self.inv = OrderInventoryService(self.conn)
        self.dsv = DeliveryService(self.conn)

    def tearDown(self):
        self.conn.close()

    # ---- 辅助 ----
    def place(self, order_id="O1", qty=1, at=0):
        return self.inv.create_order(
            order_id=order_id,
            student_id="S1",
            order_campus_id="E",
            merchant_id="M1",
            address_snapshot="东校区 1 号楼",
            items=[OrderItemInput("D1", qty)],
            created_at=ts(at),
            delivery_fee_cents=600,
            packaging_fee_cents=200,
            stock_date="2026-12-04",
        )

    def stock(self, dish="D1"):
        return self.conn.execute(
            "SELECT available FROM daily_stock WHERE dish_id=? AND stock_date='2026-12-04'",
            (dish,),
        ).fetchone()[0]


class TestOrderFlow(BaseCase):
    def test_full_lifecycle(self):
        self.place()
        self.assertEqual(self.stock(), 9)

        self.inv.pay_order("O1", "S1", ts(1))
        self.assertEqual(self.conn.execute(
            "SELECT status FROM orders WHERE order_id='O1'").fetchone()[0], "PAID")

        self.inv.accept_order("O1", "U1", ts(2))
        self.dsv.open_task("O1")
        self.dsv.assign("O1", "C1", ts(2))

        self.assertEqual(self.conn.execute(
            "SELECT courier_id FROM delivery WHERE order_id='O1'").fetchone()[0], "C1")

        promised = self.dsv.pickup("O1", "C1", ts(10))
        self.assertEqual(promised, ts(25), "承诺送达应为取餐 + 15 分钟")

        late = self.dsv.deliver("O1", "C1", ts(30))
        self.assertTrue(late, "11:10 取餐、11:30 送达，超过 11:25 承诺")

        self.dsv.complete("O1", ts(31), actor_id="S1")
        row = self.conn.execute(
            "SELECT status, completed_at FROM orders WHERE order_id='O1'").fetchone()
        self.assertEqual(row["status"], "COMPLETED")
        self.assertEqual(row["completed_at"], ts(31))

    def test_on_time_is_not_late(self):
        self.place()
        self.inv.pay_order("O1", "S1", ts(1))
        self.inv.accept_order("O1", "U1", ts(2))
        self.dsv.open_task("O1")
        self.dsv.assign("O1", "C1", ts(2))
        self.dsv.pickup("O1", "C1", ts(10))
        self.assertFalse(self.dsv.deliver("O1", "C1", ts(25)),
                         "恰好准点不算延误")

    def test_insufficient_stock_rolls_back(self):
        with self.assertRaises(InsufficientStockError):
            self.place(qty=99)
        self.assertEqual(self.stock(), 10)
        self.assertIsNone(self.conn.execute(
            "SELECT 1 FROM orders WHERE order_id='O1'").fetchone())

    def test_cancel_restores_stock(self):
        self.place()
        self.assertEqual(self.stock(), 9)
        self.inv.cancel_order("O1", "S1", ts(2), "学生取消")
        self.assertEqual(self.stock(), 10)
        release = self.conn.execute(
            "SELECT quantity_delta FROM inventory_event "
            "WHERE order_id='O1' AND event_type='RELEASE'").fetchone()
        self.assertEqual(release["quantity_delta"], 1)

    def test_reassign_keeps_history(self):
        self.place()
        self.inv.pay_order("O1", "S1", ts(1))
        self.inv.accept_order("O1", "U1", ts(2))
        self.dsv.open_task("O1")
        self.dsv.assign("O1", "C1", ts(2))
        changed = self.dsv.reassign("O1", ts(3))
        self.assertIsNotNone(changed)
        rows = self.conn.execute(
            "SELECT courier_id, ended_at FROM delivery_assignment "
            "WHERE order_id='O1' ORDER BY assignment_id").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["courier_id"], "C1")
        self.assertEqual(rows[0]["ended_at"], ts(3), "旧派单应回填结束时间")
        self.assertEqual(rows[1]["courier_id"], "C2")
        self.assertIsNone(rows[1]["ended_at"])

    def test_cannot_deliver_before_pickup(self):
        self.place()
        self.inv.pay_order("O1", "S1", ts(1))
        self.inv.accept_order("O1", "U1", ts(2))
        self.dsv.open_task("O1")
        self.dsv.assign("O1", "C1", ts(2))
        with self.assertRaises(DeliveryError):
            self.dsv.deliver("O1", "C1", ts(5))

    def test_paid_timeout_auto_cancel(self):
        self.place()
        self.inv.pay_order("O1", "S1", ts(1))
        cancelled = self.inv.auto_cancel_timeout_orders(ts(12))
        self.assertEqual(cancelled, ["O1"])
        self.assertEqual(self.conn.execute(
            "SELECT status FROM orders WHERE order_id='O1'").fetchone()[0], "CANCELLED")
        self.assertEqual(self.stock(), 10, "自动取消也要释放库存")


class TestOrderIdSequence(BaseCase):
    """历史种子单号带字母（H01），不能把流水号算错或撞主键。"""

    def _insert_order(self, order_id):
        self.conn.execute(
            "INSERT INTO orders(order_id, student_id, order_campus_id, merchant_id,"
            " address_snapshot, status, created_at)"
            " VALUES (?, 'S1', 'E', 'M1', '东校区 1 号楼', 'COMPLETED', ?)",
            (order_id, ts(0)),
        )

    def test_skips_letter_suffix(self):
        from web.routes_student import _next_order_id

        self._insert_order("O20261204-H01")
        self._insert_order("O20261204-H02")
        self.assertEqual(_next_order_id(self.conn, "2026-12-04"), "O20261204-0001")

    def test_increments_numeric_suffix(self):
        from web.routes_student import _next_order_id

        self._insert_order("O20261204-H12")
        self._insert_order("O20261204-0003")
        self.assertEqual(_next_order_id(self.conn, "2026-12-04"), "O20261204-0004")


if __name__ == "__main__":
    unittest.main()
