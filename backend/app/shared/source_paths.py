"""Versioned external inputs. Resolving a path must never contact the file server."""

import os
from pathlib import Path, PurePosixPath, PureWindowsPath

from app.core.exceptions import BusinessError
from app.shared.exchange import KPI_SOURCES, Exchange, is_unc

MASTER = "Номенклатура"
MASTER_FILE = "Номенклатура.json"
DEFAULT_FILES = {**KPI_SOURCES, MASTER: MASTER_FILE}
KEY = "external_sources_v1"
MERCHANDISE_ENV = "KANZLER_MERCHANDISE_RESOURCES_DIR"


def path_type(value):
    return PureWindowsPath if is_unc(value) or PureWindowsPath(value).drive else PurePosixPath


def absolute(value):
    if not value:
        return ""
    value = str(value)
    path = path_type(value)(value)
    if is_unc(value):
        return str(path).rstrip("\\")
    return str(path if path.is_absolute() else Path(value).expanduser().absolute())


def merchandise_directory():
    return absolute(os.getenv(MERCHANDISE_ENV))


def legacy_workbooks():
    """Standalone pre-bundle comparator only. API jobs always use a pinned reference version."""
    from app.core.config import RESOURCES

    return Path(merchandise_directory() or RESOURCES / "kanzler-merchandise-performance-controller")


def defaults(settings):
    root = absolute(settings.exchange_dir)
    master = absolute(settings.master_exchange_dir)
    paths = {"root": root, "merchandise": merchandise_directory()}
    for folder, name in DEFAULT_FILES.items():
        paths[folder] = f"{folder}/{name}" if name else folder
    if master != root:
        paths[MASTER] = str(path_type(master)(master) / MASTER / MASTER_FILE) if master else ""
    return paths


def resolve(paths, key):
    value = paths[key]
    if not value:
        return None
    path = path_type(value)(value)
    if path.is_absolute():
        return path
    root = paths["root"]
    return path_type(root)(root).joinpath(*PureWindowsPath(value).parts) if root else None


def updated(current, changes):
    paths = dict(current)
    for key, raw in changes.items():
        value = raw.strip()
        path = PureWindowsPath(value)
        if (
            key not in paths
            or len(value) > 4096
            or any(c in value for c in '\r\n\x00"<>|?*')
            or ".." in path.parts
            or ":" in value.removeprefix(path.drive)
            or "@" in path.drive
        ):
            raise BusinessError("Укажите корректный путь без адресов URL и переходов в родительский каталог.")
        if value:
            if not path_type(value)(value).is_absolute() and (
                key in {"root", "merchandise"} or path.anchor or not path.name
            ):
                raise BusinessError("Укажите полный путь к каталогу.")
            if DEFAULT_FILES.get(key) and (
                path.suffix.lower() != ".json" or path.name.startswith((".", "~"))
            ):
                raise BusinessError("Укажите путь к файлу JSON.")
        elif key != "merchandise":
            raise BusinessError("Заполните путь к источнику 1С.")
        paths[key] = value
    for key in changes:
        if key in DEFAULT_FILES and not resolve(paths, key):
            raise BusinessError("Укажите общий каталог обмена или полный путь к источнику.")
    return paths


def bind(paths, key, overrides, limit):
    path = resolve(paths, key)
    file = bool(DEFAULT_FILES.get(key))
    folder = path.parent if path and file else path
    return Exchange(
        str(folder.parent) if folder else None,
        max_bytes=limit,
        overrides=overrides,
        folder=folder.name if folder else None,
        filename=path.name if path and file else None,
    )
