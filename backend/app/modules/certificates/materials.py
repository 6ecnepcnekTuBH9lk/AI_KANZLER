"""Material evidence for the shell, lining and filling, evaluated independently."""

import re
from decimal import Decimal

from app.modules.certificates.normalization import EMPTY, norm

MATERIALS = {
    "cotton": r"хлоп\w*|cotton|baumwolle",
    "polyester": r"полиэст\w*|полиест\w*|polyester|pes|лавсан\w*",
    "viscose": r"вискоз\w*|viscose|rayon",
    "elastane": r"эластан\w*|еластан\w*|elastane|spandex|спандекс\w*|лайкр\w*",
    "linen": r"лен|льнян\w*|льна|linen|flax",
    "wool": r"шерст\w*|wool|merino",
    "polyamide": r"полиамид\w*|polyamide|nylon|нейлон\w*",
    "acrylic": r"акрил\w*|acrylic",
    "silk": r"шелк\w*|silk",
    "cashmere": r"кашемир\w*|cashmere",
    "cellulosic": r"тенсел\w*|tencel|лиоцелл?\w*|lyocell|модал\w*|modal",
    "acetate": r"ацетат\w*|acetate",
    "leather": r"натуральн\w+ кож\w*|замш\w*|genuine leather|suede",
    "artificial_leather": r"искусственн\w+ кож\w*|экокож\w*|pu leather",
    "down": r"пух\w*|перо\w*|down|feather",
    "polyurethane": r"полиуретан\w*|polyurethane",
    "rubber": r"резин\w*|каучук\w*|rubber",
}
GROUPS = {
    r"синтетич\w*": {"polyester", "polyamide", "elastane", "acrylic", "polyurethane"},
    r"искусственн\w*(?!\s+(?:кож|мех))": {"viscose", "cellulosic", "acetate"},
    r"химическ\w*": {"polyester", "polyamide", "elastane", "acrylic", "viscose", "cellulosic", "acetate"},
}
MATERIAL_RE = re.compile(r"\b(?:" + "|".join(f"(?P<{k}>{v})" for k, v in MATERIALS.items()) + r")\b")
PLACEMENT = re.compile(
    r"\b(?P<lining>подклад\w*|подкладк\w*)\b|"
    r"\b(?P<filling>наполнитель|наполнител\w+|утеплител\w*|утеплен\w*)\b|"
    r"\b(?P<finish>отделк\w*|фурнитур\w*|стельк\w*|подошв\w*)\b"
)


def components(row):
    raw = norm(row.get("composition"))
    chunks = list(PLACEMENT.finditer(raw))
    parts = {"shell": [raw[: chunks[0].start()] if chunks else raw], "lining": [], "filling": []}
    for i, hit in enumerate(chunks):
        if hit.lastgroup in parts:
            stop = chunks[i + 1].start() if i + 1 < len(chunks) else len(raw)
            parts[hit.lastgroup].append(raw[hit.start() : stop])
    for key in ("lining", "filling"):
        if norm(row.get(key)) not in EMPTY:
            parts[key].append(norm(row[key]))
    return {key: " ".join(text).strip() for key, text in parts.items()}


def optional_components(row):
    raw = norm(row.get("composition"))
    return {
        hit.lastgroup
        for hit in PLACEMENT.finditer(raw)
        if re.search(r"\b(?:в том числе|опционально)\s+(?:на|с)?\s*$", raw[: hit.start()])
    }


def fibers(text):
    return {m.lastgroup for m in MATERIAL_RE.finditer(text)}


def allowed_fibers(text):
    result = fibers(text)
    for pattern, members in GROUPS.items():
        if re.search(rf"\b(?:{pattern})\b", text):
            result |= members
    return result


def recipe(text):
    fractions = list(re.finditer(r"(?<![\d-])(\d+(?:[.,]\d+)?)\s*%", text))
    materials = list(MATERIAL_RE.finditer(text))
    if not fractions or len(fractions) != text.count("%") or len(fractions) != len(materials):
        return None
    percentages = [Decimal(part[1].replace(",", ".")) for part in fractions]
    names = [m.lastgroup for m in materials]
    if (
        not all(percent > 0 for percent in percentages)
        or sum(percentages) != 100
        or len(set(names)) != len(names)
    ):
        return None
    tokens = sorted(
        [(p.start(), "percent") for p in fractions] + [(m.start(), "material") for m in materials]
    )
    kinds = [kind for _, kind in tokens]
    if kinds not in (["percent", "material"] * len(names), ["material", "percent"] * len(names)):
        return None
    return dict(zip(names, percentages, strict=True))


def compare_material(actual, scope):
    if actual in EMPTY or actual in {"нет", "без подкладки", "без наполнителя"}:
        if actual not in EMPTY and re.search(r"\b(?:обязательн\w*|исключительно)\b", scope):
            return "CONFLICT", "Документ требует компонент, отсутствующий у изделия."
        return "UNKNOWN", "Состав компонента не указан или компонент отсутствует."
    if re.search(r"\b(?:кроме|исключен\w*|не более|не менее|до \d+|без)\b", scope):
        return "UNKNOWN", "Ограничение по материалам требует отдельной проверки."
    given, allowed = fibers(actual), allowed_fibers(scope)
    if not given or not allowed:
        return "UNKNOWN", "Нет однозначно распознаваемых материалов в заказе или реестре."
    if given - allowed:
        return "CONFLICT", "Материалы вне описанной области: " + ", ".join(sorted(given - allowed)) + "."
    if "%" in scope:
        expected = recipe(scope)
        actual_recipe = recipe(actual)
        if expected is None or actual_recipe is None:
            return "UNKNOWN", "Точное ограничение по процентам не подтверждено."
        if expected != actual_recipe:
            return "CONFLICT", "Процентный состав противоречит точной рецептуре документа."
        return "MATCH", "Материалы и доли совпадают."
    if "%" in actual and len(MATERIAL_RE.findall(actual)) < actual.count("%"):
        return "UNKNOWN", "Процентный состав содержит нераспознанный материал."
    if len(given) > 1 and not re.search(r"смес|смешан|вложен|добавлен|комбинирован", scope):
        return "UNKNOWN", "Разрешение на смесь материалов не установлено."
    broad = bool(re.search(r"\b(?:(?:из )?их смес\w*|смешан\w*|комбинирован\w*)\b", scope))
    if not broad:
        alternatives = re.split(r"[,;]|\bили\b", scope)
        has_mixture = False
        for clause in alternatives:
            if re.search(r"\b(?:из смеси|с вложением|с добавлением)\b", clause):
                has_mixture = True
                constituents = re.split(r"\b(?:из смеси|с вложением|с добавлением|и)\b", clause)
                groups = [materials for part in constituents if (materials := allowed_fibers(part))]
                if (
                    len(groups) >= 2
                    and given <= set.union(*groups)
                    and all(given & group for group in groups)
                ):
                    return "COMPATIBLE", "Состав соответствует отдельной разрешённой смеси."
            elif len(given) == 1 and given <= allowed_fibers(clause):
                return "COMPATIBLE", "Материал отдельно указан в записи."
        if has_mixture:
            return "UNKNOWN", "Сочетание материалов не подтверждено для отдельной разрешённой смеси."
    return "COMPATIBLE", "Материалы входят в область действия записи."
