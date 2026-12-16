"""Bounded JSON v1 parser. Yield only a single section row at a time."""

import codecs
import json
from decimal import Decimal
from hashlib import sha256

SECTIONS = {
    "Номенклатура": "items",
    "Характеристики": "characteristics",
    "Штрихкоды": "barcodes",
    "Упаковки": "packages",
    "ДополнительныеРеквизиты": "properties",
    "ПлановаяСебестоимость": "costs",
    "Метаданные": "metadata",
    "Диагностика": "diagnostics",
}
ARRAYS = frozenset(SECTIONS.values()) - {"metadata", "diagnostics"}
COUNTERS = dict(
    zip(
        ("items", "characteristics", "barcodes", "packages", "properties", "costs"),
        (
            "КоличествоНоменклатуры",
            "КоличествоХарактеристик",
            "КоличествоШтрихкодов",
            "КоличествоУпаковок",
            "КоличествоДополнительныхРеквизитов",
            "КоличествоПлановойСебестоимости",
        ),
        strict=True,
    )
)


class InvalidSnapshot(ValueError):
    pass


def invalid_constant(_):
    raise InvalidSnapshot("Недопустимое число JSON.")


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise InvalidSnapshot("В JSON обнаружен повторяющийся ключ.")
    return result


class Reader:
    chunk = 1024 * 1024
    limit = 16 * 1024 * 1024

    def __init__(self, stream):
        self.stream = stream
        self.utf8 = codecs.getincrementaldecoder("utf-8-sig")()
        self.decoder = json.JSONDecoder(
            parse_float=Decimal, parse_constant=invalid_constant, object_pairs_hook=unique_object
        )
        self.buffer = ""
        self.pos = 0
        self.eof = False
        self.bytes_read = 0
        self.sha256 = sha256()

    def fill(self):
        if self.eof:
            return
        data = self.stream.read(self.chunk)
        self.bytes_read += len(data)
        self.sha256.update(data)
        self.eof = not data
        self.buffer = self.buffer[self.pos :] + self.utf8.decode(data, final=self.eof)
        self.pos = 0

    def skip(self):
        while True:
            while self.pos < len(self.buffer) and self.buffer[self.pos] in " \r\n\t":
                self.pos += 1
            if self.pos < len(self.buffer):
                return self.buffer[self.pos]
            if self.eof:
                return ""
            self.fill()

    def expect(self, token):
        if self.skip() != token:
            raise InvalidSnapshot("Повреждена структура JSON.")
        self.pos += 1

    def value(self):
        self.skip()
        if len(self.buffer) - self.pos < 65536:
            self.fill()
        while True:
            try:
                result, stop = self.decoder.raw_decode(self.buffer, self.pos)
            except json.JSONDecodeError:
                if self.eof or len(self.buffer) - self.pos >= self.limit:
                    raise InvalidSnapshot("Поврежденный JSON или слишком большая запись.") from None
                self.fill()
            else:
                self.pos = stop
                return result

    def object(self):
        self.expect("{")
        self.pos -= 1
        return self.value()

    def rows(self):
        self.expect("{")
        seen = set()
        while True:
            self.expect('"')
            self.pos -= 1
            name = self.value()
            if name not in SECTIONS or name in seen:
                raise InvalidSnapshot("Неизвестный или повторяющийся раздел JSON.")
            seen.add(name)
            section = SECTIONS[name]
            self.expect(":")
            if section in ARRAYS:
                self.expect("[")
                if self.skip() != "]":
                    while True:
                        yield section, self.object()
                        if self.skip() != ",":
                            break
                        self.pos += 1
                self.expect("]")
            else:
                yield section, self.object()
            if self.skip() != ",":
                break
            self.pos += 1
        self.expect("}")
        if self.skip() or seen != SECTIONS.keys():
            raise InvalidSnapshot("Не все обязательные разделы получены или после JSON остались данные.")


def encode(value):
    """JSON with exact numeric tokens for Decimal values."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return (
            "{" + ",".join(f"{json.dumps(k, ensure_ascii=False)}:{encode(v)}" for k, v in value.items()) + "}"
        )
    if isinstance(value, list):
        return "[" + ",".join(map(encode, value)) + "]"
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
