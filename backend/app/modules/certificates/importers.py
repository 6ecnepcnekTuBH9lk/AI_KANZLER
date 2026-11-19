"""Read the uploaded pair by headers and retain original worksheet coordinates."""

from contextlib import closing
from datetime import date, datetime
from zipfile import BadZipFile

from app.core.exceptions import InputError
from app.modules.certificates.normalization import norm
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.utils.datetime import from_excel
from openpyxl.utils.exceptions import InvalidFileException

COMMON = {
    "supplier": ("поставщик", "код поставщика"),
    "manufacturer": ("производитель", "изготовитель"),
    "gender": ("пол",),
    "layer": ("слой", "слой одежды"),
    "code": ("тнвэд", "код тнвэд", "код тн вэд", "тн вэд"),
}
ORDER = {
    **COMMON,
    "article": ("артикул", "артикул изделия"),
    "country": ("страна производитель", "страна производства", "страна"),
    "supplier_name": ("полное наименование поставщика",),
    "number": ("серт образец", "сертификат образец"),
    "brand": ("бренд", "тм", "торговая марка"),
    "name": ("описание", "наименование", "наименование изделия"),
    "composition": ("состав ткань верха наполнитель", "состав", "состав верха"),
    "lining": ("состав подклада", "состав подкладки"),
    "filling": ("состав наполнителя", "наполнитель"),
    "knit": ("трикотаж", "трикотажность"),
    "actual_date": ("фактическая дата отгрузки",),
    "supplier_date": ("дата отгрузки поставщика",),
    "commercial_date": ("дата отгрузки коммерция", "дата отгрузки коммерческого отдела"),
}
REGISTER = {
    **COMMON,
    "number": ("номер сертификата", "номер документа", "номер декларации"),
    "brand": ("тм", "торговая марка", "бренд"),
    "country": ("страна", "страна производства", "страна производитель"),
    "name": ("наименование", "описание", "наименование изделия"),
    "composition": ("состав", "состав ткани", "состав верха"),
    "lining": ("состав подкладки", "состав подклада"),
    "filling": ("состав наполнителя", "наполнитель"),
    "knit": ("трикотажность", "трикотаж"),
    "issued": ("дата выдачи", "дата регистрации"),
    "expires": ("срок действия", "действителен до", "дата окончания"),
    "document_type": ("вид сертификата", "вид документа"),
}
REQUIRED = {
    "orders": {"article", "number", "supplier", "brand", "name", "code", "composition", "knit"},
    "registry": {"number", "supplier", "brand", "name", "code", "composition", "knit", "issued", "expires"},
}
DATE_KEYS = {"actual_date", "supplier_date", "commercial_date", "issued", "expires"}


def parse_date(value, epoch):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if 1 <= value <= 2958465:
            try:
                parsed = from_excel(value, epoch)
                return parsed.date() if isinstance(parsed, datetime) else None
            except (ValueError, OverflowError):
                return None
        return None
    text = str(value or "").strip()
    for pattern in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, pattern).date()  # noqa: DTZ007 - Excel calendar date
        except ValueError:
            continue
    return None


def header_key(value):
    return norm(value).translate(str.maketrans({c: " " for c in "()/.-_"})).split()


def find_header(sheet, role):
    aliases = ORDER if role == "orders" else REGISTER
    lookup = {tuple(header_key(alias)): key for key, values in aliases.items() for alias in values}
    for row in sheet.iter_rows(max_row=min(sheet.max_row or 80, 80), max_col=1024):
        columns, repeated = {}, set()
        for cell in row:
            key = lookup.get(tuple(header_key(cell.value)))
            if key:
                if key in columns:
                    repeated.add(key)
                columns[key] = cell.column
        marker = {"number", "article" if role == "orders" else "name"}
        if marker <= columns.keys():
            if missing := REQUIRED[role] - columns.keys():
                names = ", ".join(aliases[key][0] for key in sorted(missing))
                raise InputError(f"Лист «{sheet.title}»: отсутствуют колонки {names}.")
            if repeated:
                names = ", ".join(aliases[key][0] for key in sorted(repeated))
                raise InputError(f"Лист «{sheet.title}»: повторяются колонки {names}.")
            return next(cell.row for cell in row if cell.value is not None), columns
    return None


def read(path, role):
    result = []
    try:
        with (
            closing(load_workbook(path, read_only=True, data_only=True)) as cached,
            closing(load_workbook(path, read_only=True, data_only=False)) as formulas,
        ):
            for sheet in cached:
                header = find_header(sheet, role)
                if header is None:
                    continue
                start, columns = header
                sheet.reset_dimensions()
                source = sheet.iter_rows(min_row=start + 1, max_col=max(columns.values()))
                raw = formulas[sheet.title].iter_rows(min_row=start + 1, max_col=max(columns.values()))
                for row_index, (row, raw_row) in enumerate(zip(source, raw, strict=True), start + 1):
                    fields = {}
                    invalid = []
                    for key, col in columns.items():
                        cell = row[col - 1]
                        value = cell.value
                        if key in DATE_KEYS:
                            parsed = parse_date(value, cached.epoch)
                            if norm(value) not in {"", "-", "—"} and parsed is None:
                                invalid.append(key)
                            value = parsed.isoformat() if parsed else None
                        elif (
                            key == "code" and isinstance(value, (int, float)) and not isinstance(value, bool)
                        ):
                            fmt = cell.number_format or ""
                            if float(value).is_integer():
                                code = str(int(value))
                                value = code.zfill(len(fmt)) if fmt and set(fmt) == {"0"} else code
                        if raw_row[col - 1].data_type == "f" and cell.value is None:
                            invalid.append(key)
                        fields[key] = value.isoformat() if isinstance(value, (date, datetime)) else value
                    if role == "registry" and not str(fields["number"] or "").strip():
                        continue
                    if role == "orders" and not norm(fields["article"]):
                        if "article" in invalid:
                            raise InputError(
                                f"Лист «{sheet.title}», строка {row_index}: нет кеша формулы артикула."
                            )
                        continue
                    col = columns["number"]
                    fields.update(
                        sheet=sheet.title,
                        row=row_index,
                        coordinate=f"{get_column_letter(col)}{row_index}",
                        locked=raw_row[col - 1].data_type == "f",
                        invalid=invalid,
                    )
                    result.append(fields)
    except (BadZipFile, InvalidFileException, KeyError, OSError, ValueError) as exc:
        raise InputError("Не удалось прочитать структуру XLSX. Откройте и сохраните файл в Excel.") from exc
    if not result:
        label = "заказов" if role == "orders" else "реестра"
        raise InputError(f"Нет товарных строк или подходящих листов в файле {label}. Проверьте заголовки.")
    return result
