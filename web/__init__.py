"""Flask 应用工厂：模板/静态目录、会话身份、通用模板变量。"""

import os

from flask import Flask, g, session

import db as dbmod
from config import BASE_DIR, DEFAULT_USER_ID

STATUS_LABELS = {
    "CREATED": "Awaiting payment",
    "PAID": "Awaiting acceptance",
    "ACCEPTED": "Preparing",
    "PICKED_UP": "Out for delivery",
    "DELIVERED": "Awaiting confirmation",
    "COMPLETED": "Completed",
    "CANCELLED": "Cancelled",
}

STATUS_CLASS = {
    "CREATED": "st-created",
    "PAID": "st-paid",
    "ACCEPTED": "st-accepted",
    "PICKED_UP": "st-picked",
    "DELIVERED": "st-delivered",
    "COMPLETED": "st-completed",
    "CANCELLED": "st-cancelled",
}

TRACK_LABELS = {
    "CREATED": "Placed",
    "PAID": "Paid",
    "ACCEPTED": "Accepted",
    "ASSIGNED": "Assigned",
    "PICKED_UP": "Picked up",
    "DELIVERED": "Delivered",
    "COMPLETED": "Completed",
    "CANCELLED": "Cancelled",
}


def create_app() -> Flask:
    app = Flask(
        __name__,
        template_folder=os.path.join(BASE_DIR, "templates"),
        static_folder=os.path.join(BASE_DIR, "static"),
    )
    app.secret_key = "dsc5003-demo-secret"
    app.teardown_appcontext(dbmod.close_db)

    from web.routes_misc import bp as misc_bp
    from web.routes_student import bp as student_bp
    from web.routes_orders import bp as orders_bp
    from web.routes_merchant import bp as merchant_bp
    from web.routes_courier import bp as courier_bp
    from web.routes_stats import bp as stats_bp
    from web.routes_sql import bp as sql_bp

    for bp in (misc_bp, student_bp, orders_bp, merchant_bp, courier_bp, stats_bp, sql_bp):
        app.register_blueprint(bp)

    @app.before_request
    def load_user():
        conn = dbmod.get_db()
        uid = session.get("user_id", DEFAULT_USER_ID)
        row = conn.execute(
            "SELECT u.*, c.name AS campus_name FROM app_user u "
            "LEFT JOIN campus c ON c.campus_id = u.campus_id WHERE u.user_id = ?",
            (uid,),
        ).fetchone()
        if row is None:
            session["user_id"] = uid = DEFAULT_USER_ID
            row = conn.execute(
                "SELECT u.*, c.name AS campus_name FROM app_user u "
                "LEFT JOIN campus c ON c.campus_id = u.campus_id WHERE u.user_id = ?",
                (uid,),
            ).fetchone()
        g.user = dict(row) if row else None

    @app.context_processor
    def inject():
        from core.clock import now_str

        conn = dbmod.get_db()
        users = conn.execute(
            "SELECT user_id, name, role FROM app_user "
            "ORDER BY CASE role WHEN 'STUDENT' THEN 1 WHEN 'MERCHANT' THEN 2 "
            "WHEN 'COURIER' THEN 3 ELSE 4 END, user_id"
        ).fetchall()
        merchants = conn.execute(
            "SELECT merchant_id, name, campus_id FROM merchant ORDER BY merchant_id"
        ).fetchall()
        return {
            "current_user": g.get("user"),
            "switch_users": [dict(u) for u in users],
            "merchants": [dict(m) for m in merchants],
            "status_labels": STATUS_LABELS,
            "status_class": STATUS_CLASS,
            "track_labels": TRACK_LABELS,
            "clock_text": now_str(),
        }

    @app.after_request
    def tick_demo_clock(resp):
        """演示模式下，每个业务操作后把时钟推进 1 分钟。

        否则连点几下，下单/支付/接单会挤在同一分钟，
        时间线全是 0.0 分钟，看不出流程。手动 +N 分钟仍然可用。
        """
        from flask import request

        from core.clock import advance

        skip = {
            "misc.clock_advance", "misc.clock_reset", "misc.run_timers",
            "misc.demo_reset", "misc.switch_role", "static",
        }
        if request.method == "POST" and request.endpoint not in skip:
            if resp.status_code < 400:
                advance(1)
        return resp

    @app.template_filter("yuan")
    def yuan(cents):
        if cents is None:
            return "—"
        return "¥%.2f" % (cents / 100.0)

    @app.template_filter("minute")
    def minute(value):
        if value is None:
            return "—"
        return "%.1f" % float(value)

    @app.template_filter("hm")
    def hm(ts):
        return ts[11:16] if ts else "—"

    return app
