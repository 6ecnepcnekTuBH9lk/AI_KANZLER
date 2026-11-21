"""Detect independent workbook structures and resolve field mappings."""

import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import permutations

from app.core.exceptions import InputError
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

ROLES = {
    "items": "Перечень товара",
    "invoice": "Инвойс",
    "packing": "Упаковочный лист",
}
ALIASES = {
    "article": (
        "артикул",
        "артикул товара",
        "article",
        "item no",
        "sku",
        "style",
        "style no",
        "style number",
        "kanzler style no",
        "kanzler article",
        "арт канзлер",
        "артикул kanzler",
        "customer style no",
        "supplier style no",
        "款号",
        "对应款号",
    ),
    "name": (
        "наименование",
        "наименование товара",
        "описание",
        "description",
        "descriptions",
        "product name",
    ),
    "size": ("размер", "характеристика", "размер товара", "size", "product size", "规格"),
    "qty": (
        "количество",
        "количество шт",
        "кол ве шт",
        "кол во",
        "qty",
        "quantity",
        "pcs",
        "units",
        "qty pcs",
        "quantity pcs",
        "数量",
    ),
    "box": (
        "коробка",
        "номер коробки",
        "номер короба",
        "box no",
        "carton",
        "carton no",
        "carton number",
        "carton nos",
        "box number",
        "c n",
        "ctn",
        "ctn no",
        "箱号",
    ),
    "total": ("total", "итого", "всего", "total qty", "total pcs"),
    "row_total": ("小计", "итого по строке", "row total", "line total", "subtotal"),
    "box_total": ("合计", "итого по коробке", "итого по коробу", "box total", "carton total", "ctn total"),
}
TOTAL_LABELS = {"total", "grand total", "итого", "всего", "общий итог", "总计", "合计"}
SUBTOTAL_LABELS = {"subtotal", "подытог", "小计"}
BOX_TOTAL_LABELS = set(ALIASES["box_total"])
MARKING_HEADERS = {
    "barcode",
    "bar code",
    "datamatrix",
    "datamatrixбезсимволов",
    "data matrix",
    "qr",
    "qr code",
    "кодмаркировки",
    "код маркировки",
    "штрихкод",
    "штрих код",
}


def display(value, number_format=""):
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, int | float) and value == int(value):
        integer = int(value)
        return str(integer).zfill(len(number_format)) if re.fullmatch(r"0+", number_format) else str(integer)
    return " ".join(str(value).split())


def key(value):
    return display(value).casefold()


def header(value):
    return " ".join(re.sub(r"[.():№/_-]+", " ", key(value)).split())


def size_label(value):
    value = display(value).upper()
    explicit = re.fullmatch(r"(?:SIZE|РАЗМЕР)\s+(.{1,20})", value)
    if explicit:
        return explicit[1]
    if re.fullmatch(r"(?:[2-9]?X{0,5}[SL]|M|XXM|OS|ONE SIZE|UNI|\d{1,3}(?:[./-]\d{1,3})?)", value):
        return value
    return ""


@contextmanager
def workbook(path, **kwargs):
    try:
        with open(path, "rb") as source:
            book = load_workbook(source, **kwargs)
            try:
                yield book
            finally:
                book.close()
    except InputError:
        raise
    except (OSError, ValueError, KeyError, TypeError, SyntaxError) as exc:
        raise InputError("Не удалось прочитать структуру XLSX.") from exc


@dataclass
class Table:
    sheet: str
    first: int
    last: int
    columns: dict[str, list[int]]
    sizes: dict[str, list[int]]
    labels: dict[int, str]
    roles: tuple[str, ...]
    articles: dict[int, set[str]] = field(default_factory=dict)
    end: int | None = None


def headings(cells):
    matched = {}
    for index, value in cells.items():
        normalized = header(value)
        for kind, labels in ALIASES.items():
            if normalized in labels:
                matched[index] = kind
                break
    return matched


