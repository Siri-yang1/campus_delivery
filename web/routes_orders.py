"""订单详情与状态操作：支付、取消、确认收货。"""

from flask import (
    Blueprint, flash, g, redirect, render_template, request, url_for,
)

import db as dbmod
from core.board_service import BoardService
from core.clock import now_str
from core.delivery_service import DeliveryError, DeliveryService
from core.order_inventory_service import OrderInventoryService

bp = Blueprint("orders", __name__)


@bp.route("/orders/<order_id>")
def detail(order_id):
    conn = dbmod.get_db()
    board = BoardService(conn)
    order = board.order_detail(order_id)
    if order is None:
        flash(f"Order {order_id} does not exist", "error")
        return redirect(url_for("misc.index"))

    is_owner = g.user and g.user["user_id"] == order["student_id"]
    merchant = conn.execute(
        "SELECT manager_id FROM merchant WHERE merchant_id = ?", (order["merchant_id"],)
    ).fetchone()
    is_manager = g.user and merchant and g.user["user_id"] == merchant["manager_id"]
    is_courier = g.user and g.user["user_id"] == order["courier_id"]

    can = {
        "pay": is_owner and order["status"] == "CREATED",
        "cancel": is_owner and order["status"] in ("CREATED", "PAID"),
        "confirm": is_owner and order["status"] == "DELIVERED",
        "accept": is_manager and order["status"] == "PAID",
        "pickup": is_courier and order["status"] in ("ACCEPTED", "PICKED_UP"),
        "deliver": is_courier and order["status"] == "PICKED_UP",
    }

    late_minutes = None
    if order["delivered_at"] and order["promised_delivery_at"]:
        late_minutes = conn.execute(
            "SELECT CAST(ROUND((julianday(?) - julianday(?)) * 1440) AS INTEGER)",
            (order["delivered_at"], order["promised_delivery_at"]),
        ).fetchone()[0]

    return render_template(
        "order.html", order=order, can=can, late_minutes=late_minutes,
        is_owner=is_owner, is_manager=is_manager, is_courier=is_courier,
    )


@bp.route("/orders/<order_id>/pay", methods=["POST"])
def pay(order_id):
    conn = dbmod.get_db()
    svc = OrderInventoryService(conn)
    try:
        svc.pay_order(order_id, g.user["user_id"], now_str())
        flash("Payment successful, waiting for the merchant", "ok")
    except Exception as exc:
        flash(f"Payment failed: {exc}", "error")
    return redirect(url_for("orders.detail", order_id=order_id))


@bp.route("/orders/<order_id>/cancel", methods=["POST"])
def cancel(order_id):
    conn = dbmod.get_db()
    svc = OrderInventoryService(conn)
    reason = request.form.get("reason") or "Cancelled by student"
    try:
        now = now_str()
        svc.cancel_order(
            order_id=order_id,
            actor_id=g.user["user_id"],
            cancelled_at=now,
            reason=reason,
            merchant_approved=True,
        )
        conn.execute(
            "UPDATE delivery_assignment SET ended_at = ? "
            "WHERE order_id = ? AND ended_at IS NULL",
            (now, order_id),
        )
        conn.commit()
        flash("Order cancelled; reserved stock released", "ok")
    except Exception as exc:
        flash(f"Cancellation failed: {exc}", "error")
    return redirect(url_for("orders.detail", order_id=order_id))


@bp.route("/orders/<order_id>/confirm", methods=["POST"])
def confirm(order_id):
    conn = dbmod.get_db()
    dsv = DeliveryService(conn)
    try:
        dsv.complete(order_id, now_str(), actor_id=g.user["user_id"], reason="Receipt confirmed by student")
        flash("Receipt confirmed; order completed", "ok")
    except DeliveryError as exc:
        flash(f"Confirmation failed: {exc}", "error")
    return redirect(url_for("orders.detail", order_id=order_id))
