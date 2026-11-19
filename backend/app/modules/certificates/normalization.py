"""Controlled dictionaries. Text normalization does not alter the exported cell."""

import re
import unicodedata

EMPTY = {"", "-", "—", "нет данных", "н/д", "n/a"}
PLACEHOLDERS = EMPTY | {"нужен", "надо", "неизвестно", "нет", "требуется", "ожидается", "нужно"}


def norm(value):
    return " ".join(
        unicodedata.normalize("NFKC", str(value if value is not None else ""))
        .casefold()
        .replace("ё", "е")
        .split()
    )


def number_key(value):
    text = norm(value)
    if text in PLACEHOLDERS:
        return ""
    text = re.sub(r"^(?:еаэс\s+)?(?:n|№)\s+(?=ru\s)|^еаэс\s+(?=ru\s)", "", text)
    return text.translate(str.maketrans("–—−", "---"))


def identifiers(value):
    return {norm(v).strip(' «»"') for v in re.split(r"[/;,\n]+", str(value or "")) if norm(v) not in EMPTY}


def company(value):
    text = norm(value).replace("i\u0307", "i").translate(str.maketrans("ı", "i"))
    text = " ".join(re.findall(r"[^\W_]+", text))
    return re.sub(
        r"\b(?:san ve tic ltd sti|san tic ltd sti|sanayi ve ticari? limited sirketi)\Z",
        "san tic ltd sti",
        text.replace("ş", "s"),
    )


def companies(value):
    names = set()
    for part in re.split(r";|\s+/\s+", str(value or "")):
        lines = [name for line in part.splitlines() if (name := company(line))]
        if len(lines) > 1 and all(re.search(r"\b(?:ltd|limited|san tic ltd sti)\Z", name) for name in lines):
            names.update(lines)
        elif name := company(part):
            names.add(name)
    return names


def countries(value):
    aliases = {
        "кнр": "китай",
        "china": "китай",
        "cn": "китай",
        "рф": "россия",
        "ru": "россия",
        "узб": "узбекистан",
        "uz": "узбекистан",
        "tr": "турция",
        "turkey": "турция",
        "рб": "беларусь",
        "белоруссия": "беларусь",
        "in": "индия",
    }
    return {aliases.get(x, x) for x in identifiers(value)}


BRAND_LINES = (
    "limited edition",
    "black label",
    "white label",
    "weekend",
    "one",
    "basic",
    "concept",
    "woman",
    "cruise",
    "sport",
    "signature",
    "ceremony",
    "traveller",
    "travel",
)


def brands(value):
    raw = norm(value).translate(str.maketrans("касевнмортху", "kacebhmoptxy"))
    # Parse separately from word matching: a listed line does not also list the base brand.
    text = re.sub(r"""[«»"';,]+|\.(?=\s)""", " | ", raw)
    text = re.sub(r"\s+(?=(?:institute of form )?kanzler\b)", " | ", text)
    text = text.replace("institute of form | kanzler", "institute of form kanzler")
    result = set()
    for part in text.split("|"):
        part = part.strip(" .")
        if part in BRAND_LINES:
            part = f"kanzler {part}"
        if part not in EMPTY:
            result.add(part)
    return result


def codes(value):
    valid, invalid = set(), set()
    for raw in re.split(r"[,;\n/]+", str(value or "")):
        part = norm(raw)
        if part in EMPTY:
            continue
        code = re.sub(r"[ .]", "", part)
        recognized = code.isascii() and code.isdecimal() and len(code) in {2, 4, 6, 8, 10}
        (valid if recognized else invalid).add(code if code.isdecimal() else part)
    return valid, invalid


def knit(value):
    return {
        "да": True,
        "трикотаж": True,
        "трикотажное": True,
        "вязаное": True,
        "нет": False,
        "не трикотаж": False,
        "нетрикотаж": False,
        "нетрикотажное": False,
        "швейное из ткани": False,
    }.get(norm(value))


def genders(value):
    text = norm(value)
    return {
        label
        for label, pattern in (
            ("М", r"\b(?:м|муж\w*|мужчин\w*)(?!\w)"),
            ("Ж", r"\b(?:ж|жен\w*|женщин\w*)(?!\w)"),
        )
        if re.search(pattern, text)
    }


