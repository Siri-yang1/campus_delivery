"""Read-only query console: run a statement and show SQL, rows, timing and plan.

Why it exists: the screenshots alone prove the UI, not the queries. This page puts
the statement text, bound parameters, row count, elapsed milliseconds and
EXPLAIN QUERY PLAN on one screen, so "what was queried and which index it used"
is answerable in a single shot.
"""

from __future__ import annotations

import time

from flask import Blueprint, render_template, request

import db as dbmod
from core.clock import now_str

bp = Blueprint("sqlconsole", __name__)

# ---------------------------------------------------------------- presets
# Every statement is read-only and parameter-bound; no string concatenation.

SQL_TRACKING = """WITH ev AS (
    SELECT occurred_at AS ts, 0 AS ord, to_status AS label,
           COALESCE(reason, '') AS note, COALESCE(actor_id, 'SYSTEM') AS actor
    FROM order_status_event
    WHERE order_id = ?
    UNION ALL
    SELECT assigned_at, 1, 'ASSIGNED', 'dispatched', courier_id
    FROM delivery_assignment
    WHERE order_id = ?
)
SELECT ts AS "Time", label AS "Event", note AS "Detail", actor AS "Actor",
       ROUND((julianday(ts) - julianday(
             LAG(ts) OVER (ORDER BY ts, ord))) * 1440, 1) AS "Minutes since previous"
FROM ev
ORDER BY ts, ord;"""

SQL_STOCK = """SELECT ie.event_type AS "Type", ie.dish_id AS "Dish",
       d.name AS "Name", ie.quantity_delta AS "Change",
       ds.available AS "Stock after", ie.occurred_at AS "Time"
FROM inventory_event ie
JOIN dish d ON d.dish_id = ie.dish_id
JOIN daily_stock ds ON ds.dish_id = ie.dish_id
                   AND ds.stock_date = ie.stock_date
WHERE ie.order_id = ?
ORDER BY ie.event_id;"""

SQL_ASSIGN = """SELECT a.assignment_id AS "No.", u.name AS "Courier",
       u.campus_id AS "Campus", a.assigned_at AS "Assigned",
       COALESCE(a.ended_at, 'in progress') AS "Ended",
       ROUND((julianday(COALESCE(a.ended_at, ?))
              - julianday(a.assigned_at)) * 86400) AS "Seconds"
FROM delivery_assignment a
JOIN app_user u ON u.user_id = a.courier_id
WHERE a.order_id = ?
ORDER BY a.assignment_id;"""

SQL_LATE = """SELECT o.order_id AS "Order", m.name AS "Merchant",
       d.promised_delivery_at AS "Promised", d.delivered_at AS "Delivered",
       CAST(ROUND((julianday(d.delivered_at)
                   - julianday(d.promised_delivery_at)) * 1440) AS INTEGER) AS "Late minutes",
       (SELECT COUNT(*) FROM delivery_assignment a
         WHERE a.order_id = o.order_id) - 1 AS "Reassignments"
FROM orders o
JOIN delivery d ON d.order_id = o.order_id
JOIN merchant m ON m.merchant_id = o.merchant_id
WHERE o.status = 'COMPLETED'
  AND d.picked_up_at IS NOT NULL
  AND d.promised_delivery_at IS NOT NULL
  AND d.delivered_at > d.promised_delivery_at
  AND o.created_at >= ? AND o.created_at < ?
ORDER BY "Late minutes" DESC;"""

SQL_OVERDUE = """SELECT o.order_id AS "Order", m.name AS "Merchant",
       u.name AS "Courier", d.picked_up_at AS "Picked up",
       d.promised_delivery_at AS "Promised",
       CAST(ROUND((julianday(?) - julianday(d.promised_delivery_at))
                  * 1440) AS INTEGER) AS "Overdue minutes"
FROM orders o
JOIN delivery d ON d.order_id = o.order_id
JOIN merchant m ON m.merchant_id = o.merchant_id
LEFT JOIN app_user u ON u.user_id = d.courier_id
WHERE o.status = 'PICKED_UP'
  AND d.picked_up_at IS NOT NULL
  AND d.delivered_at IS NULL
  AND ? > d.promised_delivery_at
ORDER BY "Overdue minutes" DESC;"""

SQL_SUMMARY = """WITH classified AS (
    SELECT v.*, CASE
        WHEN time(created_at) >= '06:00:00' AND time(created_at) < '10:00:00' THEN 'Breakfast'
        WHEN time(created_at) >= '10:00:00' AND time(created_at) < '14:00:00' THEN 'Lunch'
        WHEN time(created_at) >= '17:00:00' AND time(created_at) < '21:00:00' THEN 'Dinner'
        ELSE 'Other' END AS meal
    FROM v_completed_order v
), filtered AS (
    SELECT c.* FROM classified c
    WHERE c.created_at >= ? AND c.created_at < ?
      AND (? IS NULL OR c.order_campus_id = ?)
)
SELECT COUNT(*) AS "Completed orders",
       (SELECT COALESCE(SUM(i.quantity), 0)
          FROM order_item i JOIN filtered f ON f.order_id = i.order_id) AS "Portions",
       ROUND(AVG(delivery_minutes), 1) AS "Avg delivery minutes",
       COUNT(is_late) AS "Determinable",
       COALESCE(SUM(is_late), 0) AS "Late orders",
       ROUND(AVG(is_late) * 100.0, 1) AS "Late %"
FROM filtered;"""


