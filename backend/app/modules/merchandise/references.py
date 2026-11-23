"""Local immutable reference sets for the merchandise module."""

import json
import re
from datetime import date
from hashlib import file_digest
from pathlib import Path, PurePosixPath
from shutil import copyfile, copyfileobj
from stat import S_ISLNK
from tempfile import TemporaryDirectory
from threading import Lock
from uuid import uuid4
from xml.etree.ElementTree import ParseError, fromstring
from zipfile import BadZipFile, ZipFile

from app.core.exceptions import InputError
from app.modules.merchandise import history
from app.shared.models import now
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

EXT = {
    "report": ".xlsx",
    "rules": ".docx",
    "category_history": ".xlsx",
    "article_history": ".xlsx",
    "final_history": ".xlsx",
}
HISTORY_NAMES = dict(
    zip(("category_history", "article_history", "final_history"), history.REQUIRED_FILES, strict=True)
)
REPORT_SHEETS = (
    "Сводка",
    "Контроль",
    "Категории",
    "План по месяцам",
    "План недельный детально",
    "Вторая волна",
    "WB — аутлеты и МП",
    "WB план недельный",
    "Методика",
    "Проверка данных",
)
LIMIT = 80 * 1024**2
_lock = Lock()


def signature(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def safe_members(book, limit):
    members = book.infolist()
    if len(members) > 30000 or sum(m.file_size for m in members) > limit:
        raise InputError("Распакованный архив справочников превышает допустимый размер.")
    seen = set()
    for member in members:
        raw = member.filename
        name = PurePosixPath(raw)
        folded = str(name).casefold()
        if (
            "\\" in raw
            or ":" in raw
            or name.is_absolute()
            or ".." in name.parts
            or S_ISLNK(member.external_attr >> 16)
            or member.flag_bits & 1
            or folded in seen
            or member.file_size > max(member.compress_size, 1) * 1000
        ):
            raise InputError("Архив справочников содержит небезопасные пути или сжатые записи.")
        seen.add(folded)
    return members


def identify(path):
    try:
        with ZipFile(path) as blob:
            safe_members(blob, 700 * 1024**2)
            names = set(blob.namelist())
            if any("vbaproject" in n.casefold() for n in names):
                raise InputError("Макросы в справочниках не поддерживаются.")
            if path.suffix.lower() == ".docx" and "word/document.xml" in names:
                root = fromstring(blob.read("word/document.xml"))
                text = " ".join(root.itertext()).casefold()
                if "ассортимент" in text and "поставк" in text:
                    return "rules"
            if path.suffix.lower() != ".xlsx" or "xl/workbook.xml" not in names:
                raise InputError("Ожидается справочник Excel XLSX или регламент DOCX.")
        book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            tabs = tuple("Контроль" if re.fullmatch(r"Контроль W\d{2}", x) else x for x in book.sheetnames)
            if tabs == REPORT_SHEETS:
                return "report"
            rows = book.active.iter_rows(max_row=6, max_col=256, values_only=True)
            for index, row in enumerate(rows):
                names = [" ".join(str(value or "").casefold().split()) for value in row]
                if {"начальный остаток", "артикул", "продано за 12 мес"}.issubset(names):
                    return "final_history"
                if (
                    index == 0
                    and names[1:3] == ["вид номенклатуры", "вид ассортимента"]
                    and any(isinstance(value, date) for value in row[4:])
                ):
                    if names[3] == "артикул":
                        return "article_history"
                    if names[3] in {"", "начало недели (номер)"}:
                        return "category_history"
        finally:
            book.close()
    except (BadZipFile, InvalidFileException, OSError, KeyError, ValueError, ParseError) as exc:
        raise InputError("Повреждённый или неподдерживаемый справочник.") from exc
    raise InputError("Структура справочника не соответствует ни одной из пяти ролей.")


def get_version(root, version, *, allow_incomplete=False):
    if not re.fullmatch(r"[0-9a-f]{32}", version or ""):
        raise InputError("Некорректная версия справочников.")
    folder = root / "versions" / version
    try:
        info = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        roles = set(info["files"])
        if info["version"] != version or roles - set(EXT) or (not allow_incomplete and roles != set(EXT)):
            raise ValueError
        unavailable = []
        for role, record in info["files"].items():
            path = folder / filename(role)
            if not path.is_file() or signature(path) != record["sha256"]:
                if allow_incomplete:
                    unavailable.append(role)
                    continue
                raise InputError(
                    f"Повреждён или отсутствует справочник «{record['name']}». Загрузите комплект заново."
                )
    except (OSError, ValueError, KeyError) as exc:
        raise InputError("Версия справочников недоступна. Загрузите комплект заново.") from exc
    if unavailable:
        info["files"] = {role: record for role, record in info["files"].items() if role not in unavailable}
        info["error"] = "Загрузите заново отсутствующие или повреждённые справочники."
    return info


def filename(role):
    return HISTORY_NAMES.get(role) or role + EXT[role]


def folder_for(root, version):
    return root / "versions" / version


def active(root, external=None):
    pointer = root / "active"
    if pointer.is_file():
        return get_version(root, pointer.read_text(encoding="ascii").strip(), allow_incomplete=True)
    if external and external.is_dir():
        candidates = {
            p.name: p for p in external.iterdir() if p.is_file() and p.suffix.lower() in EXT.values()
        }
        if len(candidates) == len(EXT):
            return publish(root, candidates, initialize=True)
    return {"version": None, "files": {}}


def bundle(root, path):
    root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=root) as staging:
        try:
            with ZipFile(path) as archive:
                documents = {}
                for member in safe_members(archive, 200 * 1024**2):
                    name = PurePosixPath(member.filename)
                    if member.is_dir() or "__MACOSX" in name.parts or name.name.startswith("._"):
                        continue
                    if name.suffix.lower() not in EXT.values() or name.name in documents:
                        raise InputError("ZIP должен содержать пять различных справочных XLSX/DOCX.")
                    local = Path(staging) / f"{len(documents)}{name.suffix.lower()}"
                    with archive.open(member) as src, local.open("wb") as dst:
                        copyfileobj(src, dst)
                    documents[name.name] = local
                return publish(root, documents)
        except (BadZipFile, OSError, RuntimeError) as exc:
            raise InputError("Не удалось прочитать ZIP справочников.") from exc


