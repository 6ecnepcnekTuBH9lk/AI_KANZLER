from collections import defaultdict
from dataclasses import asdict, dataclass
from decimal import Decimal

from app.core.exceptions import InputError
from app.modules.order_invoice_reconciliation import importers
from app.modules.order_invoice_reconciliation.importers import token

TITLE = "Сверка заказов и инвойсов"
DEFER = "defer"
FIELD_LABELS = {
    "sku": "Артикул",
    "model": "Модель",
    "qty": "Количество",
    "price": "Цена",
    "name": "Наименование",
    "color": "Цвет",
    "size": "Размер",
    "po": "Номер заказа",
    "line": "ID строки",
    "ship": "Дата отгрузки",
    "ready": "Дата готовности",
    "invoice": "Номер инвойса",
    "invoice_date": "Дата инвойса",
    "currency": "Валюта",
}
LABELS = {
    "match": ("Без отклонений", "No deviations"),
    "quantity": ("Изменено количество", "Quantity changed"),
    "price": ("Изменена цена", "Price changed"),
    "date": ("Изменена дата", "Date changed"),
    "multiple": ("Несколько отклонений", "Multiple deviations"),
    "unconfirmed": ("Не подтверждено поставщиком", "Not confirmed by supplier"),
    "additional": ("Дополнительная позиция в инвойсе", "Additional item in invoice"),
    "currency": ("Цена не сопоставима — разные валюты", "Price not comparable — different currencies"),
    "unavailable": ("Нет данных для сравнения", "No data available for comparison"),
    "ambiguous": ("Не удалось однозначно сопоставить", "Unable to match unambiguously"),
    "invalid": ("Обязательные данные неполные", "Required data is incomplete"),
    "part_price": ("Цены партий различаются", "Shipment prices differ"),
    "date_missing": ("Нет сопоставимой даты отгрузки или готовности", "No comparable shipment or ready date"),
    "price_missing": ("Нет сопоставимой цены или валюты", "No comparable price or currency"),
    "fallback": (
        "Основной лист Invoice отсутствует. Использован товарный лист",
        "Invoice worksheet unavailable. Product worksheet used",
    ),
    "aux_qty": (
        "Количество на вспомогательном листе отличается. Использован основной инвойс",
        "Auxiliary worksheet quantity differs. Primary invoice retained",
    ),
    "aux_sku": (
        "Артикул и данные модели или упаковочного листа указывают на разные позиции",
        "SKU and model or packing evidence point to different items",
    ),
    "currency_labels": (
        "Валюта в итоговой подписи отличается от валюты цены строки. Использована валюта строки",
        "Footer currency differs from line price currency. Line currency retained",
    ),
    "po_missing": (
        "Номер заказа отсутствует. Использованы товарные идентификаторы",
        "Order number missing. Product identifiers used",
    ),
    "duplicate": ("Найдены возможные дубликаты", "Possible duplicates detected"),
    "selected": ("Принято решение пользователя", "User decision recorded"),
    "deferred": (
        "Партия отложена и не включена в сопоставленные количества",
        "Shipment deferred and excluded from matched quantities",
    ),
    "files_order": ("Файлов заказов", "Order files"),
    "files_invoice": ("Файлов инвойсов", "Invoice files"),
    "order_lines": ("Позиций заказа", "Order lines"),
    "invoice_lines": ("Строк инвойсов", "Invoice lines"),
    "matched": ("Сопоставлено", "Matched"),
    "deviations": ("С отклонениями", "With deviations"),
    "unconfirmed_count": ("Не подтверждено", "Unconfirmed"),
    "additional_count": ("Дополнительные позиции", "Additional lines"),
    "issues_count": ("Проблемы и предупреждения", "Issues and warnings"),
    "quantity_delta": (
        "Δ количества по сопоставленным позициям, шт.",
        "Matched-line quantity variance, units",
    ),
    "max_delay": ("Максимальная задержка, дней", "Maximum delay, days"),
    "order_qty": ("Заказано в выбранных листах, шт.", "Ordered units on selected worksheets"),
    "invoice_qty": ("Всего в принятых инвойсах, шт.", "Units in accepted invoices"),
    "matched_qty": ("Привязано к позициям заказа, шт.", "Units allocated to order lines"),
    "deferred_qty": ("Отложено без привязки, шт.", "Deferred unallocated units"),
    "overall_delta": (
        "Δ по всем выбранным позициям и принятым инвойсам, шт.",
        "Overall variance across selected orders and accepted invoices, units",
    ),
    "matched_scope": (
        "В Δ по сопоставленным входят только строки с известным количеством и подтверждённой связью",
        "Matched variance includes only linked lines with known quantities",
    ),
}


