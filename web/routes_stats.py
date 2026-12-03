"""数据看板（5 号指标）与配送监控（4 号在途预警）。"""

from flask import Blueprint, render_template, request

import db as dbmod
from config import AUTO_COMPLETE_MINUTES, PROMISE_MINUTES
from core.clock import now_str
from core.delivery_service import DeliveryService
from core.stats_service import MEALS, StatsService

bp = Blueprint("stats", __name__)


def _range_from_args():
    now = now_str()
    day = request.args.get("date") or now[:10]
    campus = request.args.get("campus") or None
    if campus == "ALL":
        campus = None
    meal = request.args.get("meal") or "All"
    if meal not in MEALS:
        meal = "All"
    start_at = f"{day} 00:00:00"
    end_at = f"{day} 23:59:59"
    return day, campus, meal, start_at, end_at


@bp.route("/stats")
def dashboard():
    conn = dbmod.get_db()
    svc = StatsService(conn)
    day, campus, meal, start_at, end_at = _range_from_args()

    summary = svc.summary(start_at, end_at, campus, meal)
    top = svc.top_dishes(start_at, end_at, campus, meal)
    rows = svc.campus_breakdown(start_at, end_at, campus, meal)
    meals = svc.meal_distribution(start_at, end_at, campus)

    meal_map = {m["meal"]: m["orders"] for m in meals}
    total_meal = sum(meal_map.values()) or 1

    return render_template(
        "stats.html",
        summary=summary,
        top=top,
        rows=rows,
        meals=meals,
        meal_map=meal_map,
        total_meal=total_meal,
        day=day,
        campus=campus or "ALL",
        meal=meal,
        meals_options=MEALS,
    )


@bp.route("/monitor")
def monitor():
    conn = dbmod.get_db()
    dsv = DeliveryService(conn)
    now = now_str()

    in_transit = [dict(r) for r in dsv.in_transit()]
    overdue = dsv.overdue(now)

    recent = conn.execute(
        """
        SELECT a.assignment_id, a.order_id, a.assigned_at, a.ended_at,
               u.name AS courier_name, o.status
        FROM delivery_assignment a
        JOIN app_user u ON u.user_id = a.courier_id
        JOIN orders o ON o.order_id = a.order_id
        ORDER BY a.assigned_at DESC, a.assignment_id DESC
        LIMIT 12
        """
    ).fetchall()

    pending = conn.execute(
        """
        SELECT o.order_id, o.status, o.created_at, o.paid_at, m.name AS merchant_name
        FROM orders o JOIN merchant m ON m.merchant_id = o.merchant_id
        WHERE o.status IN ('CREATED', 'PAID')
        ORDER BY o.created_at
        """
    ).fetchall()

    return render_template(
        "monitor.html",
        in_transit=in_transit,
        overdue=overdue,
        recent=[dict(r) for r in recent],
        pending=[dict(r) for r in pending],
        now=now,
        promise_minutes=PROMISE_MINUTES,
        auto_complete=AUTO_COMPLETE_MINUTES,
    )
