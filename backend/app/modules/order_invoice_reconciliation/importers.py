import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from math import isfinite
from pathlib import Path
from zipfile import BadZipFile

from app.core.exceptions import InputError
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.utils.datetime import from_excel

ALIASES = {
    "sku": {
        "sku",
        "article",
        "article no",
        "article nr",
        "article kanzler",
        "art no",
        "art name",
        "артикул",
        "item",
        "item no",
    },
    "model": {"model", "model no", "style", "style no", "article model", "модель"},
    "qty": {
        "qty",
        "quantity",
        "qty pcs",
        "qty psc",
        "total pcs",
        "new quantity",
        "количество",
        "количество шт",
        "pcs",
    },
    "name": {
        "name",
        "description",
        "description of merchandise",
        "article description",
        "article descripton",
        "assortment",
        "наименование",
    },
    "color": {"color", "colour", "цвет"},
    "size": {"size", "размер"},
    "po": {"po", "po no", "order no", "order number", "purchase order", "номер заказа"},
    "line": {"line id", "order line", "line no", "id строки"},
    "invoice": {"invoice no", "invoice number", "номер инвойса"},
    "ship": {"shipment date", "shipping date", "дата отгрузки"},
    "ready": {"ready date", "readiness date", "дата готовности"},
    "invoice_date": {"invoice date", "дата инвойса"},
    "currency": {"currency", "валюта"},
}
CURRENCIES = {
    "USD",
    "INR",
    "CNY",
    "EUR",
    "RUB",
    "GBP",
    "HKD",
    "TRY",
    "AED",
    "KZT",
    "JPY",
    "CHF",
    "CAD",
    "AUD",
    "VND",
}


def clean(value, fmt=""):
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, float) and not isfinite(value):
        return ""
    if isinstance(value, int | float) and value == int(value):
        value = int(value)
        return str(value).zfill(len(fmt)) if re.fullmatch("0+", fmt) else str(value)
    return " ".join(str(value).split())


def token(value):
    return clean(value).casefold()


def heading(value):
    return " ".join(re.sub(r"[^\w]+", " ", token(value).replace("№", " no ").replace("_", " ")).split())


def decimal(value):
    if value is None or isinstance(value, bool):
        return None
    v = re.sub(r"\s", "", str(value)).replace("−", "-")
    if "." in v and "," in v:
        group, point = (",", ".") if v.rindex(".") > v.rindex(",") else (".", ",")
        whole, _, fraction = v.partition(point)
        if not re.fullmatch(rf"[+-]?\d{{1,3}}(?:{re.escape(group)}\d{{3}})+", whole):
            return None
        v = whole.replace(group, "") + "." + fraction
    elif "," in v:
        v = v.replace(",", ".")
    try:
        parsed = Decimal(v)
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() and 0 <= parsed <= 10**12 else None


def parse_date(value, epoch):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, int | float) and not isinstance(value, bool) and 0 < value < 3_000_000:
        try:
            parsed = from_excel(value, epoch)
        except (OverflowError, ValueError):
            return None
        return parsed.date() if isinstance(parsed, datetime) else None
    value = clean(value)
    if "/" in value:
        match = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", value)
        if not match or int(match[1]) <= 12 and int(match[2]) <= 12 and match[1] != match[2]:
            return None
        pattern = "%m/%d/%Y" if int(match[2]) > 12 else "%d/%m/%Y"
        patterns = (pattern,)
    else:
        patterns = ("%Y-%m-%d", "%d.%m.%Y", "%B %d %Y", "%d %B %Y")
    for pattern in patterns:
        try:
            return datetime.strptime(value, pattern).date()  # noqa: DTZ007
        except ValueError:
            continue
    return None