def source_data(line, files):
    cells = " / ".join(filter(None, (line.sku_cell, line.model_cell)))
    return {
        "file": files[line.file].original_name,
        "sheet": line.sheet,
        "coordinates": f"{line.sheet}!{cells or line.row}",
        "po": line.po,
        "invoice": line.invoice,
        "invoice_date": line.invoice_date.isoformat() if line.invoice_date else "",
        "article": line.sku,
        "model": line.model,
        "quantity": line.qty,
    }


def source(line, files):
    ref = source_data(line, files)
    return " · ".join(
        ref[key] for key in ("file", "coordinates", "po", "invoice", "invoice_date") if ref[key]
    )


def total(lines):
    values = [line.qty for line in lines]
    return sum(values) if None not in values else None


def comparable(line, options):
    def compatible(order):
        return all(
            not token(getattr(line, field))
            or not token(getattr(order, field))
            or token(getattr(line, field)) == token(getattr(order, field))
            for field in ("color", "size", "po")
        )

    return [order for order in options if compatible(order)]


@dataclass
class OrderIndex:
    by_sku: dict[str, list[importers.Line]]
    by_model: dict[str, list[importers.Line]]
    by_line: dict[tuple[str, str], list[importers.Line]]
    purchase_orders: set[str] | None

    @classmethod
    def build(cls, orders):
        sku, model, lines = defaultdict(list), defaultdict(list), defaultdict(list)
        for order in orders:
            sku[token(order.sku)].append(order)
            model[token(order.model)].append(order)
            lines[token(order.po), token(order.line)].append(order)
        purchase_orders = (
            {token(order.po) for order in orders} if orders and all(o.po for o in orders) else None
        )
        return cls(sku, model, lines, purchase_orders)


def signature(line):
    return tuple(
        token(getattr(line, field))
        for field in (
            "sku",
            "model",
            "po",
            "line",
            "color",
            "size",
            "qty",
            "price",
            "currency",
            "ship",
            "ready",
        )
    )


def resolve_line(line, orders, helpers):
    by_line = orders.by_line.get((token(line.po), token(line.line)), ()) if line.po and line.line else ()
    by_sku = orders.by_sku.get(token(line.sku), ()) if line.sku else ()
    by_model = orders.by_model.get(token(line.model), ()) if line.model else ()
    corroboration = [
        item
        for item in helpers
        if line.model
        and line.qty is not None
        and item.qty == line.qty
        and token(line.model) == token(item.model)
        and item.sku
        and token(item.sku) != token(line.sku)
    ]
    by_packing = [order for item in corroboration for order in orders.by_sku.get(token(item.sku), ())]
    groups = [comparable(line, pool) for pool in (by_line, by_sku, by_model, by_packing)]
    candidates = {o.id: o for pool in groups for o in pool}
    intersection = (
        set.intersection(*[{o.id for o in pool} for pool in groups if pool]) if candidates else set()
    )
    conflict = bool(candidates and not intersection) or any(
        raw and not checked
        for raw, checked in zip((by_line, by_sku, by_model, by_packing), groups, strict=True)
    )
    conflict = conflict or bool(line.sku and not by_sku and any(order.sku for order in by_model))
    if line.po and orders.purchase_orders is not None and token(line.po) not in orders.purchase_orders:
        return None, {}, False, corroboration
    if len(intersection) == 1 and not conflict:
        return candidates[next(iter(intersection))], {}, False, corroboration
    return None, candidates, conflict, corroboration


