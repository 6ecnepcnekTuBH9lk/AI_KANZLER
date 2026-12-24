"""Read-only access to bounded, stable snapshots of exchanged files."""

import errno
import json
import logging
import os
import re
import socket
import stat
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryFile
from time import sleep

import smbclient
from smbprotocol.exceptions import SMBAuthenticationError, SMBConnectionClosed, SMBException
from smbprotocol.header import NtStatus

try:
    from app.shared._corporate_smb import EMBEDDED_SMB_CREDENTIALS
except ModuleNotFoundError as error:
    if error.name != "app.shared._corporate_smb":
        raise
    EMBEDDED_SMB_CREDENTIALS = (None, None)

DELIVERY = "GMROI_Поставки_Партии"
COLLECTION = "GMROI_Коллекций"
CORPORATE = "GMROI_Корпоративный"
TIM = "TIM"
AGED = "Aged_Stock"
KPI_SOURCES = {
    DELIVERY: None,
    COLLECTION: None,
    CORPORATE: "GMROI.json",
    TIM: "TIM.json",
    AGED: "Aged_Stock.json",
}
REMOTE_PROBE_TIMEOUT = 12
REMOTE_IO_TIMEOUT = 25
_overrides = ContextVar("smb_overrides", default=None)
log = logging.getLogger("app.exchange")
SOURCE_OPERATION_FAILURES = {"metadata": "metadata_failed", "copy_file": "copy_failed"}
SOURCE_MESSAGES = {
    "not_configured": "Каталог обмена с 1С не настроен.",
    "invalid_path": "Указан некорректный путь к источнику обмена с 1С.",
    "dns_failure": "Не удалось определить сетевой адрес источника 1С.",
    "authentication_failed": "Не удалось авторизоваться на сетевом ресурсе 1С.",
    "credentials_incomplete": "Для служебного подключения к 1С нужны имя пользователя и пароль.",
    "credentials_unavailable": "Не удалось прочитать служебные реквизиты для подключения к 1С.",
    "permission_denied": "Недостаточно прав на чтение источника 1С.",
    "missing_directory": "Папка модуля в каталоге обмена отсутствует.",
    "missing_file": "В папке инструмента отсутствуют выгрузки JSON.",
    "timeout": "Истекло время ожидания сетевого источника 1С.",
    "unstable_file": "Файл изменился во время чтения. Повторите проверку.",
    "not_found": "Файл выгрузки 1С не найден.",
    "network_unavailable": "Сетевой ресурс обмена с 1С недоступен.",
    "metadata_failed": "Не удалось получить метаданные файла выгрузки 1С.",
    "copy_failed": "Не удалось скопировать файл выгрузки 1С.",
    "unsafe_path": "Путь к выгрузке 1С ведет за пределы каталога или к неподдерживаемому типу файла.",
    "sharing_violation": "Файл выгрузки занят другим процессом. Повторите проверку после завершения выгрузки.",
}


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


def is_unc(value):
    return str(value).startswith(("\\\\", "//"))


def source_error(code):
    return ExchangeError(code, SOURCE_MESSAGES.get(code, "Нет доступа к каталогу обмена с 1С."))


def credentials_configured():
    return any(
        os.getenv(f"KANZLER_SMB_{name}{suffix}")
        for name in ("USERNAME", "PASSWORD")
        for suffix in ("", "_FILE")
    )


def _direct_smb(value):
    return is_unc(value) and (sys.platform != "win32" or _smb_auth_mode() != "ambient")


def _smb_auth_mode():
    if _overrides.get() or credentials_configured():
        return "service_credentials"
    return "embedded_service_credentials" if all(EMBEDDED_SMB_CREDENTIALS) else "ambient"


def _export_name(path, extension):
    return (
        path.suffix.casefold() == extension
        and not path.name.startswith((".", "~"))
        and not path.stem.casefold().endswith((".tmp", ".bak", ".part", ".partial"))
    )