def layers(value):
    text = norm(value)
    return {
        i
        for i, token in enumerate(("перв", "втор", "трет"), 1)
        if re.search(rf"\b(?:{token}\w*|{i}(?:-й|-го)?)\b", text)
    }


# Category tokens match word boundaries and Russian inflections, not arbitrary substrings.
PRODUCT = {
    "pants": r"брюк\w*|штан[ыов]+",
    "jeans": r"джинс\w*",
    "blazer": r"пиджак\w*|жакет\w*",
    "shirt": r"сорочк\w*|рубашк\w*",
    "jacket": r"куртк\w*|ветровк\w*",
    "vest": r"жилет\w*",
    "coat": r"(?:полу)?пальто",
    "raincoat": r"плащ\w*|тренч\w*",
    "down": r"пуховик\w*",
    "jumper": r"джемпер\w*|свитер\w*|пуловер\w*",
    "cardigan": r"кардиган\w*",
    "tshirt": r"футболк\w*|фуфайк\w*",
    "tank": r"майк\w*|топ[ыа]?",
    "hoodie": r"толстовк\w*|худи|свитшот\w*",
    "shorts": r"шорт\w*",
    "tie": r"галстук\w*",
    "pocket_square": r"паше|(?:декоративн\w*|карманн\w*)\s+платк\w*",
    "handkerchief": r"носов\w*\s+платк\w*",
    "cap": r"кепк\w*|бейсболк\w*",
    "hat": r"шапк\w*|шляп\w*|панам\w*",
    "glove": r"перчат\w*|варежк\w*",
    "scarf": r"шарф\w*|снуд\w*",
    "belt": r"ремн\w*|ремень",
    "footwear": r"обув\w*|лофер\w*|туфл\w*|ботин\w*|тапоч\w*|кед\w*|кроссов\w*|мокасин\w*",
    "glasses": r"очк[ио]\w*",
    "cosmetics": r"дезодорант\w*|антиперспирант\w*|шампун\w*",
    "suit": r"костюм\w*",
    "underwear": r"трус\w*|кальсон\w*",
}
NON_KNIT = {"footwear", "cosmetics", "glasses", "belt", "tie", "handkerchief", "pocket_square"}
NON_LAYER = NON_KNIT | {"glove", "hat", "cap", "scarf"}

# Only unambiguous ordinary categories with consistent TN VED headings.
LAYER_CONTEXT = {
    "pants": (2, {"6103", "6104", "6203", "6204"}),
    "jeans": (2, {"6103", "6104", "6203", "6204"}),
    "shorts": (2, {"6103", "6104", "6203", "6204"}),
    "shirt": (2, {"6105", "6106", "6205", "6206"}),
    "jumper": (2, {"6110"}),
    "cardigan": (2, {"6110"}),
    "coat": (3, {"6101", "6102", "6201", "6202"}),
    "raincoat": (3, {"6101", "6102", "6201", "6202"}),
    "jacket": (3, {"6101", "6102", "6201", "6202"}),
    "down": (3, {"6101", "6102", "6201", "6202"}),
}


def contextual_layer(name, code):
    types = product_types(name)
    values, invalid = codes(code)
    if len(types) != 1 or invalid or not values or restrictions(name):
        return None
    if re.search(r"\b(?:термо\w*|нательн\w*|утеплен\w*|непромокаем\w*|защитн\w*)\b", norm(name)):
        return None
    layer, headings = LAYER_CONTEXT.get(next(iter(types)), (None, set()))
    return layer if all(len(value) == 10 and value[:4] in headings for value in values) else None


def product_types(text):
    return {key for key, regex in PRODUCT.items() if re.search(rf"\b(?:{regex})\b", norm(text))}


def restrictions(text):
    raw = norm(text)
    return {
        key
        for key, pat in {
            "home": r"домашн\w*",
            "sport": r"спортивн\w*",
            "swim": r"купальн\w*|для плавания",
            "child": r"детск\w*|для детей|подростк\w*",
            "work": r"профессиональн\w*|производственн\w*",
        }.items()
        if re.search(rf"\b(?:{pat})\b", raw)
    }