@dataclass(frozen=True)
class Line:
    file: int
    sheet: str
    row: int
    sku: str = ""
    model: str = ""
    name: str = ""
    color: str = ""
    size: str = ""
    po: str = ""
    line: str = ""
    invoice: str = ""
    currency: str = ""
    qty: int | None = None
    price: Decimal | None = None
    ship: date | None = None
    ready: date | None = None
    invoice_date: date | None = None
    sku_cell: str = ""
    model_cell: str = ""
    invalid: tuple[str, ...] = ()

    @property
    def id(self):
        return f"{self.file}:{self.sheet}:{self.row}"


@dataclass
class Sheet:
    name: str
    hidden: bool
    season: str
    role: str
    lines: list[Line]
    problem: tuple[str, dict[str, str]] | None = None
    footer_currencies: tuple[str, ...] = ()


def fields(row):
    found = {}
    for index, value in enumerate(row):
        h = heading(value)
        field = next((name for name, aliases in ALIASES.items() if h in aliases), None)
        if not field and re.match(r"^(?:price|unit price|цена)(?:\s|$)", h) and "total" not in h:
            field = "price"
        if field:
            found.setdefault(field, []).append(index)
    return found


def invoice_metadata(rows, epoch):
    ref, day = "", None
    for row in rows:
        for i, value in enumerate(row):
            h = heading(value)
            following = next((v for v in row[i + 1 :] if v is not None), None)
            if (
                h in {"invoice no", "invoice number", "invoice no date", "no"}
                and isinstance(following, str)
                and re.search(r"\d", following)
            ):
                ref = ref or clean(following)
            if h in {"invoice date", "date"} and following is not None:
                day = day or parse_date(following, epoch)
            if isinstance(value, str) and re.fullmatch(r"[A-Z]{2,}/[\w./-]+", value.strip(), re.IGNORECASE):
                ref = ref or value.strip()
            if isinstance(value, str) and re.fullmatch(
                r"(?:DATE\s+)?\d{1,2}\.\d{1,2}\.\d{4}", value.strip(), re.IGNORECASE
            ):
                day = day or parse_date(re.sub(r"^DATE\s+", "", value.strip(), flags=re.IGNORECASE), epoch)
    return ref, day


