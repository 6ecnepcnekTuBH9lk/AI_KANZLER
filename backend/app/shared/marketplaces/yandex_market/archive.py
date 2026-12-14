import csv
import io
import re
import stat
import zipfile
from hashlib import sha256
from pathlib import PurePosixPath

from .client import MarketError, remaining

MAX_MEMBERS = 128
MAX_DIRECTORY = 8 * 1024**2
MAX_INFLATED = 8 * 1024**3
MAX_RATIO = 400
SAFE_COLUMNS = {
    "SHOP_SKU",
    "OFFER_ID",
    "WAREHOUSE_ID",
    "CAMPAIGN_ID",
    "BUSINESS_ID",
    "MARKET_SKU",
    "SKU",
    "DATE",
    "DAY",
    "YEAR",
    "MONTH",
    "QUANTITY",
    "COUNT",
    "PRICE",
    "DISCOUNT",
    "ORDERS_COUNT",
    "STOCK_COUNT",
    "AVAILABLE_COUNT",
    "SHOWS",
    "SALES",
    "REVENUE",
    "ORDERED_COUNT",
}
IDENTITY_COLUMNS = SAFE_COLUMNS - {"COUNT", "PRICE", "DISCOUNT", "QUANTITY"}
REALIZATION_SHEETS = {
    "transferred_to_delivery": "TRANSFERRED_TO_DELIVERY_DATE",
    "delivered": "DELIVERY_DATE",
    "unredeemed": "UNREDEEMED_WAREHOUSE_OR_SC_ACCEPT_DATE",
    "returned": "RETURN_WAREHOUSE_OR_SC_ACCEPT_DATE",
    "lost_items": "COMPENSATION_DATE",
}
REALIZATION_COLUMNS = {"YOUR_SKU", "ORDER_ID", "PARTNER_ID", "DELIVERY_DATE", "COMPENSATION_DATE"}
BAD_NAME = re.compile(r'[<>:"\\|?*\x00-\x1f]')
DEVICE = re.compile(r"(?i)(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)")


def inspect_zip(path, deadline, *, source=None):
    names, sheets, inflated = set(), [], 0
    try:
        # Check the ZIP64-aware footer before ZipFile allocates the central directory.
        with path.open("rb") as raw:
            footer = zipfile._EndRecData(raw)
            if (
                footer is None
                or not 1 <= footer[zipfile._ECD_ENTRIES_TOTAL] <= MAX_MEMBERS
                or not 1 <= footer[zipfile._ECD_SIZE] <= MAX_DIRECTORY
                or footer[zipfile._ECD_DISK_NUMBER] != 0
                or footer[zipfile._ECD_DISK_START] != 0
            ):
                raise ValueError
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
            if len(members) != footer[zipfile._ECD_ENTRIES_TOTAL]:
                raise ValueError
            for member in members:
                name = member.orig_filename
                pieces = name.rstrip("/").split("/")
                canonical = "/".join(pieces).casefold()
                mode = stat.S_IFMT(member.external_attr >> 16)
                if (
                    canonical in names
                    or BAD_NAME.search(name)
                    or member.flag_bits & 1
                    or any(
                        not part or part in {".", ".."} or part.endswith((".", " ")) or DEVICE.match(part)
                        for part in pieces
                    )
                    or mode not in (0, stat.S_IFREG, stat.S_IFDIR)
                    or member.file_size > MAX_RATIO * max(member.compress_size, 1)
                    or inflated + member.file_size > MAX_INFLATED
                ):
                    raise ValueError
                names.add(canonical)
                inflated += member.file_size
            for member in members:
                if member.is_dir():
                    continue
                digest, count = sha256(), 0
                with archive.open(member) as stream:
                    while chunk := stream.read(65536):
                        remaining(deadline)
                        count += len(chunk)
                        if count > member.file_size:
                            raise ValueError
                        digest.update(chunk)
                if count != member.file_size:
                    raise ValueError
                sheet = {
                    "name": member.filename,
                    "bytes": count,
                    "sha256": digest.hexdigest(),
                    "records": None,
                }
                category = PurePosixPath(member.filename).stem
                if member.filename.lower().endswith(".csv") and (
                    source != "realization" or category in REALIZATION_SHEETS
                ):
                    with (
                        archive.open(member) as stream,
                        io.TextIOWrapper(stream, encoding="utf-8-sig", newline="") as lines,
                    ):
                        sheet.update(
                            tabular_info(
                                lines, deadline, realization=category if source == "realization" else None
                            )
                        )
                sheets.append(sheet)
        if not sheets:
            raise ValueError
    except (ValueError, OSError, RuntimeError, NotImplementedError, EOFError, zipfile.BadZipFile):
        raise MarketError(
            "archive_invalid", "ZIP отчета поврежден или превышает защитные ограничения."
        ) from None
    return sheets


def extract_verified(path, folder, sheets, filename, budget, source_bytes, deadline):
    staged, written = [], 0
    try:
        with zipfile.ZipFile(path) as archive:
            for index, sheet in enumerate(sheets, 1):
                suffix = PurePosixPath(sheet["name"]).suffix.lower()
                suffix = suffix if suffix in {".csv", ".json", ".txt"} else ".bin"
                stored_name = f"{filename.removesuffix('.zip')}-sheet-{index:03d}{suffix}"
                target = folder / stored_name
                temporary = target.with_suffix(".tmp")
                staged.append((temporary, target, sheet))
                with archive.open(sheet["name"]) as data, temporary.open("xb") as stream:
                    while chunk := data.read(65536):
                        remaining(deadline)
                        with budget.add_page(folder, source_bytes + written + len(chunk), len(chunk)):
                            stream.write(chunk)
                        written += len(chunk)
        for temporary, target, sheet in staged:
            temporary.replace(target)
            sheet["filename"] = target.name
        return written
    finally:
        for temporary, _, _ in staged:
            temporary.unlink(missing_ok=True)


def tabular_info(lines, deadline, *, realization=None):
    try:
        header = lines.readline(65537)
        if len(header) > 65536 or not header:
            return {}
        delimiter = max((",", ";", "\t"), key=header.count)
        columns = next(csv.reader([header], delimiter=delimiter, strict=True))
        if realization:
            valid = {"YOUR_SKU", "ORDER_ID", REALIZATION_SHEETS[realization]}.issubset(columns)
            safe_columns = REALIZATION_COLUMNS | {REALIZATION_SHEETS[realization], "QUANTITY"}
        else:
            valid = bool(IDENTITY_COLUMNS.intersection(columns))
            safe_columns = SAFE_COLUMNS
        if not valid or len(columns) != len(set(columns)):
            return {}
        order_id_index = columns.index("ORDER_ID") if realization else None
        selected = [(index, name) for index, name in enumerate(columns) if name in safe_columns]
        records, preview = 0, []
        for values in csv.reader(lines, delimiter=delimiter, strict=True):
            remaining(deadline)
            if not any(values):
                continue
            if len(values) != len(columns):
                return {}
            if order_id_index is not None:
                order_id = values[order_id_index].strip()
                if not order_id.isascii() or not order_id.isdecimal():
                    return {}
            records += 1
            if len(preview) < 5:
                preview.append({name: values[index][:160] for index, name in selected})
        return {"records": records, "preview": preview}
    except (UnicodeError, csv.Error):
        return {}
