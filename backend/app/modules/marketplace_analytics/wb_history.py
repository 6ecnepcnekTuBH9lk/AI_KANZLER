from app.shared.marketplaces.wildberries.sources import finance_pages

WB_SALE_FIELDS = (
    "reportId",
    "rrdId",
    "srid",
    "sku",
    "docTypeName",
    "sellerOperName",
    "currency",
    "saleDt",
    "rrDate",
    "quantity",
    "retailPriceWithDisc",
)


def collect_originals(client, span, references, deadline, *, on_wait, max_pages, on_page=None):
    """Scan documented daily financial pages while retaining only requested original sales."""
    if not references:
        return []
    originals = []
    for page in finance_pages(
        client,
        span.start,
        span.end,
        False,
        "daily",
        deadline,
        on_wait,
        max_pages,
        None,
        fields=WB_SALE_FIELDS,
        page_size=20_000,
    ):
        originals.extend(
            {field: row.get(field) for field in WB_SALE_FIELDS}
            for row in page.records
            if row.get("srid") in references
            and row.get("docTypeName") == "Продажа"
            and row.get("sellerOperName") == "Продажа"
        )
        if on_page is not None:
            on_page(page.response.status, len(page.records))
    return originals
