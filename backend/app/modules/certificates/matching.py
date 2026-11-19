"""Deterministic certificate decisions, with evidence for each independently checked row."""

import re
from collections import defaultdict

from app.modules.certificates import normalization as n
from app.modules.certificates.materials import compare_material, components, optional_components

CONFIRMED = "Подтверждено"
LIMITED = "Подтверждено с ограничениями"
REVIEW = "Требует проверки"
MISSING = "Не найдено"
CONFLICT = "Конфликт"
STRONG = {"MATCH", "COMPATIBLE", "NOT_APPLICABLE", "SUPPORTED_BY_CONTEXT"}
DATE_FIELDS = ("actual_date", "supplier_date", "commercial_date")
LABELS = {
    "supplier": "Поставщик",
    "brand": "Марка",
    "product": "Изделие и назначение",
    "knit": "Трикотажность",
    "code": "ТН ВЭД",
    "shell": "Состав верха",
    "lining": "Подкладка",
    "filling": "Наполнитель",
    "gender": "Пол",
    "layer": "Слой",
    "manufacturer": "Производитель",
    "country": "Страна",
    "date": "Срок действия",
}
EXCLUSIONS = re.compile(r"\b(?:кроме|за исключением|не предназначен\w*|исключая|не включа\w*)\b")


def shipment(order):
    for key in DATE_FIELDS:
        if key in order.get("invalid", []):
            return None, key
        if date := order.get(key):
            return date, key
    return None, None


def scope_match(actual, scope):
    if not actual or not scope:
        return "UNKNOWN"
    if actual == scope:
        return "MATCH"
    return "COMPATIBLE" if actual <= scope else "CONFLICT"


def product_match(actual, scope):
    expected = n.product_types(actual)
    covered = n.product_types(scope)
    if len(expected) != 1:
        return "UNKNOWN", "В заказе нет однозначного вида изделия."
    category = next(iter(expected))
    scope = n.norm(scope)
    # An explicitly local exception on sports suits does not apply to adjacent listed products.
    if category != "suit" and "sport" not in n.restrictions(actual):
        scope = re.sub(r"\(не предназначен\w* для экипировки спортивных команд\)", "", scope)
    if EXCLUSIONS.search(scope):
        return "UNKNOWN", "Описание содержит исключение, которое необходимо проверить."
    if covered and not expected <= covered:
        return "CONFLICT", "Конкретный вид изделия не перечислен в записи."
    if not covered:
        return "UNKNOWN", "Общее наименование не подтверждает конкретное изделие."
    use = n.restrictions(actual)
    if "child" in use and re.search(r"\bвзросл\w*", scope):
        return "CONFLICT", "Детское изделие не входит в область записи для взрослых."
    scopes = re.split(r"[,;:]", scope)
    mentions = [part for part in scopes if category in n.product_types(part)]
    allowed = set.union(set(), *(n.restrictions(part) for part in mentions))
    intro = scope.split(":", 1)[0] if ":" in scope else ""
    global_restrictions = (n.restrictions(scope) & {"child", "work"}) | (
        n.restrictions(intro) if not n.product_types(intro) else set()
    )
    if (
        global_restrictions - use
        or (use - allowed)
        or (allowed - use and all(n.restrictions(part) for part in mentions))
    ):
        return "UNKNOWN", "Область назначения (спорт, дом, возраст или работа) требует уточнения."
    if re.search(r"\bполо\b", n.norm(actual)) and not re.search(
        rf"\b(?:{n.PRODUCT[category]})\b(?:[, ]+в том числе)?\s+\(?\s*с\s+воротом\s*[«\"“]?поло\b",
        scope,
    ):
        return "UNKNOWN", "Модель с воротом поло отдельно не подтверждена для нужного вида изделия."
    return "MATCH", "Конкретный тип изделия указан в записи."


def code_check(actual, scope):
    order, invalid_order = n.codes(actual)
    registry, invalid_registry = n.codes(scope)
    if invalid_order or not order or not registry:
        return "UNKNOWN", "Нет проверяемого кода в заказе или реестре."
    if order <= registry and all(len(code) == 10 for code in order):
        return "MATCH", "Полные коды совпадают."
    if all(
        any(len(code) >= len(prefix) and code.startswith(prefix) for prefix in registry) for code in order
    ):
        return "COMPATIBLE", "Код заказа входит в указанную товарную группу."
    if invalid_registry or any(prefix.startswith(code) for prefix in registry for code in order):
        return "UNKNOWN", "Код заказа неполный или в списке реестра есть некорректный код."
    return "CONFLICT", f"Код заказа {actual} вне области {scope}."


