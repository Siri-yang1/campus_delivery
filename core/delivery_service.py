"""4 号配送服务：接单建档 → 派单 → 取餐 → 送达 → 完成。

所有状态迁移都写成条件 UPDATE（`WHERE status='X'`），依赖 rowcount 判断
是否被并发改过；时间戳一律由调用方（演示时钟）传入，服务内部不读系统时间，
这样才可复现、可测试。

对应表（全部来自 2 号 schema，未新增表/列）：
  delivery              一单一行，保存骑手、取餐/送达/承诺时间
  delivery_assignment   每次派单一行，改派即追加，ended_at 回填旧记录
  order_status_event    状态轨迹，PICKED_UP / DELIVERED / COMPLETED 由本服务写入
"""

from __future__ import annotations

import sqlite3

from config import (
    AUTO_COMPLETE_MINUTES,
    MAX_ASSIGNMENTS,
    PROMISE_MINUTES,
    REASSIGN_SECONDS,
)
from core.clock import shift


class DeliveryError(Exception):
    """配送侧业务规则不满足。"""


class DeliveryService:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    def get(self, order_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            """
            SELECT d.*, u.name AS courier_name,
                   (SELECT COUNT(*) FROM delivery_assignment a
                     WHERE a.order_id = d.order_id) AS assignment_count
            FROM delivery d
            LEFT JOIN app_user u ON u.user_id = d.courier_id
            WHERE d.order_id = ?
            """,
            (order_id,),
        ).fetchone()

    def assignments(self, order_id: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            """
            SELECT a.*, u.name AS courier_name,
                   ROW_NUMBER() OVER (ORDER BY a.assigned_at, a.assignment_id) AS seq
            FROM delivery_assignment a
            JOIN app_user u ON u.user_id = a.courier_id
            WHERE a.order_id = ?
            ORDER BY a.assigned_at, a.assignment_id
            """,
            (order_id,),
        ).fetchall()

    def tracking(self, order_id: str) -> list[dict]:
        """状态事件 + 派单记录合并成一条时间线，并算出每步耗时。"""
        rows = self.conn.execute(
            """
            SELECT ts, kind, label, note, actor, actor_name FROM (
                SELECT e.occurred_at AS ts, 'STATUS' AS kind, e.to_status AS label,
                       COALESCE(e.reason, '') AS note, e.actor_id AS actor,
                       COALESCE(u.name, 'SYSTEM') AS actor_name
                FROM order_status_event e
                LEFT JOIN app_user u ON u.user_id = e.actor_id
                WHERE e.order_id = ?
                UNION ALL
                SELECT a.assigned_at AS ts, 'ASSIGN' AS kind, 'ASSIGNED' AS label,
                       'assigned to ' || u.name AS note, a.courier_id AS actor, u.name AS actor_name
                FROM delivery_assignment a
                JOIN app_user u ON u.user_id = a.courier_id
                WHERE a.order_id = ?
            )
            ORDER BY ts, CASE kind WHEN 'STATUS' THEN 0 ELSE 1 END
            """,
            (order_id, order_id),
        ).fetchall()

        out: list[dict] = []
        prev = None
        for r in rows:
            step = None
            if prev is not None:
                delta = self.conn.execute(
                    "SELECT ROUND((julianday(?) - julianday(?)) * 1440, 1)", (r["ts"], prev)
                ).fetchone()[0]
                step = delta
            out.append(
                {
                    "ts": r["ts"],
                    "kind": "STATUS" if r["kind"] == "STATUS" else "ASSIGN",
                    "label": r["label"],
                    "note": r["note"],
                    "actor_name": r["actor_name"],
                    "step_minutes": step,
                }
            )
            prev = r["ts"]
        return out

    def in_transit(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            """
            SELECT o.order_id, o.status, d.courier_id, u.name AS courier_name,
                   d.picked_up_at, d.promised_delivery_at, d.delivered_at
            FROM orders o
            JOIN delivery d ON d.order_id = o.order_id
            LEFT JOIN app_user u ON u.user_id = d.courier_id
            WHERE o.status = 'PICKED_UP' AND d.delivered_at IS NULL
            ORDER BY d.promised_delivery_at
            """
        ).fetchall()

    def overdue(self, now: str) -> list[dict]:
        """Q3：还在路上但已超过承诺时间的订单（事前预警）。"""
        rows = self.conn.execute(
            """
            SELECT o.order_id, o.order_campus_id, m.campus_id AS merchant_campus_id,
                   m.name AS merchant_name, u.name AS courier_name,
                   d.picked_up_at, d.promised_delivery_at,
                   CAST(ROUND((julianday(?) - julianday(d.promised_delivery_at)) * 1440)
                        AS INTEGER) AS overdue_minutes
            FROM orders o
            JOIN delivery d ON d.order_id = o.order_id
            JOIN merchant m ON m.merchant_id = o.merchant_id
            LEFT JOIN app_user u ON u.user_id = d.courier_id
            WHERE o.status = 'PICKED_UP'
              AND d.picked_up_at IS NOT NULL
              AND d.promised_delivery_at IS NOT NULL
              AND d.delivered_at IS NULL
              AND ? > d.promised_delivery_at
            ORDER BY overdue_minutes DESC, o.order_id
            """,
            (now, now),
        ).fetchall()
        return [dict(r) for r in rows]

    def active_count(self, courier_id: str) -> int:
        return self.conn.execute(
            """
            SELECT COUNT(*) FROM delivery
            WHERE courier_id = ? AND delivered_at IS NULL
            """,
            (courier_id,),
        ).fetchone()[0]

    # ------------------------------------------------------------------
    # 派单
    # ------------------------------------------------------------------
    def pick_courier(self, prefer_campus: str | None = None,
                     exclude: str | None = None) -> sqlite3.Row | None:
        """在途单量最少者优先；同校区优先；排除刚被改派掉的骑手。"""
        sql = """
            SELECT u.user_id, u.name, u.campus_id,
                   (SELECT COUNT(*) FROM delivery d
                     WHERE d.courier_id = u.user_id AND d.delivered_at IS NULL) AS active
            FROM app_user u
            WHERE u.role = 'COURIER'
        """
        params: list[object] = []
        if exclude:
            sql += " AND u.user_id <> ?"
            params.append(exclude)
        sql += """
            ORDER BY CASE WHEN u.campus_id = ? THEN 0 ELSE 1 END,
                     active ASC, u.user_id ASC
            LIMIT 1
        """
        params.append(prefer_campus)
        return self.conn.execute(sql, params).fetchone()

    def open_task(self, order_id: str) -> None:
        """商家接单后建档：只插一行占位，骑手与时间稍后由派单写入。"""
        self.conn.execute(
            "INSERT OR IGNORE INTO delivery(order_id) VALUES (?)", (order_id,)
        )
        self.conn.commit()

    def assign(self, order_id: str, courier_id: str, now: str) -> None:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            d = self.conn.execute(
                "SELECT * FROM delivery WHERE order_id = ?", (order_id,)
            ).fetchone()
            if d is None:
                raise DeliveryError(f"Order {order_id} has no delivery task yet")
            if d["picked_up_at"] is not None:
                raise DeliveryError("Order already picked up; it cannot be reassigned")
            order = self.conn.execute(
                "SELECT status FROM orders WHERE order_id = ?", (order_id,)
            ).fetchone()
            if order["status"] != "ACCEPTED":
                raise DeliveryError(f"Order is {order['status']}; only orders in Preparing can be dispatched")

            # 旧派单收尾，保证"同时只有一条未结束的派单"
            self.conn.execute(
                "UPDATE delivery_assignment SET ended_at = ? "
                "WHERE order_id = ? AND ended_at IS NULL",
                (now, order_id),
            )
            self.conn.execute(
                "INSERT INTO delivery_assignment(order_id, courier_id, assigned_at) "
                "VALUES (?, ?, ?)",
                (order_id, courier_id, now),
            )
            self.conn.execute(
                "UPDATE delivery SET courier_id = ?, assigned_at = ? WHERE order_id = ?",
                (courier_id, now, order_id),
            )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def reassign(self, order_id: str, now: str) -> tuple[str, str] | None:
        """改派：追加一条派单记录，旧记录回填 ended_at。"""
        d = self.get(order_id)
        if d is None:
            raise DeliveryError("Delivery task not found")
        if d["picked_up_at"] is not None:
            raise DeliveryError("Already picked up; cannot reassign")
        if d["assignment_count"] >= MAX_ASSIGNMENTS:
            return None

        new = self.pick_courier(prefer_campus=self._pickup_campus(order_id),
                                exclude=d["courier_id"])
        if new is None:
            raise DeliveryError("No courier available for reassignment")

        old_name = d["courier_name"] or "Unassigned"
        self.assign(order_id, new["user_id"], now)
        return old_name, new["name"]

    def _pickup_campus(self, order_id: str) -> str | None:
        row = self.conn.execute(
            """
            SELECT m.campus_id FROM orders o
            JOIN merchant m ON m.merchant_id = o.merchant_id
            WHERE o.order_id = ?
            """,
            (order_id,),
        ).fetchone()
        return row["campus_id"] if row else None

    # ------------------------------------------------------------------
    # 状态推进
    # ------------------------------------------------------------------
    def pickup(self, order_id: str, courier_id: str, now: str) -> str:
        d = self.get(order_id)
        if d is None:
            raise DeliveryError("Delivery task not found")
        if d["courier_id"] != courier_id:
            raise DeliveryError("This order is not assigned to you")
        if d["picked_up_at"] is not None:
            raise DeliveryError("Order already picked up")

        promised = shift(now, PROMISE_MINUTES)
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            cur = self.conn.execute(
                "UPDATE delivery SET picked_up_at = ?, promised_delivery_at = ? "
                "WHERE order_id = ? AND picked_up_at IS NULL",
                (now, promised, order_id),
            )
            if cur.rowcount != 1:
                raise DeliveryError("Pickup time already recorded; please refresh")
            cur = self.conn.execute(
                "UPDATE orders SET status = 'PICKED_UP' "
                "WHERE order_id = ? AND status = 'ACCEPTED'",
                (order_id,),
            )
            if cur.rowcount != 1:
                raise DeliveryError("Order status changed; cannot confirm pickup")
            self.conn.execute(
                "INSERT INTO order_status_event"
                "(order_id, from_status, to_status, occurred_at, actor_id, reason) "
                "VALUES (?, 'ACCEPTED', 'PICKED_UP', ?, ?, ?)",
                (order_id, now, courier_id,
                 f"Picked up at the restaurant; promised within {PROMISE_MINUTES} minutes"),
            )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        return promised

    def deliver(self, order_id: str, courier_id: str, now: str) -> bool:
        d = self.get(order_id)
        if d is None or d["courier_id"] != courier_id:
            raise DeliveryError("This order is not assigned to you")
        if d["picked_up_at"] is None:
            raise DeliveryError("Not picked up yet; cannot mark as delivered")

        self.conn.execute("BEGIN IMMEDIATE")
        try:
            cur = self.conn.execute(
                "UPDATE delivery SET delivered_at = ? "
                "WHERE order_id = ? AND picked_up_at IS NOT NULL AND delivered_at IS NULL",
                (now, order_id),
            )
            if cur.rowcount != 1:
                raise DeliveryError("Order already delivered; please refresh")
            cur = self.conn.execute(
                "UPDATE orders SET status = 'DELIVERED' "
                "WHERE order_id = ? AND status = 'PICKED_UP'",
                (order_id,),
            )
            if cur.rowcount != 1:
                raise DeliveryError("Order status changed; cannot mark as delivered")
            self.conn.execute(
                "INSERT INTO order_status_event"
                "(order_id, from_status, to_status, occurred_at, actor_id, reason) "
                "VALUES (?, 'PICKED_UP', 'DELIVERED', ?, ?, 'Delivered to the pickup point')",
                (order_id, now, courier_id),
            )
            # 送达即结束本次派单，派单记录不再显示"进行中"
            self.conn.execute(
                "UPDATE delivery_assignment SET ended_at = ? "
                "WHERE order_id = ? AND ended_at IS NULL",
                (now, order_id),
            )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

        row = self.conn.execute(
            "SELECT julianday(delivered_at) > julianday(promised_delivery_at) AS late "
            "FROM delivery WHERE order_id = ?",
            (order_id,),
        ).fetchone()
        return bool(row["late"])

    def complete(self, order_id: str, now: str, actor_id: str | None = None,
                 reason: str = "Receipt confirmed by student") -> None:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            cur = self.conn.execute(
                "UPDATE orders SET status = 'COMPLETED', completed_at = ? "
                "WHERE order_id = ? AND status = 'DELIVERED'",
                (now, order_id),
            )
            if cur.rowcount != 1:
                raise DeliveryError("Only delivered orders can be completed")
            self.conn.execute(
                "INSERT INTO order_status_event"
                "(order_id, from_status, to_status, occurred_at, actor_id, reason) "
                "VALUES (?, 'DELIVERED', 'COMPLETED', ?, ?, ?)",
                (order_id, now, actor_id, reason),
            )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    # ------------------------------------------------------------------
    # 定时任务（由"运行定时任务"按钮触发，等价于生产环境的定时器）
    # ------------------------------------------------------------------
    def auto_reassign_stale(self, now: str) -> list[tuple[str, str, str]]:
        rows = self.conn.execute(
            """
            SELECT d.order_id, d.courier_id, u.name AS courier_name, a.assigned_at
            FROM delivery d
            JOIN orders o ON o.order_id = d.order_id
            LEFT JOIN app_user u ON u.user_id = d.courier_id
            JOIN delivery_assignment a
              ON a.order_id = d.order_id AND a.ended_at IS NULL
            WHERE o.status = 'ACCEPTED'
              AND d.picked_up_at IS NULL
              AND (julianday(?) - julianday(a.assigned_at)) * 86400 >= ?
            ORDER BY a.assigned_at
            """,
            (now, REASSIGN_SECONDS),
        ).fetchall()

        done: list[tuple[str, str, str]] = []
        for r in rows:
            try:
                changed = self.reassign(r["order_id"], now)
            except DeliveryError:
                continue
            if changed:
                done.append((r["order_id"], changed[0], changed[1]))
        return done

    def auto_complete(self, now: str) -> list[str]:
        rows = self.conn.execute(
            """
            SELECT d.order_id FROM delivery d
            JOIN orders o ON o.order_id = d.order_id
            WHERE o.status = 'DELIVERED'
              AND d.delivered_at IS NOT NULL
              AND (julianday(?) - julianday(d.delivered_at)) * 1440 >= ?
            """,
            (now, AUTO_COMPLETE_MINUTES),
        ).fetchall()

        done: list[str] = []
        for r in rows:
            self.complete(
                r["order_id"], now, actor_id=None,
                reason=f"Not confirmed {AUTO_COMPLETE_MINUTES} minutes after delivery; completed automatically",
            )
            done.append(r["order_id"])
        return done
