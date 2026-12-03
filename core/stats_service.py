"""5 号统计查询的可用化封装。

SQL 结构、口径与 5 号 `统计查询.sql` 完全一致（CTE → classified → filtered），
只把写死的 params 换成绑定参数，好在页面上做日期/校区/时段筛选。
口径要点：
  - 只统计 v_completed_order（status = COMPLETED）
  - 配送时长 = delivered_at - picked_up_at，按分钟保留 1 位
  - 延误率分母只算 is_late 非空的单，不可判定单单独计数
  - 时段按 created_at 的时分划分：早 6–10、午 10–14、晚 17–21、其余
"""

from __future__ import annotations

import sqlite3

MEALS = ("All", "Breakfast", "Lunch", "Dinner", "Other")

_MEAL_CASE = """
        CASE
            WHEN time(created_at) >= '06:00:00' AND time(created_at) < '10:00:00' THEN 'Breakfast'
            WHEN time(created_at) >= '10:00:00' AND time(created_at) < '14:00:00' THEN 'Lunch'
            WHEN time(created_at) >= '17:00:00' AND time(created_at) < '21:00:00' THEN 'Dinner'
            ELSE 'Other'
        END
"""


class StatsService:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.conn.row_factory = sqlite3.Row

    def _filtered_cte(self) -> str:
        return f"""
        WITH classified AS (
            SELECT v.*, {_MEAL_CASE} AS meal
            FROM v_completed_order v
        ), filtered AS (
            SELECT c.* FROM classified c
            WHERE c.created_at >= ? AND c.created_at < ?
              AND (? IS NULL OR c.order_campus_id = ?)
              AND (? = 'All' OR c.meal = ?)
        )
        """

    # ---- Q1 指标卡 ----
    def summary(self, start_at: str, end_at: str, campus: str | None,
                meal: str = "All") -> dict:
        sql = self._filtered_cte() + """
        SELECT COUNT(*) AS completed_orders,
               (SELECT COALESCE(SUM(i.quantity), 0)
                  FROM order_item i JOIN filtered f ON f.order_id = i.order_id) AS portions,
               ROUND(AVG(delivery_minutes), 1) AS avg_delivery_minutes,
               COUNT(delivery_minutes) AS valid_delivery_orders,
               COUNT(*) - COUNT(delivery_minutes) AS invalid_delivery_orders,
               COUNT(is_late) AS determinable_orders,
               COALESCE(SUM(is_late), 0) AS late_orders,
               COUNT(*) - COUNT(is_late) AS undeterminable_orders,
               ROUND(AVG(is_late) * 100.0, 1) AS late_percent
        FROM filtered
        """
        row = self.conn.execute(sql, self._p(start_at, end_at, campus, meal)).fetchone()
        return dict(row)

    # ---- Q2 热门菜品 ----
    def top_dishes(self, start_at: str, end_at: str, campus: str | None,
                   meal: str = "All", limit: int = 5) -> list[dict]:
        sql = self._filtered_cte() + """
        SELECT i.dish_id, d.name AS dish_name, m.name AS merchant_name,
               SUM(i.quantity) AS portions
        FROM filtered f
        JOIN order_item i ON i.order_id = f.order_id
        JOIN dish d ON d.dish_id = i.dish_id
        JOIN merchant m ON m.merchant_id = d.merchant_id
        GROUP BY i.dish_id, d.name, m.name
        ORDER BY portions DESC, i.dish_id ASC
        LIMIT ?
        """
        rows = self.conn.execute(
            sql, self._p(start_at, end_at, campus, meal) + [limit]
        ).fetchall()
        return [dict(r) for r in rows]

    # ---- Q3 校区 / 日期 / 时段汇总 ----
    def campus_breakdown(self, start_at: str, end_at: str, campus: str | None,
                         meal: str = "All") -> list[dict]:
        sql = self._filtered_cte() + """
        , per_order AS (
            SELECT order_id, SUM(quantity) AS portions FROM order_item GROUP BY order_id
        )
        SELECT f.order_campus_id, f.campus_name, date(f.created_at) AS order_date, f.meal,
               COUNT(*) AS completed_orders,
               COALESCE(SUM(i.portions), 0) AS portions,
               ROUND(AVG(f.delivery_minutes), 1) AS avg_delivery_minutes,
               COUNT(f.is_late) AS determinable_orders,
               COUNT(*) - COUNT(f.is_late) AS undeterminable_orders,
               ROUND(AVG(f.is_late) * 100.0, 1) AS late_percent
        FROM filtered f
        LEFT JOIN per_order i ON i.order_id = f.order_id
        GROUP BY f.order_campus_id, f.campus_name, date(f.created_at), f.meal
        ORDER BY order_date, f.order_campus_id,
                 CASE f.meal WHEN 'Breakfast' THEN 1 WHEN 'Lunch' THEN 2
                             WHEN 'Dinner' THEN 3 ELSE 4 END
        """
        rows = self.conn.execute(sql, self._p(start_at, end_at, campus, meal)).fetchall()
        return [dict(r) for r in rows]

    # ---- 时段分布（页面画柱状图用，口径同上）----
    def meal_distribution(self, start_at: str, end_at: str, campus: str | None) -> list[dict]:
        sql = self._filtered_cte() + """
        SELECT meal, COUNT(*) AS orders FROM filtered GROUP BY meal
        """
        rows = self.conn.execute(sql, self._p(start_at, end_at, campus, "All")).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def _p(start_at, end_at, campus, meal) -> list[object]:
        return [start_at, end_at, campus, campus, meal, meal]
