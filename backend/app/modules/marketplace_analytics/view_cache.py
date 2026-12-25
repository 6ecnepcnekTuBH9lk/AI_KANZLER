"""Disposable responses. The authoritative publication is always read in a WAL snapshot."""

import json
import logging
import os
import sys
from collections import OrderedDict
from concurrent.futures import Future
from decimal import Context, localcontext
from hashlib import sha256
from tempfile import NamedTemporaryFile
from threading import BoundedSemaphore, Lock

from fastapi.encoders import jsonable_encoder
from starlette.responses import JSONResponse

from .finance import reuse_reports
from .queries import Filters, snapshot

STANDARD = ("finance", "overview", "extended", "assortment", "filters")
FORMAT = "views-v1"
MB = 1024 * 1024
log = logging.getLogger(__name__)


class SharedCache:
    """Byte-limited LRU with one producer per key. Failed computations are never cached."""

    def __init__(self, budget, size=len, limit=128):
        self.budget = budget
        self.size = size
        self.limit = limit
        self.entries = OrderedDict()
        self.pending = {}
        self.lock = Lock()
        self.used = 0
        self.version = None

    def get_or_build(self, key, build):
        with self.lock:
            if key in self.entries:
                self.entries.move_to_end(key)
                return self.entries[key][0]
            observed = self.version
            future = self.pending.get(key)
            leader = future is None
            if leader:
                future = self.pending[key] = Future()
        if not leader:
            return future.result()
        try:
            value = build()
            weight = self.size(value)
            with self.lock:
                if weight <= self.budget and (observed == self.version or key[:2] == self.version):
                    while self.entries and (self.used + weight > self.budget or len(self.entries) >= self.limit):
                        self.used -= self.entries.popitem(last=False)[1][1]
                    self.entries[key] = value, weight
                    self.used += weight
            future.set_result(value)
            return value
        except BaseException as error:
            future.set_exception(error)
            raise
        finally:
            with self.lock:
                del self.pending[key]

    def retain(self, version):
        with self.lock:
            self.version = version
            for key in list(self.entries):
                if key[:2] != version:
                    self.used -= self.entries.pop(key)[1]


def row_size(value):
    if isinstance(value, dict):
        return sys.getsizeof(value) + sum(row_size(k) + row_size(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return sys.getsizeof(value) + sum(map(row_size, value))
    return sys.getsizeof(value)


def version(meta):
    return meta.get("id"), meta["published_at"]


def canonical(filters, tab):
    params = filters.model_dump(mode="json", exclude_defaults=True)
    if tab == "assortment" and filters.sort == "units" and filters.direction == "desc":
        params.pop("direction", None)
    return tuple(sorted(params.items()))


class ViewCache:
    def __init__(self, storage):
        self.directory = storage.path.parent / FORMAT
        self.responses = SharedCache(32 * MB)
        self.rows = SharedCache(64 * MB, row_size, 12)
        self.slots = BoundedSemaphore(3)

    def path(self, meta, tab):
        identity = json.dumps(version(meta)).encode()
        return self.directory / f"{sha256(identity).hexdigest()}-{tab}.cache"

    def load(self, path):
        if self.directory.resolve() != self.directory:
            return None
        try:
            if path.is_symlink() or path.stat().st_size > 16 * MB + 64:
                return None
            content = path.read_bytes()
            body = content[64:]
            if sha256(path.name.encode() + body).hexdigest().encode() == content[:64]:
                return body
        except OSError:
            pass
        return None

    def store(self, path, body):
        if len(body) > 16 * MB:
            return
        self.directory.mkdir(exist_ok=True)
        if self.directory.resolve() != self.directory:
            raise OSError("Unsafe view directory")
        checksum = sha256(path.name.encode() + body).hexdigest().encode()
        with NamedTemporaryFile(dir=self.directory, delete_on_close=False) as temp:
            temp.write(checksum + body)
            temp.close()
            os.replace(temp.name, path)

    def render(self, db, meta, filters, tab, required, master, *, preparing=False):
        params = canonical(filters, tab)
        dependencies = () if "source_dependencies" in meta else tuple(sorted(required))
        key = (*version(meta), tab, params, dependencies)
        standard = not params and not dependencies and tab in STANDARD
        path = self.path(meta, tab) if standard else None

        def compute():
            if path and not preparing and (saved := self.load(path)):
                return saved
            # A build runs under precision 48. Use the normal request context for display calculations.
            with self.slots, localcontext(Context(prec=28)):
                result = snapshot(db, filters, tab, master=master, required_sources=required,
                                  assortment_cache=None if preparing else self.rows)
                body = JSONResponse(jsonable_encoder(result)).body
            if path:
                try:
                    self.store(path, body)
                except OSError:
                    log.warning("Cannot save derived analytics response for %s", tab)
            return body

        return compute() if preparing else self.responses.get_or_build(key, compute)

    def prepare(self, db, meta, master):
        with reuse_reports():
            for tab in STANDARD:
                self.render(db, meta, Filters(), tab, (), master, preparing=True)

    def published(self, meta):
        try:
            self._prune(meta)
        except OSError:
            log.warning("Cannot prune derived analytics views")

    def _prune(self, meta):
        self.responses.retain(version(meta))
        self.rows.retain(version(meta))
        if self.directory.resolve() != self.directory:
            return
        keep = {self.path(meta, tab) for tab in STANDARD}
        for tab in STANDARD:
            for path in self.directory.glob(f"{'?' * 64}-{tab}.cache"):
                if path not in keep:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        log.warning("Cannot prune derived analytics response")
