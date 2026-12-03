"""
DSC5003 Track 1 - 校园跨校区餐饮与配送管理系统
3号模块：菜单浏览、下单、取消订单、库存扣减与恢复核心服务（基于2号 SQLite 3 schema.sql）
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable, Optional


TIMESTAMP_FMT = "%Y-%m-%d %H:%M:%S"
DATE_FMT = "%Y-%m-%d"

CANCELLABLE_BEFORE_ACCEPT = ("CREATED", "PAID")
CANCELLABLE_AFTER_ACCEPT = ("ACCEPTED",)
NON_CANCELLABLE_STATUSES = ("PICKED_UP", "DELIVERED", "COMPLETED", "CANCELLED")


class BusinessRuleError(Exception):
    """业务规则或状态机校验失败。"""


class InsufficientStockError(BusinessRuleError):
    """库存不足，触发事务回滚。"""


class InvalidTransitionError(BusinessRuleError):
    """非法状态迁移或权限不匹配。"""


@dataclass(frozen=True)
class OrderItemInput:
    dish_id: str
    quantity: int


@dataclass(frozen=True)
class MenuDish:
    dish_id: str
    merchant_id: str
    merchant_name: str
    merchant_campus_id: str
    dish_name: str
    price_cents: int
    available: int


def parse_beijing_ts(ts_str: str) -> datetime:
    try:
        return datetime.strptime(ts_str, TIMESTAMP_FMT)
    except ValueError as exc:
        raise BusinessRuleError(f"Invalid timestamp (expected {TIMESTAMP_FMT}): {ts_str}") from exc


def parse_stock_date(date_str: str) -> str:
    try:
        datetime.strptime(date_str, DATE_FMT)
        return date_str
    except ValueError as exc:
        raise BusinessRuleError(f"Invalid stock date (expected {DATE_FMT}): {date_str}") from exc


class OrderInventoryService:
    """3号下单与库存事务服务，严格遵循2号 schema.sql 约束与事务边界。"""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON;")

    # ------------------------------------------------------------------
    # 1. 菜单浏览（支持按校区 / 商家筛选，返回指定日期实时可售库存）
    # ------------------------------------------------------------------
    def browse_menu(
        self,
        stock_date: str,
        campus_id: Optional[str] = None,
        merchant_id: Optional[str] = None,
        include_sold_out: bool = True,
    ) -> list[MenuDish]:
        parse_stock_date(stock_date)
        sql = """
            SELECT
                d.dish_id,
                d.merchant_id,
                m.name AS merchant_name,
                m.campus_id AS merchant_campus_id,
                d.name AS dish_name,
                d.price_cents,
                COALESCE(ds.available, 0) AS available
            FROM dish d
            JOIN merchant m ON m.merchant_id = d.merchant_id
            LEFT JOIN daily_stock ds
                ON ds.dish_id = d.dish_id AND ds.stock_date = ?
            WHERE d.active = 1
        """
        params: list[object] = [stock_date]
        if campus_id is not None:
            sql += " AND m.campus_id = ?"
            params.append(campus_id)
        if merchant_id is not None:
            sql += " AND d.merchant_id = ?"
            params.append(merchant_id)
        if not include_sold_out:
            sql += " AND COALESCE(ds.available, 0) > 0"
        sql += " ORDER BY m.campus_id, d.merchant_id, d.dish_id"

        rows = self.conn.execute(sql, params).fetchall()
        return [
            MenuDish(
                dish_id=r["dish_id"],
                merchant_id=r["merchant_id"],
                merchant_name=r["merchant_name"],
                merchant_campus_id=r["merchant_campus_id"],
                dish_name=r["dish_name"],
                price_cents=r["price_cents"],
                available=r["available"],
            )
            for r in rows
        ]

    # ------------------------------------------------------------------
    # 2. 下单与库存锁定（CREATED 即扣减 daily_stock.available 并记 RESERVE）
    # ------------------------------------------------------------------
    def create_order(
        self,
        order_id: str,
        student_id: str,
        order_campus_id: str,
        merchant_id: str,
        address_snapshot: str,
        items: Iterable[OrderItemInput],
        created_at: str,
        delivery_fee_cents: int = 0,
        packaging_fee_cents: int = 0,
        stock_date: Optional[str] = None,
    ) -> dict:
        created_dt = parse_beijing_ts(created_at)
        effective_stock_date = parse_stock_date(stock_date or created_dt.strftime(DATE_FMT))
        if delivery_fee_cents < 0 or packaging_fee_cents < 0:
            raise BusinessRuleError("Delivery and packaging fees cannot be negative")
        if not address_snapshot or not address_snapshot.strip():
            raise BusinessRuleError("Delivery address cannot be empty")

        # 合并同菜品明细，校验正整数数量
        merged_qty: dict[str, int] = {}
        for item in items:
            if item.quantity <= 0:
                raise BusinessRuleError(f"Quantity for dish {item.dish_id} must be a positive integer")
            merged_qty[item.dish_id] = merged_qty.get(item.dish_id, 0) + item.quantity
        if not merged_qty:
            raise BusinessRuleError("Order must contain at least one item")

        self.conn.execute("BEGIN IMMEDIATE")
        try:
            # 1) 核验下单人角色为 STUDENT，且下单校区、商家存在
            student = self.conn.execute(
                "SELECT user_id, role FROM app_user WHERE user_id = ?",
                (student_id,),
            ).fetchone()
            if not student or student["role"] != "STUDENT":
                raise BusinessRuleError(f"User {student_id} does not exist or is not a student")

            campus = self.conn.execute(
                "SELECT campus_id FROM campus WHERE campus_id = ?",
                (order_campus_id,),
            ).fetchone()
            if not campus:
                raise BusinessRuleError(f"Order campus {order_campus_id} does not exist")

            merchant = self.conn.execute(
                "SELECT merchant_id FROM merchant WHERE merchant_id = ?",
                (merchant_id,),
            ).fetchone()
            if not merchant:
                raise BusinessRuleError(f"Merchant {merchant_id} does not exist")

            # 2) 核验全部菜品属于该商家且在售，并条件扣减库存
            dish_snapshots: list[tuple[str, int, int, str]] = []
            for dish_id, qty in merged_qty.items():
                dish = self.conn.execute(
                    """
                    SELECT dish_id, merchant_id, name, price_cents, active
                    FROM dish WHERE dish_id = ?
                    """,
                    (dish_id,),
                ).fetchone()
                if not dish:
                    raise BusinessRuleError(f"Dish {dish_id} does not exist")
                if dish["merchant_id"] != merchant_id:
                    raise BusinessRuleError(f"Dish {dish_id} does not belong to merchant {merchant_id}; cross-merchant orders are not allowed")
                if dish["active"] != 1:
                    raise BusinessRuleError(f"Dish {dish_id} ({dish['name']}) is sold out")

                cur = self.conn.execute(
                    """
                    UPDATE daily_stock
                    SET available = available - ?
                    WHERE dish_id = ? AND stock_date = ? AND available >= ?
                    """,
                    (qty, dish_id, effective_stock_date, qty),
                )
                if cur.rowcount != 1:
                    raise InsufficientStockError(
                        f"Dish {dish_id} ({dish['name']}) is out of stock on {effective_stock_date} (requested {qty})"
                    )
                dish_snapshots.append((dish_id, qty, dish["price_cents"], dish["name"]))

            # 3) 插入订单主表（状态 CREATED）
            self.conn.execute(
                """
                INSERT INTO orders(
                    order_id, student_id, order_campus_id, merchant_id,
                    address_snapshot, status, created_at,
                    delivery_fee_cents, packaging_fee_cents
                ) VALUES (?, ?, ?, ?, ?, 'CREATED', ?, ?, ?)
                """,
                (
                    order_id,
                    student_id,
                    order_campus_id,
                    merchant_id,
                    address_snapshot,
                    created_at,
                    delivery_fee_cents,
                    packaging_fee_cents,
                ),
            )

            # 4) 插入订单明细快照与 RESERVE 库存流水
            for dish_id, qty, unit_price_cents, dish_name in dish_snapshots:
                self.conn.execute(
                    """
                    INSERT INTO order_item(
                        order_id, dish_id, merchant_id, quantity,
                        unit_price_cents, dish_name_snapshot
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (order_id, dish_id, merchant_id, qty, unit_price_cents, dish_name),
                )
                self.conn.execute(
                    """
                    INSERT INTO inventory_event(
                        order_id, dish_id, stock_date, event_type,
                        quantity_delta, occurred_at
                    ) VALUES (?, ?, ?, 'RESERVE', ?, ?)
                    """,
                    (order_id, dish_id, effective_stock_date, -qty, created_at),
                )

            # 5) 写入状态审计历史
            self.conn.execute(
                """
                INSERT INTO order_status_event(
                    order_id, from_status, to_status, occurred_at, actor_id, reason
                ) VALUES (?, NULL, 'CREATED', ?, ?, 'Order placed, stock reserved')
                """,
                (order_id, created_at, student_id),
            )

            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

        return self.get_order_summary(order_id)

    # ------------------------------------------------------------------
    # 3. 模拟支付（CREATED -> PAID，不重复扣减库存）
    # ------------------------------------------------------------------
    def pay_order(self, order_id: str, student_id: str, paid_at: str) -> dict:
        paid_dt = parse_beijing_ts(paid_at)
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            order = self.conn.execute(
                "SELECT order_id, student_id, status, created_at FROM orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            if not order:
                raise BusinessRuleError(f"Order {order_id} does not exist")
            if order["student_id"] != student_id:
                raise InvalidTransitionError("Only the student who placed this order can pay for it")
            if order["status"] != "CREATED":
                raise InvalidTransitionError(f"Order is {order['status']}; only CREATED orders can be paid")
            if paid_dt < parse_beijing_ts(order["created_at"]):
                raise BusinessRuleError("Payment time cannot be earlier than the order time")

            cur = self.conn.execute(
                """
                UPDATE orders
                SET status = 'PAID', paid_at = ?
                WHERE order_id = ? AND status = 'CREATED'
                """,
                (paid_at, order_id),
            )
            if cur.rowcount != 1:
                raise InvalidTransitionError("Order status changed; payment failed")

            self.conn.execute(
                """
                INSERT INTO order_status_event(
                    order_id, from_status, to_status, occurred_at, actor_id, reason
                ) VALUES (?, 'CREATED', 'PAID', ?, ?, 'Payment received (stock already reserved at checkout)')
                """,
                (order_id, paid_at, student_id),
            )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

        return self.get_order_summary(order_id)

    # ------------------------------------------------------------------
    # 4. 商家接单（PAID -> ACCEPTED，校验未超过10分钟接单窗口）
    # ------------------------------------------------------------------
    def accept_order(
        self,
        order_id: str,
        merchant_manager_id: str,
        accepted_at: str,
        accept_timeout_minutes: int = 10,
    ) -> dict:
        accepted_dt = parse_beijing_ts(accepted_at)
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self.conn.execute(
                """
                SELECT o.order_id, o.status, o.paid_at, m.manager_id
                FROM orders o
                JOIN merchant m ON m.merchant_id = o.merchant_id
                WHERE o.order_id = ?
                """,
                (order_id,),
            ).fetchone()
            if not row:
                raise BusinessRuleError(f"Order {order_id} does not exist")
            if row["manager_id"] != merchant_manager_id:
                raise InvalidTransitionError("Only the merchant manager can accept this order")
            if row["status"] != "PAID":
                raise InvalidTransitionError(f"Order is {row['status']}; only PAID orders can be accepted")

            paid_dt = parse_beijing_ts(row["paid_at"])
            if accepted_dt < paid_dt:
                raise BusinessRuleError("Acceptance time cannot be earlier than payment time")
            if accepted_dt - paid_dt >= timedelta(minutes=accept_timeout_minutes):
                raise InvalidTransitionError(
                    f"Order passed the {accept_timeout_minutes}-minute acceptance window and should be cancelled automatically"
                )

            cur = self.conn.execute(
                """
                UPDATE orders
                SET status = 'ACCEPTED', accepted_at = ?
                WHERE order_id = ? AND status = 'PAID'
                """,
                (accepted_at, order_id),
            )
            if cur.rowcount != 1:
                raise InvalidTransitionError("Order status changed; acceptance failed")

            self.conn.execute(
                """
                INSERT INTO order_status_event(
                    order_id, from_status, to_status, occurred_at, actor_id, reason
                ) VALUES (?, 'PAID', 'ACCEPTED', ?, ?, 'Accepted by merchant')
                """,
                (order_id, accepted_at, merchant_manager_id),
            )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

        return self.get_order_summary(order_id)

    # ------------------------------------------------------------------
    # 5. 取消订单并恢复原 stock_date 库存（含幂等与并发防重入保护）
    # ------------------------------------------------------------------
    def cancel_order(
        self,
        order_id: str,
        actor_id: Optional[str],
        cancelled_at: str,
        reason: str,
        merchant_approved: bool = False,
        system_timeout: bool = False,
    ) -> dict:
        cancelled_dt = parse_beijing_ts(cancelled_at)
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            order = self.conn.execute(
                """
                SELECT o.order_id, o.student_id, o.status, o.created_at, m.manager_id
                FROM orders o
                JOIN merchant m ON m.merchant_id = o.merchant_id
                WHERE o.order_id = ?
                """,
                (order_id,),
            ).fetchone()
            if not order:
                raise BusinessRuleError(f"Order {order_id} does not exist")

            current_status = order["status"]
            if current_status == "CANCELLED":
                # 幂等保护：已取消订单不再重复恢复库存
                self.conn.rollback()
                return self.get_order_summary(order_id)

            if current_status in ("PICKED_UP", "DELIVERED", "COMPLETED"):
                raise InvalidTransitionError(f"Order is already {current_status}; it cannot be cancelled after pickup")

            if cancelled_dt < parse_beijing_ts(order["created_at"]):
                raise BusinessRuleError("Cancellation time cannot be earlier than the order time")

            # 权限校验：接单前学生可取消（或系统超时）；接单后需商家同意
            if current_status in CANCELLABLE_BEFORE_ACCEPT:
                if not system_timeout and actor_id != order["student_id"]:
                    raise InvalidTransitionError("Before acceptance only the student or the timeout rule can cancel the order")
            elif current_status in CANCELLABLE_AFTER_ACCEPT:
                if not (merchant_approved or actor_id == order["manager_id"]):
                    raise InvalidTransitionError("After acceptance the merchant must approve the cancellation")

            # 条件更新订单状态，防止并发重复取消
            cur = self.conn.execute(
                """
                UPDATE orders
                SET status = 'CANCELLED', cancelled_at = ?
                WHERE order_id = ? AND status IN ('CREATED', 'PAID', 'ACCEPTED')
                """,
                (cancelled_at, order_id),
            )
            if cur.rowcount != 1:
                raise InvalidTransitionError("Order status changed; cancellation failed")

            # 按原 RESERVE 流水的 stock_date 恢复库存（不恢复到取消日）
            reserves = self.conn.execute(
                """
                SELECT dish_id, stock_date, -quantity_delta AS reserved_qty
                FROM inventory_event
                WHERE order_id = ? AND event_type = 'RESERVE'
                """,
                (order_id,),
            ).fetchall()

            for res in reserves:
                self.conn.execute(
                    """
                    UPDATE daily_stock
                    SET available = available + ?
                    WHERE dish_id = ? AND stock_date = ?
                    """,
                    (res["reserved_qty"], res["dish_id"], res["stock_date"]),
                )
                self.conn.execute(
                    """
                    INSERT INTO inventory_event(
                        order_id, dish_id, stock_date, event_type,
                        quantity_delta, occurred_at
                    ) VALUES (?, ?, ?, 'RELEASE', ?, ?)
                    """,
                    (order_id, res["dish_id"], res["stock_date"], res["reserved_qty"], cancelled_at),
                )

            self.conn.execute(
                """
                INSERT INTO order_status_event(
                    order_id, from_status, to_status, occurred_at, actor_id, reason
                ) VALUES (?, ?, 'CANCELLED', ?, ?, ?)
                """,
                (order_id, current_status, cancelled_at, actor_id, reason),
            )

            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

        return self.get_order_summary(order_id)

    # ------------------------------------------------------------------
    # 6. 超时自动取消扫描（已支付10分钟未接单；可选未支付15分钟过期）
    # ------------------------------------------------------------------
    def auto_cancel_timeout_orders(
        self,
        now_at: str,
        paid_timeout_minutes: int = 10,
        unpaid_timeout_minutes: Optional[int] = 15,
    ) -> list[str]:
        now_dt = parse_beijing_ts(now_at)
        cancelled_ids: list[str] = []

        paid_cutoff = (now_dt - timedelta(minutes=paid_timeout_minutes)).strftime(TIMESTAMP_FMT)
        timed_out_paid = self.conn.execute(
            """
            SELECT order_id
            FROM orders
            WHERE status = 'PAID' AND paid_at <= ?
            ORDER BY paid_at ASC
            """,
            (paid_cutoff,),
        ).fetchall()

        for row in timed_out_paid:
            self.cancel_order(
                order_id=row["order_id"],
                actor_id=None,
                cancelled_at=now_at,
                reason=f"Merchant did not accept within {paid_timeout_minutes} minutes after payment; cancelled automatically and stock restored",
                system_timeout=True,
            )
            cancelled_ids.append(row["order_id"])

        if unpaid_timeout_minutes is not None:
            unpaid_cutoff = (now_dt - timedelta(minutes=unpaid_timeout_minutes)).strftime(TIMESTAMP_FMT)
            timed_out_unpaid = self.conn.execute(
                """
                SELECT order_id
                FROM orders
                WHERE status = 'CREATED' AND created_at <= ?
                ORDER BY created_at ASC
                """,
                (unpaid_cutoff,),
            ).fetchall()
            for row in timed_out_unpaid:
                self.cancel_order(
                    order_id=row["order_id"],
                    actor_id=None,
                    cancelled_at=now_at,
                    reason=f"Not paid within {unpaid_timeout_minutes} minutes; cancelled automatically and reserved stock released",
                    system_timeout=True,
                )
                cancelled_ids.append(row["order_id"])

        return cancelled_ids

    # ------------------------------------------------------------------
    # 查询辅助：订单详情与金额汇总
    # ------------------------------------------------------------------
    def get_order_summary(self, order_id: str) -> dict:
        order = self.conn.execute(
            """
            SELECT
                o.*,
                COALESCE(SUM(i.quantity * i.unit_price_cents), 0) AS dishes_total_cents,
                COALESCE(SUM(i.quantity), 0) AS total_portions
            FROM orders o
            LEFT JOIN order_item i ON i.order_id = o.order_id
            WHERE o.order_id = ?
            GROUP BY o.order_id
            """,
            (order_id,),
        ).fetchone()
        if not order:
            raise BusinessRuleError(f"Order {order_id} does not exist")
        result = dict(order)
        result["grand_total_cents"] = (
            result["dishes_total_cents"]
            + result["delivery_fee_cents"]
            + result["packaging_fee_cents"]
        )
        return result