def commercial_row(order, invoices, unresolved=False):
    anchor = order or invoices[0]
    qty_invoice = total(invoices) if invoices else None
    qty_order = order.qty if order else None
    qty_delta = (
        qty_invoice - qty_order if qty_invoice is not None and qty_order is not None and order else None
    )
    commercial_prices = {(inv.price, inv.currency) for inv in invoices}
    price_invoice = next(iter(commercial_prices))[0] if len(commercial_prices) == 1 else None
    currencies = sorted({inv.currency for inv in invoices if inv.currency})
    price_delta = None
    flags = []
    date_values = {}
    delays = []
    changes = []
    if qty_delta:
        changes.append("quantity")
    if order and invoices:
        if order.currency and any(inv.currency and inv.currency != order.currency for inv in invoices):
            flags.append("currency")
        if len(commercial_prices) > 1:
            flags.append("part_price")
        if (
            order.price is None
            or not order.currency
            or any(inv.price is None or not inv.currency for inv in invoices)
        ):
            flags.append("price_missing")
        deltas = [
            inv.price - order.price
            for inv in invoices
            if inv.price is not None
            and order.price is not None
            and inv.currency
            and inv.currency == order.currency
        ]
        if len(deltas) == len(invoices) and len(set(deltas)) == 1:
            price_delta = deltas[0]
        if any(deltas):
            changes.append("price")
        for kind in ("ship", "ready"):
            base = getattr(order, kind)
            dates = [getattr(inv, kind) for inv in invoices if getattr(inv, kind)]
            effective = max(dates) if dates else None
            date_values[f"{kind}_order"] = base.isoformat() if base else None
            date_values[f"{kind}_invoice"] = effective.isoformat() if effective else None
            date_values[f"{kind}_delta"] = (effective - base).days if base and effective else None
            if base:
                delays.extend((date - base).days for date in dates)
        if not delays:
            flags.append("date_missing")
        if any(delays):
            changes.append("date")
    elif order:
        for kind in ("ship", "ready"):
            base = getattr(order, kind)
            date_values[f"{kind}_order"] = base.isoformat() if base else None
    invalid = (order and order.qty is None) or any(inv.qty is None for inv in invoices)
    if invalid:
        flags.append("invalid")
    if order and not invoices:
        status = "unconfirmed"
    elif not order:
        status = "ambiguous" if unresolved else "additional"
    elif invalid:
        status = "invalid"
    elif len(changes) > 1:
        status = "multiple"
    elif changes:
        status = changes[0]
    else:
        status = "currency" if "currency" in flags else "unavailable" if flags else "match"
    return {
        "id": anchor.id,
        "article": anchor.sku,
        "model": anchor.model,
        "name": anchor.name,
        "color": anchor.color,
        "size": anchor.size,
        "qty_order": qty_order,
        "qty_invoice": None if unresolved else qty_invoice,
        "unallocated": qty_invoice if unresolved else None,
        "qty_delta": qty_delta,
        "qty_pct": float(Decimal(qty_delta) / qty_order) if qty_delta is not None and qty_order else None,
        "price_order": float(order.price) if order and order.price is not None else None,
        "currency_order": order.currency if order else "",
        "price_invoice": float(price_invoice) if price_invoice is not None else None,
        "currency_invoice": " / ".join(currencies),
        "price_delta": float(price_delta) if price_delta is not None else None,
        "price_pct": float(price_delta / order.price)
        if price_delta is not None and order and order.price
        else None,
        **date_values,
        "delay": max(delays) if delays else None,
        "status": status,
        "flags": list(dict.fromkeys([*changes, *flags])),
    }