def _smb_secret(name):
    try:
        file = os.getenv(name + "_FILE")
        return Path(file).read_text(encoding="utf-8").rstrip("\r\n") if file else os.getenv(name)
    except (OSError, ValueError):
        raise ExchangeError("credentials_unavailable", "Не удалось прочитать секрет SMB.") from None


def _smb_value(key, overrides):
    value = overrides.get(key)
    if value is None:
        if credentials_configured():
            value = _smb_secret(f"KANZLER_{key.upper()}")
        else:
            value = EMBEDDED_SMB_CREDENTIALS[0 if key == "smb_username" else 1]
    return value if value and value.strip() else None


def smb_credential_status(overrides):
    result = {}
    for key in ("smb_username", "smb_password"):
        try:
            result[key] = bool(_smb_value(key, overrides))
        except ExchangeError:
            result[key] = False
    return result


def _smb_options():
    overrides = _overrides.get() or {}
    username = _smb_value("smb_username", overrides)
    password = _smb_value("smb_password", overrides)
    if bool(username) != bool(password):
        raise ExchangeError("credentials_incomplete", "Для служебной авторизации SMB нужны имя и пароль.")
    options = {"connection_timeout": 4}
    if username:
        options.update(username=username, password=password)
    return options


def _access_code(error, missing):
    if isinstance(error, ExchangeError):
        return error.code
    cause = error
    while cause is not None:
        if isinstance(cause, socket.gaierror):
            return "dns_failure"
        if isinstance(cause, TimeoutError):
            return "timeout"
        if isinstance(cause, (ConnectionError, SMBConnectionClosed)) or getattr(cause, "errno", None) in {
            errno.ENETDOWN,
            errno.ENETUNREACH,
            errno.EHOSTUNREACH,
            errno.ESTALE,
        }:
            return "network_unavailable"
        cause = cause.__cause__
    status = getattr(error, "ntstatus", getattr(error, "status", None))
    winerror = getattr(error, "winerror", None)
    if (
        isinstance(error, SMBAuthenticationError)
        or status
        in {
            NtStatus.STATUS_LOGON_FAILURE,
            NtStatus.STATUS_WRONG_PASSWORD,
        }
        or winerror in {86, 1219, 1244, 1326, 1385, 1909}
    ):
        return "authentication_failed"
    if winerror == 121 or status == NtStatus.STATUS_IO_TIMEOUT:
        return "timeout"
    if winerror in {51, 53, 54, 59, 64, 1222, 1231, 1232, 1236} or status in {
        NtStatus.STATUS_BAD_NETWORK_NAME,
        NtStatus.STATUS_NETWORK_NAME_DELETED,
    }:
        return "network_unavailable"
    if winerror in {32, 33} or status == NtStatus.STATUS_SHARING_VIOLATION:
        return "sharing_violation"
    error_number = getattr(error, "errno", None)
    if (
        isinstance(error, PermissionError)
        or winerror in {5, 65}
        or status == NtStatus.STATUS_ACCESS_DENIED
        or error_number in {errno.EACCES, errno.EPERM}
    ):
        return "permission_denied"
    if (
        isinstance(error, (FileNotFoundError, NotADirectoryError))
        or error_number in {errno.ENOENT, errno.ENOTDIR}
        or status == NtStatus.STATUS_NO_SUCH_FILE
    ):
        return missing
    return "unavailable"


ACCESS_ERRORS = (ExchangeError, OSError, RuntimeError, ValueError, SMBException)


def _source_failure(operation, error):
    if isinstance(error, ExchangeError):
        return error
    code = _access_code(error, "not_found")
    if code == "unavailable":
        code = SOURCE_OPERATION_FAILURES[operation]
    return source_error(code)


