import sqlite3
import unittest
from pathlib import Path
from unittest.mock import patch

import app


class AnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db_path_patcher = patch.object(app, "DB_PATH", Path("test.db"))
        self.db_path_patcher.start()
        self.connect_patcher = patch("app.connect_db", lambda: self.db)
        self.connect_patcher.start()
        app.initialize_db()
        self.reset_to_task_dataset()

    def reset_to_task_dataset(self):
        for table in ("financial_operation", "fifo_allocation", "sale_line", "sale", "receipt_line", "receipt", "marketplace_listing", "product", "marketplace"):
            self.db.execute(f"DELETE FROM {table}")
        self.db.executemany("INSERT INTO product(sku,name) VALUES (?,?)", [("SKU-001","Товар А"),("SKU-002","Товар Б")])
        self.db.executemany("INSERT INTO marketplace(code,name) VALUES (?,?)", [("ozon","Ozon"),("wb","Wildberries")])
        products={r["sku"]:r["id"] for r in self.db.execute("SELECT id,sku FROM product")}
        markets={r["code"]:r["id"] for r in self.db.execute("SELECT id,code FROM marketplace")}
        for day,sku,qty,cost in [("2026-12-01","SKU-001",1,80000),("2026-12-03","SKU-001",3,100000),("2026-12-04","SKU-002",5,60000)]:
            receipt=self.db.execute("INSERT INTO receipt(occurred_at) VALUES (?)",(day,)).lastrowid
            self.db.execute("INSERT INTO receipt_line(receipt_id,product_id,quantity,unit_cost_minor) VALUES (?,?,?,?)",(receipt,products[sku],qty,cost))
        for day,channel,external,sku,qty,price in [("2026-12-05","ozon","SALE-001","SKU-001",2,150000),("2026-12-06","wb","SALE-002","SKU-001",1,150000),("2026-12-07","ozon","SALE-003","SKU-002",2,120000)]:
            sale=self.db.execute("INSERT INTO sale(marketplace_id,external_id,occurred_at) VALUES (?,?,?)",(markets[channel],external,day)).lastrowid
            self.db.execute("INSERT INTO sale_line(sale_id,product_id,quantity,unit_price_minor) VALUES (?,?,?,?)",(sale,products[sku],qty,price))
        expenses=[("2026-12-05","ozon","SKU-001","SALE-001","commission",30000,"Комиссия"),("2026-12-05","ozon","SKU-001","SALE-001","logistics",10000,"Логистика"),("2026-12-05","ozon","SKU-001","SALE-001","advertising",15000,"Реклама"),("2026-12-06","wb","SKU-001","SALE-002","commission",15000,"Комиссия"),("2026-12-06","wb","SKU-001","SALE-002","logistics",5000,"Логистика"),("2026-12-06","wb","SKU-001","SALE-002","advertising",10000,"Реклама"),("2026-12-07","ozon","SKU-002","SALE-003","commission",24000,"Комиссия"),("2026-12-07","ozon","SKU-002","SALE-003","logistics",12000,"Логистика"),("2026-12-07","ozon","SKU-002","SALE-003","advertising",8000,"Реклама")]
        for day,channel,sku,external,kind,amount,label in expenses:
            sale=self.db.execute("SELECT id FROM sale WHERE external_id=?",(external,)).fetchone()[0]
            self.db.execute("INSERT INTO financial_operation(marketplace_id,sale_id,product_id,occurred_at,operation_type,amount_minor,description) VALUES (?,?,?,?,?,?,?)",(markets[channel],sale,products[sku],day,kind,amount,label))
        app.recalculate_fifo(self.db)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.db_path_patcher.stop()
        self.connect_patcher.stop()

    def test_seed_data_fifo_and_financial_totals(self):
        report = app.report_data("2026-12-01", "2026-12-31")
        self.assertEqual(report["revenue"], 690000)
        self.assertEqual(report["cogs"], 400000)
        self.assertEqual(report["expenses"], 129000)
        self.assertEqual(report["profit"], 161000)
        self.assertEqual(report["stock_quantity"], 4)
        self.assertEqual(report["stock_value"], 280000)
        self.assertEqual(report["sales"][0]["allocations"][0]["unit_cost"], 80000)

    def test_sales_api_has_product_name_and_standard_sku(self):
        page = app.operation_page("sales", "2026-12-01", "2026-12-31", page_size=10)
        self.assertTrue(page["items"])
        self.assertTrue(page["items"][0]["product"])
        self.assertRegex(page["items"][0]["sku"], r"^SKU-\d{3}$")

    def test_operation_search_filters_receipts_and_expenses(self):
        receipts = app.operation_page("receipts", "2026-12-01", "2026-12-31", search="SKU-001")
        expenses = app.operation_page("expenses", "2026-12-01", "2026-12-31", search="Комиссия")
        self.assertTrue(receipts["items"])
        self.assertTrue(all(row["sku"] == "SKU-001" for row in receipts["items"]))
        self.assertTrue(expenses["items"])
        self.assertTrue(all(row["description"] == "Комиссия" for row in expenses["items"]))

    def test_operation_sort_changes_order(self):
        newest = app.operation_page("receipts", "2026-12-01", "2026-12-31", sort="amount", direction="desc", page_size=10)
        oldest = app.operation_page("receipts", "2026-12-01", "2026-12-31", sort="amount", direction="asc", page_size=10)
        self.assertGreaterEqual(newest["items"][0]["total_minor"], newest["items"][-1]["total_minor"])
        self.assertLessEqual(oldest["items"][0]["total_minor"], oldest["items"][-1]["total_minor"])

    def test_inventory_search_filters_products(self):
        page = app.operation_page("inventory", "2026-12-01", "2026-12-31", search="SKU-001")
        self.assertTrue(page["items"])
        self.assertTrue(all(row["sku"] == "SKU-001" for row in page["items"]))

    def test_inventory_sort_by_quantity(self):
        page = app.operation_page("inventory", "2026-12-01", "2026-12-31", sort="quantity", direction="desc")
        quantities = [row["quantity"] for row in page["items"]]
        self.assertEqual(quantities, sorted(quantities, reverse=True))

    def test_sale_recalculates_fifo_and_remaining_stock(self):
        app.insert_sale({
            "date": "2026-12-08", "sku": "SKU-001", "quantity": "1",
            "unit_price": "1600", "marketplace": "ozon",
        })
        report = app.report_data("2026-12-01", "2026-12-31")
        self.assertEqual(report["revenue"], 850000)
        self.assertEqual(report["cogs"], 500000)
        self.assertEqual(report["stock_quantity"], 3)
        self.assertEqual(report["stock_value"], 180000)

    def test_sale_without_stock_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Недостаточно остатка"):
            app.insert_sale({
                "date": "2026-12-08", "sku": "SKU-002", "quantity": "10",
                "unit_price": "1500", "marketplace": "ozon",
            })
        report = app.report_data("2026-12-01", "2026-12-31")
        self.assertEqual(report["revenue"], 690000)


if __name__ == "__main__":
    unittest.main()