def prepare(row):
    return {
        **row,
        "suppliers": n.identifiers(row.get("supplier")),
        "brands": n.brands(row.get("brand")),
        "countries": n.countries(row.get("country")),
        "materials": components(row),
        "optional_components": optional_components(row),
        "document_key": n.number_key(row.get("number")),
    }


def layer_check(order, record, types):
    actual, scope = order.get("layer"), record.get("layer")
    phrase = r"\b(?:перв\w*|втор\w*|трет\w*|[123](?:-го|-й)?)\s+сло\w*\b"
    from_order = n.layers(" ".join(re.findall(phrase, n.norm(order.get("name")))))
    from_record = n.layers(" ".join(re.findall(phrase, n.norm(record.get("name")))))
    if any(
        re.search(rf"\b(?:не|кроме)\s+(?:одежд\w*\s+)?{phrase}", n.norm(value))
        for value in (actual, scope, order.get("name"), record.get("name"))
    ):
        return (
            "UNKNOWN",
            "Формулировка исключения по слою требует проверки.",
            actual,
            scope or record.get("name"),
        )
    declared, described = n.layers(scope), n.layers(actual)
    if (declared and from_record and declared != from_record) or (
        described and from_order and described != from_order
    ):
        return "UNKNOWN", "Колонка и описание указывают разные слои. Нужна сверка.", actual, scope
    if (scope and not declared and not (types and types <= n.NON_LAYER)) or (actual and not described):
        return "UNKNOWN", "Не удалось разобрать указанное значение слоя.", actual, scope
    declared, described = declared or from_record, described or from_order
    scope = scope or (record.get("name") if from_record else None)
    if types and types <= n.NON_LAYER and not declared and not described:
        return "NOT_APPLICABLE", "Для этой записи нет применимого ограничения по слою.", actual, scope
    if not described and (layer := n.contextual_layer(order.get("name"), order.get("code"))):
        if layer in declared:
            return (
                "SUPPORTED_BY_CONTEXT",
                f"Слой {layer} обоснован видом изделия и кодом ТН ВЭД заказа.",
                actual,
                scope,
            )
        return "UNKNOWN", "Слой по контексту не подтверждает область записи. Нужна сверка.", actual, scope
    verdict = scope_match(described, declared)
    return (
        verdict,
        {
            "MATCH": "Указанный слой совпадает.",
            "COMPATIBLE": "Указанный слой входит в область записи.",
            "UNKNOWN": "Нет однозначного указания слоя в заказе или реестре.",
            "CONFLICT": "Указанный в заказе слой вне области записи.",
        }[verdict],
        actual or (order.get("name") if from_order else None),
        scope,
    )


