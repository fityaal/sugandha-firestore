"""Low-read dashboard queries shared by the web dashboard and mobile API."""
from collections import defaultdict
from datetime import date, datetime
import calendar
from google.cloud.firestore_v1 import Query
from app import db


def _count(query):
    rows = query.count(alias="n").get()
    return int(rows[0][0].value or 0) if rows else 0


def _money(value):
    try: return float(value or 0)
    except (TypeError, ValueError): return 0.0


def build_dashboard_data():
    today = date.today()
    six_months_start = today.replace(day=1)
    for _ in range(5):
        month = six_months_start.month - 1 or 12
        year = six_months_start.year - 1 if six_months_start.month == 1 else six_months_start.year
        six_months_start = six_months_start.replace(year=year, month=month, day=1)

    purchases_ref = db.collection("purchases")
    sales_ref = db.collection("sales")
    total_purchases = _count(purchases_ref)
    total_sales = _count(sales_ref)
    stock_count = total_purchases - _count(purchases_ref.where("sold", "==", True))

    # Read only the six-month sales window, not the entire sales collection.
    monthly_revenue = monthly_count = today_revenue = today_count = 0
    payment_totals = defaultdict(lambda: {"cnt": 0, "total": 0.0})
    chart_buckets = defaultdict(lambda: {"revenue": 0.0, "cnt": 0})
    query = sales_ref.where("sell_date", ">=", six_months_start.isoformat())
    for snap in query.stream():
        sale = snap.to_dict() or {}
        try: sale_date = datetime.strptime(sale.get("sell_date"), "%Y-%m-%d").date()
        except (TypeError, ValueError): continue
        amount = _money(sale.get("total_price"))
        if sale_date.year == today.year and sale_date.month == today.month:
            monthly_revenue += amount
            monthly_count += 1
            payment_type = sale.get("payment_type") or "CASH"
            payment_totals[payment_type]["cnt"] += 1
            payment_totals[payment_type]["total"] += amount
        if sale_date == today:
            today_revenue += amount
            today_count += 1
        bucket = chart_buckets[(sale_date.year, sale_date.month)]
        bucket["revenue"] += amount
        bucket["cnt"] += 1

    recent_sales = [{**(d.to_dict() or {}), "id": d.id}
                    for d in sales_ref.order_by("created_at", direction=Query.DESCENDING).limit(10).stream()]
    recent_purchases = [{**(d.to_dict() or {}), "id": d.id}
                        for d in purchases_ref.order_by("created_at", direction=Query.DESCENDING).limit(8).stream()]

    # Count per item through aggregation queries; no purchase documents downloaded.
    low_stock = []
    for item_snap in db.collection("items").stream():
        item = item_snap.to_dict() or {}
        item_purchases = purchases_ref.where("item_id", "==", item_snap.id)
        count = _count(item_purchases) - _count(item_purchases.where("sold", "==", True))
        if 1 <= count <= 3:
            low_stock.append({"item_name": item.get("item_name", ""), "stock": count})
    low_stock.sort(key=lambda r: r["stock"])

    chart_data = [{"yr": y, "mo": m, "month": f"{calendar.month_abbr[m]} {y}",
                   "revenue": v["revenue"], "cnt": v["cnt"]}
                  for (y, m), v in sorted(chart_buckets.items())]
    payment_split = [{"payment_type": k, **v}
                     for k, v in sorted(payment_totals.items(), key=lambda pair: -pair[1]["total"])]
    return {"total_purchases": total_purchases, "total_sales": total_sales,
            "monthly_revenue": monthly_revenue, "monthly_count": monthly_count,
            "today_revenue": today_revenue, "today_count": today_count,
            "stock_count": stock_count, "recent_sales": recent_sales,
            "recent_purchases": recent_purchases, "low_stock": low_stock[:12],
            "chart_data": chart_data, "payment_split": payment_split}
