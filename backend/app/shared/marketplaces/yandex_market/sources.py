from datetime import date, timedelta

LABELS = {
    "products": "Карточки товаров",
    "prices": "Цены и скидки",
    "promos": "Акции",
    "stocks_market": "Остатки на складах Маркета",
    "stocks_seller": "Остатки на складах продавца",
    "orders": "Заказы",
    "orders_report": "Отчет по заказам",
    "returns": "Невыкупы и возвраты",
    "realization": "Отчет по реализации",
    "services": "Стоимость услуг",
    "payments": "Платежи",
    "analytics": "Аналитика продаж",
    "boost": "Буст продаж",
    "movement": "Движение товаров",
    "turnover": "Оборачиваемость",
}
REPORTS = {
    "stocks_market": ("stocks-on-warehouses", 120),
    "orders_report": ("united-orders", 120),
    "returns": ("united-returns", 120),
    "realization": ("goods-realization", 120),
    "services": ("united-marketplace-services", 120),
    "payments": ("united-netting", 120),
    "analytics": ("shows-sales", 600),
    "boost": ("boost-consolidated", 120),
    "movement": ("goods-movement", 120),
    "turnover": ("goods-turnover", 120),
}
DATED = {"orders", "orders_report", "returns", "services", "payments", "analytics", "movement", "boost"}
FBY = {"stocks_market", "movement", "turnover"}
SELLER = {"FBS", "DBS", "EXPRESS"}
BUSINESS_CATALOG = {"products", "prices", "promos"}
CAMPAIGN_REPORTS = FBY | {"realization", "analytics"}
CHECK_LABELS = {
    "auth": "Общая авторизация",
    "shops": "Кабинеты и магазины",
    "products": "Товары",
    "prices": "Цены и скидки",
    "promos": "Акции",
    "stocks": "Остатки",
    "orders": "Заказы",
    "returns": "Возвраты",
    "finance": "Финансы",
    "analytics": "Аналитика",
}


def period_for(source, options):
    if source in DATED:
        end = options["end"]
        return {"start": end if options["mode"] == "trial" else options["start"], "end": end}
    if source in {"stocks_market", "turnover"}:
        day = options["stocks_date" if source == "stocks_market" else "turnover_date"]
        return {"start": day, "end": day}
    if source == "realization":
        start = date.fromisoformat(options["report_month"] + "-01")
        end = (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        return {"start": start.isoformat(), "end": end.isoformat()}
    return None


def intervals(period, days):
    start = date.fromisoformat(period["start"])
    end = date.fromisoformat(period["end"])
    while start <= end:
        until = min(end, start + timedelta(days=days - 1))
        yield start.isoformat(), until.isoformat()
        start = until + timedelta(days=1)


def report_requests(source, shops, options):
    period = period_for(source, options)
    if source == "boost":
        for business in businesses(shops):
            for start, end in intervals(period, 7):
                yield {"businessId": business, "dateFrom": start, "dateTo": end}
    elif source in CAMPAIGN_REPORTS:
        for shop in shops:
            base = {"campaignId": shop["campaign_id"]}
            if source == "stocks_market":
                snapshot = date.fromisoformat(options["stocks_date"])
                yield {**base, "reportDate": (snapshot + timedelta(days=1)).isoformat()}
            elif source == "turnover":
                yield {**base, "date": options["turnover_date"]}
            elif source == "realization":
                year, month = map(int, options["report_month"].split("-"))
                yield {**base, "year": year, "month": month}
            elif source == "analytics":
                yield {**base, "dateFrom": period["start"], "dateTo": period["end"], "grouping": "OFFERS"}
            else:
                for start, end in intervals(period, 90):
                    yield {**base, "dateFrom": start, "dateTo": end}
    else:
        for business, ids in businesses(shops).items():
            for start, end in intervals(period, 365 if source == "orders_report" else 90):
                yield {"businessId": business, "campaignIds": ids, "dateFrom": start, "dateTo": end}


def businesses(shops):
    result = {}
    for shop in shops:
        result.setdefault(shop["business_id"], []).append(shop["campaign_id"])
    return result


def shop_available(shop):
    return shop.get("availability") in {None, "", "AVAILABLE"}


def applicable(source, shops):
    if source in FBY:
        return [
            shop
            for shop in shops
            if shop["model"] == "FBY" or (source in {"stocks_market", "movement"} and shop["model"] == "LAAS")
        ]
    if source == "stocks_seller":
        return [shop for shop in shops if shop["model"] in SELLER]
    return shops
