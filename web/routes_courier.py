"""骑手端：待取餐 / 配送中任务、取餐、送达、抢单。"""

from flask import Blueprint, flash, g, redirect, render_template, url_for

import db as dbmod
from core.board_service import BoardService
from core.clock import now_str
from core.delivery_service import DeliveryError, DeliveryService

bp = Blueprint("courier", __name__)


def _require_courier():
    if not g.user or g.user["role"] != "COURIER":
        flash("This account has no courier access. Switch account in the top right and try again.", "warn")
        return False
    return True


@bp.route("/courier")
def board():
    if not _require_courier():
        return redirect(url_for("misc.index"))

    conn = dbmod.get_db()
    svc = BoardService(conn)
    tasks = svc.courier_tasks(g.user["user_id"])
    stats = svc.courier_stats(g.user["user_id"], now_str()[:10])
    open_accepts = svc.open_accepts(g.user["user_id"])

    return render_template(
        "courier.html", tasks=tasks, stats=stats, open_accepts=open_accepts
    )


@bp.route("/courier/<order_id>/pickup", methods=["POST"])
def pickup(order_id):
    if not _require_courier():
        return redirect(url_for("misc.index"))
    conn = dbmod.get_db()
    dsv = DeliveryService(conn)
    try:
        promised = dsv.pickup(order_id, g.user["user_id"], now_str())
        flash(f"{order_id} picked up; promised by {promised} (pickup + 15 min)", "ok")
    except DeliveryError as exc:
        flash(f"Pickup failed: {exc}", "error")
    return redirect(url_for("courier.board"))


@bp.route("/courier/<order_id>/deliver", methods=["POST"])
def deliver(order_id):
    if not _require_courier():
        return redirect(url_for("misc.index"))
    conn = dbmod.get_db()
    dsv = DeliveryService(conn)
    try:
        late = dsv.deliver(order_id, g.user["user_id"], now_str())
        if late:
            flash(f"{order_id} delivered late — recorded as a late order", "warn")
        else:
            flash(f"{order_id} delivered within the promised time", "ok")
    except DeliveryError as exc:
        flash(f"Delivery failed: {exc}", "error")
    return redirect(url_for("courier.board"))


@bp.route("/courier/<order_id>/claim", methods=["POST"])
def claim(order_id):
    if not _require_courier():
        return redirect(url_for("misc.index"))
    conn = dbmod.get_db()
    dsv = DeliveryService(conn)
    try:
        dsv.assign(order_id, g.user["user_id"], now_str())
        flash(f"Claimed {order_id}", "ok")
    except DeliveryError as exc:
        flash(f"Acceptance failed: {exc}", "error")
    return redirect(url_for("courier.board"))
