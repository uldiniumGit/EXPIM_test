import argparse
import sqlite3
import sys
from pathlib import Path


ROOT = Path(__file__).parent
DB_PATH = ROOT / "expim.db"
REPORT_PATH = ROOT / "report.sql"
QUERY_NAMES = ("summary", "sales_detail", "expenses_detail")


def load_report_queries():
    text = REPORT_PATH.read_text(encoding="utf-8")
    queries = {}
    current_name = None
    current_lines = []
    for line in text.splitlines():
        marker = line.strip()
        if marker.startswith("-- QUERY:"):
            if current_name:
                queries[current_name] = "\n".join(current_lines).strip()
            current_name = marker.split(":", 1)[1].strip()
            current_lines = []
        elif current_name and not marker.startswith("--"):
            current_lines.append(line)
    if current_name:
        queries[current_name] = "\n".join(current_lines).strip()

    missing = set(QUERY_NAMES) - queries.keys()
    if missing:
        raise ValueError(f"В report.sql отсутствуют запросы: {', '.join(sorted(missing))}")
    return queries


def format_rubles(amount_minor):
    rubles = amount_minor / 100
    return f"{rubles:,.2f}".replace(",", " ").replace(".", ",")


def main():
    parser = argparse.ArgumentParser(description="Подробный SQL-отчёт по товарам, продажам, FIFO и расходам")
    parser.add_argument("--from", dest="start_date", default="2026-12-01", help="Начало периода: YYYY-MM-DD")
    parser.add_argument("--to", dest="end_date", default="2026-12-17", help="Конец периода: YYYY-MM-DD")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    if not DB_PATH.exists():
        raise SystemExit("База expim.db не найдена. Сначала запустите приложение командой python app.py")

    queries = load_report_queries()
    parameters = {"start_date": args.start_date, "end_date": args.end_date}
    with sqlite3.connect(DB_PATH) as db:
        summary_rows = db.execute(queries["summary"], parameters).fetchall()
        sale_rows = db.execute(queries["sales_detail"], parameters).fetchall()
        expense_rows = db.execute(queries["expenses_detail"], parameters).fetchall()

    print(f"Период отчёта: с {args.start_date} по {args.end_date} (включительно)")
    print("Подробный отчёт")
    print("Все денежные значения показаны в рублях.")

    print("\n1. Сводные показатели по товару и площадке")
    print("-" * 102)
    print(f"{'Товар':<18} {'Площадка':<16} {'Выручка':>12} {'FIFO':>12} {'Расходы':>12} {'Прибыль':>12}")
    print("-" * 102)
    if summary_rows:
        for product, marketplace, revenue, cogs, expenses, profit in summary_rows:
            print(f"{product:<18} {marketplace:<16} {format_rubles(revenue):>12} {format_rubles(cogs):>12} {format_rubles(expenses):>12} {format_rubles(profit):>12}")
    else:
        print("Продаж за выбранный период нет.")
    print("-" * 102)
    if summary_rows:
        totals = [sum(row[index] for row in summary_rows) for index in range(2, 6)]
        print(f"{'ИТОГО':<35} {format_rubles(totals[0]):>12} {format_rubles(totals[1]):>12} {format_rubles(totals[2]):>12} {format_rubles(totals[3]):>12}")

    print("\n2. Продажи и FIFO-распределение по закупочным партиям")
    print("-" * 122)
    print(f"{'Продажа':<12} {'Площадка':<14} {'Товар':<12} {'Продано':>8} {'Выручка':>12} {'Поступление':<12} {'Списано':>9} {'Цена партии':>12} {'Себест. части':>14} {'Прибыль после расходов':>23}")
    print("-" * 122)
    if sale_rows:
        previous_sale = None
        for sale_id, sale_date, marketplace, product, quantity, unit_price, revenue, receipt_date, allocated_qty, unit_cost, allocated_cost, profit_after_expenses in sale_rows:
            receipt_date = receipt_date or "не распределено"
            allocated_qty = allocated_qty or 0
            unit_cost = unit_cost or 0
            allocated_cost = allocated_cost or 0
            if sale_id != previous_sale:
                sale_label, sale_market, sale_product = sale_date, marketplace, product
                sale_quantity, sale_revenue = quantity, format_rubles(revenue)
                sale_profit_after_expenses = format_rubles(profit_after_expenses)
                previous_sale = sale_id
            else:
                sale_label = sale_market = sale_product = sale_quantity = sale_revenue = ""
                sale_profit_after_expenses = ""
            print(f"{sale_label:<12} {sale_market:<14} {sale_product:<12} {str(sale_quantity):>8} {sale_revenue:>12} {receipt_date:<12} {allocated_qty:>9} {format_rubles(unit_cost):>12} {format_rubles(allocated_cost):>14} {sale_profit_after_expenses:>18}")
    else:
        print("Продаж за выбранный период нет.")
    print("-" * 122)

    print("\n3. Расходы по операциям")
    print("-" * 86)
    print(f"{'Дата':<12} {'Площадка':<14} {'Товар':<12} {'Статья':<20} {'Сумма':>12}")
    print("-" * 86)
    if expense_rows:
        for occurred_at, marketplace, product, operation_type, description, amount in expense_rows:
            print(f"{occurred_at:<12} {(marketplace or '—'):<14} {(product or '—'):<12} {description or operation_type:<20} {format_rubles(amount):>12}")
    else:
        print("Расходов за выбранный период нет.")
    print("-" * 86)
    print(f"Итого расходов: {format_rubles(sum(row[5] for row in expense_rows))} ₽")


if __name__ == "__main__":
    main()
