"""Read-only access to bounded, stable snapshots of exchanged files."""

from dataclasses import dataclass
from hashlib import sha256
from os import fstat
from pathlib import Path
from time import sleep


class ExchangeError(Exception):
    def __init__(self, code: str, message: str):
        self.code, self.message = code, message
        super().__init__(message)


@dataclass(frozen=True)
class Snapshot:
    name: str
    raw: bytes
    modified_ns: int

    @property
    def size(self) -> int:
        return len(self.raw)

    @property
    def digest(self) -> str:
        return sha256(self.raw).hexdigest()


def _child(parent: Path, name: str) -> Path:
    if name in {"", ".", ".."} or any(char in name for char in "/\\:"):
        raise ExchangeError("unsafe_path", "Недопустимое имя в каталоге обмена.")
    path = (parent / name).resolve()
    if path.parent != parent:
        raise ExchangeError("unsafe_path", "Файл или папка находится вне каталога обмена.")
    return path


def _identity(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@dataclass(frozen=True)
class Exchange:
    root: Path | None
    max_bytes: int = 80 * 1024 * 1024

    def directory(self, module: str) -> Path:
        if self.root is None:
            raise ExchangeError("not_configured", "Каталог обмена с 1С не настроен.")
        return _child(self.root.expanduser().resolve(), module)

    def files(self, module: str, extension: str) -> list[str]:
        try:
            directory = self.directory(module)
            return sorted(
                path.name
                for path in directory.iterdir()
                if path.suffix.casefold() == extension
                and not path.name.startswith((".", "~"))
                and not path.stem.casefold().endswith((".tmp", ".bak", ".part", ".partial"))
                and (path.is_file() or path.is_symlink())
            )
        except FileNotFoundError:
            raise ExchangeError("missing_directory", "Папка модуля в каталоге обмена отсутствует.") from None
        except (OSError, RuntimeError):
            raise ExchangeError("unavailable", "Нет доступа к каталогу обмена с 1С.") from None

    def read(self, module: str, name: str) -> Snapshot:
        for attempt in range(3):
            try:
                path = _child(self.directory(module), name)
                before = path.stat()
                if before.st_size > self.max_bytes:
                    raise ExchangeError("too_large", "Размер выгрузки превышает допустимый предел.")
                with path.open("rb") as stream:
                    opened = fstat(stream.fileno())
                    raw = stream.read(self.max_bytes + 1)
                    closed = fstat(stream.fileno())
                after = _child(self.directory(module), name).stat()
                if len(raw) > self.max_bytes:
                    raise ExchangeError("too_large", "Размер выгрузки превышает допустимый предел.")
                # Windows may expose different ctime semantics for a path and
                # an open descriptor. Compare ctime within each API only.
                if (
                    len(raw) == after.st_size
                    and _identity(before) == _identity(after)
                    and _identity(opened) == _identity(closed)
                    and _identity(opened)[:4] == _identity(before)[:4]
                ):
                    return Snapshot(name, raw, after.st_mtime_ns)
            except (OSError, RuntimeError):
                pass
            if attempt < 2:
                sleep(0.05 * (attempt + 1))
        raise ExchangeError("unstable_file", "Файл недоступен или меняется. Повторите обновление данных.")
