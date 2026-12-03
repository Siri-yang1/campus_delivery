"""商家工作台：接单派单、改派、当日经营数据。"""

from flask import (
    Blueprint, flash, g, redirect, render_template, request, url_for,
)

import db as dbmod
from config import PROMISE_MINUTES
from core.board_service import BoardService
from core.clock import now_str
from core.delivery_service import DeliveryError, DeliveryService
from core.order_inventory_service import OrderInventoryService

bp = Blueprint("merchant", __name__)


def _current_merchant(conn):
    if not g.user or g.user["role"] != "MERCHANT":
        return None
    return conn.execute(
        "SELECT * FROM merchant WHERE manager_id = ?", (g.user["user_id"],)
    ).fetchone()


@bp.route("/merchant")
def board():
    conn = dbmod.get_db()
    merchant = _current_merchant(conn)
    if merchant is None:
        flash("This account has no merchant access. Switch account in the top right and try again.", "warn")
        return redirect(url_for("misc.index"))

    board_svc = BoardService(conn)
    groups = board_svc.merchant_orders(merchant["merchant_id"])
    day = now_str()[:10]
    stats = board_svc.merchant_stats(merchant["merchant_id"], day)
    couriers = conn.execute(
        "SELECT u.user_id, u.name, u.campus_id, "
        "(SELECT COUNT(*) FROM delivery d WHERE d.courier_id = u.user_id "
        " AND d.delivered_at IS NULL) AS active "
        "FROM app_user u WHERE u.role = 'COURIER' ORDER BY active, u.user_id"
    ).fetchall()

    return render_template(
        "merchant.html",
        merchant=dict(merchant),
        groups=groups,
        stats=stats,
        couriers=[dict(c) for c in couriers],
        day=day,
        promise_minutes=PROMISE_MINUTES,
    )


@bp.route("/merchant/<order_id>/accept", methods=["POST"])
def accept(order_id):
    conn = dbmod.get_db()
    merchant = _current_merchant(conn)
    if merchant is None:
        flash("This account has no merchant access", "warn")
        return redirect(url_for("misc.index"))

    now = now_str()
    inv = OrderInventoryService(conn)
    dsv = DeliveryService(conn)

    try:
        inv.accept_order(order_id, g.user["user_id"], now)
        dsv.open_task(order_id)
        courier = dsv.pick_courier(prefer_campus=merchant["campus_id"])
        if courier is None:
            flash(f"Order {order_id} accepted, but no courier is available", "warn")
        else:
            dsv.assign(order_id, courier["user_id"], now)
            flash(
                f"Order {order_id} accepted and assigned to {courier['name']}"
                f" ({courier['active']} orders in transit — fewest load first)",
                "ok",
            )
    except Exception as exc:
        flash(f"Acceptance failed: {exc}", "error")

    return redirect(url_for("merchant.board"))


@bp.route("/merchant/<order_id>/reassign", methods=["POST"])
def reassign(order_id):
    conn = dbmod.get_db()
    if _current_merchant(conn) is None:
        flash("This account has no merchant access", "warn")
        return redirect(url_for("misc.index"))

    dsv = DeliveryService(conn)
    try:
        changed = dsv.reassign(order_id, now_str())
        if changed is None:
            flash(f"{order_id} reached the reassignment limit (3); needs manual handling", "warn")
        else:
            flash(f"{order_id} reassigned: {changed[0]} → {changed[1]}", "ok")
    except DeliveryError as exc:
        flash(f"Reassignment failed: {exc}", "error")
    return redirect(url_for("merchant.board"))
