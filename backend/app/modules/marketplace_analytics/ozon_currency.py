from .domain import currency


def report_currency(body, row, detail, report="RUB"):
    """Russian realization report only. Explicit foreign currency always takes precedence."""
    for record in (detail, row, body):
        for field in ("currency", "currency_code", "currencyCode"):
            if record.get(field):
                value = currency(record[field])
                if value != "RUB":
                    return value
    return currency(report or "RUB")
