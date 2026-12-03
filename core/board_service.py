"""页面用到的读查询：学生订单、商家工作台、骑手任务、数据库概览。

这里只做 SELECT，所有写操作在 3 号 / 4 号服务里。
"""

from __future__ import annotations

import sqlite3

from core.delivery_service import DeliveryService


class BoardService:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self.delivery = DeliveryService(conn)

    # ---------------- 学生 ----------------
    def student_orders(self, student_id: str, limit: int = 30) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT o.*, m.name AS merchant_name, m.campus_id AS merchant_campus_id,
                   c.name AS campus_name, d.courier_id, d.picked_up_at, d.delivered_at,
                   d.promised_delivery_at,
                   (SELECT COALESCE(SUM(i.quantity * i.unit_price_cents), 0)
                      FROM order_item i WHERE i.order_id = o.order_id) AS dishes_total_cents,
                   (SELECT COALESCE(SUM(i.quantity), 0)
                      FROM order_item i WHERE i.order_id = o.order_id) AS portions
            FROM orders o
            JOIN merchant m ON m.merchant_id = o.merchant_id
            JOIN campus c ON c.campus_id = o.order_campus_id
            LEFT JOIN delivery d ON d.order_id = o.order_id
            WHERE o.student_id = ?
            ORDER BY o.created_at DESC
            LIMIT ?
            """,
            (student_id, limit),
        ).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["grand_total_cents"] = (
                item["dishes_total_cents"] + item["delivery_fee_cents"]
                + item["packaging_fee_cents"]
            )
            out.append(item)
        return out

    def order_detail(self, order_id: str) -> dict | None:
        row = self.conn.execute(
            """
            SELECT o.*, m.name AS merchant_name, m.campus_id AS merchant_campus_id,
                   c.name AS campus_name, u.name AS student_name, s.campus_id AS student_campus,
                   d.courier_id, d.assigned_at, d.picked_up_at, d.delivered_at,
                   d.promised_delivery_at,
                   cu.name AS courier_name
            FROM orders o
            JOIN merchant m ON m.merchant_id = o.merchant_id
            JOIN campus c ON c.campus_id = o.order_campus_id
            JOIN app_user u ON u.user_id = o.student_id
            LEFT JOIN app_user s ON s.user_id = o.student_id
            LEFT JOIN delivery d ON d.order_id = o.order_id
            LEFT JOIN app_user cu ON cu.user_id = d.courier_id
            WHERE o.order_id = ?
            """,
            (order_id,),
        ).fetchone()
        if row is None:
            return None

        order = dict(row)
        items = self.conn.execute(
            "SELECT * FROM order_item WHERE order_id = ? ORDER BY dish_id",
            (order_id,),
        ).fetchall()
        order["items"] = [dict(i) for i in items]
        order["dishes_total_cents"] = sum(
            i["quantity"] * i["unit_price_cents"] for i in order["items"]
        )
        order["grand_total_cents"] = (
            order["dishes_total_cents"] + order["delivery_fee_cents"]
            + order["packaging_fee_cents"]
        )
        order["delivery"] = dict(self.delivery.get(order_id) or {})
        order["assignments"] = [dict(a) for a in self.delivery.assignments(order_id)]
        order["timeline"] = self.delivery.tracking(order_id)

        # 数据流视图：这一单在各表里到底留下了哪些行
        order["inventory_events"] = [
            dict(r)
            for r in self.conn.execute(
                """
                SELECT ie.event_type, ie.dish_id, d.name AS dish_name,
                       ie.quantity_delta, ie.occurred_at
                FROM inventory_event ie
                JOIN dish d ON d.dish_id = ie.dish_id
                WHERE ie.order_id = ?
                ORDER BY ie.event_id
                """,
                (order_id,),
            )
        ]
        order["status_events"] = [
            dict(r)
            for r in self.conn.execute(
                """
                SELECT e.from_status, e.to_status, e.occurred_at, e.reason,
                       COALESCE(u.name, 'SYSTEM') AS actor_name
                FROM order_status_event e
                LEFT JOIN app_user u ON u.user_id = e.actor_id
                WHERE e.order_id = ?
                ORDER BY e.event_id
                """,
                (order_id,),
            )
        ]
        order["is_cross_campus"] = order["merchant_campus_id"] != order["order_campus_id"]
        return order

    # ---------------- 商家 ----------------
    def merchant_orders(self, merchant_id: str) -> dict[str, list[dict]]:
        base = """
            SELECT o.*, c.name AS campus_name,
                   (SELECT COALESCE(SUM(i.quantity), 0) FROM order_item i
                     WHERE i.order_id = o.order_id) AS portions,
                   (SELECT COALESCE(SUM(i.quantity * i.unit_price_cents), 0)
                      FROM order_item i WHERE i.order_id = o.order_id) AS dishes_total_cents,
                   d.courier_id, d.assigned_at, d.picked_up_at, d.promised_delivery_at,
                   cu.name AS courier_name,
                   (SELECT COUNT(*) FROM delivery_assignment a
                     WHERE a.order_id = o.order_id) AS assignment_count
            FROM orders o
            JOIN campus c ON c.campus_id = o.order_campus_id
            LEFT JOIN delivery d ON d.order_id = o.order_id
            LEFT JOIN app_user cu ON cu.user_id = d.courier_id
            WHERE o.merchant_id = ?
        """
        groups = {
            "PAID": "Awaiting acceptance",
            "ACCEPTED": "Preparing",
            "PICKED_UP": "Out for delivery",
            "DELIVERED": "Awaiting confirmation",
        }
        out: dict[str, list[dict]] = {}
        for status, key in groups.items():
            rows = self.conn.execute(
                base + " AND o.status = ? ORDER BY o.paid_at, o.order_id",
                (merchant_id, status),
            ).fetchall()
            out[key] = [dict(r) for r in rows]
        return out

    def merchant_stats(self, merchant_id: str, day: str) -> dict:
        row = self.conn.execute(
            """
            SELECT
              SUM(CASE WHEN status = 'COMPLETED' THEN 1 ELSE 0 END) AS completed,
              SUM(CASE WHEN status IN ('PAID','ACCEPTED','PICKED_UP','DELIVERED')
                       THEN 1 ELSE 0 END) AS active,
              SUM(CASE WHEN status = 'COMPLETED'
                       THEN (SELECT COALESCE(SUM(i.quantity * i.unit_price_cents), 0)
                               FROM order_item i WHERE i.order_id = orders.order_id)
                       ELSE 0 END) AS revenue_cents
            FROM orders
            WHERE merchant_id = ? AND date(created_at) = ?
            """,
            (merchant_id, day),
        ).fetchone()
        return dict(row) if row else {}

    # ---------------- 骑手 ----------------
    def courier_tasks(self, courier_id: str) -> dict[str, list[dict]]:
        rows = self.conn.execute(
            """
            SELECT o.order_id, o.status, o.address_snapshot, o.created_at,
                   m.name AS merchant_name, m.campus_id AS merchant_campus_id,
                   c.name AS campus_name, o.order_campus_id,
                   d.picked_up_at, d.promised_delivery_at, d.delivered_at,
                   (SELECT COUNT(*) FROM delivery_assignment a
                     WHERE a.order_id = o.order_id) AS assignment_count,
                   CAST(ROUND((julianday(COALESCE(d.promised_delivery_at, o.created_at))
                               - julianday(COALESCE(d.picked_up_at, d.assigned_at)))
                              * 1440) AS INTEGER) AS minutes_in_hand
            FROM orders o
            JOIN delivery d ON d.order_id = o.order_id
            JOIN merchant m ON m.merchant_id = o.merchant_id
            JOIN campus c ON c.campus_id = o.order_campus_id
            WHERE d.courier_id = ? AND d.delivered_at IS NULL
              AND o.status IN ('ACCEPTED', 'PICKED_UP')
            ORDER BY d.assigned_at
            """,
            (courier_id,),
        ).fetchall()
        out: dict[str, list[dict]] = {"Awaiting pickup": [], "Out for delivery": []}
        for r in rows:
            out["Awaiting pickup" if r["status"] == "ACCEPTED" else "Out for delivery"].append(dict(r))
        return out

    def courier_stats(self, courier_id: str, day: str) -> dict:
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS delivered_today,
                   ROUND(AVG((julianday(d.delivered_at) - julianday(d.picked_up_at)) * 1440), 1)
                       AS avg_minutes,
                   SUM(CASE WHEN d.delivered_at > d.promised_delivery_at THEN 1 ELSE 0 END)
                       AS late_today
            FROM delivery d
            WHERE d.courier_id = ? AND d.delivered_at IS NOT NULL
              AND date(d.delivered_at) = ?
            """,
            (courier_id, day),
        ).fetchone()
        return dict(row) if row else {}

    def open_accepts(self, courier_id: str) -> list[dict]:
        """还没派出去的备餐中订单，允许骑手主动接单。"""
        rows = self.conn.execute(
            """
            SELECT o.order_id, m.name AS merchant_name, m.campus_id AS merchant_campus_id,
                   o.order_campus_id, o.accepted_at
            FROM orders o
            JOIN merchant m ON m.merchant_id = o.merchant_id
            JOIN delivery d ON d.order_id = o.order_id
            WHERE o.status = 'ACCEPTED' AND d.courier_id IS NULL
            ORDER BY o.accepted_at
            """
        ).fetchall()
        return [dict(r) for r in rows]

    # ---------------- 数据库概览 ----------------
    def schema_overview(self) -> dict:
        tables = [
            "campus", "app_user", "merchant", "dish", "daily_stock", "orders",
            "order_item", "inventory_event", "delivery", "delivery_assignment",
            "order_status_event",
        ]
        info = []
        for t in tables:
            count = self.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            cols = self.conn.execute(f"PRAGMA table_info({t})").fetchall()
            fks = self.conn.execute(f"PRAGMA foreign_key_list({t})").fetchall()
            info.append(
                {
                    "name": t,
                    "rows": count,
                    "columns": [c["name"] for c in cols],
                    "fk_count": len(fks),
                }
            )
        indexes = self.conn.execute(
            "SELECT name, tbl_name, sql FROM sqlite_master "
            "WHERE type='index' AND sql IS NOT NULL ORDER BY tbl_name, name"
        ).fetchall()
        view = self.conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='view' AND name='v_completed_order'"
        ).fetchone()
        return {
            "tables": info,
            "indexes": [dict(r) for r in indexes],
            "view_sql": view["sql"] if view else "",
        }

    def explain(self, sql: str, params: tuple = ()) -> list[str]:
        return [r[-1] for r in self.conn.execute("EXPLAIN QUERY PLAN " + sql, params)]

    def db_stats(self) -> dict:
        page_count = self.conn.execute("PRAGMA page_count").fetchone()[0]
        page_size = self.conn.execute("PRAGMA page_size").fetchone()[0]
        return {
            "size_kb": round(page_count * page_size / 1024, 1),
            "journal": self.conn.execute("PRAGMA journal_mode").fetchone()[0],
        }
