from __future__ import annotations

import json
import math
import re
import sqlite3
import sys
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse


DB_PATH = Path(__file__).parent / "expim.db"


def connect_db():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def initialize_db():
    with connect_db() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS product (
                id INTEGER PRIMARY KEY, sku TEXT NOT NULL UNIQUE, name TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS marketplace (
                id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, name TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS marketplace_listing (
                id INTEGER PRIMARY KEY,
                product_id INTEGER NOT NULL REFERENCES product(id),
                marketplace_id INTEGER NOT NULL REFERENCES marketplace(id),
                external_product_id TEXT NOT NULL,
                UNIQUE(marketplace_id, external_product_id)
            );
            CREATE TABLE IF NOT EXISTS receipt (
                id INTEGER PRIMARY KEY, occurred_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS receipt_line (
                id INTEGER PRIMARY KEY,
                receipt_id INTEGER NOT NULL REFERENCES receipt(id),
                product_id INTEGER NOT NULL REFERENCES product(id),
                quantity INTEGER NOT NULL CHECK(quantity > 0),
                unit_cost_minor INTEGER NOT NULL CHECK(unit_cost_minor >= 0)
            );
            CREATE TABLE IF NOT EXISTS sale (
                id INTEGER PRIMARY KEY,
                marketplace_id INTEGER NOT NULL REFERENCES marketplace(id),
                external_id TEXT NOT NULL UNIQUE,
                occurred_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sale_line (
                id INTEGER PRIMARY KEY,
                sale_id INTEGER NOT NULL REFERENCES sale(id),
                product_id INTEGER NOT NULL REFERENCES product(id),
                quantity INTEGER NOT NULL CHECK(quantity > 0),
                unit_price_minor INTEGER NOT NULL CHECK(unit_price_minor >= 0)
            );
            CREATE TABLE IF NOT EXISTS fifo_allocation (
                id INTEGER PRIMARY KEY,
                sale_line_id INTEGER NOT NULL REFERENCES sale_line(id) ON DELETE CASCADE,
                receipt_line_id INTEGER NOT NULL REFERENCES receipt_line(id),
                quantity INTEGER NOT NULL CHECK(quantity > 0),
                unit_cost_minor INTEGER NOT NULL CHECK(unit_cost_minor >= 0)
            );
            CREATE TABLE IF NOT EXISTS financial_operation (
                id INTEGER PRIMARY KEY,
                marketplace_id INTEGER REFERENCES marketplace(id),
                sale_id INTEGER REFERENCES sale(id),
                product_id INTEGER REFERENCES product(id),
                occurred_at TEXT NOT NULL,
                operation_type TEXT NOT NULL,
                amount_minor INTEGER NOT NULL,
                description TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_receipt_date ON receipt(occurred_at);
            CREATE INDEX IF NOT EXISTS idx_sale_date ON sale(occurred_at);
            CREATE INDEX IF NOT EXISTS idx_finance_date ON financial_operation(occurred_at);
            """
        )
        reset_demo_data(db)
        seed_data(db)
        recalculate_fifo(db)


def reset_demo_data(db):
    for table in (
        "financial_operation", "fifo_allocation", "sale_line", "sale",
        "receipt_line", "receipt", "marketplace_listing", "product", "marketplace",
    ):
        db.execute(f"DELETE FROM {table}")


def seed_data(db):
    product_names = [
        "Кофемолка", "Термокружка", "Беспроводная мышь", "Настольная лампа",
        "Органайзер", "Пауэрбанк", "Наушники", "Подставка для ноутбука",
        "Увлажнитель воздуха", "Кабель USB-C",
    ]
    products_data = [(f"SKU-{i:03d}", name) for i, name in enumerate(product_names, start=1)]
    db.executemany("INSERT INTO product(sku, name) VALUES (?, ?)", products_data)
    db.executemany("INSERT INTO marketplace(code, name) VALUES (?, ?)", [("ozon", "Ozon"), ("wb", "Wildberries")])
    products = {r["sku"]: r["id"] for r in db.execute("SELECT id, sku FROM product")}
    markets = {r["code"]: r["id"] for r in db.execute("SELECT id, code FROM marketplace")}
    db.executemany(
        "INSERT INTO marketplace_listing(product_id, marketplace_id, external_product_id) VALUES (?, ?, ?)",
        [(product_id, market_id, f"{code.upper()}-{sku}") for sku, product_id in products.items() for code, market_id in markets.items()],
    )
    rng = __import__("random").Random(41)
    start_date = date(2026, 12, 1)
    sale_sequence = 1
    for index, (sku, product_id) in enumerate(products.items()):
        first_quantity = rng.randint(5, 20)
        second_quantity = rng.randint(5, 20)
        first_cost = rng.randint(500, 3000) * 100
        second_cost = rng.randint(500, 3000) * 100
        for day_offset, quantity, unit_cost in (
            (index, first_quantity, first_cost),
            (index + 1, second_quantity, second_cost),
        ):
            day = (start_date.fromordinal(start_date.toordinal() + day_offset)).isoformat()
            receipt_id = db.execute("INSERT INTO receipt(occurred_at) VALUES (?)", (day,)).lastrowid
            db.execute(
                "INSERT INTO receipt_line(receipt_id, product_id, quantity, unit_cost_minor) VALUES (?, ?, ?, ?)",
                (receipt_id, product_id, quantity, unit_cost),
            )

    for index, (sku, product_id) in enumerate(products.items()):
        sales_count = rng.randint(1, 10)
        available_quantity = db.execute(
            "SELECT SUM(rl.quantity) FROM receipt_line rl WHERE rl.product_id = ?", (product_id,)
        ).fetchone()[0]
        remaining_quantity = available_quantity
        for sale_index in range(sales_count):
            quantity = min(rng.randint(1, 3), remaining_quantity)
            if quantity <= 0:
                break
            remaining_quantity -= quantity
            # Keep sales after both receipts and within 1-17 December.
            day_offset = index + 1 + sale_index
            day = (start_date.fromordinal(start_date.toordinal() + day_offset)).isoformat()
            channel = rng.choice(("ozon", "wb"))
            price = rng.randint(900, 7500) * 100
            external_id = f"SALE-{sale_sequence:03d}"
            sale_sequence += 1
            sale_id = db.execute(
                "INSERT INTO sale(marketplace_id, external_id, occurred_at) VALUES (?, ?, ?)",
                (markets[channel], external_id, day),
            ).lastrowid
            db.execute(
                "INSERT INTO sale_line(sale_id, product_id, quantity, unit_price_minor) VALUES (?, ?, ?, ?)",
                (sale_id, product_id, quantity, price),
            )
            db.execute(
                """INSERT INTO financial_operation
                   (marketplace_id, sale_id, product_id, occurred_at, operation_type, amount_minor, description)
                   VALUES (?, ?, ?, ?, 'sale_revenue', ?, 'Выручка')""",
                (markets[channel], sale_id, product_id, day, quantity * price),
            )
            expenses = [
                ("commission", rng.randint(600, 1600) * quantity, "Комиссия"),
                ("logistics", rng.randint(250, 900) * quantity, "Логистика"),
                ("advertising", rng.randint(100, 700) * quantity, "Реклама"),
            ]
            for kind, amount_minor, label in expenses:
                db.execute(
                    """INSERT INTO financial_operation
                       (marketplace_id, sale_id, product_id, occurred_at, operation_type, amount_minor, description)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (markets[channel], sale_id, product_id, day, kind, amount_minor, label),
                )


def recalculate_fifo(db):
    db.execute("DELETE FROM fifo_allocation")
    for product in db.execute("SELECT id FROM product").fetchall():
        product_id = product["id"]
        batches = db.execute(
            """SELECT rl.id, rl.quantity, rl.unit_cost_minor, r.occurred_at
               FROM receipt_line rl JOIN receipt r ON r.id = rl.receipt_id
               WHERE rl.product_id = ? ORDER BY r.occurred_at, rl.id""",
            (product_id,),
         ).fetchall()
        sales = db.execute(
            """SELECT sl.id, sl.quantity, s.occurred_at
               FROM sale_line sl JOIN sale s ON s.id = sl.sale_id
               WHERE sl.product_id = ? ORDER BY s.occurred_at, sl.id""",
            (product_id,),
        ).fetchall()
        remaining = [{"id": b["id"], "quantity": b["quantity"], "cost": b["unit_cost_minor"], "date": b["occurred_at"]} for b in batches]
        for sale in sales:
            needed = sale["quantity"]
            for batch in remaining:
                if batch["date"] > sale["occurred_at"] or needed == 0:
                    continue
                amount = min(needed, batch["quantity"])
                if amount:
                    db.execute(
                        "INSERT INTO fifo_allocation(sale_line_id, receipt_line_id, quantity, unit_cost_minor) VALUES (?, ?, ?, ?)",
                        (sale["id"], batch["id"], amount, batch["cost"]),
                    )
                    batch["quantity"] -= amount
                    needed -= amount
            if needed:
                raise ValueError("Недостаточно остатка на дату продажи")


def report_data(start, end):
    with connect_db() as db:
        sales = db.execute(
             """SELECT s.id AS sale_id, s.occurred_at, s.external_id, m.name AS marketplace,
                       p.id AS product_id, p.name AS product, p.sku AS sku, sl.id AS sale_line_id,
                      sl.quantity, sl.unit_price_minor,
                      sl.quantity * sl.unit_price_minor AS revenue_minor,
                      COALESCE((SELECT SUM(fa.quantity * fa.unit_cost_minor)
                                FROM fifo_allocation fa WHERE fa.sale_line_id = sl.id), 0) AS cogs_minor
               FROM sale s JOIN marketplace m ON m.id = s.marketplace_id
               JOIN sale_line sl ON sl.sale_id = s.id JOIN product p ON p.id = sl.product_id
                WHERE s.occurred_at BETWEEN ? AND ? ORDER BY s.occurred_at, s.id""",
            (start, end),
        ).fetchall()
        expenses = db.execute(
            """SELECT fo.*, m.name AS marketplace, p.name AS product
               FROM financial_operation fo
               LEFT JOIN marketplace m ON m.id = fo.marketplace_id
               LEFT JOIN product p ON p.id = fo.product_id
               WHERE fo.occurred_at BETWEEN ? AND ? AND fo.operation_type != 'sale_revenue'
               ORDER BY fo.occurred_at, fo.id""",
            (start, end),
        ).fetchall()
        receipts = db.execute(
            """SELECT r.occurred_at, p.id AS product_id, p.name AS product,
                      rl.quantity, rl.unit_cost_minor
               FROM receipt_line rl JOIN receipt r ON r.id = rl.receipt_id
               JOIN product p ON p.id = rl.product_id
               WHERE r.occurred_at BETWEEN ? AND ? ORDER BY r.occurred_at, rl.id""",
            (start, end),
         ).fetchall()
        products = db.execute("SELECT id,sku,name FROM product ORDER BY name").fetchall()
        stock = db.execute(
            """SELECT p.id AS product_id, p.name AS product, rl.id AS receipt_line_id,
                      r.occurred_at, rl.quantity, rl.unit_cost_minor,
                      COALESCE((SELECT SUM(fa.quantity)
                                FROM fifo_allocation fa JOIN sale_line sl ON sl.id = fa.sale_line_id
                                JOIN sale s ON s.id = sl.sale_id
                                WHERE fa.receipt_line_id = rl.id AND s.occurred_at <= ?), 0) AS sold
               FROM receipt_line rl JOIN receipt r ON r.id = rl.receipt_id
               JOIN product p ON p.id = rl.product_id
               WHERE r.occurred_at <= ? ORDER BY r.occurred_at, rl.id""",
            (end, end),
        ).fetchall()
        allocations = db.execute(
            """SELECT fa.sale_line_id, r.occurred_at AS receipt_date, fa.quantity,
                      fa.unit_cost_minor, fa.quantity * fa.unit_cost_minor AS cost_minor
               FROM fifo_allocation fa JOIN receipt_line rl ON rl.id = fa.receipt_line_id
               JOIN receipt r ON r.id = rl.receipt_id
               JOIN sale_line sl ON sl.id = fa.sale_line_id
               JOIN sale s ON s.id = sl.sale_id
               WHERE s.occurred_at BETWEEN ? AND ? ORDER BY s.occurred_at, s.id, fa.id""",
            (start, end),
        ).fetchall()

    allocation_map = {}
    for allocation in allocations:
        allocation_map.setdefault(allocation["sale_line_id"], []).append({
            "date": allocation["receipt_date"], "quantity": allocation["quantity"],
            "unit_cost": allocation["unit_cost_minor"], "cost": allocation["cost_minor"],
        })

    revenue = sum(s["revenue_minor"] for s in sales)
    cogs = sum(s["cogs_minor"] for s in sales)
    expense_total = sum(e["amount_minor"] for e in expenses)
    profit = revenue - cogs - expense_total

    stock_details = []
    stock_by_product = {}
    for row in stock:
        quantity_left = row["quantity"] - row["sold"]
        if quantity_left <= 0:
            continue
        value = quantity_left * row["unit_cost_minor"]
        stock_details.append({
            "product": row["product"], "date": row["occurred_at"], "quantity": quantity_left,
            "unit_cost": row["unit_cost_minor"], "value": value,
        })
        item = stock_by_product.setdefault(row["product_id"], {"product": row["product"], "quantity": 0, "value": 0})
        item["quantity"] += quantity_left
        item["value"] += value

    by_product = {}
    by_market = {}
    sale_details = []
    for row in sales:
        item = by_product.setdefault(row["product_id"], {"product": row["product"], "sku": row["sku"], "revenue": 0, "cogs": 0, "expenses": 0, "profit": 0, "units": 0})
        item["revenue"] += row["revenue_minor"]
        item["cogs"] += row["cogs_minor"]
        item["units"] += row["quantity"]
        market = by_market.setdefault(row["marketplace"], {"marketplace": row["marketplace"], "revenue": 0, "cogs": 0, "expenses": 0, "profit": 0})
        market["revenue"] += row["revenue_minor"]
        market["cogs"] += row["cogs_minor"]
        sale_details.append({
            "id": row["sale_id"], "date": row["occurred_at"], "marketplace": row["marketplace"],
            "product": row["product"], "quantity": row["quantity"], "price": row["unit_price_minor"],
            "revenue": row["revenue_minor"], "cogs": row["cogs_minor"],
            "allocations": allocation_map.get(row["sale_line_id"], []),
        })
    for expense in expenses:
        if expense["product_id"] in by_product:
            by_product[expense["product_id"]]["expenses"] += expense["amount_minor"]
        if expense["marketplace"] in by_market:
            by_market[expense["marketplace"]]["expenses"] += expense["amount_minor"]
    for item in by_product.values():
        item["profit"] = item["revenue"] - item["cogs"] - item["expenses"]
    for item in by_market.values():
        item["profit"] = item["revenue"] - item["cogs"] - item["expenses"]
    for name in ("Ozon", "Wildberries"):
        by_market.setdefault(name, {"marketplace": name, "revenue": 0, "cogs": 0, "expenses": 0, "profit": 0})
    expense_types = {}
    for expense in expenses:
        expense_types[expense["operation_type"]] = expense_types.get(expense["operation_type"], 0) + expense["amount_minor"]

    return {
        "start": start, "end": end, "revenue": revenue, "cogs": cogs,
        "expenses": expense_total, "profit": profit,
        "margin": profit / revenue * 100 if revenue else 0,
        "stock_quantity": sum(x["quantity"] for x in stock_by_product.values()),
        "stock_value": sum(x["value"] for x in stock_by_product.values()),
        "stock_details": stock_details, "stock_by_product": list(stock_by_product.values()),
        "by_product": list(by_product.values()),
        "all_products": [dict(row) for row in products],
        "by_market": [by_market["Ozon"], by_market["Wildberries"]],
        "expense_types": expense_types, "sales": sale_details,
        "expenses_detail": [dict(e) for e in expenses],
        "receipts": [dict(r) for r in receipts],
    }


def operation_page(kind, start, end, page=1, page_size=25, search="", marketplace="", sort="date", direction="desc"):
    page = max(1, int(page))
    page_size = min(100, max(5, int(page_size)))
    offset = (page - 1) * page_size
    search = search.strip()
    direction = "ASC" if direction.lower() == "asc" else "DESC"

    with connect_db() as db:
        if kind == "sales":
            base = """FROM sale s JOIN marketplace m ON m.id=s.marketplace_id
                     JOIN sale_line sl ON sl.sale_id=s.id JOIN product p ON p.id=sl.product_id
                     WHERE s.occurred_at BETWEEN ? AND ?"""
            params = [start, end]
            if marketplace:
                base += " AND m.code=?"
                params.append(marketplace)
            if search:
                base += " AND (p.name LIKE ? OR p.sku LIKE ? OR s.external_id LIKE ?)"
                params.extend([f"%{search}%"] * 3)
            sort_columns = {"date": "s.occurred_at", "product": "p.name", "amount": "sl.quantity*sl.unit_price_minor", "marketplace": "m.name"}
            order_by = sort_columns.get(sort, "s.occurred_at")
            count = db.execute("SELECT COUNT(*) " + base, params).fetchone()[0]
            rows = db.execute(
                """SELECT s.id, s.occurred_at, s.external_id, m.name AS marketplace, p.name AS product,
                          p.sku AS sku, sl.quantity, sl.unit_price_minor,
                          sl.quantity*sl.unit_price_minor revenue_minor,
                          COALESCE((SELECT SUM(fa.quantity*fa.unit_cost_minor) FROM fifo_allocation fa WHERE fa.sale_line_id=sl.id),0) cogs_minor
                   """ + base + f" ORDER BY {order_by} {direction}, s.id DESC LIMIT ? OFFSET ?",
                [*params, page_size, offset],
            ).fetchall()
            return {"items": [dict(r) for r in rows], "page": page, "page_size": page_size, "total": count, "pages": max(1, math.ceil(count/page_size))}

        if kind == "receipts":
            base = """FROM receipt r JOIN receipt_line rl ON rl.receipt_id=r.id
                     JOIN product p ON p.id=rl.product_id WHERE r.occurred_at BETWEEN ? AND ?"""
            params = [start, end]
            if search:
                base += " AND (p.name LIKE ? OR p.sku LIKE ?)"
                params.extend([f"%{search}%"] * 2)
            sort_columns = {"date": "r.occurred_at", "product": "p.name", "amount": "rl.quantity*rl.unit_cost_minor"}
            order_by = sort_columns.get(sort, "r.occurred_at")
            count = db.execute("SELECT COUNT(*) " + base, params).fetchone()[0]
            rows = db.execute(
                "SELECT r.id,r.occurred_at,p.name product,p.sku,rl.quantity,rl.unit_cost_minor,rl.quantity*rl.unit_cost_minor total_minor " + base + f" ORDER BY {order_by} {direction},r.id DESC LIMIT ? OFFSET ?",
                [*params, page_size, offset],
            ).fetchall()
            return {"items": [dict(r) for r in rows], "page": page, "page_size": page_size, "total": count, "pages": max(1, math.ceil(count/page_size))}

        if kind == "expenses":
            base = """FROM financial_operation fo LEFT JOIN marketplace m ON m.id=fo.marketplace_id
                     LEFT JOIN product p ON p.id=fo.product_id
                     WHERE fo.occurred_at BETWEEN ? AND ? AND fo.operation_type!='sale_revenue'"""
            params = [start, end]
            if marketplace:
                base += " AND m.code=?"
                params.append(marketplace)
            if search:
                base += " AND (p.name LIKE ? OR p.sku LIKE ? OR fo.description LIKE ? OR fo.operation_type LIKE ?)"
                params.extend([f"%{search}%"] * 4)
            sort_columns = {"date": "fo.occurred_at", "product": "p.name", "amount": "fo.amount_minor", "marketplace": "m.name"}
            order_by = sort_columns.get(sort, "fo.occurred_at")
            count = db.execute("SELECT COUNT(*) " + base, params).fetchone()[0]
            rows = db.execute(
                "SELECT fo.id,fo.occurred_at,m.name marketplace,p.name product,p.sku,fo.operation_type,fo.description,fo.amount_minor " + base + f" ORDER BY {order_by} {direction},fo.id DESC LIMIT ? OFFSET ?",
                [*params, page_size, offset],
            ).fetchall()
            return {"items": [dict(r) for r in rows], "page": page, "page_size": page_size, "total": count, "pages": max(1, math.ceil(count/page_size))}

        if kind == "inventory":
            sort_column = "quantity" if sort == "quantity" else "value_minor"
            base = """FROM product p LEFT JOIN receipt_line rl ON rl.product_id=p.id
                     LEFT JOIN receipt r ON r.id=rl.receipt_id AND r.occurred_at<=?
                     WHERE 1=1"""
            params = [end]
            if search:
                base += " AND (p.name LIKE ? OR p.sku LIKE ?)"
                params.extend([f"%{search}%"] * 2)
            count = db.execute("SELECT COUNT(*) FROM (SELECT p.id " + base + " GROUP BY p.id HAVING COALESCE(SUM(rl.quantity-COALESCE((SELECT SUM(fa.quantity) FROM fifo_allocation fa JOIN sale_line sl ON sl.id=fa.sale_line_id JOIN sale s ON s.id=sl.sale_id WHERE fa.receipt_line_id=rl.id AND s.occurred_at<=?),0)),0)>0)", [*params, end]).fetchone()[0]
            rows = db.execute(
                """SELECT p.id product_id,p.name product,p.sku,
                          SUM(rl.quantity-COALESCE((SELECT SUM(fa.quantity) FROM fifo_allocation fa JOIN sale_line sl ON sl.id=fa.sale_line_id JOIN sale s ON s.id=sl.sale_id WHERE fa.receipt_line_id=rl.id AND s.occurred_at<=?),0)) quantity,
                          COALESCE(SUM((rl.quantity-COALESCE((SELECT SUM(fa.quantity) FROM fifo_allocation fa JOIN sale_line sl ON sl.id=fa.sale_line_id JOIN sale s ON s.id=sl.sale_id WHERE fa.receipt_line_id=rl.id AND s.occurred_at<=?),0))*rl.unit_cost_minor),0) value_minor
                    """ + base + f" GROUP BY p.id HAVING quantity>0 ORDER BY {sort_column} {direction},p.name LIMIT ? OFFSET ?",
                [end, end, *params, page_size, offset],
            ).fetchall()
            return {"items": [dict(r) for r in rows], "page": page, "page_size": page_size, "total": count, "pages": max(1, math.ceil(count/page_size))}

        if kind == "products":
            base = " FROM product p"
            params = []
            if search:
                base += " WHERE p.name LIKE ? OR p.sku LIKE ?"
                params.extend([f"%{search}%"] * 2)
            count = db.execute("SELECT COUNT(*)" + base, params).fetchone()[0]
            rows = db.execute("SELECT p.name,p.sku" + base + " ORDER BY p.name LIMIT ? OFFSET ?", [*params, page_size, offset]).fetchall()
        return {"items": [dict(r) for r in rows], "page": page, "page_size": page_size, "total": count, "pages": max(1, math.ceil(count/page_size))}

    raise ValueError("Неизвестный раздел операций")


def validate_date(value):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value or ""):
        raise ValueError("Укажите дату в формате ГГГГ-ММ-ДД")


def insert_receipt(payload):
    occurred_at = payload.get("date", "")
    quantity = int(payload.get("quantity", 0))
    unit_cost = int(round(float(payload.get("unit_cost", 0)) * 100))
    validate_date(occurred_at)
    if quantity <= 0 or unit_cost < 0:
        raise ValueError("Количество должно быть больше нуля, цена не может быть отрицательной")
    with connect_db() as db:
        db.execute("SAVEPOINT new_receipt")
        try:
            product = db.execute("SELECT id FROM product WHERE sku = ?", (payload.get("sku"),)).fetchone()
            if not product:
                raise ValueError("Неизвестный товар")
            receipt_id = db.execute("INSERT INTO receipt(occurred_at) VALUES (?)", (occurred_at,)).lastrowid
            db.execute("INSERT INTO receipt_line(receipt_id, product_id, quantity, unit_cost_minor) VALUES (?, ?, ?, ?)", (receipt_id, product["id"], quantity, unit_cost))
            recalculate_fifo(db)
        except Exception:
            db.execute("ROLLBACK TO new_receipt")
            db.execute("RELEASE new_receipt")
            raise
        db.execute("RELEASE new_receipt")


def insert_sale(payload):
    occurred_at = payload.get("date", "")
    quantity = int(payload.get("quantity", 0))
    unit_price = int(round(float(payload.get("unit_price", 0)) * 100))
    validate_date(occurred_at)
    if quantity <= 0 or unit_price < 0:
        raise ValueError("Количество должно быть больше нуля, цена не может быть отрицательной")
    with connect_db() as db:
        db.execute("SAVEPOINT new_sale")
        try:
            product = db.execute("SELECT id FROM product WHERE sku = ?", (payload.get("sku"),)).fetchone()
            marketplace = db.execute("SELECT id FROM marketplace WHERE code = ?", (payload.get("marketplace"),)).fetchone()
            if not product or not marketplace:
                raise ValueError("Выберите товар и площадку")
            next_id = db.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM sale").fetchone()[0]
            sale_id = db.execute("INSERT INTO sale(marketplace_id, external_id, occurred_at) VALUES (?, ?, ?)", (marketplace["id"], f"LOCAL-{next_id:06d}", occurred_at)).lastrowid
            db.execute("INSERT INTO sale_line(sale_id, product_id, quantity, unit_price_minor) VALUES (?, ?, ?, ?)", (sale_id, product["id"], quantity, unit_price))
            recalculate_fifo(db)
            db.execute("INSERT INTO financial_operation(marketplace_id, sale_id, product_id, occurred_at, operation_type, amount_minor, description) VALUES (?, ?, ?, ?, 'sale_revenue', ?, 'Выручка')", (marketplace["id"], sale_id, product["id"], occurred_at, quantity * unit_price))
        except Exception:
            db.execute("ROLLBACK TO new_sale")
            db.execute("RELEASE new_sale")
            raise
        db.execute("RELEASE new_sale")


HTML = r'''<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>EXPIM — Управленческая аналитика</title>
<style>
:root{--canvas:#f4f2ec;--surface:#fffefa;--ink:#1c2824;--muted:#68746e;--line:#dddcd3;--green:#215e46;--green-soft:#e7efe8;--orange:#b46d3d;--red:#a94035;--sans:Arial,Helvetica,sans-serif;--mono:Consolas,monospace}*{box-sizing:border-box}body{margin:0;background:var(--canvas);color:var(--ink);font:16px var(--sans)}button,input,select{font:inherit}.wrap{max-width:1440px;margin:auto;padding:30px clamp(16px,3.6vw,52px) 56px}.masthead{display:flex;align-items:end;justify-content:space-between;gap:20px;margin-bottom:25px}.brand{font-size:14px;font-weight:800;letter-spacing:1.4px;color:var(--green)}h1{font-size:36px;letter-spacing:-1.4px;margin:7px 0 0}.datebar{display:flex;align-items:end;gap:9px;flex-wrap:wrap}.datefield{display:grid;gap:5px;color:var(--muted);font-size:13px}.datefield input{min-height:42px;border:1px solid var(--line);background:var(--surface);border-radius:7px;padding:8px 10px;color:var(--ink)}.button{min-height:42px;border:1px solid var(--green);background:var(--green);color:white;border-radius:7px;padding:9px 15px;font-weight:700;cursor:pointer}.button.secondary{background:var(--surface);color:var(--ink);border-color:var(--line)}.period-note{margin:0 0 17px;color:var(--muted);font-size:14px}.metric-grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:11px}.metric{padding:17px 18px;background:var(--surface);border:1px solid var(--line);border-radius:8px;min-height:117px}.metric-label{font-size:14px;color:var(--muted);font-weight:700}.metric-value{font-size:28px;font-weight:800;letter-spacing:-.7px;margin:15px 0 6px}.metric-foot{font-size:13px;color:var(--muted)}.metric.profit .metric-value{color:var(--green)}.section{margin-top:30px}.section-title{display:flex;align-items:end;justify-content:space-between;gap:15px;margin-bottom:11px}.section-title h2{font-size:22px;margin:0}.section-title p{font-size:14px;color:var(--muted);margin:5px 0 0}.surface{background:var(--surface);border:1px solid var(--line);border-radius:8px;padding:17px 18px}.table-scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;white-space:nowrap}th{text-align:left;padding:10px 11px;border-bottom:1px solid var(--line);color:var(--muted);font-size:12px}td{padding:12px 11px;border-bottom:1px solid #ecebe4;font-size:15px}tbody tr:last-child td{border-bottom:0}.right{text-align:right;font:14px var(--mono)}.bold{font-weight:700}.good{color:var(--green);font-weight:700}.bad{color:var(--red);font-weight:700}.market-note{font-size:13px;color:var(--muted);margin:0 0 13px}.expense-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:9px;margin-top:12px}.expense-chip{border:1px solid var(--line);border-radius:7px;padding:11px 12px;background:white}.expense-chip span{display:block;color:var(--muted);font-size:13px}.expense-chip strong{display:block;margin-top:7px;font:700 16px var(--mono)}.details summary{cursor:pointer;font-size:16px;font-weight:700;color:var(--green);padding:4px 0}.details-block{margin-top:14px}.empty{color:var(--muted);padding:15px 10px;font-size:14px}.explain{margin:12px 0 0;padding:12px 14px;background:#f5f4ee;border-radius:6px;color:#46524b;font-size:14px;line-height:1.55}.shade{position:fixed;inset:0;z-index:5;background:#18241fcc;display:none;align-items:center;justify-content:center;padding:16px}.shade.open{display:flex}.dialog{background:var(--surface);border-radius:9px;padding:23px;width:min(460px,100%)}.dialog-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:15px}.dialog h2{margin:0;font-size:23px}.x{border:0;background:transparent;color:var(--muted);font-size:28px;cursor:pointer}.tabs{display:flex;gap:8px;margin-bottom:16px}.tab{flex:1;padding:10px;border:1px solid var(--line);background:white;border-radius:6px;cursor:pointer}.tab.active{border-color:var(--green);color:var(--green);background:var(--green-soft);font-weight:700}.form-field{display:grid;gap:6px;margin:12px 0}.form-field label{color:var(--muted);font-size:14px}.form-field input,.form-field select{border:1px solid var(--line);border-radius:6px;padding:10px;background:white;min-height:42px}.error{min-height:18px;color:var(--red);font-size:14px}.form-actions{display:flex;justify-content:end;gap:8px;margin-top:14px}.toast{position:fixed;right:18px;bottom:18px;background:#20372c;color:white;border-radius:7px;padding:13px 16px;font-size:15px;opacity:0;transition:opacity .2s;pointer-events:none}.toast.show{opacity:1}
@media(max-width:1000px){.metric-grid{grid-template-columns:repeat(3,1fr)}}@media(max-width:700px){.wrap{padding:20px 13px 36px}.masthead{align-items:start;flex-direction:column}h1{font-size:30px}.datebar{width:100%}.datefield{flex:1}.datefield input{width:100%}.datebar .button{flex:1}.metric-grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}.metric{padding:13px;min-height:103px}.metric-value{font-size:22px;margin:12px 0 5px}.metric-label{font-size:13px}.section{margin-top:24px}.section-title h2{font-size:19px}.surface{padding:12px 9px}.period-note{font-size:13px}.toolbar{align-items:stretch}.control,.search-control{min-width:100%}.table-footer{align-items:flex-start;flex-direction:column}.nav-caption{width:100%;padding:4px 8px}.nav-button{flex:1;padding:9px 7px;font-size:13px}}
</style>
<style>
 .section{margin-top:24px}.toolbar{display:flex;gap:12px;margin:0 0 12px;padding:13px;background:#eeece4;border:1px solid var(--line);border-radius:8px;align-items:end;flex-wrap:wrap}.control{display:grid;gap:6px;min-width:160px}.control>span{font-size:12px;font-weight:700;color:var(--muted)}.control input,.control select{width:100%;min-height:42px;border:1px solid #d4d5cd;border-radius:6px;background:white;padding:9px 11px;color:var(--ink)}.control input:focus,.control select:focus{outline:2px solid #9bb8a5;outline-offset:1px}.search-control{flex:1;min-width:240px}.table-shell{border-radius:8px;overflow:hidden}.table-shell .surface{border-radius:8px 8px 0 0}.table-footer{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:12px 14px;background:#eeece4;border:1px solid var(--line);border-top:0;border-radius:0 0 8px 8px;font-size:14px;color:var(--muted)}.pager-controls{display:flex;align-items:center;gap:7px}.pager button{border:1px solid #d4d5cd;background:white;border-radius:5px;padding:7px 12px;color:var(--ink);cursor:pointer}.pager button:hover:not(:disabled){border-color:var(--green);color:var(--green)}.pager button:disabled{opacity:.45;cursor:default}.section-nav{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin:12px 0 0;padding:8px;background:#e9e7de;border-radius:9px}.nav-caption{padding:0 10px;font-size:11px;letter-spacing:.8px;font-weight:800;color:#85877f}.nav-button{border:0;background:transparent;padding:11px 15px;border-radius:6px;font-weight:700;color:var(--muted);cursor:pointer}.nav-button.active{background:var(--surface);color:var(--green);box-shadow:0 1px 3px #0001}.nav-button:hover:not(.active){background:#f6f5f0;color:var(--ink)}.section-nav .button{margin-left:auto}.is-hidden{display:none!important}.text-button{border:0;background:none;color:var(--green);font-weight:700;cursor:pointer;padding:8px}
@media(max-width:700px){.toolbar{align-items:stretch}.control,.search-control{min-width:100%}.table-footer{align-items:flex-start;flex-direction:column}.nav-caption{width:100%;padding:4px 8px}.nav-button{flex:1;padding:9px 7px;font-size:13px}}
</style></head><body><main class="wrap">
<header class="masthead"><div><div class="brand">EXPIM / УПРАВЛЕНЧЕСКАЯ АНАЛИТИКА</div><h1>Результат бизнеса</h1></div><div class="datebar"><label class="datefield">Период с<input id="start" type="date"></label><label class="datefield">по<input id="end" type="date"></label><button class="button secondary" id="filter">Обновить</button><button class="button" id="add">Добавить операцию</button></div></header>
<p class="period-note" id="periodLabel">Отчёт за выбранный период</p>
<section class="section" id="overviewSection"><div class="section-title"><div><h2>Ключевые показатели</h2></div></div><div class="metric-grid"><article class="metric"><div class="metric-label">Выручка</div><div class="metric-value" id="revenue">—</div><div class="metric-foot">Продажи за период</div></article><article class="metric"><div class="metric-label">Себестоимость FIFO</div><div class="metric-value" id="cogs">—</div><div class="metric-foot">Списано из закупочных партий</div></article><article class="metric"><div class="metric-label">Расходы</div><div class="metric-value" id="expenses">—</div><div class="metric-foot">Комиссия, логистика, реклама</div></article><article class="metric profit"><div class="metric-label">Прибыль / маржинальность</div><div class="metric-value" id="profit">—</div><div class="metric-foot" id="margin">—</div></article><article class="metric"><div class="metric-label">Остатки на конец периода</div><div class="metric-value" id="stockValue">—</div><div class="metric-foot" id="stockQty">—</div></article></div></section>
<div class="section-nav" aria-label="Разделы аналитики"><span class="nav-caption">РАЗДЕЛЫ</span><button class="nav-button active" data-view="products">Товары</button><button class="nav-button" data-view="market">Маркетплейсы</button><button class="nav-button" data-view="sales">Продажи</button><button class="nav-button" data-view="receipts">Поступления</button><button class="nav-button" data-view="expenses">Расходы</button><button class="nav-button" data-view="inventory">Остатки</button></div>
   <section class="section" id="contentSection"><div class="section-title"><div><h2 id="contentTitle">Товары</h2><p id="contentDescription"></p></div></div>
<div class="toolbar" id="tableControls"></div>
<div class="table-shell"><div class="surface table-scroll" id="sharedTable"></div><div class="table-footer" id="sharedPager"></div></div>
</section>
<p class="period-note" style="margin-top:24px">Демо-данные Ozon и Wildberries · SQLite · рубли</p></main>
<div class="shade" id="modal"><div class="dialog"><div class="dialog-head"><h2>Добавить операцию</h2><button class="x" id="close">×</button></div><div class="tabs"><button class="tab active" data-kind="receipt">Поступление</button><button class="tab" data-kind="sale">Продажа</button></div><form id="operationForm"><div class="form-field"><label>Дата операции</label><input name="date" type="date" required></div><div class="form-field"><label>Товар</label><select name="sku" id="productSelect"></select></div><div class="form-field" id="marketField" style="display:none"><label>Площадка</label><select name="marketplace"><option value="ozon">Ozon</option><option value="wb">Wildberries</option></select></div><div class="form-field"><label>Количество, шт.</label><input name="quantity" type="number" min="1" step="1" value="1" required></div><div class="form-field"><label id="priceLabel">Цена закупки за единицу, ₽</label><input name="price" type="number" min="0" step="0.01" value="1000" required></div><div class="error" id="error"></div><div class="form-actions"><button type="button" class="button secondary" id="cancel">Отмена</button><button class="button">Сохранить</button></div></form></div></div><div class="toast" id="toast"></div>
<div class="shade" id="detailModal"><div class="dialog"><div class="dialog-head"><h2 id="detailTitle">Детализация FIFO</h2><button class="x" id="detailClose">×</button></div><div id="detailBody"></div></div></div>
<script>
const rub=v=>new Intl.NumberFormat('ru-RU',{style:'currency',currency:'RUB',maximumFractionDigits:0}).format((v||0)/100);const num=v=>new Intl.NumberFormat('ru-RU',{maximumFractionDigits:1}).format(v||0);const $=s=>document.querySelector(s);const startEl=$('#start'),endEl=$('#end');let kind='receipt',activeView='products',operationPage=1,reportCache=null,searchTimer;
function setDefaultPeriod(){startEl.value='2026-12-01';endEl.value='2026-12-17'}
function displayDate(value){const parts=(value||'').split('-');return parts.length===3?`${parts[2]}.${parts[1]}.${parts[0]}`:value}
function emptyRow(columns,label='Нет записей за выбранный период'){return `<tr><td class="empty" colspan="${columns}">${label}</td></tr>`}
async function loadReport(){const q=new URLSearchParams({start:startEl.value,end:endEl.value});const response=await fetch('/api/report?'+q);const data=await response.json();if(!response.ok){alert(data.error||'Не удалось загрузить отчёт');return}reportCache=data;render(data);renderActiveView()}
function render(data){
 $('#periodLabel').textContent=`Отчёт за период ${displayDate(data.start)} — ${displayDate(data.end)}`;$('#revenue').textContent=rub(data.revenue);$('#cogs').textContent=rub(data.cogs);$('#expenses').textContent=rub(data.expenses);$('#profit').textContent=rub(data.profit);$('#margin').textContent=`Маржинальность: ${num(data.margin)}%`;$('#stockValue').textContent=rub(data.stock_value);$('#stockQty').textContent=`${num(data.stock_quantity)} шт. на конец периода`;
 const stockByName=Object.fromEntries(data.stock_by_product.map(x=>[x.product,x]));
 data.by_product.forEach(x=>x.stock=stockByName[x.product]?.quantity||0);
 }
async function loadProductOptions(){const response=await fetch('/api/operations/products?start='+startEl.value+'&end='+endEl.value+'&page=1&page_size=100');const result=await response.json();$('#productSelect').innerHTML=result.items.map(x=>`<option value="${x.sku}">${x.name} · ${x.sku}</option>`).join('')}
function setTableControls(view){const configs={
  products:{controls:'<label class="control search-control"><span>Поиск товара</span><input id="tableSearch" type="search" placeholder="Название или SKU"></label><label class="control"><span>Сортировка</span><select id="tableSort"><option value="profit">По прибыли</option><option value="revenue">По выручке</option><option value="margin">По марже</option><option value="stock">По остатку</option></select></label><label class="control"><span>Показать</span><select id="tableFilter"><option value="all">Все товары</option><option value="unprofitable">Убыточные</option><option value="no-sales">Без продаж</option><option value="overstock">С остатком</option></select></label><label class="control"><span>Порядок</span><select id="tableDirection"><option value="desc">По убыванию</option><option value="asc">По возрастанию</option></select></label>',headers:['Товар / SKU','Продано','Выручка','Себестоимость','Расходы','Прибыль','Маржа','Остаток']},
  market:{controls:'',headers:['Показатель','Ozon','Wildberries']},
  sales:{controls:'<label class="control search-control"><span>Поиск</span><input id="tableSearch" type="search" placeholder="Товар, SKU или номер продажи"></label><label class="control"><span>Сортировать по</span><select id="tableSort"><option value="date">Дате</option><option value="product">Товару</option><option value="amount">Выручке</option><option value="marketplace">Площадке</option></select></label><label class="control"><span>Площадка</span><select id="tableMarketplace"><option value="">Все</option><option value="ozon">Ozon</option><option value="wb">Wildberries</option></select></label><label class="control"><span>Порядок</span><select id="tableDirection"><option value="desc">По убыванию</option><option value="asc">По возрастанию</option></select></label>',headers:['Дата','Номер','Площадка','Товар','Количество','Выручка','FIFO-себестоимость']},
  receipts:{controls:'<label class="control search-control"><span>Поиск</span><input id="tableSearch" type="search" placeholder="Товар или SKU"></label><label class="control"><span>Сортировать по</span><select id="tableSort"><option value="date">Дате</option><option value="product">Товару</option><option value="amount">Сумме</option></select></label><label class="control"><span>Порядок</span><select id="tableDirection"><option value="desc">По убыванию</option><option value="asc">По возрастанию</option></select></label>',headers:['Дата','Товар','SKU','Количество','Цена закупки','Сумма']},
  expenses:{controls:'<label class="control search-control"><span>Поиск</span><input id="tableSearch" type="search" placeholder="Товар, SKU или статья"></label><label class="control"><span>Сортировать по</span><select id="tableSort"><option value="date">Дате</option><option value="product">Товару</option><option value="amount">Сумме</option><option value="marketplace">Площадке</option></select></label><label class="control"><span>Площадка</span><select id="tableMarketplace"><option value="">Все</option><option value="ozon">Ozon</option><option value="wb">Wildberries</option></select></label><label class="control"><span>Порядок</span><select id="tableDirection"><option value="desc">По убыванию</option><option value="asc">По возрастанию</option></select></label>',headers:['Дата','Площадка','Товар','Статья','Сумма']},
   inventory:{controls:'<label class="control search-control"><span>Поиск товара</span><input id="tableSearch" type="search" placeholder="Название или SKU"></label><label class="control"><span>Сортировать по</span><select id="tableSort"><option value="amount">Цене остатка</option><option value="quantity">Количеству товара</option></select></label><label class="control"><span>Порядок</span><select id="tableDirection"><option value="desc">По убыванию</option><option value="asc">По возрастанию</option></select></label>',headers:['Товар','SKU','Остаток','Стоимость']}
 };const config=configs[view];$('#tableControls').innerHTML=config.controls;$('#sharedTable').innerHTML=`<table><thead><tr>${config.headers.map((header,index)=>`<th class="${index?'right':''}">${header}</th>`).join('')}</tr></thead><tbody id="sharedRows"></tbody></table>`;$('#sharedPager').innerHTML='';if(view==='products'||view==='sales'||view==='receipts'||view==='expenses'||view==='inventory'){const search=$('#tableSearch');if(search)search.oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>{operationPage=1;loadOperations()},250)};['tableSort','tableFilter','tableMarketplace','tableDirection'].forEach(id=>{const el=$('#'+id);if(el)el.onchange=()=>{operationPage=1;loadOperations()}})}}
function renderActiveView(){setTableControls(activeView);if(activeView==='market'){const markets=Object.fromEntries(reportCache.by_market.map(x=>[x.marketplace,x]));const values=[['Выручка','revenue'],['Себестоимость FIFO','cogs'],['Расходы','expenses'],['Прибыль','profit']];$('#sharedRows').innerHTML=values.map(([label,key],index)=>`<tr><td>${label}</td><td class="right">${rub(markets.Ozon[key])}</td><td class="right">${rub(markets.Wildberries[key])}</td></tr>`).join('');return}loadOperations()}
async function loadOperations(){const search=$('#tableSearch')?.value||'',marketplace=$('#tableMarketplace')?.value||'',sort=$('#tableSort')?.value||(activeView==='products'?'profit':'date'),direction=$('#tableDirection')?.value||'desc',filter=$('#tableFilter')?.value||'all';const q=new URLSearchParams({start:startEl.value,end:endEl.value,page:operationPage,page_size:100,search,marketplace,sort,direction,filter});const response=await fetch(`/api/operations/${activeView}?${q}`);const result=await response.json();if(!response.ok){$('#sharedTable').textContent=result.error;return}if(activeView==='products'){let rows=result.items.map(product=>{const totals=reportCache.by_product.find(x=>x.sku===product.sku)||{},stock=reportCache.stock_by_product.find(x=>x.product===product.name)||{};return {...product,units:totals.units||0,revenue:totals.revenue||0,cogs:totals.cogs||0,expenses:totals.expenses||0,profit:totals.profit||0,stock:stock.quantity||0}});if(filter==='unprofitable')rows=rows.filter(x=>x.units>0&&x.profit<0);if(filter==='no-sales')rows=rows.filter(x=>x.units===0);if(filter==='overstock')rows=rows.filter(x=>x.stock>0);const key={profit:'profit',revenue:'revenue',margin:'profit',stock:'stock'}[sort]||'profit';rows.sort((a,b)=>{const left=sort==='margin'?(a.revenue?a.profit/a.revenue:0):a[key],right=sort==='margin'?(b.revenue?b.profit/b.revenue:0):b[key];return (right-left)*(direction==='asc'?-1:1)});result.items=rows;result.total=rows.length;result.pages=1;result.page=1;result.page_size=rows.length||100}renderOperationTable(activeView,result)}
function renderOperationTable(view,result){const rows=result.items;let body='';if(view==='products')body=rows.map(x=>{const totals=reportCache.by_product.find(item=>item.sku===x.sku)||{},stock=reportCache.stock_by_product.find(item=>item.product===x.name)||{};const profit=totals.profit||0;return `<tr><td class="bold">${x.name}<br><small>${x.sku}</small></td><td class="right">${num(totals.units||0)} шт.</td><td class="right">${rub(totals.revenue||0)}</td><td class="right">${rub(totals.cogs||0)}</td><td class="right">${rub(totals.expenses||0)}</td><td class="right ${profit<0?'bad':'good'}">${rub(profit)}</td><td class="right">${totals.revenue?num(profit/totals.revenue*100):'—'}%</td><td class="right">${num(stock.quantity||0)} шт.</td></tr>`}).join('');else if(view==='sales')body=rows.map(x=>`<tr><td>${displayDate(x.occurred_at)}</td><td>${x.external_id}</td><td>${x.marketplace}</td><td>${x.product}<br><small>${x.sku}</small></td><td class="right">${x.quantity}</td><td class="right">${rub(x.revenue_minor)}</td><td class="right">${rub(x.cogs_minor)}</td></tr>`).join('');else if(view==='receipts')body=rows.map(x=>`<tr><td>${displayDate(x.occurred_at)}</td><td>${x.product}</td><td>${x.sku}</td><td class="right">${x.quantity}</td><td class="right">${rub(x.unit_cost_minor)}</td><td class="right">${rub(x.total_minor)}</td></tr>`).join('');else if(view==='expenses'){const labels={commission:'Комиссия',logistics:'Логистика',advertising:'Реклама',other_expense:'Прочие расходы'};body=rows.map(x=>`<tr><td>${displayDate(x.occurred_at)}</td><td>${x.marketplace||'—'}</td><td>${x.product||'—'}<br><small>${x.sku||''}</small></td><td>${labels[x.operation_type]||x.description}</td><td class="right">${rub(x.amount_minor)}</td></tr>`).join('')}else body=rows.map(x=>`<tr><td>${x.product}</td><td>${x.sku}</td><td class="right">${num(x.quantity)} шт.</td><td class="right">${rub(x.value_minor)}</td></tr>`).join('');const columnCount={products:8,sales:7,receipts:6,expenses:5,inventory:4}[view];$('#sharedRows').innerHTML=body||emptyRow(columnCount);if(view==='products'){$('#sharedPager').textContent=`Показано ${result.total} товаров`;return}renderPager('#sharedPager',result.page,result.pages,result.total,page=>{operationPage=page;loadOperations()},result.page_size)}
async function showSaleDetail(id){const sale=reportCache.sales.find(x=>x.id===id);if(!sale)return;const list=sale.allocations.map(a=>`${displayDate(a.date)} · ${a.quantity} шт. × ${rub(a.unit_cost)} = ${rub(a.cost)}`).join('<br>')||'Нет FIFO-списаний';$('#detailTitle').textContent=`FIFO: ${sale.product} · ${displayDate(sale.date)} · ${sale.marketplace}`;$('#detailBody').innerHTML=`<table><thead><tr><th>Закупочная партия</th><th class="right">Количество</th><th class="right">Цена</th><th class="right">Себестоимость</th></tr></thead><tbody>${sale.allocations.map(a=>`<tr><td>${displayDate(a.date)}</td><td class="right">${a.quantity} шт.</td><td class="right">${rub(a.unit_cost)}</td><td class="right">${rub(a.cost)}</td></tr>`).join('')||emptyRow(4,'FIFO-списание не найдено')}</tbody></table><p class="explain">Итого по продаже: ${sale.quantity} шт. · выручка ${rub(sale.revenue)} · себестоимость ${rub(sale.cogs)}</p>`;$('#detailModal').classList.add('open')}
   function setView(view){const validViews=['products','market','sales','receipts','expenses','inventory'];if(!validViews.includes(view))return;activeView=view;document.querySelectorAll('.nav-button').forEach(b=>b.classList.toggle('active',b.dataset.view===view));const titles={products:'Товары',market:'Маркетплейсы',sales:'Продажи',receipts:'Поступления',expenses:'Расходы',inventory:'Остатки'};const descriptions={products:'Показатели по товарам · SKU — внутренний артикул компании',market:'Сравнение финансовых показателей площадок'};$('#contentTitle').textContent=titles[view];$('#contentDescription').textContent=descriptions[view]||'';operationPage=1;renderActiveView()}
  document.querySelectorAll('.nav-button').forEach(button=>button.addEventListener('click',event=>{event.preventDefault();setView(button.dataset.view)}));
 document.querySelectorAll('[data-go]').forEach(button=>button.onclick=()=>setView(button.dataset.go));
  $('#filter').onclick=loadReport;$('#add').onclick=()=>{$('#modal').classList.add('open');$('[name=date]').value=endEl.value||'2026-12-17';loadProductOptions()};$('#close').onclick=$('#cancel').onclick=()=>$('#modal').classList.remove('open');$('#detailClose').onclick=()=>$('#detailModal').classList.remove('open');document.querySelectorAll('.tab').forEach(tab=>tab.onclick=()=>{document.querySelectorAll('.tab').forEach(t=>t.classList.toggle('active',t===tab));kind=tab.dataset.kind;$('#marketField').style.display=kind==='sale'?'grid':'none';$('#priceLabel').textContent=kind==='sale'?'Цена продажи за единицу, ₽':'Цена закупки за единицу, ₽';$('[name=price]').value=kind==='sale'?'1500':'1000';$('#error').textContent=''});
  $('#operationForm').onsubmit=async event=>{event.preventDefault();const form=new FormData(event.target);const payload={date:form.get('date'),sku:form.get('sku'),quantity:form.get('quantity'),marketplace:form.get('marketplace')};payload[kind==='sale'?'unit_price':'unit_cost']=form.get('price');const response=await fetch('/api/'+kind,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});const result=await response.json();if(!response.ok){$('#error').textContent=result.error;return}$('#modal').classList.remove('open');if(payload.date<startEl.value)startEl.value=payload.date;if(payload.date>endEl.value)endEl.value=payload.date;await loadReport();$('#toast').textContent='Операция сохранена, показатели пересчитаны';$('#toast').classList.add('show');setTimeout(()=>$('#toast').classList.remove('show'),2400)};
  setDefaultPeriod();setTableControls(activeView);loadProductOptions();loadReport();
</script></body></html>'''


class Handler(BaseHTTPRequestHandler):
    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path)
        if path.path == "/":
            body = HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif path.path == "/api/report":
            params = parse_qs(path.query)
            start = params.get("start", ["2026-12-01"])[0]
            end = params.get("end", ["2026-12-17"])[0]
            try:
                validate_date(start)
                validate_date(end)
                self.send_json(report_data(start, end))
            except ValueError as error:
                self.send_json({"error": str(error)}, 400)
        elif path.path.startswith("/api/operations/"):
            params = parse_qs(path.query)
            start = params.get("start", ["2026-12-01"])[0]
            end = params.get("end", ["2026-12-17"])[0]
            try:
                kind = path.path.rsplit("/", 1)[-1]
                if kind != "products":
                    validate_date(start)
                    validate_date(end)
                result = operation_page(
                    kind, start, end,
                    page=params.get("page", ["1"])[0],
                    page_size=params.get("page_size", ["25"])[0],
                    search=params.get("search", [""])[0],
                    marketplace=params.get("marketplace", [""])[0],
                    sort=params.get("sort", ["date"])[0],
                    direction=params.get("direction", ["desc"])[0],
                )
                if kind == "products":
                    result["filter"] = params.get("filter", ["all"])[0]
                self.send_json(result)
            except (ValueError, TypeError) as error:
                self.send_json({"error": str(error)}, 400)
        else:
            self.send_json({"error": "Не найдено"}, 404)

    def do_POST(self):
        try:
            payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
            if self.path == "/api/receipt":
                insert_receipt(payload)
            elif self.path == "/api/sale":
                insert_sale(payload)
            else:
                self.send_json({"error": "Не найдено"}, 404)
                return
            self.send_json({"ok": True}, 201)
        except (ValueError, TypeError, sqlite3.IntegrityError, OverflowError) as error:
            self.send_json({"error": str(error)}, 400)

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    initialize_db()
    server = ThreadingHTTPServer(("127.0.0.1", 8000), Handler)
    print("EXPIM demo is running at http://127.0.0.1:8000")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped")
        server.server_close()