def publish(root, documents, replacement=None, initialize=False):
    with _lock:
        current = active(root) if replacement or initialize else None
        if initialize and current["version"]:
            return current
        if (not replacement and len(documents) != len(EXT)) or (replacement and len(documents) != 1):
            raise InputError("Нужны пять справочников или один файл для выбранной роли.")
        root.mkdir(parents=True, exist_ok=True)
        roles = {}
        for name, path in documents.items():
            role = identify(path)
            if role in roles or replacement and role != replacement:
                raise InputError(f"Неоднозначная или неверная роль для файла «{name}».")
            roles[role] = (name, path)
        if replacement and current["version"]:
            previous = folder_for(root, current["version"])
            roles.update(
                (role, (record["name"], previous / filename(role)))
                for role, record in current["files"].items()
                if role != replacement
            )
        if not replacement and set(roles) != set(EXT):
            raise InputError("Комплект не содержит все пять различных ролей.")
        version = uuid4().hex
        revision = folder_for(root, version)
        revision.mkdir(parents=True)
        stamp = now().isoformat()
        info = {"version": version, "updated_at": stamp, "files": {}}
        for role, (name, path) in roles.items():
            out = revision / filename(role)
            copyfile(path, out)
            old = current["files"].get(role) if replacement and role != replacement else None
            info["files"][role] = old or {
                "name": name,
                "size": out.stat().st_size,
                "sha256": signature(out),
                "updated_at": stamp,
            }
        (revision / "manifest.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        pointer = root / f"{version}.pending"
        pointer.write_text(version, encoding="ascii")
        pointer.replace(root / "active")
        return info