def parse_sheet(ws, index, epoch, decisions, expected):
    before, header_row, columns = [], None, {}
    for row in ws.iter_rows():
        values = [c.value for c in row]
        possible = fields(values)
        if (({"sku", "model"} & possible.keys()) or {"po", "line"} <= possible.keys()) and "qty" in possible:
            header_row, columns = row, possible
            break
        before.append(values)
    if not header_row:
        return None
    name = ws.title
    title = token(name)
    first = next(cell.row for cell in header_row if cell.value is not None)
    raw_header = [clean(cell.value) for cell in header_row]
    ref, invoice_date = invoice_metadata(before, epoch) if expected == "invoice" else ("", None)
    header_text = " ".join(clean(v) for row in before for v in row)
    season = re.search(r"\b(?:AW|SS|FW)\s*\d{2,4}\b", header_text, re.IGNORECASE)
    role = (
        "invoice"
        if title in {"invoice", "инвойс"}
        or re.search(r"\b(?:commercial invoice|инвойс|invoice)\b", token(header_text))
        else ""
    )
    if (
        not role
        and any(k in columns for k in ("po", "ship", "ready"))
        and any(k in columns for k in ("name", "model"))
    ):
        role = "order"
    choices = {}
    for field, candidates in columns.items():
        if field == "price" and len(candidates) > 1:
            present = set()
            for row in ws.iter_rows(min_row=first + 1, max_col=max(candidates) + 1, values_only=True):
                if any(
                    row[i] is not None for i in columns.get("sku", columns.get("model", [])) if i < len(row)
                ):
                    present.update(i for i in candidates if row[i] is not None)
            if len(present) == 1:
                candidates = sorted(present)
        if len(candidates) == 1:
            choices[field] = candidates[0]
        else:
            opts = {str(i): f"{get_column_letter(i + 1)} - {raw_header[i]}" for i in candidates}
            selected = decisions.get(f"column:{index}:{name}:{field}")
            if not isinstance(selected, str) or selected not in opts:
                return Sheet(
                    name, ws.sheet_state != "visible", season[0] if season else "", role, [], (field, opts)
                )
            choices[field] = int(selected)
    price_header = raw_header[choices["price"]] if "price" in choices else ""
    currency_tokens = set(re.findall(r"\b[A-Z]{3}\b", price_header.upper())) & CURRENCIES
    default_currency = next(iter(currency_tokens)) if len(currency_tokens) == 1 else ""
    rows = []
    cartons = next(
        (i for i, value in enumerate(raw_header) if heading(value) in {"box no", "carton no"}), None
    )
    last_model = ""
    footer_currencies = set()
    width = max(*choices.values(), cartons if cartons is not None else 0) + 1
    for nr, row in enumerate(ws.iter_rows(min_row=first + 1, max_col=width), first + 1):

        def cell(field, cells=row):
            return cells[choices[field]] if field in choices else None

        data = {field: clean(row[i].value, row[i].number_format or "") for field, i in choices.items()}
        name_label = heading(data.get("name"))
        if re.match(r"^(?:total amount|quantity packages|deposit paid|balance payable)\b", name_label):
            footer_currencies |= set(re.findall(r"\b[A-Z]{3}\b", data.get("name", "").upper())) & CURRENCIES
            continue
        if "consolidat" in title and cartons is not None and clean(row[cartons].value):
            last_model = data.get("model") or last_model
            data["model"] = last_model
        if not any(data.get(field) for field in ("sku", "model", "line")) and not (
            data.get("name") and data.get("qty")
        ):
            continue
        if any(
            heading(data.get(field))
            in {"total", "subtotal", "grand total", "итого", "всего", *ALIASES[field]}
            for field in ("sku", "model")
        ):
            continue
        count = decimal(data.get("qty"))
        qty = int(count) if count is not None and count == count.to_integral_value() else None
        price = decimal(data.get("price"))
        invalid = ["qty"] if qty is None else []
        if data.get("price") and price is None:
            invalid.append("price")
        dates = {}
        for kind in ("ship", "ready", "invoice_date"):
            dates[kind] = parse_date(cell(kind).value, epoch) if kind in choices else None
            if data.get(kind) and dates[kind] is None and kind != "invoice_date":
                invalid.append(kind)
        data.update(dates)
        data.update(
            qty=qty,
            price=price,
            currency=data.get("currency", "").upper() or default_currency,
            invoice=data.get("invoice") or ref,
            invoice_date=dates["invoice_date"] or invoice_date,
            sku_cell=f"{get_column_letter(choices['sku'] + 1)}{nr}" if "sku" in choices else "",
            model_cell=f"{get_column_letter(choices['model'] + 1)}{nr}" if "model" in choices else "",
            invalid=tuple(invalid),
        )
        rows.append(Line(index, name, nr, **data))
    return Sheet(
        name,
        ws.sheet_state != "visible",
        season[0] if season else "",
        role,
        rows,
        footer_currencies=tuple(sorted(footer_currencies - currency_tokens)),
    )


def read(path: Path, index: int, decisions, expected):
    try:
        with open(path, "rb") as stream:
            book = load_workbook(stream, read_only=True, data_only=True, keep_links=False)
            try:
                sheets = []
                for ws in book:
                    if re.search(r"qr\s*code|datamatrix|маркиров|штрихкод", token(ws.title)):
                        continue
                    sheet = parse_sheet(ws, index, book.epoch, decisions, expected)
                    if sheet and (sheet.lines or sheet.problem):
                        sheets.append(sheet)
                return sheets
            finally:
                book.close()
    except (BadZipFile, OSError, ValueError, KeyError, SyntaxError, TypeError) as exc:
        raise InputError("Не удалось прочитать структуру XLSX.") from exc
