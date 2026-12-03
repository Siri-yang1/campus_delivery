# Campus Delivery

A cross-campus food ordering and delivery system built with Flask and SQLite.
Students order, merchants accept and dispatch, couriers pick up and deliver, and every
state change is written to a single relational schema.

---

## Requirements

| Item | Version |
| --- | --- |
| Python | 3.10 or newer (developed on 3.13) |
| Flask | 3.1 (see `requirements.txt`) |
| SQLite | 3.35 or newer — bundled with Python |

No database server, no API keys, no external services.

```bash
pip install -r requirements.txt
```

---

## How to run

```bash
pip install -r requirements.txt
python seed.py          # optional: build data/app.db with demo data
python run.py           # http://127.0.0.1:5000
```

`run.py` builds the database automatically on first start if `data/app.db` is missing,
so `python seed.py` is only needed to rebuild it.

Set `APP_DEBUG=1` before `python run.py` to enable the reloader.

**Tests**

```bash
python -m unittest discover -s tests -v
```

**Clock.** Every timestamp in the system comes from `data/clock.json`, not from the wall
clock, so timeout rules can be exercised without waiting. The staging bar in the UI can
advance it or run the scheduled rule checks.

**Account switching.** There is no login. The account selector in the top bar switches
between a student, the three merchant managers and the couriers, which is what makes the
whole order lifecycle reachable from one browser.

---

## Project structure

```text
.
├── run.py                        Entry point; builds the database on first run
├── config.py                     Paths and business constants (promise = 15 min,
│                                 payment/acceptance timeouts, delivery and packaging fees)
├── db.py                         Connection per request, foreign keys enforced
├── seed.py                       Builds data/app.db from schema.sql + demo data
├── core/
│   ├── order_inventory_service.py   Menu, order placement, payment, acceptance, cancellation
│   ├── delivery_service.py          Dispatch, reassignment, pickup, delivery, completion,
│   │                                scheduled rule checks
│   ├── stats_service.py             Dashboard aggregations
│   ├── board_service.py             Read models for merchant / courier / monitoring pages
│   └── clock.py                     Server-side clock used for all timestamps
├── web/
│   ├── __init__.py               App factory, session account, shared template context
│   ├── routes_student.py         Menu, place order, my orders
│   ├── routes_orders.py          Order detail, pay, cancel, confirm receipt
│   ├── routes_merchant.py        Merchant board, accept and dispatch, reassign
│   ├── routes_courier.py         Courier tasks, pickup, deliver, claim
│   ├── routes_stats.py           Dashboard and delivery monitoring
│   ├── routes_sql.py             Read-only query console
│   └── routes_misc.py            Home, account switch, clock, rule checks, data dictionary
├── templates/                    Jinja templates, one per page
├── static/
│   ├── css/app.css               All styling
│   └── img/delivery_flow.svg     Order and delivery flow diagram
├── tests/
│   └── test_flow.py              Service-level tests: state machine, stock, reassignment
└── data/
    └── schema.sql                DDL — 11 tables, 6 indexes, 1 view
```

`data/app.db` and `data/clock.json` are generated at runtime and are ignored by git.

---

## Pages

| Path | Purpose |
| --- | --- |
| `/` (site root) | Work queue and today's numbers |
| `/menu` | Browse dishes by campus and place an order |
| `/student/orders` | The current student's orders |
| `/orders/<id>` | Order detail, actions, timeline, per-order data flow |
| `/merchant` | Merchant board: accept, dispatch, reassign |
| `/courier` | Courier tasks: pickup, deliver |
| `/stats` | Dashboard with campus / date / meal filters |
| `/monitor` | In-transit overdue alert and assignment log |
| `/sql` | Read-only query console with plans and timings |
| `/about` | Data dictionary: tables, indexes, view, plans |

---

## Data model in one paragraph

Eleven tables cover reference data (`campus`, `app_user`, `merchant`, `dish`), daily stock
(`daily_stock`, `inventory_event`), orders (`orders`, `order_item`), delivery
(`delivery`, `delivery_assignment`) and the audit trail (`order_status_event`).
`delivery` holds exactly one row per order; `delivery_assignment` keeps every dispatch as a
separate row and closes the previous one with `ended_at`. The view `v_completed_order`
derives delivery minutes and the late flag, so lateness has a single definition.