def _presets(order_id: str, day: str, campus: str | None, now: str) -> list[dict]:
    start_at = f"{day} 00:00:00"
    end_at = f"{day} 23:59:59"
    return [
        {
            "key": "tracking",
            "title": "Order tracking",
            "hint": "Status events and assignments merged into one timeline, with per-step gaps",
            "sql": SQL_TRACKING,
            "params": [order_id, order_id],
            "param_text": f"order_id = '{order_id}'",
        },
        {
            "key": "stock",
            "title": "Stock movements",
            "hint": "Reservations and releases both land here; reconcile against available stock",
            "sql": SQL_STOCK,
            "params": [order_id],
            "param_text": f"order_id = '{order_id}'",
        },
        {
            "key": "assign",
            "title": "Assignment history",
            "hint": "Reassignment appends a row and back-fills the end time of the previous one",
            "sql": SQL_ASSIGN,
            "params": [now, order_id],
            "param_text": f"order_id = '{order_id}', now = '{now}'",
        },
        {
            "key": "late",
            "title": "Late deliveries",
            "hint": "Only deliveries past the promise; orders without a promise are excluded",
            "sql": SQL_LATE,
            "params": [start_at, end_at],
            "param_text": f"created_at ∈ [{start_at}, {end_at})",
        },
        {
            "key": "overdue",
            "title": "In-transit overdue",
            "hint": "Not delivered yet but already past the promise — lateness seen in advance",
            "sql": SQL_OVERDUE,
            "params": [now, now],
            "param_text": f"now = '{now}'",
        },
        {
            "key": "summary",
            "title": "Ops summary",
            "hint": "Denominator excludes undeterminable orders; reads the completed-order view",
            "sql": SQL_SUMMARY,
            "params": [start_at, end_at, campus, campus],
            "param_text": (
                f"range [{start_at}, {end_at}], campus = "
                f"{'NULL (all)' if campus is None else repr(campus)}"
            ),
        },
    ]


def _readonly(sql: str) -> tuple[bool, str]:
    body = sql.strip().rstrip(";").strip()
    if not body:
        return False, "SQL is empty"
    if ";" in body:
        return False, "Only a single statement is allowed"
    head = body.split(None, 1)[0].upper()
    if head not in ("SELECT", "WITH"):
        return False, "Only SELECT / WITH queries are allowed"
    return True, ""


def _execute(conn, sql: str, params: list) -> dict:
    t0 = time.perf_counter()
    cur = conn.execute(sql, params)
    rows = cur.fetchall()
    elapsed = (time.perf_counter() - t0) * 1000
    columns = [d[0] for d in cur.description] if cur.description else []
    plan = [
        r[-1]
        for r in conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()
    ]
    return {
        "rows": [dict(r) for r in rows],
        "columns": columns,
        "elapsed_ms": round(elapsed, 3),
        "plan": plan,
    }


@bp.route("/sql")
def console():
    conn = dbmod.get_db()
    now = now_str()
    day = request.args.get("date") or now[:10]
    campus = request.args.get("campus") or None
    if campus == "ALL":
        campus = None
    order_id = request.args.get("order_id")
    if not order_id:
        row = conn.execute(
            "SELECT order_id FROM orders ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        order_id = row["order_id"] if row else ""

    presets = _presets(order_id, day, campus, now)
    selected_key = request.args.get("q", "tracking")
    selected = next((p for p in presets if p["key"] == selected_key), presets[0])

    run = request.args.get("run") == "1"
    result = None
    error = None
    if run:
        try:
            result = _execute(conn, selected["sql"], selected["params"])
        except Exception as exc:
            error = str(exc)

    return render_template(
        "sql.html",
        presets=presets,
        selected=selected,
        selected_key=selected_key,
        result=result,
        error=error,
        run=run,
        order_id=order_id,
        day=day,
        campus=campus or "ALL",
        now=now,
        custom_sql="",
        custom_result=None,
        custom_error=None,
    )


@bp.route("/sql/custom", methods=["POST"])
def custom():
    conn = dbmod.get_db()
    now = now_str()
    day = request.args.get("date") or request.form.get("date") or now[:10]
    campus = request.args.get("campus") or request.form.get("campus") or None
    if campus == "ALL":
        campus = None
    order_id = request.form.get("order_id", "")
    if not order_id:
        row = conn.execute(
            "SELECT order_id FROM orders ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        order_id = row["order_id"] if row else ""

    sql_text = request.form.get("sql", "")
    ok, msg = _readonly(sql_text)
    presets = _presets(order_id, day, campus, now)
    custom_result = None
    custom_error = None
    if not ok:
        custom_error = msg
    else:
        try:
            custom_result = _execute(conn, sql_text, [])
        except Exception as exc:
            custom_error = str(exc)

    return render_template(
        "sql.html",
        presets=presets,
        selected=presets[0],
        selected_key=presets[0]["key"],
        result=None,
        error=None,
        run=False,
        order_id=order_id,
        day=day,
        campus=campus or "ALL",
        now=now,
        custom_sql=sql_text,
        custom_result=custom_result,
        custom_error=custom_error,
    )