def _error_details(error):
    # Exception text from a transport or a secret reader can contain credentials.
    details = []
    while error is not None:
        item = {"type": type(error).__name__}
        for key in ("errno", "winerror", "ntstatus", "status"):
            value = getattr(error, key, None)
            if type(value) is int:
                item[key] = value
        details.append(item)
        error = error.__cause__
    return details


def _mechanism(value):
    if is_unc(value):
        return "direct_smb" if _direct_smb(value) else "windows_unc"
    if sys.platform != "win32":
        path = Path(value)
        try:
            # is_mount() alone misses bind mounts on the same filesystem.
            mountinfo = Path("/proc/self/mountinfo")
            ancestors = {str(part) for part in (path, *path.parents)} - {"/"}
            if mountinfo.is_file() and any(
                re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), line.split()[4]) in ancestors
                for line in mountinfo.read_text(encoding="utf-8", errors="replace").splitlines()
            ):
                return "mounted_filesystem"
        except OSError:
            pass
    return "local_filesystem"


def _remote(operation, root, *args, timeout, overrides=None):
    # An isolated process bounds DNS, authentication, referrals and blocked I/O.
    # Buffer its response in a temporary file so snapshots are not duplicated in memory.
    with TemporaryFile() as output:
        try:
            subprocess.run(
                [sys.executable, "-m", "app.shared.exchange", operation, str(root), *map(str, args)],
                cwd=Path(__file__).resolve().parents[2],
                stdout=output,
                input=json.dumps(overrides or {}).encode("ascii"),
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=True,
            )
            output.seek(0)
            result = json.loads(output.readline())
        except subprocess.TimeoutExpired:
            if operation in SOURCE_OPERATION_FAILURES:
                log.warning("1C exchange operation=%s code=timeout limit_seconds=%s", operation, timeout)
            raise source_error("timeout") from None
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            if operation in SOURCE_OPERATION_FAILURES:
                failure = source_error(SOURCE_OPERATION_FAILURES[operation])
                log.warning(
                    "1C exchange operation=%s code=%s error=%s",
                    operation,
                    failure.code,
                    _error_details(error),
                )
                raise failure from None
            raise ExchangeError("unavailable", "Не удалось выполнить чтение сетевого источника 1С.") from None
        if "error" in result:
            if operation in SOURCE_OPERATION_FAILURES:
                log.warning(
                    "1C exchange operation=%s mechanism=%s code=%s error=%s",
                    operation,
                    result["mechanism"],
                    result["error"],
                    result["details"],
                )
            raise ExchangeError(result["error"], result["message"])
        return result, output.read() if operation == "read" else b""


def probe_root(value: str, overrides=None) -> dict:
    """List KPI folders and open JSON files without reading business values into logs."""
    if is_unc(value):
        try:
            return _remote("probe", value, timeout=REMOTE_PROBE_TIMEOUT, overrides=overrides)[0]
        except ExchangeError as error:
            return {
                "status": error.code,
                "mechanism": "direct_smb" if overrides else _mechanism(value),
                "explicit_smb_credentials": bool(overrides) or credentials_configured(),
            }
    return _probe_root(value)