def analyze(files, groups, decisions):
    questions, prompts, issues, sources = [], [], [], []
    orders, invoice_docs = [], []
    seen = {"order": [], "invoice": []}

    def ask(identifier, title, options, evidence=(), multiple=False, comparison=None):
        value = decisions.get(identifier)
        good = (
            bool(value) and isinstance(value, list) and set(value) <= options.keys()
            if multiple
            else (isinstance(value, str) and value in options)
        )
        prompt = {
            "id": identifier,
            "title": title,
            "options": options,
            "evidence": list(evidence),
            "multiple": multiple,
        }
        if comparison:
            prompt["comparison"] = comparison
        prompts.append(prompt)
        if not good:
            questions.append(prompt)
            return None
        return value

    def issue(code, evidence, details="", **display):
        item = {"code": code, "source": evidence, "details": details}
        if display:
            item["display"] = display
        issues.append(item)

    for index, (file, role) in enumerate(zip(files, groups, strict=True)):
        try:
            available = importers.read(file.path, index, decisions, role)
        except InputError as exc:
            raise InputError(f"«{file.original_name}»: {exc.message}") from exc
        if not available:
            raise InputError(
                f"«{file.original_name}»: не найдена таблица с товарным идентификатором и количеством."
            )
        primary = [s for s in available if token(s.name) in {"invoice", "инвойс"}]
        inferred = (
            "invoice"
            if primary
            else "order"
            if any(s.role == "order" for s in available)
            else "invoice"
            if any(s.role == "invoice" for s in available)
            else ""
        )
        if role != inferred:
            value = ask(
                f"role:{index}",
                f"Уточните тип файла «{file.original_name}»",
                {"order": "Заказ", "invoice": "Инвойс"},
            )
            if not value:
                continue
            role = value
        if file.sha256 in seen[role]:
            value = ask(
                f"hash:{index}",
                f"Файл «{file.original_name}» побайтно совпадает с уже загруженным",
                {"skip": "Исключить копию"},
            )
            if not value:
                # A one-option acknowledgement still requires an explicit decision.
                continue
            issue("duplicate", file.original_name)
            continue
        seen[role].append(file.sha256)
        source_info = {"file": file.original_name, "role": role, "sheets": []}
        sources.append(source_info)
        if role == "order":
            opts = {
                sheet.name: f"{sheet.name} - {sheet.season or '—'} - {len(sheet.lines) if not sheet.problem else 'уточнить колонки'}"
                + (" - скрытый лист" if sheet.hidden else "")
                for sheet in available
            }
            picked = ask(
                f"sheets:{index}", f"Выберите товарные листы «{file.original_name}»", opts, multiple=True
            )
            selected = [s for s in available if s.name in (picked or opts)]
        else:
            candidates = (
                primary
                or [
                    s
                    for s in available
                    if not s.hidden
                    and not any(tag in token(s.name) for tag in ("packing", "consolidat", "customs"))
                ]
                or available
            )
            picked = (
                candidates[0].name
                if len(candidates) == 1
                else ask(
                    f"sheets:{index}",
                    f"Выберите основной лист «{file.original_name}»",
                    {s.name: s.name for s in candidates},
                )
            )
            selected = [s for s in candidates if s.name == picked]
            if picked and not primary:
                issue("fallback", file.original_name, picked)
        for sheet in available:
            source_info["sheets"].append(
                {
                    "name": sheet.name,
                    "season": sheet.season,
                    "positions": len(sheet.lines),
                    "quantity": total(sheet.lines),
                    "selected": sheet in selected,
                    "hidden": sheet.hidden,
                }
            )
        for sheet in selected:
            if sheet.problem:
                field, choices = sheet.problem
                ask(
                    f"column:{index}:{sheet.name}:{field}",
                    f"{file.original_name} - {sheet.name} - {FIELD_LABELS[field]}",
                    choices,
                )
            elif role == "order":
                if not any(line.po for line in sheet.lines):
                    issue(
                        "po_missing",
                        f"{file.original_name} · {sheet.name}",
                        sources=[{"file": file.original_name, "sheet": sheet.name}],
                    )
                orders.extend(sheet.lines)
            else:
                if sheet.footer_currencies:
                    issue(
                        "currency_labels",
                        f"{file.original_name} · {sheet.name}",
                        ", ".join(sheet.footer_currencies),
                        sources=[{"file": file.original_name, "sheet": sheet.name}],
                        line_currencies=sorted({line.currency for line in sheet.lines if line.currency}),
                        footer_currencies=sheet.footer_currencies,
                    )
                helpers = [
                    line for aux in available if aux is not sheet and not aux.problem for line in aux.lines
                ]
                invoice_docs.append((sheet.lines, helpers))

    order_index = OrderIndex.build(orders)
    used_docs, invoice_lines, attached, remaining, links = [], [], defaultdict(list), [], []
    for ordinal, (main, helpers) in enumerate(invoice_docs, 1):
        index = main[0].file
        ref = {token(line.invoice) for line in main if line.invoice}
        fingerprint = sorted(signature(line) for line in main)
        if any(
            ref & previous_ref or fingerprint == previous_fingerprint
            for previous_ref, previous_fingerprint in used_docs
        ):
            answer = ask(
                f"duplicate-document:{index}",
                f"Возможный повтор инвойса «{files[index].original_name}»",
                {"skip": "Исключить этот инвойс", "distinct": "Подтвердить, что это отдельный инвойс"},
            )
            if answer != "distinct":
                if answer:
                    issue("duplicate", files[index].original_name)
                continue
            issue("selected", files[index].original_name)
        used_docs.append((ref, fingerprint))
        seen_lines = set()
        helper_sheets = defaultdict(list)
        for helper in helpers:
            helper_sheets[helper.sheet].append(helper)
        for name, rows in helper_sheets.items():
            if "consolidat" in token(name):
                qmain, qother = total(main), total(rows)
                if qmain is not None and qother is not None and qmain != qother:
                    issue(
                        "aux_qty",
                        f"{files[index].original_name} · {main[0].sheet} / {name}",
                        f"{qmain} / {qother}",
                        sources=[
                            {"file": files[index].original_name, "sheet": name}
                            for name in (main[0].sheet, name)
                        ],
                        quantities=[qmain, qother],
                    )
        for line in main:
            description = source(line, files)
            fp = signature(line)
            if fp in seen_lines:
                answer = ask(
                    f"duplicate-line:{line.id}",
                    f"Дублирующаяся строка - {files[index].original_name} - {line.sheet} - строка {line.row}",
                    {"skip": "Исключить повтор", "distinct": "Подтвердить отдельную товарную строку"},
                )
                if answer:
                    issue(
                        "duplicate" if answer == "skip" else "selected",
                        description,
                        sources=[source_data(line, files)],
                    )
                if answer != "distinct":
                    continue
            seen_lines.add(fp)
            invoice_lines.append(line)
            for aux in helpers:
                if (
                    line.qty is not None
                    and aux.qty is not None
                    and line.qty != aux.qty
                    and line.sku
                    and token(line.sku) == token(aux.sku)
                    and ("packing" in token(aux.sheet) or len(main) > 1 and "sheet" in token(aux.sheet))
                ):
                    issue(
                        "aux_qty",
                        f"{description} / {source(aux, files)}",
                        f"{line.qty} / {aux.qty}",
                        sources=[source_data(line, files), source_data(aux, files)],
                        quantities=[line.qty, aux.qty],
                    )
            packing = [
                aux for aux in helpers if "packing" in token(aux.sheet) or "упаков" in token(aux.sheet)
            ]
            matched, candidates, conflict, corroboration = resolve_line(line, order_index, packing)
            if (candidates or conflict) and not matched:
                options = {
                    key: f"{target.sku or target.model} · "
                    + (
                        "по артикулу основного инвойса · "
                        if line.sku and token(target.sku) == token(line.sku)
                        else "по модели и упаковочному листу · "
                        if any(token(aux.sku) == token(target.sku) for aux in corroboration)
                        else ""
                    )
                    + source(target, files)
                    for key, target in candidates.items()
                }
                options[DEFER] = "Отложить партию"
                info = [f"{description} · {line.sku} / {line.model} · {line.qty}"]
                info.extend(
                    f"{source(aux, files)} · {aux.sku} / {aux.model} · {aux.qty}" for aux in corroboration
                )
                comparison = {
                    "conflict": conflict,
                    "invoice_position": ordinal,
                    "primary": source_data(line, files),
                    "supporting": [source_data(aux, files) for aux in corroboration],
                    "candidates": {
                        key: {
                            "target": source_data(target, files),
                            "basis": (
                                "invoice_sku"
                                if line.sku and token(target.sku) == token(line.sku)
                                else "model_packing"
                                if any(token(aux.sku) == token(target.sku) for aux in corroboration)
                                else "model"
                                if line.model and token(target.model) == token(line.model)
                                else "order"
                            ),
                        }
                        for key, target in candidates.items()
                    },
                }
                answer = ask(
                    f"match:{line.id}",
                    "Конфликт идентификаторов" if conflict else "Несколько возможных позиций заказа",
                    options,
                    info,
                    comparison=comparison,
                )
                issue("aux_sku" if conflict else "ambiguous", " | ".join(info), comparison=comparison)
                if answer in candidates:
                    matched = candidates[answer]
                    issue(
                        "selected",
                        description,
                        options[answer],
                        sources=[comparison["primary"], comparison["candidates"][answer]["target"]],
                    )
                else:
                    if answer == DEFER:
                        issue(
                            "deferred",
                            description,
                            str(line.qty) if line.qty is not None else "",
                            sources=[comparison["primary"]],
                        )
                    remaining.append(commercial_row(None, [line], unresolved=True))
            elif not matched:
                remaining.append(commercial_row(None, [line]))
            if matched:
                attached[matched.id].append(line)
                links.append(
                    {
                        "invoice": line.id,
                        "order": matched.id,
                        "basis": "explicit_choice"
                        if f"match:{line.id}" in decisions
                        else "compatible_identity",
                    }
                )
    for line in orders + invoice_lines:
        if line.invalid:
            issue("invalid", source(line, files), sources=[source_data(line, files)])
    rows = [commercial_row(order, attached.get(order.id, [])) for order in orders] + remaining
    linked = [r for r in rows if r["qty_delta"] is not None]
    matched_qty = [line for lines in attached.values() for line in lines]
    oq, iq = total(orders), total(invoice_lines)
    unallocated_values = [r["unallocated"] for r in remaining if r["status"] == "ambiguous"]
    summary = {
        "files_order": groups.count("order"),
        "files_invoice": groups.count("invoice"),
        "order_lines": len(orders),
        "invoice_lines": len(invoice_lines),
        "matched": len(attached),
        "deviations": sum(r["status"] in ("quantity", "price", "date", "multiple") for r in rows),
        "unconfirmed_count": sum(r["status"] == "unconfirmed" for r in rows),
        "additional_count": sum(r["status"] == "additional" for r in rows),
        "issues_count": len(issues),
        "quantity_delta": sum(r["qty_delta"] for r in linked) if linked else None,
        "max_delay": max((max(0, r["delay"]) for r in rows if r["delay"] is not None), default=None),
        "order_qty": oq,
        "invoice_qty": iq,
        "matched_qty": total(matched_qty),
        "deferred_qty": sum(unallocated_values) if None not in unallocated_values else None,
        "overall_delta": iq - oq if iq is not None and oq is not None else None,
    }
    ready = not questions and bool(orders and invoice_lines)
    verdict = "match"
    if not ready or issues or any(r["status"] != "match" or r["flags"] for r in rows):
        verdict = "incomplete"
    if ready and any(
        r["status"] in {"quantity", "price", "date", "multiple", "unconfirmed", "additional"} for r in rows
    ):
        verdict = "deviations"
    return {
        "summary": summary,
        "verdict": verdict,
        "rows": rows,
        "issues": issues,
        "questions": questions,
        "prompts": prompts,
        "sources": sources,
        "ready": ready,
        "_audit": {
            "orders": [asdict(line) for line in orders],
            "invoices": [asdict(line) for line in invoice_lines],
            "links": links,
        },
    }
