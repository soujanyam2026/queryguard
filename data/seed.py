"""Reproducible seed script for QueryGuard's commerce_ops database.

Supports both SQLite (zero-setup local mirror) and MySQL 8.0.
Embeds three realistic, inspectable operational anomalies so investigations
produce concrete, verifiable root-cause findings:

1. Refund Spike (2026-10-15 .. 2026-10-31):
   Carrier 'SwiftShip' in the 'West' region suffers hub delays (>6 days) and
   elevated damaged/late_delivery refunds, heavily concentrated on SKU EL-401.
2. Payment Gateway Timeout Cluster (2026-10-20 .. 2026-10-27):
   Gateway 'PayFast' exhibits a high 'gateway_timeout' failure rate on 'card'
   payments above $250.
3. Support Ticket Escalation (2026-10-18 .. 2026-10-31):
   High/urgent 'shipping_delay' and 'refund_request' tickets surge among West
   region 'pro' and 'enterprise' customers.
"""

from __future__ import annotations

import argparse
import os
import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

from dotenv import load_dotenv

try:
    from faker import Faker
except ImportError:
    Faker = None


SQLITE_SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS customers (
    customer_id INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    region TEXT NOT NULL CHECK (region IN ('North', 'South', 'East', 'West')),
    tier TEXT NOT NULL CHECK (tier IN ('standard', 'pro', 'enterprise')),
    created_at TEXT NOT NULL,
    is_deleted INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS products (
    product_id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku TEXT NOT NULL UNIQUE,
    product_name TEXT NOT NULL,
    category TEXT NOT NULL CHECK (category IN ('electronics', 'home', 'apparel', 'office', 'fitness')),
    unit_price REAL NOT NULL,
    supplier_name TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS marketing_campaigns (
    campaign_id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_name TEXT NOT NULL,
    channel TEXT NOT NULL CHECK (channel IN ('email', 'paid_search', 'social', 'affiliate')),
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    budget_usd REAL NOT NULL,
    conversions INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS orders (
    order_id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL,
    campaign_id INTEGER NULL,
    order_date TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('completed', 'cancelled', 'refunded', 'pending')),
    total_amount REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'USD',
    is_deleted INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (customer_id) REFERENCES customers(customer_id),
    FOREIGN KEY (campaign_id) REFERENCES marketing_campaigns(campaign_id)
);

CREATE TABLE IF NOT EXISTS order_items (
    order_item_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    quantity INTEGER NOT NULL,
    unit_price REAL NOT NULL,
    FOREIGN KEY (order_id) REFERENCES orders(order_id),
    FOREIGN KEY (product_id) REFERENCES products(product_id)
);

CREATE TABLE IF NOT EXISTS shipments (
    shipment_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    carrier TEXT NOT NULL CHECK (carrier IN ('FastFreight', 'SwiftShip', 'NorthStar', 'EcoPost')),
    shipped_date TEXT NOT NULL,
    promised_date TEXT NOT NULL,
    delivered_date TEXT NULL,
    delivery_days INTEGER NULL,
    status TEXT NOT NULL CHECK (status IN ('delivered', 'delayed', 'lost', 'in_transit')),
    FOREIGN KEY (order_id) REFERENCES orders(order_id)
);

CREATE TABLE IF NOT EXISTS payments (
    payment_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    gateway TEXT NOT NULL CHECK (gateway IN ('Stripe', 'PayFast', 'Adyen')),
    method TEXT NOT NULL CHECK (method IN ('card', 'wallet', 'bank_transfer')),
    amount REAL NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('succeeded', 'failed', 'pending')),
    error_code TEXT NULL,
    payment_date TEXT NOT NULL,
    FOREIGN KEY (order_id) REFERENCES orders(order_id)
);

CREATE TABLE IF NOT EXISTS refunds (
    refund_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    refund_date TEXT NOT NULL,
    amount REAL NOT NULL,
    reason TEXT NOT NULL CHECK (reason IN ('late_delivery', 'damaged', 'wrong_item', 'buyer_remorse', 'duplicate_charge')),
    refund_status TEXT NOT NULL CHECK (refund_status IN ('processed', 'pending', 'rejected')),
    FOREIGN KEY (order_id) REFERENCES orders(order_id)
);

CREATE TABLE IF NOT EXISTS support_tickets (
    ticket_id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL,
    order_id INTEGER NULL,
    created_date TEXT NOT NULL,
    category TEXT NOT NULL CHECK (category IN ('shipping_delay', 'refund_request', 'payment_issue', 'product_question', 'account')),
    priority TEXT NOT NULL CHECK (priority IN ('low', 'medium', 'high', 'urgent')),
    status TEXT NOT NULL CHECK (status IN ('open', 'resolved', 'escalated')),
    resolution_hours REAL NULL,
    FOREIGN KEY (customer_id) REFERENCES customers(customer_id),
    FOREIGN KEY (order_id) REFERENCES orders(order_id)
);

CREATE TABLE IF NOT EXISTS warehouse_inventory (
    inventory_id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL,
    warehouse_region TEXT NOT NULL CHECK (warehouse_region IN ('North', 'South', 'East', 'West')),
    stock_on_hand INTEGER NOT NULL,
    reorder_point INTEGER NOT NULL,
    last_restocked_date TEXT NOT NULL,
    UNIQUE(product_id, warehouse_region),
    FOREIGN KEY (product_id) REFERENCES products(product_id)
);

CREATE INDEX IF NOT EXISTS idx_orders_date_status ON orders(order_date, status);
CREATE INDEX IF NOT EXISTS idx_shipments_carrier_date ON shipments(carrier, shipped_date);
CREATE INDEX IF NOT EXISTS idx_payments_gateway_date ON payments(gateway, payment_date);
CREATE INDEX IF NOT EXISTS idx_refunds_date_reason ON refunds(refund_date, reason);
CREATE INDEX IF NOT EXISTS idx_tickets_date_category ON support_tickets(created_date, category);
"""


PRODUCTS = [
    ("EL-401", "AeroSound Wireless Headset", "electronics", 189.00, "SonicCore Ltd"),
    ("EL-402", "VoltEdge 65W USB-C Charger", "electronics", 54.00, "SonicCore Ltd"),
    ("EL-403", "ClearView 4K Webcam", "electronics", 149.00, "OptiWorks Inc"),
    ("HM-101", "Ceramic Pour-Over Kettle", "home", 78.00, "HearthHome Co"),
    ("HM-102", "Thermal Desk Carafe", "home", 42.00, "HearthHome Co"),
    ("AP-201", "Merino Commuter Hoodie", "apparel", 118.00, "NorthLoom Apparel"),
    ("AP-202", "WeatherGuard Shell Jacket", "apparel", 195.00, "NorthLoom Apparel"),
    ("OF-301", "ErgoLift Laptop Stand", "office", 89.00, "DeskCraft Supply"),
    ("OF-302", "Mechanical Keypad Pro", "office", 132.00, "DeskCraft Supply"),
    ("FT-501", "FlexBand Resistance Kit", "fitness", 64.00, "ActivePulse Gear"),
    ("FT-502", "Insulated Recovery Bottle", "fitness", 38.00, "ActivePulse Gear"),
    ("OF-303", "LED Monitor Light Bar", "office", 110.00, "OptiWorks Inc"),
]

CAMPAIGNS = [
    ("Fall Productivity Push", "email", "2026-08-15", "2026-09-15", 18000.0, 290),
    ("Back-to-Office Search", "paid_search", "2026-09-01", "2026-10-15", 42000.0, 610),
    ("Creator Audio Spotlight", "social", "2026-09-20", "2026-10-31", 26500.0, 415),
    ("Partner Q4 Kickoff", "affiliate", "2026-10-01", "2026-10-31", 15000.0, 210),
]


def _generate_dataset(seed: int = 42, n_customers: int = 450, n_orders: int = 2400):
    rng = random.Random(seed)
    fake = Faker() if Faker else None
    if fake:
        fake.seed_instance(seed)

    regions = ["North", "South", "East", "West"]
    tiers = ["standard", "pro", "enterprise"]
    tier_weights = [0.62, 0.26, 0.12]
    carriers = ["FastFreight", "SwiftShip", "NorthStar", "EcoPost"]
    gateways = ["Stripe", "PayFast", "Adyen"]
    methods = ["card", "wallet", "bank_transfer"]

    start_date = date(2026, 8, 1)
    end_date = date(2026, 10, 31)
    total_days = (end_date - start_date).days

    customers = []
    for cid in range(1, n_customers + 1):
        name = fake.name() if fake else f"Customer {cid}"
        email = f"customer{cid}@example-ops.test"
        region = rng.choice(regions)
        tier = rng.choices(tiers, weights=tier_weights, k=1)[0]
        created = (date(2025, 1, 1) + timedelta(days=rng.randint(0, 550))).isoformat()
        is_deleted = 1 if rng.random() < 0.02 else 0
        customers.append((cid, name, email, region, tier, created, is_deleted))

    products = [
        (idx + 1, sku, name, cat, price, supplier, 1)
        for idx, (sku, name, cat, price, supplier) in enumerate(PRODUCTS)
    ]

    campaigns = [
        (idx + 1, name, ch, sd, ed, budget, conv)
        for idx, (name, ch, sd, ed, budget, conv) in enumerate(CAMPAIGNS)
    ]

    inventory = []
    inv_id = 1
    for p in products:
        pid = p[0]
        for reg in regions:
            stock = rng.randint(15, 260)
            reorder = 40
            restocked = (date(2026, 9, 15) + timedelta(days=rng.randint(0, 40))).isoformat()
            inventory.append((inv_id, pid, reg, stock, reorder, restocked))
            inv_id += 1

    orders = []
    order_items = []
    shipments = []
    payments = []
    refunds = []
    tickets = []

    oi_id = 1
    sh_id = 1
    pay_id = 1
    ref_id = 1
    tkt_id = 1

    for oid in range(1, n_orders + 1):
        cust = rng.choice(customers)
        cid, _, _, region, tier, _, _ = cust
        odate = start_date + timedelta(days=rng.randint(0, total_days))
        odate_str = odate.isoformat()
        campaign_id = rng.choice([None, None, 1, 2, 3, 4])

        # Select 1-3 line items; bias EL-401 slightly higher in late October West orders
        n_items = rng.choices([1, 2, 3], weights=[0.55, 0.32, 0.13], k=1)[0]
        in_refund_window = date(2026, 10, 15) <= odate <= date(2026, 10, 31)
        in_payment_window = date(2026, 10, 20) <= odate <= date(2026, 10, 27)
        in_ticket_window = date(2026, 10, 18) <= odate <= date(2026, 10, 31)

        chosen_prods = []
        if in_refund_window and region == "West" and rng.random() < 0.36:
            chosen_prods.append(products[0])  # EL-401 AeroSound Wireless Headset
            remaining = [p for p in products if p[0] != 1]
            if n_items > 1:
                chosen_prods.extend(rng.sample(remaining, n_items - 1))
        else:
            chosen_prods = rng.sample(products, n_items)

        order_total = 0.0
        has_el401 = False
        for prod in chosen_prods:
            pid, sku, _, _, uprice, _, _ = prod
            qty = rng.choices([1, 2, 3], weights=[0.74, 0.20, 0.06], k=1)[0]
            order_total += qty * uprice
            if sku == "EL-401":
                has_el401 = True
            order_items.append((oi_id, oid, pid, qty, uprice))
            oi_id += 1
        order_total = round(order_total, 2)

        # Payment simulation (Anomaly #2: PayFast card > $250 timeout cluster Oct 20-27)
        gateway = rng.choices(gateways, weights=[0.46, 0.34, 0.20], k=1)[0]
        method = rng.choices(methods, weights=[0.68, 0.22, 0.10], k=1)[0]
        pay_status = "succeeded"
        err_code = None
        if in_payment_window and gateway == "PayFast" and method == "card" and order_total >= 250.0:
            if rng.random() < 0.58:
                pay_status = "failed"
                err_code = "gateway_timeout"
        elif rng.random() < 0.025:
            pay_status = "failed"
            err_code = rng.choice(["insufficient_funds", "card_declined", "3ds_failed"])

        payments.append((pay_id, oid, gateway, method, order_total, pay_status, err_code, odate_str))
        pay_id += 1

        if pay_status == "failed":
            orders.append((oid, cid, campaign_id, odate_str, "cancelled", order_total, "USD", 0))
            if rng.random() < 0.28:
                t_prio = "high" if order_total >= 250 else "medium"
                tickets.append((
                    tkt_id, cid, oid, odate_str, "payment_issue", t_prio,
                    rng.choice(["open", "resolved"]), round(rng.uniform(2.5, 18.0), 2)
                ))
                tkt_id += 1
            continue

        # Shipment simulation (Anomaly #1: SwiftShip in West Oct 15-31)
        carrier = rng.choices(carriers, weights=[0.30, 0.28, 0.24, 0.18], k=1)[0]
        shipped_dt = odate + timedelta(days=rng.randint(0, 1))
        promised_dt = shipped_dt + timedelta(days=3)

        is_swift_west_spike = in_refund_window and region == "West" and carrier == "SwiftShip"
        if is_swift_west_spike:
            delivery_days = rng.randint(6, 12)
            ship_status = "delayed" if rng.random() < 0.84 else "lost"
        elif rng.random() < 0.05:
            delivery_days = rng.randint(5, 8)
            ship_status = "delayed"
        else:
            delivery_days = rng.randint(2, 4)
            ship_status = "delivered"

        delivered_dt = None if ship_status == "lost" else (shipped_dt + timedelta(days=delivery_days)).isoformat()
        shipments.append((
            sh_id, oid, carrier, shipped_dt.isoformat(), promised_dt.isoformat(),
            delivered_dt, delivery_days if delivered_dt else None, ship_status
        ))
        sh_id += 1

        # Refund simulation (Anomaly #1 driven by SwiftShip/West + EL-401)
        refund_prob = 0.035
        if is_swift_west_spike:
            refund_prob = 0.62 if has_el401 else 0.38
        elif has_el401 and in_refund_window and region == "West":
            refund_prob = 0.22
        elif ship_status == "delayed":
            refund_prob = 0.16

        if rng.random() < refund_prob:
            ref_date = (shipped_dt + timedelta(days=rng.randint(2, 6))).isoformat()
            if is_swift_west_spike:
                reason = rng.choices(
                    ["late_delivery", "damaged", "wrong_item"],
                    weights=[0.52, 0.43, 0.05],
                    k=1,
                )[0]
            elif has_el401 and in_refund_window:
                reason = rng.choices(["damaged", "late_delivery", "buyer_remorse"], weights=[0.55, 0.30, 0.15], k=1)[0]
            else:
                reason = rng.choices(
                    ["buyer_remorse", "wrong_item", "late_delivery", "damaged", "duplicate_charge"],
                    weights=[0.42, 0.20, 0.18, 0.15, 0.05],
                    k=1,
                )[0]
            ref_amount = round(order_total * rng.choice([1.0, 1.0, 1.0, 0.5]), 2)
            ref_status = rng.choices(["processed", "pending"], weights=[0.88, 0.12], k=1)[0]
            refunds.append((ref_id, oid, ref_date, ref_amount, reason, ref_status))
            ref_id += 1
            order_status = "refunded"
        else:
            order_status = "completed"

        is_deleted = 1 if rng.random() < 0.01 else 0
        orders.append((oid, cid, campaign_id, odate_str, order_status, order_total, "USD", is_deleted))

        # Support ticket simulation (Anomaly #3: West pro/enterprise shipping_delay & refund_request)
        tkt_prob = 0.04
        if is_swift_west_spike and in_ticket_window:
            tkt_prob = 0.68 if tier in ("pro", "enterprise") else 0.36
        elif order_status == "refunded":
            tkt_prob = 0.28

        if rng.random() < tkt_prob:
            if is_swift_west_spike:
                cat = rng.choice(["shipping_delay", "refund_request"])
                prio = "urgent" if tier == "enterprise" else "high"
                status = rng.choices(["open", "escalated", "resolved"], weights=[0.42, 0.38, 0.20], k=1)[0]
                res_hours = round(rng.uniform(18.0, 56.0), 2) if status == "resolved" else None
            else:
                cat = rng.choice(["product_question", "account", "shipping_delay", "refund_request"])
                prio = rng.choice(["low", "medium"])
                status = rng.choices(["resolved", "open"], weights=[0.82, 0.18], k=1)[0]
                res_hours = round(rng.uniform(1.5, 14.0), 2) if status == "resolved" else None
            tkt_date = (shipped_dt + timedelta(days=rng.randint(1, 5))).isoformat()
            tickets.append((tkt_id, cid, oid, tkt_date, cat, prio, status, res_hours))
            tkt_id += 1

    return {
        "customers": customers,
        "products": products,
        "marketing_campaigns": campaigns,
        "warehouse_inventory": inventory,
        "orders": orders,
        "order_items": order_items,
        "shipments": shipments,
        "payments": payments,
        "refunds": refunds,
        "support_tickets": tickets,
    }


def seed_sqlite(db_path: Path, data: dict) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(SQLITE_SCHEMA)
        conn.executemany(
            "INSERT INTO customers VALUES (?, ?, ?, ?, ?, ?, ?)",
            data["customers"],
        )
        conn.executemany(
            "INSERT INTO products VALUES (?, ?, ?, ?, ?, ?, ?)",
            data["products"],
        )
        conn.executemany(
            "INSERT INTO marketing_campaigns VALUES (?, ?, ?, ?, ?, ?, ?)",
            data["marketing_campaigns"],
        )
        conn.executemany(
            "INSERT INTO warehouse_inventory VALUES (?, ?, ?, ?, ?, ?)",
            data["warehouse_inventory"],
        )
        conn.executemany(
            "INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            data["orders"],
        )
        conn.executemany(
            "INSERT INTO order_items VALUES (?, ?, ?, ?, ?)",
            data["order_items"],
        )
        conn.executemany(
            "INSERT INTO shipments VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            data["shipments"],
        )
        conn.executemany(
            "INSERT INTO payments VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            data["payments"],
        )
        conn.executemany(
            "INSERT INTO refunds VALUES (?, ?, ?, ?, ?, ?)",
            data["refunds"],
        )
        conn.executemany(
            "INSERT INTO support_tickets VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            data["support_tickets"],
        )
        conn.commit()
    finally:
        conn.close()


def seed_mysql(data: dict) -> None:
    import mysql.connector

    host = os.getenv("QG_MYSQL_HOST", "127.0.0.1")
    port = int(os.getenv("QG_MYSQL_PORT", "3306"))
    user = os.getenv("QG_MYSQL_ADMIN_USER", "root")
    password = os.getenv("QG_MYSQL_ADMIN_PASSWORD", "root_dev_password")
    database = os.getenv("QG_MYSQL_DATABASE", "commerce_ops")

    conn = mysql.connector.connect(host=host, port=port, user=user, password=password, database=database)
    cur = conn.cursor()
    try:
        cur.execute("SET FOREIGN_KEY_CHECKS = 0")
        for table in [
            "support_tickets", "refunds", "payments", "shipments",
            "order_items", "orders", "warehouse_inventory",
            "marketing_campaigns", "products", "customers",
        ]:
            cur.execute(f"TRUNCATE TABLE {table}")
        cur.execute("SET FOREIGN_KEY_CHECKS = 1")

        inserts = {
            "customers": "INSERT INTO customers (customer_id, full_name, email, region, tier, created_at, is_deleted) VALUES (%s,%s,%s,%s,%s,%s,%s)",
            "products": "INSERT INTO products (product_id, sku, product_name, category, unit_price, supplier_name, active) VALUES (%s,%s,%s,%s,%s,%s,%s)",
            "marketing_campaigns": "INSERT INTO marketing_campaigns (campaign_id, campaign_name, channel, start_date, end_date, budget_usd, conversions) VALUES (%s,%s,%s,%s,%s,%s,%s)",
            "warehouse_inventory": "INSERT INTO warehouse_inventory (inventory_id, product_id, warehouse_region, stock_on_hand, reorder_point, last_restocked_date) VALUES (%s,%s,%s,%s,%s,%s)",
            "orders": "INSERT INTO orders (order_id, customer_id, campaign_id, order_date, status, total_amount, currency, is_deleted) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            "order_items": "INSERT INTO order_items (order_item_id, order_id, product_id, quantity, unit_price) VALUES (%s,%s,%s,%s,%s)",
            "shipments": "INSERT INTO shipments (shipment_id, order_id, carrier, shipped_date, promised_date, delivered_date, delivery_days, status) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            "payments": "INSERT INTO payments (payment_id, order_id, gateway, method, amount, status, error_code, payment_date) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            "refunds": "INSERT INTO refunds (refund_id, order_id, refund_date, amount, reason, refund_status) VALUES (%s,%s,%s,%s,%s,%s)",
            "support_tickets": "INSERT INTO support_tickets (ticket_id, customer_id, order_id, created_date, category, priority, status, resolution_hours) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
        }
        for table, sql in inserts.items():
            cur.executemany(sql, data[table])
        conn.commit()
    finally:
        cur.close()
        conn.close()


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Seed QueryGuard commerce_ops database.")
    parser.add_argument("--backend", choices=["sqlite", "mysql"], default="sqlite")
    parser.add_argument("--sqlite-path", default="data/ops_demo.db")
    parser.add_argument("--orders", type=int, default=2400)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    data = _generate_dataset(seed=args.seed, n_orders=args.orders)
    if args.backend == "sqlite":
        target = Path(args.sqlite_path)
        seed_sqlite(target, data)
        print(f"Seeded SQLite database at {target.resolve()}")
    else:
        seed_mysql(data)
        print("Seeded MySQL database 'commerce_ops'")

    for table, rows in data.items():
        print(f"  {table:22s}: {len(rows):6d} rows")


if __name__ == "__main__":
    main()