def check(order, record):
    criteria = {}
    restrictions = []
    location = {"sheet": record["sheet"], "row": record["row"]}
    date, source = shipment(order)

    def put(key, verdict, reason, actual=None, scope=None):
        criteria[key] = {
            "label": LABELS[key],
            "verdict": verdict,
            "reason": reason,
            "order": actual,
            "registry": scope,
            "field": key,
            "outcome": verdict,
            "source_value": actual,
            "registry_value": scope,
            "registry_location": location,
            "date_basis": source if key == "date" else None,
        }

    def set_check(key, actual, scope, wanted=None, covered=None):
        verdict = scope_match(wanted, covered)
        reason = {
            "MATCH": "Подтверждено по явному значению.",
            "COMPATIBLE": "Значение заказа входит в область действия записи.",
            "UNKNOWN": "Не хватает проверяемого значения в заказе или реестре.",
            "CONFLICT": "Значение заказа не входит в область действия записи.",
        }[verdict]
        put(key, verdict, reason, actual, scope)

    for key, pkey in (("supplier", "suppliers"), ("brand", "brands"), ("country", "countries")):
        set_check(key, order.get(key), record.get(key), order[pkey], record[pkey])
    name, scope = order.get("name"), record.get("name")
    types = n.product_types(name)
    code_status, code_note = code_check(order.get("code"), record.get("code"))
    put("code", code_status, code_note, order.get("code"), record.get("code"))
    _, invalid_codes = n.codes(record.get("code"))
    if invalid_codes:
        criteria["code"]["issues"] = [
            {"code": "INVALID_REGISTRY_CODE", "value": value} for value in sorted(invalid_codes)
        ]
        criteria["code"]["reason"] += (
            " Некорректные токены реестра: " + ", ".join(sorted(invalid_codes)) + "."
        )
    put("product", *product_match(name, scope), name, scope)
    a_knit, b_knit = n.knit(order.get("knit")), n.knit(record.get("knit"))
    if types and types <= n.NON_KNIT and b_knit is None:
        put("knit", "NOT_APPLICABLE", "В записи нет ограничения по технологии для этой категории.")
    else:
        verdict = (
            "UNKNOWN" if a_knit is None or b_knit is None else "MATCH" if a_knit == b_knit else "CONFLICT"
        )
        put("knit", verdict, "Сравнение технологических признаков.", order.get("knit"), record.get("knit"))
        order_codes, _ = n.codes(order.get("code"))
        chapters = {code[:2] for code in order_codes}
        if a_knit is not None and chapters in ({"61"}, {"62"}) and (chapters == {"61"}) != a_knit:
            put(
                "knit",
                "CONFLICT",
                "Указанная трикотажность противоречит коду заказа.",
                order.get("knit"),
                order.get("code"),
            )

    actual_gender = n.genders(order.get("gender") or name)
    registry_gender = n.genders(record.get("gender"))
    text_gender = n.genders(scope)
    if text_gender:
        registry_gender = (registry_gender & text_gender) if registry_gender else text_gender
    if text_gender and n.genders(record.get("gender")) and not registry_gender:
        put(
            "gender",
            "CONFLICT",
            "Пол в колонке и описании записи противоречит друг другу.",
            order.get("gender") or name,
            scope,
        )
    else:
        set_check(
            "gender",
            order.get("gender") or name,
            record.get("gender") or scope,
            actual_gender,
            registry_gender,
        )

    put("layer", *layer_check(order, record, types))

    maker, registry_maker = order.get("manufacturer"), record.get("manufacturer")
    if maker and registry_maker:
        a, b = n.companies(maker), n.companies(registry_maker)
        put(
            "manufacturer",
            scope_match(a, b) if not a & b or a <= b else "UNKNOWN",
            "Сравнение явно указанных изготовителей по списку и нормализованным юридическим формам.",
            maker,
            registry_maker,
        )
    else:
        supplier_company = order.get("supplier_name")
        verified = supplier_company and n.company(supplier_company) in n.companies(registry_maker)
        put(
            "manufacturer",
            "SUPPORTED_BY_CONTEXT" if verified else "UNKNOWN",
            "Юридическое имя поставщика совпадает с именем изготовителя в записи. Отдельное поле изготовителя не заполнено."
            if verified
            else "Изготовитель заказа не указан отдельно или не подтверждён.",
            supplier_company,
            registry_maker,
        )

    for key in ("shell", "lining", "filling"):
        actual, allowed = order["materials"][key], record["materials"][key]
        if key != "shell" and not allowed:
            put(key, "NOT_APPLICABLE", "В записи нет отдельного ограничения на компонент.", actual, allowed)
        elif (
            key != "shell"
            and n.norm(actual) in {"нет", "без подкладки", "без наполнителя"}
            and key in record["optional_components"]
        ):
            put(key, "NOT_APPLICABLE", "Компонент явно отсутствует.", actual, allowed)
        elif key != "shell" and n.norm(actual) in n.EMPTY and key in record["optional_components"]:
            put(
                key,
                "UNKNOWN",
                "Запись допускает вариант с компонентом, его наличие не подтверждено.",
                actual,
                allowed,
            )
        elif key == "shell" and types and types <= {"cosmetics", "glasses"} and not allowed:
            put(key, "NOT_APPLICABLE", "В записи нет ограничения по текстильному составу.", actual, allowed)
        else:
            put(key, *compare_material(actual, allowed), actual, allowed)

    issue, expiry = record.get("issued"), record.get("expires")
    if (issue and expiry and issue > expiry) or (
        date and ((issue and date < issue) or (expiry and date > expiry))
    ):
        verdict, why = "CONFLICT", "Дата отгрузки вне срока либо срок в реестре противоречив."
    elif date and issue and expiry:
        verdict, why = "MATCH", "Отгрузка входит в указанный в реестре срок."
    else:
        verdict, why = (
            "UNKNOWN",
            "Нужна дата отгрузки." if date is None else "Нет полной корректной пары дат документа.",
        )
    put("date", verdict, why, date, [issue, expiry])
    if source and date is None:
        restrictions.append("Заполненная приоритетная дата отгрузки не распознана.")
    for key in ("code", "knit", "composition", "lining", "filling", "manufacturer", "gender", "layer"):
        if key in order.get("invalid", []) or key in record.get("invalid", []):
            restrictions.append(f"Нет сохранённого значения формулы: {key}.")

    conflicts = [key for key, value in criteria.items() if value["verdict"] == "CONFLICT"]
    unknown = [key for key, value in criteria.items() if value["verdict"] == "UNKNOWN"]
    mandatory = {"supplier", "brand", "product", "date", "knit", "lining", "filling"}
    for component in ("lining", "filling"):
        if criteria[component]["reason"].startswith("Запись допускает вариант"):
            mandatory.discard(component)
    supported = not mandatory.intersection(unknown)
    # A missing material or code may be corroborated by independent evidence.
    full_code = criteria["code"]["verdict"] == "MATCH"
    supports_composition = (
        (
            full_code
            or (
                criteria["code"]["verdict"] == "COMPATIBLE"
                and criteria["layer"]["verdict"] == "MATCH"
                and criteria["manufacturer"]["verdict"] == "MATCH"
            )
        )
        and criteria["country"]["verdict"] in STRONG
        and criteria["gender"]["verdict"] in STRONG
        and criteria["layer"]["verdict"] in STRONG
        and criteria["manufacturer"]["verdict"] in STRONG
    )
    supports_code = (
        criteria["shell"]["verdict"] in STRONG
        and criteria["country"]["verdict"] in STRONG
        and criteria["gender"]["verdict"] in STRONG
    )
    supported &= "shell" not in unknown or (not record["materials"]["shell"] and supports_composition)
    supported &= "code" not in unknown or (
        not n.codes(order.get("code"))[1]
        and not n.codes(record.get("code"))[1]
        and (not order.get("code") or not record.get("code"))
        and supports_code
    )
    supported &= not ("gender" in unknown and (actual_gender or registry_gender))
    supported &= not ("manufacturer" in unknown and maker)
    supported &= not (
        "layer" in unknown
        and (
            order.get("layer")
            or "vest" in types
            or (criteria["layer"]["registry"] and n.contextual_layer(name, order.get("code")) is not None)
        )
    )
    eligible = bool(supported and not conflicts and not restrictions)
    ready_for_write = eligible and ("layer" not in unknown or not criteria["layer"]["registry"])
    ready_for_replacement = (
        ready_for_write and criteria["shell"]["verdict"] in STRONG and "code" not in unknown
    )
    return {
        **location,
        "number": record["number"],
        "document_type": record.get("document_type"),
        "eligible": eligible,
        "ready_for_write": ready_for_write,
        "ready_for_replacement": ready_for_replacement,
        "criteria": criteria,
        "conflicts": [LABELS[key] for key in conflicts],
        "unknown": [LABELS[key] for key in unknown],
        "limitations": restrictions,
    }


