"""Count quantities and retain source coordinates for business diagnostics."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from app.core.exceptions import InputError
from app.modules.shipment_documents.importers import (
    BOX_TOTAL_LABELS,
    SUBTOTAL_LABELS,
    TOTAL_LABELS,
    display,
    header,
    is_article,
    key,
    workbook,
)


@dataclass
class Document:
    counts: Counter = field(default_factory=Counter)
    sizes: Counter = field(default_factory=Counter)
    articles: dict[str, str] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)
    size_labels: dict[tuple[str, str], str] = field(default_factory=dict)
    invalid: set[str] = field(default_factory=set)
    unknown_quantity: set[str] = field(default_factory=set)
    unknown_sizes: set[str] = field(default_factory=set)
    invalid_sizes: set[tuple[str, str]] = field(default_factory=set)
    issues: list[dict] = field(default_factory=list)
    row_count: int = 0
    boxes: int = 0


def quantity(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if re.fullmatch(r"\d{1,3}(?:[ \u00A0\u202F]\d{3})+(?:[.,]\d+)?", value):
            value = re.sub(r"\s", "", value)
        value = value.replace(",", ".")
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        return None
    if not parsed.is_finite() or not 0 <= parsed <= 10**12 or parsed != parsed.to_integral_value():
        return None
    return int(parsed)


def deviation(
    code, *, source="", sheet="", row=None, article="", size="", expected=None, actual=None, box=""
):
    return {
        "code": code,
        "source": source,
        "sheet": sheet,
        "row": row,
        "article": article,
        "size": size,
        "expected": expected,
        "actual": actual,
        "box": box,
    }


def add_size(doc, article, size, count):
    pair = (article, key(size))
    doc.sizes[pair] += count
    doc.size_labels.setdefault(pair, size)


def with_coordinate(code, role, sheet, row, **values):
    return deviation(code, source=role, sheet=sheet, row=row, **values)


def read_table(doc, role, ws, raw, table, fields):
    prior_sizes = doc.sizes.copy()
    sizes = {field[5:]: col for field, col in fields.items() if field.startswith("size:")}
    highest = max(fields.values())
    merged_boxes = {}
    if role == "packing" and "box" in fields:
        col = fields["box"]
        for merged in ws.merged_cells.ranges:
            if merged.min_col == merged.max_col == col and merged.min_row > table.last:
                value = display(ws.cell(merged.min_row, col).value)
                merged_boxes.update({nr: value for nr in range(merged.min_row, merged.max_row + 1)})
    cartons, box_records, grand_records = defaultdict(list), [], []
    assigned = 0
    current_box = ""
    last_total = False

    def issue(code, nr, **data):
        doc.issues.append(with_coordinate(code, role, ws.title, nr, **data))

    for nr, cells in enumerate(
        ws.iter_rows(min_row=table.last + 1, max_row=table.end, max_col=highest), table.last + 1
    ):
        get = {name: cells[column - 1].value for name, column in fields.items()}.get
        article_cell = cells[fields["article"] - 1]
        article = display(article_cell.value, article_cell.number_format)
        name = display(get("name"))
        numbers = {
            col: cells[col - 1].value
            for col in [
                *sizes.values(),
                *(fields[k] for k in ("qty", "row_total", "box_total") if k in fields),
            ]
        }
        box = display(get("box")) or merged_boxes.get(nr, "")
        marks = {header(value.value) for value in cells} if role != "items" else {header(article)}
        grand = bool(marks & TOTAL_LABELS) and (
            not article or header(article) in TOTAL_LABELS or header(box) in TOTAL_LABELS
        )
        box_subtotal = role == "packing" and bool(marks & BOX_TOTAL_LABELS) and not is_article(article)
        if box_subtotal or grand:
            if grand:
                last_total = True
            if role != "items":
                target = box_records if box_subtotal and not grand else grand_records
                if target is box_records:
                    amount = get("box_total") if get("box_total") is not None else get("row_total")
                    target.append(
                        (
                            box if box and header(box) not in BOX_TOTAL_LABELS else current_box,
                            nr,
                            quantity(amount),
                        )
                    )
                else:
                    target.append((nr, numbers))
            continue
        if marks & SUBTOTAL_LABELS and not is_article(article):
            continue
        if not is_article(article):
            if not article and (
                any(v is not None for v in numbers.values()) or role == "items" and get("size")
            ):
                issue("missing_article", nr)
            continue
        if last_total and role != "items" and not any(v is not None for v in numbers.values()):
            continue
        if role == "invoice" and not name and get("qty") is None and re.search(r"\s", article):
            continue

        identity = key(article)
        doc.articles.setdefault(identity, article)
        if name:
            doc.names.setdefault(identity, name)
        doc.row_count += 1
        line_count = None
        if role == "items":
            line_count = 1
            size = display(get("size"))
            if size:
                add_size(doc, identity, size, 1)
            elif "size" in fields:
                issue("missing_size", nr, article=article)
                doc.invalid.add(identity)
                doc.unknown_sizes.add(identity)
            else:
                doc.unknown_sizes.add(identity)
        elif role == "invoice":
            line_count = quantity(get("qty"))
            if line_count is None:
                doc.invalid.add(identity)
                issue("invalid_quantity", nr, article=article)
        else:
            size_counts = []
            for size, col in sizes.items():
                value = numbers[col]
                uncached = value is None and raw.cell(nr, col).data_type == "f"
                count = 0 if value is None and not uncached else quantity(value)
                size_counts.append(count)
                if count is None:
                    issue("invalid_size_quantity", nr, article=article, size=size, box=box)
                    doc.invalid.add(identity)
                    pair = (identity, key(size))
                    doc.invalid_sizes.add(pair)
                    doc.size_labels.setdefault(pair, size)
                elif count or value is not None and not uncached:
                    add_size(doc, identity, size, count)
            size_total = sum(size_counts) if size_counts and None not in size_counts else None
            if not sizes:
                doc.unknown_sizes.add(identity)
            if "row_total" in fields:
                line_count = quantity(get("row_total"))
                if line_count is None:
                    issue("invalid_row_total", nr, article=article, box=box)
                    doc.invalid.add(identity)
                elif size_total is not None and line_count != size_total:
                    issue("row_total", nr, article=article, expected=size_total, actual=line_count, box=box)
                    doc.invalid.add(identity)
            else:
                line_count = size_total
            current_box = box
            if box:
                cartons[box].append((line_count, size_total))
            if "box_total" in fields and (
                get("box_total") is not None or raw.cell(nr, fields["box_total"]).data_type == "f"
            ):
                box_records.append((box, nr, quantity(get("box_total"))))
        if line_count is not None:
            doc.counts[identity] += line_count
            assigned += line_count
        else:
            doc.unknown_quantity.add(identity)

    if role == "items" and "size" not in fields or role == "packing" and not sizes:
        issue("missing_size_block", table.last)
    doc.boxes += len(cartons)
    for box, nr, stated in box_records:
        entries = cartons.get(box, [])
        if not entries or stated is None:
            issue("invalid_box_total", nr, box=box)
            continue
        for index in (0, 1):
            values = [entry[index] for entry in entries]
            if None not in values and sum(values) != stated:
                issue("box_total", nr, expected=sum(values), actual=stated, box=box)
                break
    for nr, totals in grand_records:
        total_columns = {fields[k] for k in ("qty", "row_total", "box_total") if k in fields}
        for col in sorted(total_columns):
            amount = totals[col]
            if amount is None and raw.cell(nr, col).data_type != "f":
                continue
            stated = quantity(amount)
            if stated is None:
                issue("invalid_document_total", nr)
            elif stated != assigned:
                issue("document_total", nr, expected=assigned, actual=stated)
        if role == "packing" and sizes:
            for size, col in sizes.items():
                amount = totals[col]
                if amount is None and raw.cell(nr, col).data_type != "f":
                    continue
                stated = quantity(amount)
                if stated is None:
                    issue("invalid_size_quantity", nr, size=size)
                else:
                    calculated = sum(
                        doc.sizes[pair] - prior_sizes[pair] for pair in doc.sizes if pair[1] == key(size)
                    )
                    if stated != calculated:
                        issue("document_total", nr, size=size, expected=calculated, actual=stated)


def read_documents(mapping):
    documents = {}
    for role, (file, tables) in mapping.items():
        doc = documents[role] = Document()
        with workbook(file.path, data_only=True) as book, workbook(file.path, data_only=False) as raw:
            for table, fields in tables:
                before = doc.row_count
                read_table(doc, role, book[table.sheet], raw[table.sheet], table, fields)
                if before == doc.row_count:
                    raise InputError(
                        f"«{file.original_name}», лист «{table.sheet}»: товарные строки отсутствуют."
                    )
    return documents


def reconcile(documents):
    items, invoice, packing = (documents[role] for role in ("items", "invoice", "packing"))
    all_docs = (items, invoice, packing)
    issues = [issue for doc in all_docs for issue in doc.issues]
    articles, sizes = [], []
    names = {}
    for identity in sorted(set().union(*(doc.articles for doc in all_docs))):
        article = next(doc.articles[identity] for doc in all_docs if identity in doc.articles)
        local_name = (
            items.names.get(identity) or invoice.names.get(identity) or packing.names.get(identity, "")
        )
        foreign_name = invoice.names.get(identity) or packing.names.get(identity) or local_name
        names[identity] = (article, local_name, foreign_name)
        missing = [role for role, doc in documents.items() if identity not in doc.articles]
        quantities = [None if identity in doc.unknown_quantity else doc.counts[identity] for doc in all_docs]
        qi, qin, qp = quantities
        invalid = any(identity in doc.invalid for doc in all_docs)
        status = (
            "missing"
            if missing
            else "incomplete"
            if None in quantities
            else "mismatch"
            if len(set(quantities)) > 1
            else "incomplete"
            if invalid
            else "match"
        )
        articles.append(
            {
                "article": article,
                "name": local_name,
                "name_en": foreign_name,
                "items": qi,
                "invoice": qin,
                "packing": qp,
                "invoice_difference": qi - qin if qi is not None and qin is not None else None,
                "packing_difference": qi - qp if qi is not None and qp is not None else None,
                "status": status,
                "missing": missing,
            }
        )
        for role in missing:
            issues.append(deviation("missing_article_source", source=role, article=article))
        if not missing:
            for role, val in (("invoice", qin), ("packing", qp)):
                if val is not None and qi is not None and val != qi:
                    issues.append(
                        deviation("article_difference", source=role, article=article, expected=qi, actual=val)
                    )
    for pair in sorted(items.size_labels.keys() | packing.size_labels.keys()):
        identity, _ = pair
        article, name, name_en = names[identity]
        size = items.size_labels.get(pair) or packing.size_labels[pair]
        qi, qp = (
            None if identity in doc.unknown_sizes or pair in doc.invalid_sizes else doc.sizes[pair]
            for doc in (items, packing)
        )
        missing = [role for role, doc in (("items", items), ("packing", packing)) if pair not in doc.sizes]
        status = "incomplete" if qi is None or qp is None else "mismatch" if missing or qi != qp else "match"
        sizes.append(
            {
                "article": article,
                "name": name,
                "name_en": name_en,
                "size": size,
                "items": qi,
                "packing": qp,
                "difference": qi - qp if qi is not None and qp is not None else None,
                "status": status,
            }
        )
        if status == "mismatch":
            issues.append(
                deviation(
                    "missing_size_source" if missing else "size_difference",
                    source=missing[0] if missing else "packing",
                    article=article,
                    size=size,
                    expected=qi,
                    actual=qp,
                )
            )
    totals = {role: sum(doc.counts.values()) for role, doc in documents.items()}
    for role in ("invoice", "packing"):
        if (
            not documents[role].unknown_quantity
            and not items.unknown_quantity
            and totals[role] != totals["items"]
        ):
            issues.append(
                deviation("grand_difference", source=role, expected=totals["items"], actual=totals[role])
            )
    incomplete = any(
        issue["code"].startswith(("invalid_", "missing_size_block"))
        or issue["code"] in ("missing_size", "missing_article")
        for issue in issues
    )
    summary = {
        "verdict": "incomplete" if incomplete else "mismatch" if issues else "match",
        "totals": totals,
        "articles": len(articles),
        "size_pairs": len(sizes),
        "article_differences": sum(row["status"] != "match" for row in articles),
        "size_differences": sum(row["status"] == "mismatch" for row in sizes),
        "packing_errors": len(packing.issues),
        "packing_rows": packing.row_count,
        "boxes": packing.boxes,
    }
    return summary, {"articles": articles, "sizes": sizes, "deviations": issues}