def candidate(sheet, nr, cells, previous):
    current = headings(cells)
    prior = headings(previous)
    previous_sizes = {i: s for i, v in previous.items() if (s := size_label(v))}
    current_sizes = {i: s for i, v in cells.items() if i not in current and (s := size_label(v))}
    if not current and not (
        current_sizes and set(cells) == current_sizes.keys() and "article" in prior.values()
    ):
        return None
    combine = not any(v == "article" for v in current.values()) or bool(
        (set(prior.values()) & {"box", "row_total", "box_total"} and previous_sizes)
        or ("article" not in prior.values() and set(prior.values()) & {"qty", "total"})
    )
    combined = dict(prior) if combine else {}
    for i, kind in current.items():
        if kind == "total" and combined.get(i) in {"row_total", "box_total"}:
            continue
        combined[i] = kind
    columns, sizes = {}, {}
    for i, kind in combined.items():
        columns.setdefault(kind, []).append(i)
    for i, size in ((previous_sizes if combine else {}) | current_sizes).items():
        if i not in combined:
            sizes.setdefault(size, []).append(i)
    if not columns.get("article"):
        return None
    roles = ()
    if sizes or columns.get("box"):
        roles = ("packing",)
    elif columns.get("size"):
        roles = ("items", "invoice") if columns.get("qty") else ("items",)
    elif columns.get("qty") or columns.get("total"):
        roles = ("invoice",)
    elif columns.get("name"):
        roles = ("items",)
    if not roles:
        return None
    indices = set(combined) | {i for values in sizes.values() for i in values}
    labels = {i: display(cells.get(i) or previous.get(i)) for i in indices}
    return Table(sheet, nr - int(combine and bool(previous)), nr, columns, sizes, labels, roles)


def discover(file):
    found = []
    try:
        with workbook(file.path, read_only=True, data_only=True) as book:
            for sheet in book:
                sheet.reset_dimensions()
                tables, previous = [], {}
                marking_columns = set()
                for nr, row in enumerate(sheet.iter_rows(), 1):
                    cells = {
                        i: cell.value
                        for i, cell in enumerate(row, 1)
                        if i not in marking_columns and cell.value is not None
                    }
                    detected = candidate(sheet.title, nr, cells, previous)
                    if detected and "items" in detected.roles:
                        marking_columns.update(
                            i for i, value in cells.items() if header(value) in MARKING_HEADERS
                        )
                    if detected and tables and detected.first == tables[-1].last:
                        tables[-1] = detected
                    elif detected:
                        if (
                            not tables
                            or tables[-1].columns != detected.columns
                            or tables[-1].sizes != detected.sizes
                        ):
                            if tables:
                                tables[-1].end = detected.first - 1
                            tables.append(detected)
                    elif tables:
                        table = tables[-1]
                        for i in table.columns["article"]:
                            if i <= len(row):
                                cell = row[i - 1]
                                value = display(cell.value, cell.number_format or "")
                                if is_article(value):
                                    table.articles.setdefault(i, set()).add(key(value))
                    previous = cells
                found.extend(tables)
    except InputError as exc:
        raise InputError(f"«{file.original_name}»: {exc.message}") from exc
    return found


def is_article(value):
    word = key(value)
    return bool(word) and not (
        header(word) in set(ALIASES["article"]) | TOTAL_LABELS | SUBTOTAL_LABELS | BOX_TOTAL_LABELS
        or re.match(r"^(?:total|subtotal|grand total|итого|всего|примечание|note|amount)(?:\s|:|$)", word)
    )


class Review:
    def __init__(self, files, choices):
        self.files = files
        self.choices = choices
        self.questions = []

    def choose(self, file, field, options, *, sheet=None, multiple=False):
        if len(options) == 1:
            return list(options) if multiple else next(iter(options))
        suffix = f":{sheet}" if sheet else ""
        identifier = f"{file}:{field}{suffix}"
        value = self.choices.get(identifier)
        if multiple:
            if isinstance(value, list) and value and set(value) <= options.keys():
                return list(dict.fromkeys(value))
        elif isinstance(value, str) and value in options:
            return value
        self.questions.append(
            {
                "id": identifier,
                "file": self.files[file].original_name,
                "sheet": sheet,
                "field": field,
                "options": options,
                "multiple": multiple,
                "reason": "Найдено несколько подходящих вариантов. Укажите соответствие в исходном документе.",
            }
        )
        return None


def options_for(columns, table):
    return {str(i): f"{get_column_letter(i)} — {table.labels.get(i) or i}" for i in columns}