def _probe_root(value):
    root = PureWindowsPath(value) if is_unc(value) else Path(value)
    if not value or "\x00" in value or not root.is_absolute():
        return {"status": "invalid_path"}
    exchange = Exchange(value)
    mechanism = _mechanism(value)
    explicit = bool(_overrides.get()) or credentials_configured()
    auth = {"direct_smb": _smb_auth_mode(), "windows_unc": "windows_session"}
    report = {"mechanism": mechanism, "explicit_smb_credentials": explicit, "smb_auth": auth.get(mechanism)}
    try:
        exchange._paths(exchange._root_path())
    except ACCESS_ERRORS as error:
        return {**report, "status": _access_code(error, "not_found")}

    modules = {}
    for folder, expected in KPI_SOURCES.items():
        try:
            directory = exchange.directory(folder)
            files = [
                path.name
                for path in exchange._paths(directory)
                if _export_name(path, ".json")
                and (expected is None or path.name.casefold() == expected.casefold())
            ]
        except ACCESS_ERRORS as error:
            modules[folder] = {"status": _access_code(error, "missing_subdirectory")}
            continue
        if not files:
            modules[folder] = {"status": "no_json"}
            continue
        failures = Counter()
        opened = 0
        for name in files:
            try:
                path = exchange._child(directory, name)
                if not stat.S_ISREG(exchange._stat(path).st_mode):
                    failures["not_regular_file"] += 1
                    continue
                with exchange._open(path) as handle:
                    if handle.read(1):
                        opened += 1
                    else:
                        failures["empty_file"] += 1
            except ACCESS_ERRORS as error:
                failures[_access_code(error, "file_disappeared")] += 1
        modules[folder] = {
            "status": "readable" if opened else "file_unreadable",
            "json_found": len(files),
            "opened": opened,
            "failures": dict(failures),
        }
    complete = all(result["status"] == "readable" for result in modules.values())
    return {**report, "status": "readable" if complete else "incomplete", "modules": modules}


def _identity(metadata):
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
        getattr(metadata, "st_chgtime_ns", None),
    )


