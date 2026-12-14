from contextlib import contextmanager
from errno import EDQUOT, ENOSPC
from shutil import disk_usage
from threading import Lock

from app.shared.marketplaces.wildberries.client import WildberriesError
from app.shared.marketplaces.wildberries.limits import mib_text


def storage_error(error, code, message):
    if error.errno in (ENOSPC, EDQUOT):
        return WildberriesError(
            "disk_space", message=f"{message} На диске недостаточно места или исчерпана квота."
        )
    return WildberriesError(code, message=message)


class ExportPool:
    def __init__(self, active_bytes, disk_reserve_bytes):
        self.active_bytes = active_bytes
        self.disk_reserve_bytes = disk_reserve_bytes
        self.used = 0
        self.lock = Lock()


class ExportStorage:
    """Share the disk checks and active byte accounting across marketplace jobs."""

    def __init__(self, limits, pool=None):
        self.limits = limits
        self.pool = pool or ExportPool(limits.active_bytes, limits.disk_reserve_bytes)

    @contextmanager
    def operation(self):
        operation = ExportBudget(self)
        try:
            yield operation
        finally:
            with self.pool.lock:
                self.pool.used -= operation.bytes


class ExportBudget:
    def __init__(self, storage):
        self.storage = storage
        self.bytes = 0

    @contextmanager
    def add_page(self, folder, source_bytes, extra_bytes):
        storage = self.storage
        limits = storage.limits
        pool = storage.pool
        with pool.lock:
            for code, label, projected, maximum in (
                ("source_size", "источника", source_bytes, limits.source_bytes),
                ("job_size", "операции", self.bytes + extra_bytes, limits.job_bytes),
                (
                    "active_size",
                    "активных операций маркетплейсов",
                    pool.used + extra_bytes,
                    pool.active_bytes,
                ),
            ):
                if projected > maximum:
                    raise WildberriesError(
                        code,
                        message=f"Объем {label} превысил бы {mib_text(maximum)}.",
                        limit_bytes=maximum,
                        projected_bytes=projected,
                    )
            free = disk_usage(folder).free
            reserve = pool.disk_reserve_bytes
            if free < extra_bytes + reserve:
                raise WildberriesError(
                    "disk_space",
                    message=f"Недостаточно места на диске. Свободно {mib_text(free)}, резерв {mib_text(reserve)}.",
                    free_bytes=free,
                    reserve_bytes=reserve,
                    required_bytes=extra_bytes,
                )
            yield
            self.bytes += extra_bytes
            pool.used += extra_bytes
