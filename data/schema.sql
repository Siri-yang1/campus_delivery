-- SQLite 3; enable foreign keys on EVERY connection. All timestamps: Beijing time YYYY-MM-DD HH:MM:SS.
PRAGMA foreign_keys=ON;
CREATE TABLE campus(campus_id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE app_user(user_id TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('STUDENT','MERCHANT','COURIER','ADMIN')), campus_id TEXT REFERENCES campus);
CREATE TABLE merchant(merchant_id TEXT PRIMARY KEY, name TEXT NOT NULL, campus_id TEXT NOT NULL REFERENCES campus, manager_id TEXT NOT NULL REFERENCES app_user);
CREATE TABLE dish(dish_id TEXT PRIMARY KEY, merchant_id TEXT NOT NULL REFERENCES merchant, name TEXT NOT NULL, price_cents INTEGER NOT NULL CHECK(price_cents>=0), active INTEGER NOT NULL DEFAULT 1 CHECK(active IN(0,1)), UNIQUE(dish_id,merchant_id));
CREATE TABLE daily_stock(dish_id TEXT NOT NULL REFERENCES dish, stock_date TEXT NOT NULL, available INTEGER NOT NULL CHECK(typeof(available)='integer' AND available>=0), PRIMARY KEY(dish_id,stock_date));
CREATE TABLE orders(order_id TEXT PRIMARY KEY, student_id TEXT NOT NULL REFERENCES app_user, order_campus_id TEXT NOT NULL REFERENCES campus, merchant_id TEXT NOT NULL REFERENCES merchant, address_snapshot TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN('CREATED','PAID','ACCEPTED','PICKED_UP','DELIVERED','COMPLETED','CANCELLED')), created_at TEXT NOT NULL, paid_at TEXT, accepted_at TEXT, completed_at TEXT, cancelled_at TEXT, delivery_fee_cents INTEGER NOT NULL DEFAULT 0 CHECK(delivery_fee_cents>=0), packaging_fee_cents INTEGER NOT NULL DEFAULT 0 CHECK(packaging_fee_cents>=0), UNIQUE(order_id,merchant_id));
CREATE TABLE order_item(order_id TEXT NOT NULL, dish_id TEXT NOT NULL, merchant_id TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(typeof(quantity)='integer' AND quantity>0), unit_price_cents INTEGER NOT NULL CHECK(unit_price_cents>=0), dish_name_snapshot TEXT NOT NULL, PRIMARY KEY(order_id,dish_id), FOREIGN KEY(order_id,merchant_id) REFERENCES orders(order_id,merchant_id), FOREIGN KEY(dish_id,merchant_id) REFERENCES dish(dish_id,merchant_id));
CREATE TABLE inventory_event(event_id INTEGER PRIMARY KEY, order_id TEXT NOT NULL, dish_id TEXT NOT NULL, stock_date TEXT NOT NULL, event_type TEXT NOT NULL CHECK(event_type IN('RESERVE','RELEASE')), quantity_delta INTEGER NOT NULL CHECK(typeof(quantity_delta)='integer'), occurred_at TEXT NOT NULL, FOREIGN KEY(order_id,dish_id) REFERENCES order_item, FOREIGN KEY(dish_id,stock_date) REFERENCES daily_stock, UNIQUE(order_id,dish_id,event_type), CHECK((event_type='RESERVE' AND quantity_delta<0) OR (event_type='RELEASE' AND quantity_delta>0)));
CREATE TABLE delivery(order_id TEXT PRIMARY KEY REFERENCES orders, courier_id TEXT REFERENCES app_user, assigned_at TEXT, picked_up_at TEXT, delivered_at TEXT, promised_delivery_at TEXT, CHECK(delivered_at IS NULL OR picked_up_at IS NULL OR delivered_at>=picked_up_at));
CREATE TABLE delivery_assignment(assignment_id INTEGER PRIMARY KEY, order_id TEXT NOT NULL REFERENCES delivery, courier_id TEXT NOT NULL REFERENCES app_user, assigned_at TEXT NOT NULL, ended_at TEXT, CHECK(ended_at IS NULL OR ended_at>=assigned_at));
CREATE TABLE order_status_event(event_id INTEGER PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders, from_status TEXT, to_status TEXT NOT NULL CHECK(to_status IN('CREATED','PAID','ACCEPTED','PICKED_UP','DELIVERED','COMPLETED','CANCELLED')), occurred_at TEXT NOT NULL, actor_id TEXT REFERENCES app_user, reason TEXT);
CREATE INDEX idx_orders_stats ON orders(status,order_campus_id,created_at);
CREATE INDEX idx_orders_timeout ON orders(status,paid_at);
CREATE INDEX idx_delivery_courier ON delivery(courier_id);
CREATE INDEX idx_item_dish ON order_item(dish_id);
CREATE INDEX idx_status_order_time ON order_status_event(order_id,occurred_at);
CREATE VIEW v_completed_order AS
SELECT o.*, c.name AS campus_name,m.name AS merchant_name,m.campus_id AS merchant_campus_id,d.picked_up_at,d.delivered_at,d.promised_delivery_at,
CASE WHEN d.picked_up_at IS NOT NULL AND d.delivered_at>=d.picked_up_at THEN (strftime('%s',d.delivered_at)-strftime('%s',d.picked_up_at))/60.0 END AS delivery_minutes,
CASE WHEN d.delivered_at IS NOT NULL AND d.promised_delivery_at IS NOT NULL AND d.picked_up_at IS NOT NULL AND d.delivered_at>=d.picked_up_at THEN CASE WHEN d.delivered_at>d.promised_delivery_at THEN 1 ELSE 0 END END AS is_late
FROM orders o JOIN campus c ON c.campus_id=o.order_campus_id JOIN merchant m ON m.merchant_id=o.merchant_id LEFT JOIN delivery d ON d.order_id=o.order_id WHERE o.status='COMPLETED';

CREATE INDEX IF NOT EXISTS idx_assignment_order ON delivery_assignment(order_id,assigned_at);