@dataclass(frozen=True)
class Exchange:
    root: Path | str | None
    max_bytes: int = 80 * 1024 * 1024
    startup_error: str | None = None
    overrides: dict[str, str] = field(default_factory=dict, repr=False)
    override_loader: Callable[[], dict[str, str]] | None = field(default=None, repr=False)

    folder: str | None = None
    filename: str | None = None

    def snapshot(self):
        if self.override_loader is None:
            return self
        overrides = self.override_loader()
        startup_error = self.startup_error if overrides == self.overrides else None
        return replace(self, overrides=overrides, startup_error=startup_error, override_loader=None)

    @property
    def direct_smb(self):
        return self.root is not None and _direct_smb(self.root)

    def _root_path(self):
        if self.root is None:
            raise source_error("not_configured")
        if self.direct_smb:
            path = PureWindowsPath(self.root)
            if not path.is_absolute() or ".." in path.parts:
                raise ExchangeError("invalid_path", "Некорректный UNC-путь каталога обмена.")
            return path
        return Path(self.root).expanduser().resolve()

    def _child(self, parent, name):
        if name in {"", ".", ".."} or any(char in name for char in "/\\:\x00"):
            raise ExchangeError("unsafe_path", "Недопустимое имя в каталоге обмена.")
        path = parent / name
        if self.direct_smb:
            return path
        path = path.resolve()
        if path.parent != parent:
            raise ExchangeError("unsafe_path", "Файл или папка находится вне каталога обмена.")
        return path

    def _stat(self, path):
        if self.direct_smb:
            metadata = smbclient.stat(str(path), follow_symlinks=False, **_smb_options())
            if metadata.st_reparse_tag:
                raise ExchangeError("unsafe_path", "Перенаправленный файл или папка в каталоге обмена.")
            return metadata
        return path.stat()

    def _paths(self, path):
        if self.direct_smb:
            return [path / item.name for item in smbclient.scandir(str(path), **_smb_options())]
        return list(path.iterdir())

    def _open(self, path):
        if self.direct_smb:
            return smbclient.open_file(str(path), mode="rb", share_access="r", **_smb_options())
        return path.open("rb")

    def directory(self, module: str):
        path = self._child(self._root_path(), module) if module else self._root_path()
        if self.direct_smb:
            self._stat(path)
        return path

    def files(self, module: str, extension: str) -> list[str]:
        if self.folder is not None:
            module = self.folder
        if self.startup_error:
            raise source_error(self.startup_error)
        if self.root is not None and is_unc(self.root):
            return _remote(
                "files", self.root, module, extension, timeout=REMOTE_IO_TIMEOUT, overrides=self.overrides
            )[0]["files"]
        return self._files(module, extension)

    def _files(self, module, extension):
        try:
            return sorted(
                path.name
                for path in self._paths(self.directory(module))
                if _export_name(path, extension) and (self.direct_smb or path.is_file() or path.is_symlink())
            )
        except ACCESS_ERRORS as error:
            if isinstance(error, ExchangeError):
                raise
            if self.direct_smb:
                code = _access_code(error, "missing_directory")
            else:
                code = "missing_directory" if isinstance(error, FileNotFoundError) else "unavailable"
            raise source_error(code) from None

    def read_json(self, module):
        expected = self.filename or KPI_SOURCES[module]
        names = self.files(module, ".json")
        matches = [n for n in names if n.casefold() == expected.casefold()]
        if not matches:
            raise ExchangeError("missing_file", f"В папке обмена отсутствует {expected}.")
        if len(matches) > 1 and expected not in matches:
            raise ExchangeError("unsafe_path", "Найдено несколько файлов. Уточните регистр букв в имени.")
        return self.read(module, expected if expected in matches else matches[0])

    def file_metadata(self, module: str, name: str):
        if self.folder is not None:
            module = self.folder
        if self.root is not None and is_unc(self.root):
            return _remote(
                "metadata", self.root, module, name, timeout=REMOTE_IO_TIMEOUT, overrides=self.overrides
            )[0]["identity"]
        try:
            return self._file_metadata(module, name)
        except ExchangeError as error:
            log.warning("1C exchange operation=metadata code=%s error=%s", error.code, _error_details(error))
            raise

    def _file_metadata(self, module, name):
        try:
            if self.root is not None and (
                "\x00" in str(self.root)
                or (is_unc(self.root) and not PureWindowsPath(self.root).is_absolute())
            ):
                raise source_error("invalid_path")
            directory = self.directory(module)
            path = self._child(directory, name)
            if not self.direct_smb and (directory / name).is_symlink():
                raise source_error("unsafe_path")
            metadata = self._stat(path)
            if not stat.S_ISREG(metadata.st_mode):
                raise source_error("unsafe_path")
            return list(_identity(metadata))
        except ExchangeError:
            raise
        except ACCESS_ERRORS as error:
            raise _source_failure("metadata", error) from error

    def copy_file(self, module: str, name: str, target: Path, expected, *, timeout=900):
        if self.folder is not None:
            module = self.folder
        if self.root is not None and is_unc(self.root):
            return _remote(
                "copy_file",
                self.root,
                module,
                name,
                target,
                json.dumps(expected),
                timeout=timeout,
                overrides=self.overrides,
            )[0]
        try:
            return self._copy_file(module, name, target, expected)
        except ExchangeError as error:
            log.warning("1C exchange operation=copy_file code=%s error=%s", error.code, _error_details(error))
            raise

    def _copy_file(self, module, name, target, expected):
        before = self._file_metadata(module, name)
        if before != expected or not 0 < before[2] <= self.max_bytes:
            raise ExchangeError("unstable_file", "Источник изменился или превышает допустимый размер.")
        digest = sha256()
        count = 0
        try:
            path = self._child(self.directory(module), name)
            with self._open(path) as stream, Path(target).open("xb") as output:
                opened = list(_identity(os.fstat(stream.fileno()))) if not self.direct_smb else before
                if opened[:4] != before[:4]:
                    raise source_error("unstable_file")
                while block := stream.read(1024 * 1024):
                    count += len(block)
                    if count > before[2]:
                        raise source_error("unstable_file")
                    output.write(block)
                    digest.update(block)
                closed = list(_identity(os.fstat(stream.fileno()))) if not self.direct_smb else before
            if count != before[2] or opened != closed or self._file_metadata(module, name) != before:
                raise source_error("unstable_file")
        except ExchangeError:
            raise
        except ACCESS_ERRORS as error:
            if getattr(error, "filename", None) == os.fspath(target):
                raise source_error("copy_failed") from error
            raise _source_failure("copy_file", error) from error
        return {"bytes": count, "sha256": digest.hexdigest()}

    def read(self, module: str, name: str) -> Snapshot:
        if self.folder is not None:
            module = self.folder
        if self.startup_error:
            raise source_error(self.startup_error)
        if self.root is not None and is_unc(self.root):
            result, raw = _remote(
                "read",
                self.root,
                module,
                name,
                self.max_bytes,
                timeout=REMOTE_IO_TIMEOUT,
                overrides=self.overrides,
            )
            return Snapshot(name, raw, result["modified_ns"])
        return self._read(module, name)

    def _read(self, module, name):
        for attempt in range(3):
            try:
                path = self._child(self.directory(module), name)
                before = self._stat(path)
                if before.st_size > self.max_bytes:
                    raise ExchangeError("too_large", "Размер выгрузки превышает допустимый предел.")
                if not stat.S_ISREG(before.st_mode):
                    raise ExchangeError("unsafe_path", "Выгрузка должна быть обычным файлом.")
                with self._open(path) as stream:
                    if self.direct_smb:
                        raw = stream.read(self.max_bytes + 1)
                        opened, closed = before, self._stat(path)
                    else:
                        opened = os.fstat(stream.fileno())
                        raw = stream.read(self.max_bytes + 1)
                        closed = os.fstat(stream.fileno())
                after = self._stat(self._child(self.directory(module), name))
                if len(raw) > self.max_bytes:
                    raise ExchangeError("too_large", "Размер выгрузки превышает допустимый предел.")
                # SMB denies write/delete sharing on the open handle. Native descriptors
                # also verify file identity and metadata independently of the path.
                if (
                    len(raw) == after.st_size
                    and _identity(before) == _identity(after)
                    and _identity(opened) == _identity(closed)
                    and _identity(opened)[:4] == _identity(before)[:4]
                ):
                    return Snapshot(name, raw, after.st_mtime_ns)
            except (OSError, RuntimeError, SMBException, ValueError) as error:
                code = _access_code(error, "unstable_file")
                if self.direct_smb and code in {
                    "authentication_failed",
                    "permission_denied",
                    "dns_failure",
                    "network_unavailable",
                    "timeout",
                }:
                    raise source_error(code) from None
            if attempt < 2:
                sleep(0.05 * (attempt + 1))
        raise ExchangeError("unstable_file", "Файл недоступен или меняется. Повторите обновление данных.")


