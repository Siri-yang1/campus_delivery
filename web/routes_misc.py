"""首页、角色切换、演示时钟、定时任务、数据库说明页。"""

from flask import (
    Blueprint, flash, redirect, render_template, request, session, url_for,
)

import db as dbmod
import seed as seedmod
from config import (
    ACCEPT_TIMEOUT_MINUTES,
    AUTO_COMPLETE_MINUTES,
    CROSS_CAMPUS_FEE,
    PACKAGING_FEE,
    REASSIGN_SECONDS,
    SAME_CAMPUS_FEE,
    UNPAID_TIMEOUT_MINUTES,
)
from core.board_service import BoardService
from core.clock import advance, now_str, reset
from core.delivery_service import DeliveryService
from core.order_inventory_service import OrderInventoryService

bp = Blueprint("misc", __name__)


@bp.route("/")
def index():
    conn = dbmod.get_db()
    board = BoardService(conn)
    svc = OrderInventoryService(conn)

    day = now_str()[:10]
    stats = board.merchant_stats("M2003", day)
    counts = conn.execute(
        """
        SELECT status, COUNT(*) AS n FROM orders GROUP BY status
        """
    ).fetchall()
    summary = {r["status"]: r["n"] for r in counts}
    today = conn.execute(
        "SELECT COUNT(*) FROM orders WHERE date(created_at) = ?", (day,)
    ).fetchone()[0]
    menu_count = len(svc.browse_menu(day, include_sold_out=False))

    return render_template(
        "index.html",
        today_orders=today,
        summary=summary,
        menu_count=menu_count,
        day=day,
    )


@bp.route("/switch-role", methods=["POST"])
def switch_role():
    uid = request.form.get("user_id")
    if uid:
        session["user_id"] = uid
    return redirect(request.form.get("next") or url_for("misc.index"))


@bp.route("/demo/as/<user_id>")
def demo_as(user_id):
    """演示用快捷身份切换（录屏/截图时可固定在某个角色）。"""
    conn = dbmod.get_db()
    if conn.execute("SELECT 1 FROM app_user WHERE user_id = ?", (user_id,)).fetchone():
        session["user_id"] = user_id
    return redirect(request.args.get("next") or url_for("misc.index"))


@bp.route("/clock/advance", methods=["POST"])
def clock_advance():
    minutes = int(request.form.get("minutes", 5))
    new_now = advance(minutes)
    flash(f"System time advanced to {new_now}", "info")
    return redirect(request.form.get("next") or request.referrer or url_for("misc.index"))


@bp.route("/clock/reset", methods=["POST"])
def clock_reset():
    flash(f"System time reset to {reset()}", "info")
    return redirect(request.form.get("next") or request.referrer or url_for("misc.index"))


@bp.route("/timers/run", methods=["POST"])
def run_timers():
    conn = dbmod.get_db()
    now = now_str()
    inv = OrderInventoryService(conn)
    dsv = DeliveryService(conn)

    cancelled = inv.auto_cancel_timeout_orders(
        now, ACCEPT_TIMEOUT_MINUTES, UNPAID_TIMEOUT_MINUTES
    )
    reassigned = dsv.auto_reassign_stale(now)
    completed = dsv.auto_complete(now)

    msgs = []
    if cancelled:
        msgs.append("Auto-cancelled (timeout): " + ", ".join(cancelled))
    for order_id, old, new in reassigned:
        msgs.append(f"{order_id}: not picked up within 90 s, reassigned {old} → {new}")
    if completed:
        msgs.append("Auto-completed 30 min after delivery: " + ", ".join(completed))
    if not msgs:
        msgs.append("No rules triggered in this run (thresholds not reached)")
    for m in msgs:
        flash(m, "warn" if cancelled or reassigned else "info")
    return redirect(request.form.get("next") or request.referrer or url_for("misc.index"))


@bp.route("/demo/reset", methods=["POST"])
def demo_reset():
    dbmod.close_db()
    seedmod.build()
    session["user_id"] = "S1001"
    flash("Test data reset: seed orders and stock restored, clock back to 11:00", "info")
    return redirect(url_for("misc.index"))


@bp.route("/about")
def about():
    conn = dbmod.get_db()
    board = BoardService(conn)

    overview = board.schema_overview()
    db_stats = board.db_stats()

    tracking_plan = board.explain(
        """
        SELECT o.order_id, o.status, e.occurred_at, e.to_status, e.reason
        FROM orders o
        JOIN delivery d ON d.order_id = o.order_id
        JOIN order_status_event e ON e.order_id = o.order_id
        WHERE o.order_id = ?
        ORDER BY e.occurred_at
        """,
        ("O20261204-H01",),
    )
    stats_plan = board.explain(
        """
        SELECT COUNT(*), AVG(delivery_minutes)
        FROM v_completed_order v
        WHERE v.created_at >= ? AND v.created_at < ?
          AND v.order_campus_id = ?
        """,
        ("2026-12-04 00:00:00", "2026-12-05 00:00:00", "E"),
    )

    return render_template(
        "about.html",
        overview=overview,
        db_stats=db_stats,
        tracking_plan=tracking_plan,
        stats_plan=stats_plan,
        promise_minutes=15,
        accept_timeout=ACCEPT_TIMEOUT_MINUTES,
        unpaid_timeout=UNPAID_TIMEOUT_MINUTES,
        reassign_seconds=REASSIGN_SECONDS,
        auto_complete=AUTO_COMPLETE_MINUTES,
        cross_fee=CROSS_CAMPUS_FEE,
        same_fee=SAME_CAMPUS_FEE,
        packaging_fee=PACKAGING_FEE,
    )
