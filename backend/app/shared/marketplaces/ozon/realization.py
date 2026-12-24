from contextlib import nullcontext
from csv import DictReader
from csv import Error as CsvError
from datetime import date
from hashlib import sha256
from urllib.parse import urlsplit

import httpx

from .client import OzonError

POSTING_REPORT = "finance_realization_number_posting"
MAX_REPORT_BYTES = 64 * 1024**2
POSTING_IDENTIFIERS = {
    "row_number",
    "posting_posting_number",
    "posting_created_date",
    "item_sku",
    "item_offer_id",
}
POSTING_TRANSACTIONS = ("delivery_commission", "return_commission")
POSTING_AMOUNTS = (
    "price_per_instance",
    "amount",
    "commission",
    "bonus",
    "standard_fee",
    "compensation",
    "total",
)
POSTING_REQUIRED = (
    POSTING_IDENTIFIERS
    | {"seller_price_per_instance"}
    | {
        f"{transaction}_{field}"
        for transaction in POSTING_TRANSACTIONS
        for field in (*POSTING_AMOUNTS, "quantity")
    }
)


def posting_reader(stream):
    rows = DictReader(stream)
    try:
        headers = rows.fieldnames or []
    except CsvError as error:
        raise ValueError("Invalid Ozon posting report header") from error
    if not POSTING_REQUIRED.issubset(headers) or len(headers) != len(set(headers)):
        raise ValueError("Ozon posting report schema changed")
    return rows


def report_date(value):
    return date(*map(int, value.split("-")))


def report_numbers(read, start, end):
    if not start <= end or (end - start).days >= 31:
        raise ValueError("Ozon report range must be at most 31 calendar days")
    response = read("realization_numbers", {"from": start.isoformat(), "to": end.isoformat()})
    numbers = {}
    for report in response.get("reports") or ():
        number = report["number"]
        period = (report_date(report["from"]), report_date(report["to"]))
        if not isinstance(number, str) or not number or period[1] < period[0]:
            raise ValueError("Invalid Ozon report number or period")
        if number in numbers and numbers[number] != period:
            raise ValueError("Conflicting Ozon report periods")
        if period[0] <= end and start <= period[1]:
            numbers[number] = period
    return numbers


def postings_report(read, number, pause, *, attempts=12):
    code = read("realization_posting", {"number": number}).get("code")
    if not code:
        return None
    for attempt in range(attempts):
        result = read("report_info", {"code": code})["result"]
        state = result["status"]
        if state == "success":
            if result.get("code") != code or result.get("report_type", "").lower() != POSTING_REPORT:
                raise ValueError("The generated Ozon report has a different identifier or type")
            return result
        if state not in {"waiting", "processing"}:
            raise OzonError("report_failed", "Ozon не сформировал поотправительный отчет.")
        if attempt < attempts - 1:
            pause(5)
    raise OzonError("report_pending", "Поотправительный отчет Ozon еще формируется.")


def download_postings(report, target, *, transport=None, reserve=None):
    address = urlsplit(report.get("file") or "")
    allowed = address.hostname == "ir.ozone.ru" or (
        address.hostname == "storage.yandexcloud.net" and address.path.startswith("/ozon.reports/")
    )
    if (
        report.get("status") != "success"
        or report.get("report_type", "").lower() != POSTING_REPORT
        or not allowed
        or address.scheme != "https"
        or address.username
        or address.password
        or address.port not in (None, 443)
    ):
        raise ValueError("Unexpected Ozon report or download location")
    digest, size = sha256(), 0
    temp = target.with_suffix(".part")
    with (
        httpx.Client(transport=transport, trust_env=False, follow_redirects=False, timeout=20) as download,
        download.stream("GET", address.geturl()) as response,
    ):
        response.raise_for_status()
        with temp.open("xb") as stream:
            try:
                for chunk in response.iter_bytes(64 * 1024):
                    size += len(chunk)
                    if size > MAX_REPORT_BYTES:
                        raise ValueError("Ozon report exceeds the download limit")
                    check = reserve(size, len(chunk)) if reserve else nullcontext()
                    with check:
                        digest.update(chunk)
                        if stream.write(chunk) != len(chunk):
                            raise OSError("Incomplete Ozon report write")
            except BaseException:
                stream.close()
                temp.unlink(missing_ok=True)
                raise
    try:
        with temp.open(encoding="utf-8-sig", newline="") as stream:
            posting_reader(stream)
        temp.rename(target)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    return {"sha256": digest.hexdigest(), "bytes": size}