def _worker(operation, root, *args):
    raw = b""
    try:
        if operation == "probe":
            result = _probe_root(root)
        elif operation == "files":
            result = {"files": Exchange(root)._files(*args)}
        elif operation == "metadata":
            result = {"identity": Exchange(root)._file_metadata(*args)}
        elif operation == "copy_file":
            module, name, target, expected = args
            identity = json.loads(expected)
            result = Exchange(root, identity[2])._copy_file(module, name, target, identity)
        elif operation == "read":
            module, name, max_bytes = args
            snapshot = Exchange(root, int(max_bytes))._read(module, name)
            result, raw = {"modified_ns": snapshot.modified_ns}, snapshot.raw
        else:
            raise ValueError("Unknown exchange operation")
    except ACCESS_ERRORS as error:
        if operation in SOURCE_OPERATION_FAILURES:
            failure = _source_failure(operation, error)
            result = {
                "error": failure.code,
                "message": failure.message,
                "mechanism": _mechanism(root),
                "details": _error_details(error),
            }
        else:
            result = {
                "error": _access_code(error, "not_found"),
                "message": error.message
                if isinstance(error, ExchangeError)
                else "Не удалось прочитать источник 1С.",
            }
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=True).encode("ascii") + b"\n")
    sys.stdout.buffer.write(raw)


if __name__ == "__main__":
    _overrides.set(json.load(sys.stdin))
    _worker(*sys.argv[1:])