def compile_mapping(files, decisions):
    review = Review(files, decisions)
    tables = [discover(file) for file in files]
    possible = [{role for table in options for role in table.roles} for options in tables]
    assignments = [p for p in permutations(ROLES) if all(p[i] in possible[i] for i in range(len(files)))]
    if not assignments:
        found = ", ".join(
            f"«{file.original_name}» ({', '.join(ROLES[r] for r in sorted(roles)) or 'структура не распознана'})"
            for file, roles in zip(files, possible, strict=True)
        )
        raise InputError(f"Нужен один документ каждого типа. Обнаружено: {found}. Проверьте заголовки.")
    for i in range(len(files)):
        options = {a[i]: ROLES[a[i]] for a in assignments}
        chosen = review.choose(i, "Тип документа", options)
        if chosen is not None:
            assignments = [a for a in assignments if a[i] == chosen]
    if review.questions:
        return {}, review.questions

    selected = {}
    for i, role in enumerate(assignments[0]):
        candidates = [table for table in tables[i] if role in table.roles]
        sheets = {t.sheet: t.sheet for t in candidates}
        chosen_sheets = review.choose(i, "Рабочие листы", sheets, multiple=True)
        selected[role] = (i, [])
        for sheet in chosen_sheets or []:
            on_sheet = {str(t.last): t for t in candidates if t.sheet == sheet}
            position = review.choose(
                i, "Товарная таблица", {k: f"Заголовок до строки {k}" for k in on_sheet}, sheet=sheet
            )
            if position:
                selected[role][1].append(on_sheet[position])
    if review.questions:
        return {}, review.questions

    mapping = {}
    reference = {}
    for role in ("items", "invoice", "packing"):
        i, chosen = selected[role]
        mapping[role] = (files[i], [])
        for table in chosen:
            if not any(table.articles.values()):
                raise InputError(
                    f"«{files[i].original_name}», лист «{table.sheet}»: товарные строки отсутствуют."
                )
            columns = table.columns
            articles = columns["article"]
            if role == "packing" and len(articles) > 1:
                scores = {
                    c: tuple(
                        len(table.articles.get(c, set()) & reference.get(source, set()))
                        for source in ("items", "invoice")
                    )
                    for c in articles
                }
                for col, score in scores.items():
                    if min(score) and all(
                        score != other and all(a >= b for a, b in zip(score, other, strict=True))
                        for other_col, other in scores.items()
                        if other_col != col
                    ):
                        articles = [col]
                        break
            fields = [("Артикул", "article", articles)]
            if role == "items" and columns.get("size"):
                fields.append(("Размер", "size", columns["size"]))
            if role == "invoice":
                fields.append(("Количество", "qty", columns.get("qty") or columns["total"]))
            if role == "packing":
                totals = columns.get("total", [])
                if columns.get("row_total"):
                    fields.append(("Итог строки", "row_total", columns["row_total"]))
                elif totals or columns.get("qty"):
                    fields.append(("Итог строки", "row_total", totals or columns["qty"]))
                if columns.get("box_total"):
                    fields.append(("Итог коробки", "box_total", columns["box_total"]))
                for size, indexes in table.sizes.items():
                    fields.append((f"Колонка размера {size}", f"size:{size}", indexes))
            resolved = {}
            for label, key_, variants in fields:
                value = review.choose(i, label, options_for(variants, table), sheet=table.sheet)
                if value is not None:
                    resolved[key_] = int(value)
            if role == "packing" and "box_total" not in columns and "row_total" in resolved:
                remaining = [c for c in totals if c != resolved["row_total"]]
                if remaining:
                    options = options_for(remaining, table)
                    options["none"] = "Отдельного итога коробки нет"
                    value = review.choose(i, "Итог коробки", options, sheet=table.sheet)
                    if value not in (None, "none"):
                        resolved["box_total"] = int(value)
            if columns.get("name"):
                resolved["name"] = columns["name"][0]
            if columns.get("box"):
                resolved["box"] = columns["box"][0]
            if "article" in resolved:
                reference.setdefault(role, set()).update(table.articles.get(resolved["article"], set()))
            mapping[role][1].append((table, resolved))
        if review.questions:
            return {}, review.questions
    return mapping, []