class Matcher:
    def __init__(self, rows):
        self.rows = [prepare(r) for r in rows if n.number_key(r.get("number"))]
        self.suppliers = defaultdict(set)
        self.numbers = defaultdict(set)
        for i, r in enumerate(self.rows):
            for supplier in r["suppliers"]:
                self.suppliers[supplier].add(i)
            self.numbers[r["document_key"]].add(i)

    def decide(self, row):
        order = prepare(row)
        old = order["document_key"]
        existing = self.numbers.get(old, set())
        ids = set(existing)
        for supplier in order["suppliers"]:
            ids |= self.suppliers.get(supplier, set())
        evidence = [check(order, self.rows[i]) for i in sorted(ids)]
        existing_checks = [c for c in evidence if old and n.number_key(c["number"]) == old]
        plausible = [
            c
            for c in evidence
            if all(
                c["criteria"][key]["verdict"] in STRONG | {"UNKNOWN"}
                for key in ("supplier", "brand", "product")
            )
        ]
        eligible = defaultdict(list)
        for candidate in evidence:
            if candidate["eligible"]:
                eligible[n.number_key(candidate["number"])].append(candidate)
        chosen = None
        alternatives = []
        for key, records in eligible.items():
            if key != old:
                alternatives.append(records[0]["number"])
        if len(eligible) == 1:
            chosen = next(iter(eligible))
        elif old in eligible and any(not c["unknown"] for c in eligible[old]):
            chosen = old
        initial = row.get("number")
        final = initial
        status, action = REVIEW, "Сохранено исходное значение" if initial is not None else "Оставлено пустым"
        reasons = []
        proof = []
        if chosen is not None:
            gate = "ready_for_replacement" if old else "ready_for_write"
            proof = [c for c in eligible[chosen] if chosen == old or c[gate]]
            if chosen != old and row.get("locked"):
                reasons.append("Целевая ячейка содержит формулу. Запись номера заблокирована.")
                proof = []
            elif chosen != old and any(not candidate["conflicts"] for candidate in existing_checks):
                reasons.append("Исходный документ не опровергнут. Замену следует проверить вручную.")
                proof = []
            elif not proof:
                if existing_checks:
                    status = CONFLICT
                reasons.append("Для записи нового номера недостаточно независимых подтверждений.")
            elif (
                chosen != old
                and all(c["unknown"] for c in proof)
                and any(not c["conflicts"] and n.number_key(c["number"]) != chosen for c in plausible)
            ):
                reasons.append("Для кандидата с ограничениями есть другая не исключённая запись.")
                proof = []
            if proof:
                best = min(proof, key=lambda entry: len(entry["unknown"]))
                status = LIMITED if best["unknown"] else CONFIRMED
                if chosen == old:
                    action = "Подтверждён существующий"
                else:
                    final = best["number"]
                    action = "Исправлен" if old else "Добавлен"
                reasons.append("Подтверждены применимые признаки и дата отгрузки.")
                if best["unknown"]:
                    reasons.append("Не подтверждены: " + ", ".join(best["unknown"]) + ".")
                if len(eligible) > 1:
                    reasons.append("Сохранён подтверждённый исходный номер при наличии альтернатив.")
                if action == "Исправлен" and existing_checks:
                    rejected = ", ".join(
                        f"{c['sheet']}!{c['row']} ({', '.join(c['conflicts'])})" for c in existing_checks
                    )
                    reasons.append(f"Исходный документ отклонён по записям реестра: {rejected}.")
        elif len(eligible) > 1:
            reasons.append("Несколько разных применимых документов. Автовыбор не выполнен.")
        else:
            if existing_checks and all(c["conflicts"] for c in existing_checks):
                status = CONFLICT
                reasons.append("Исходный документ противоречит характеристикам или сроку действия.")
            elif (
                plausible
                and any(not c["conflicts"] for c in plausible)
                or not order["suppliers"]
                or not order["brands"]
                or not n.product_types(order.get("name"))
            ):
                reasons.append("Для возможного соответствия не хватает подтверждения по критериям.")
            else:
                status = MISSING
                reasons.append("Подходящей записи для поставщика, марки и изделия не найдено.")
            alternatives = list(
                dict.fromkeys(
                    c["number"] for c in plausible if not c["conflicts"] and n.number_key(c["number"]) != old
                )
            )
        if old and not existing:
            reasons.append("Исходного номера нет в загруженном реестре.")
        if not shipment(order)[0] and not proof:
            reasons.append("Дата отгрузки не подтверждена.")

        def reference(candidate):
            return {key: candidate[key] for key in ("sheet", "row", "number")}

        reviewed = [c for c in evidence if c not in proof and not c["conflicts"]]
        rejected = [c for c in evidence if c["conflicts"]]
        alternatives = list(dict.fromkeys(alternatives + [c["number"] for c in reviewed]))
        focus = (
            proof
            or (existing_checks + [c for c in reviewed if c not in existing_checks])
            or plausible
            or evidence
        )
        if not proof and focus:
            groups = (existing_checks, [c for c in reviewed if c not in existing_checks])
            for group in groups if any(groups) else (focus,):
                if not group:
                    continue
                representative = min(group, key=lambda c: (len(c["conflicts"]), len(c["unknown"])))
                findings = [
                    f"{item['label']}: {item['reason']}"
                    for item in representative["criteria"].values()
                    if item["verdict"] == "CONFLICT"
                ]
                if representative["unknown"]:
                    findings.append("Не подтверждены: " + ", ".join(representative["unknown"]) + ".")
                findings.extend(representative["limitations"])
                if findings:
                    reasons.append(
                        f"{representative['sheet']}!{representative['row']}. " + " ".join(findings)
                    )
        date, source = shipment(order)
        for candidate in evidence:
            candidate["disposition"] = (
                "SUPPORTING" if candidate in proof else "REJECTED" if candidate["conflicts"] else "REVIEW"
            )
        return {
            **row,
            "initial": initial,
            "final": final,
            "status": status,
            "action": action,
            "reason": " ".join(reasons),
            "shipment_date": date,
            "shipment_source": source,
            "registry_rows": [{"sheet": c["sheet"], "row": c["row"]} for c in proof],
            "supporting_refs": [reference(c) for c in proof],
            "review_candidate_refs": [reference(c) for c in reviewed],
            "rejected_refs": [reference(c) for c in rejected],
            "alternatives": [alt for alt in alternatives if n.number_key(alt) != n.number_key(final)],
            "missing": sorted({v for c in focus for v in c["unknown"]}),
            "conflicts": sorted({v for c in focus for v in c["conflicts"]}),
            "candidates": evidence,
        }
