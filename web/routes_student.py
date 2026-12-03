"""学生端：浏览菜单、下单、我的订单。"""

from collections import OrderedDict

from flask import (
    Blueprint, flash, g, redirect, render_template, request, url_for,
)

import db as dbmod
from config import CROSS_CAMPUS_FEE, PACKAGING_FEE, SAME_CAMPUS_FEE
from core.board_service import BoardService
from core.clock import now_str
from core.order_inventory_service import OrderInventoryService, OrderItemInput

bp = Blueprint("student", __name__)


def _require_student():
    if not g.user or g.user["role"] != "STUDENT":
        flash("This account cannot place orders. Switch account in the top right and try again.", "warn")
        return False
    return True


@bp.route("/menu")
def menu():
    conn = dbmod.get_db()
    svc = OrderInventoryService(conn)
    day = now_str()[:10]
    campus = request.args.get("campus") or None

    dishes = svc.browse_menu(day, campus_id=campus)

    grouped: "OrderedDict[str, dict]" = OrderedDict()
    for d in dishes:
        m = grouped.setdefault(
            d.merchant_id,
            {
                "merchant_id": d.merchant_id,
                "merchant_name": d.merchant_name,
                "campus_id": d.merchant_campus_id,
                "campus_name": "East Campus" if d.merchant_campus_id == "E" else "West Campus",
                "dishes": [],
            },
        )
        m["dishes"].append(d)

    student_campus = g.user["campus_id"] if g.user else "E"
    return render_template(
        "menu.html",
        grouped=list(grouped.values()),
        campus=campus,
        day=day,
        student_campus=student_campus,
    )


@bp.route("/student/order", methods=["POST"])
def create_order():
    if not _require_student():
        return redirect(url_for("student.menu"))

    conn = dbmod.get_db()
    svc = OrderInventoryService(conn)

    merchant_id = request.form.get("merchant_id")
    address = (request.form.get("address") or "").strip()
    if not address:
        flash("Please enter a delivery address", "warn")
        return redirect(url_for("student.menu"))

    items = []
    for key, value in request.form.items():
        if key.startswith("qty_"):
            try:
                qty = int(value or 0)
            except ValueError:
                continue
            if qty > 0:
                items.append(OrderItemInput(key[4:], qty))
    if not items:
        flash("Please select at least one dish", "warn")
        return redirect(url_for("student.menu"))

    merchant = conn.execute(
        "SELECT merchant_id, campus_id FROM merchant WHERE merchant_id = ?",
        (merchant_id,),
    ).fetchone()
    if merchant is None:
        flash("Merchant not found", "error")
        return redirect(url_for("student.menu"))

    cross = merchant["campus_id"] != g.user["campus_id"]
    delivery_fee = CROSS_CAMPUS_FEE if cross else SAME_CAMPUS_FEE
    now = now_str()
    order_id = _next_order_id(conn, now[:10])

    try:
        svc.create_order(
            order_id=order_id,
            student_id=g.user["user_id"],
            order_campus_id=g.user["campus_id"],
            merchant_id=merchant_id,
            address_snapshot=address,
            items=items,
            created_at=now,
            delivery_fee_cents=delivery_fee,
            packaging_fee_cents=PACKAGING_FEE,
            stock_date=now[:10],
        )
    except Exception as exc:  # 业务异常直接回显，便于演示"库存不足"等分支
        flash(f"Order failed: {exc}", "error")
        return redirect(url_for("student.menu"))

    flash(f"Order {order_id} created and stock reserved — please complete payment", "ok")
    return redirect(url_for("orders.detail", order_id=order_id))


@bp.route("/student/orders")
def my_orders():
    if not _require_student():
        return redirect(url_for("misc.index"))
    conn = dbmod.get_db()
    board = BoardService(conn)
    return render_template("orders.html", orders=board.student_orders(g.user["user_id"]))


def _next_order_id(conn, date_str: str) -> str:
    """当天流水号 +1。

    历史种子数据的单号是 O20261204-H01 这种带字母的，不能直接参与数值比较，
    所以只挑后缀是全数字的单号来取最大值。
    """
    prefix = "O" + date_str.replace("-", "") + "-"
    rows = conn.execute(
        "SELECT order_id FROM orders WHERE order_id LIKE ?", (prefix + "%",)
    ).fetchall()
    nums = [
        int(r[0][len(prefix):])
        for r in rows
        if r[0][len(prefix):].isdigit()
    ]
    return f"{prefix}{max(nums, default=0) + 1:04d}"
