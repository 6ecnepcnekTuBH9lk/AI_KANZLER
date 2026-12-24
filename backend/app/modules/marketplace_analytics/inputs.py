import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from app.modules.catalog_automation.service import ANALYTICS_SCHEDULES, context_for, job_context, same_context
from app.modules.product_matching.sources import raw_pages
from app.shared.models import Job
from sqlalchemy import and_, case, or_, select

from .adapters import lamoda_events, ozon_events, wb_events, yandex_events
from .domain import DAY, Window, moscow_day
from .market_reports import ClosureCurrency, market_report_events
from .ozon_accruals import accrual_components
from .price_snapshots import observations
from .stocks import lamoda_stocks, ozon_stocks, wb_stocks, yandex_stocks

SOURCES = {
    "wb-orders": ("order", "Заказы Wildberries"),
    "wb-sales": ("operational_sale", "Оперативные продажи и возвраты Wildberries"),
    "wb-finance": ("report_sale", "Детализация реализации Wildberries"),
    "wb-settlement": ("settlement", "Контрольные итоги Wildberries"),
    "wb-sales_funnel": ("funnel", "Воронка продаж Wildberries"),
    "ozon-fbo": ("order", "Отправления и заказы Ozon FBO"),
    "ozon-fbs": ("order", "Отправления и заказы Ozon FBS"),
    "ozon-returns": ("return_flow", "Логистические возвраты Ozon"),
    "ozon-finance": ("accrual", "Начисления Ozon"),
    "ozon-realization_daily": ("report_sale", "Ежедневная реализация Ozon"),
    "yandex-orders": ("order", "Заказы Яндекс Маркета"),
    "yandex-orders_report": ("operational", "Отчет по заказам Яндекс Маркета"),
    "yandex-realization": ("report_sale", "Реализация Яндекс Маркета"),
    "yandex-services": ("report_component", "Стоимость услуг Яндекс Маркета"),
    "yandex-payments": ("payment_transaction", "Транзакции Яндекс Маркета"),
    "yandex-analytics": ("funnel", "Воронка Яндекс Маркета"),
    "yandex-boost": ("boost", "Буст продаж Яндекс Маркета"),
    "yandex-returns": ("return_flow", "Возвратный поток Яндекс Маркета"),
    "lamoda-fbo-orders": ("order", "Заказы Lamoda FBO"),
    "lamoda-fbs-orders": ("order", "Заказы Lamoda FBS"),
    "lamoda-fbo-order_statuses": ("operational", "История статусов Lamoda FBO"),
    "lamoda-fbs-order_statuses": ("operational", "История статусов Lamoda FBS"),
    "lamoda-fbs-returns": ("return_flow", "Возвраты Lamoda FBS"),
    "lamoda-fbo-fbo_shipments": ("shipment", "Поставки Lamoda FBO"),
    "lamoda-fbs-fbs_transport": ("shipment", "Транспортные заявки Lamoda FBS"),
    "lamoda-fbs-fbs_pickups": ("shipment", "Заявки на забор Lamoda FBS"),
    "wb-stocks_wb": ("stock", "Остатки Wildberries"),
    "wb-stocks_seller": ("stock", "Остатки продавца Wildberries"),
    "ozon-stocks": ("stock", "Остатки Ozon"),
    "yandex-stocks_seller": ("stock", "Остатки продавца Яндекс Маркета"),
    "lamoda-fbo-stocks_market": ("stock", "Остатки Lamoda FBO"),
    "lamoda-fbs-stocks_seller": ("stock", "Остатки Lamoda FBS"),
    "wb-prices": ("price", "Опубликованные цены Wildberries"),
    "ozon-prices": ("price", "Опубликованные цены Ozon"),
    "yandex-prices": ("price", "Опубликованные цены Яндекс Маркета"),
    "lamoda-fbo-prices": ("price", "Опубликованные цены Lamoda FBO"),
    "lamoda-fbs-prices": ("price", "Опубликованные цены Lamoda FBS"),
    "yandex-promos": ("promotion", "Участие в акциях Яндекс Маркета"),
}
SNAPSHOT_KINDS = {"stock", "price", "promotion"}
INTERVAL_SOURCES = {"wb-sales_funnel", "yandex-boost"}
MARKET_ARCHIVES = {
    "yandex-realization",
    "yandex-orders_report",
    "yandex-services",
    "yandex-payments",
    "yandex-analytics",
    "yandex-returns",
    "yandex-boost",
}


def wb_archive_pages(path, expected_digest, decode):
    """Read WB envelopes with either compact or multiline upstream response bodies."""
    digest = sha256()
    with path.open("rb") as stream:
        first = stream.readline()
        if first.strip() != b"[":
            raise ValueError("Invalid Wildberries export header")
        digest.update(first)
        page = bytearray()
        for line in stream:
            digest.update(line)
            if line.startswith((b'{"parameters":', b'{"response":')) and page:
                serialized = page.rstrip()
                if not serialized.endswith(b","):
                    raise ValueError("Invalid Wildberries page separator")
                yield decode(serialized[:-1])
                page.clear()
            page.extend(line)
        remaining = page.rstrip()
        if not remaining.endswith(b"]") or digest.hexdigest() != expected_digest:
            raise ValueError("Invalid Wildberries export trailer or hash")
        if last := remaining[:-1].rstrip():
            yield decode(last)


@dataclass
class Input:
    key: str
    job: str
    options: dict
    path: Path
    digest: str
    size: int
    days: tuple[str, ...]
    observed: str = ""
    observed_at: str = ""
    reports: tuple = ()
    event_days: tuple[str, ...] | None = None
    currency_evidence: tuple[ClosureCurrency, ...] = ()
    market_partners: dict[tuple[str, str], str] = field(default_factory=dict)
    ozon_realization_currency: str = ""
    window_days: tuple[str, ...] = ()
    wb_order_currencies: dict[str, str] = field(default_factory=dict)
    business_currencies: dict[tuple[str, str], str] = field(default_factory=dict)

    def events(self):
        spec = ANALYTICS_SCHEDULES[self.key]
        accepted = set(self.days if self.event_days is None else self.event_days)
        if self.key in MARKET_ARCHIVES:
            if self.path.resolve() != self.path:
                raise ValueError("Unsafe report directory")
            yield from (event for event in market_report_events(self, spec.source) if event.day in accepted)
            return
        if self.path.resolve() != self.path or self.path.stat().st_size != self.size:
            raise ValueError("Input file has changed")
        if self.key == "ozon-finance":
            dictionary = {
                str(row["id"]): row["name"]
                for page in raw_pages(self.path, self.digest)
                for row in page["response"].get("accrual_types", ())
            }
            for page in raw_pages(
                self.path, self.digest, decode=lambda raw: json.loads(raw, parse_float=Decimal)
            ):
                body = page["response"]
                for row, event in zip(
                    body.get("accruals", ()), ozon_events(self, "finance", body), strict=True
                ):
                    if event.day in accepted:
                        yield event
                        yield from accrual_components(event, row, dictionary)
            return
        parser = wb_archive_pages if spec.connector == "wb" else raw_pages
        for page in parser(self.path, self.digest, decode=lambda raw: json.loads(raw, parse_float=Decimal)):
            body = page["response"]
            if spec.connector == "wb" and page.get("http_status") == 204 and body is None:
                body = []
            kind = SOURCES[self.key][0]
            if kind in {"price", "promotion"}:
                events = observations(self, spec.connector, (spec.model or "").upper(), page)
            elif self.observed:
                if spec.connector == "wb":
                    events = wb_stocks(self, spec.source, page)
                elif spec.connector == "ozon":
                    events = ozon_stocks(self, page)
                elif spec.connector == "yandex":
                    events = yandex_stocks(self, page)
                else:
                    events = lamoda_stocks(self, spec.model.upper(), page)
            elif self.key.startswith("wb-"):
                events = wb_events(self, spec.source, body)
            elif self.key.startswith("ozon-"):
                events = ozon_events(self, spec.source, body, page.get("parameters"))
            elif self.key.startswith("yandex-"):
                events = yandex_events(self, page["scope"], body)
            else:
                events = lamoda_events(spec.model.upper(), page["scope"], body, flow=spec.source)
            for event in events:
                if (event.source_day or event.day) in accepted and (
                    not event.source_day or event.day in (self.window_days or accepted)
                ):
                    yield event


def confirm_wb_order_currencies(inputs):
    # The statistics endpoint denominates its prices in the seller's currency.
    # Daily settlement reports establish that currency for the same account and day.
    currencies = defaultdict(set)
    for source in inputs:
        revision = source.options.get("_wb_revision")
        if source.key != "wb-settlement" or not revision:
            continue
        try:
            for event in source.events():
                if event.kind == "settlement":
                    currencies[revision, event.day].add(event.currency)
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            for day in source.days:
                currencies[revision, day].add("")
    for source in inputs:
        if source.key != "wb-orders":
            continue
        revision = source.options.get("_wb_revision")
        source.wb_order_currencies = {
            day: next(iter(values)) for (account, day), values in currencies.items()
            if account == revision and len(values) == 1 and "" not in values
        }


def source_window(meta):
    period = meta.get("period") or {}
    try:
        return Window(date.fromisoformat(period["start"]), date.fromisoformat(period["end"]))
    except (KeyError, TypeError, ValueError):
        return None


def report_index(directory, source, meta):
    filename = f"{source}.json"
    info = next((item for item in meta.get("files", ()) if item.get("filename") == filename), None)
    path = directory / filename
    if not info or path.resolve() != path:
        return ()
    try:
        with path.open("rb") as stream:
            raw = stream.read(8 * 1024**2 + 1)
        if len(raw) > 8 * 1024**2 or len(raw) != info["bytes"] or sha256(raw).hexdigest() != info["sha256"]:
            return ()
        index = json.loads(raw)
        if index.get("period") != meta.get("period"):
            return ()
        reports = tuple(index["reports"])
        if not all(
            report.get("state") == "empty"
            or (
                report.get("state") == "saved"
                and Path(report["filename"]).name == report["filename"]
                and artifact_size(directory / report["filename"], report["bytes"])
            )
            for report in reports
        ):
            return ()
        return reports
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return ()


def artifact_size(path, size):
    try:
        return type(size) is int and path.resolve() == path and path.is_file() and path.stat().st_size == size
    except OSError:
        return False


def archived_inputs(state, keys):
    """Complete existing archives of the current seller contexts, independent of the display window."""
    specs = {key: ANALYTICS_SCHEDULES[key] for key in keys}
    contexts = {key: context_for(state, spec, create=False) for key, spec in specs.items()}
    root = state.settings.data_dir.resolve() / "results"
    result = []
    with state.sessions() as db:
        jobs = db.scalars(select(Job).where(
            Job.module.in_(tuple({spec.module for spec in specs.values()})), Job.status == "completed",
            Job.options["kind"].as_string() == "download", Job.options["mode"].as_string() == "full",
        ).order_by(Job.finished_at, Job.id))
        for job in jobs:
            if UUID(job.id).hex != job.id or job.options.get("requested_campaign_ids"):
                continue
            for key, spec in specs.items():
                if spec.module != job.module or not contexts[key] or not same_context(spec, job, contexts[key]):
                    continue
                if spec.model and job.options.get("models") != [spec.model]:
                    continue
                meta = next((row for row in (job.result or {}).get("sources", ()) if row["source"] == spec.source), {})
                span = source_window(meta)
                if not span or meta.get("completeness") != "complete" or meta.get("status") not in {"ok", "empty"} or not meta.get("download"):
                    continue
                days = tuple(day.isoformat() for day in span.days())
                directory = root / job.id
                if key in MARKET_ARCHIVES:
                    reports = report_index(directory, spec.source, meta)
                    if reports:
                        result.append(Input(key, job.id, job.options, directory, sha256(json.dumps([r.get("sha256") for r in reports]).encode()).hexdigest(), meta.get("bytes", 0), days, reports=reports))
                else:
                    path = directory / f"{spec.source}.json"
                    digest, size = meta.get("sha256"), meta.get("bytes")
                    if isinstance(digest, str) and artifact_size(path, size):
                        result.append(Input(key, job.id, job.options, path, digest, size, days))
    return result


def archived_wb_originals(state, cutoff, references):
    """Reuse archived daily reports for requested SRIDs without extending analytical coverage."""
    spec = ANALYTICS_SCHEDULES["wb-finance"]
    context = context_for(state, spec, create=False)
    if not context or not references:
        return
    root = state.settings.data_dir.resolve() / "results"
    with state.sessions() as sessions:
        jobs = sessions.scalars(
            select(Job)
            .where(
                Job.module == spec.module,
                Job.status == "completed",
                Job.options["kind"].as_string() == "download",
                Job.options["mode"].as_string() == "full",
                Job.options["finance_period"].as_string() == "daily",
                Job.options["start"].as_string() < cutoff,
            )
            .execution_options(yield_per=16)
        )
        for job in jobs:
            if UUID(job.id).hex != job.id or not same_context(spec, job, context):
                continue
            source = next(
                (row for row in (job.result or {}).get("sources", ()) if row["source"] == "finance"), {}
            )
            if source.get("completeness") != "complete" or source.get("status") not in {"ok", "empty"}:
                continue
            path, check = root / job.id / "finance.json", source.get("sha256")
            if not isinstance(check, str) or not artifact_size(path, source.get("bytes")):
                continue
            match_source = Input(spec.key, job.id, job.options, path, check, source["bytes"], ())
            try:
                selected = [
                    event
                    for page in wb_archive_pages(
                        path, check, lambda raw: json.loads(raw, parse_float=Decimal)
                    )
                    for row in page["response"] or ()
                    if row.get("srid") in references and row.get("sellerOperName") == "Продажа"
                    for event in wb_events(match_source, "finance", [row])
                    if event.kind == "report_sale" and event.day < cutoff
                ]
            except (OSError, ValueError, KeyError, TypeError):
                continue
            yield from selected


def discover(state, window, control_jobs=None):
    """Resolve each day to the newest complete scoped API response."""
    specs = defaultdict(list)
    contexts = {}
    pinned = {}
    if control_jobs is not None:
        with state.sessions() as db:
            for key, identifier in control_jobs.items():
                if key in SOURCES and identifier:
                    job = db.get(Job, identifier)
                    if job and job.status == "completed":
                        pinned[key] = (job.id, job.options, job.finished_at)
    for key in SOURCES:
        spec = ANALYTICS_SCHEDULES[key]
        if control_jobs is not None and key not in pinned:
            continue
        contexts[key] = job_context(spec, pinned[key][1]) if key in pinned else context_for(state, spec, create=False)
        if contexts[key]:
            specs[spec.module].append(spec)
    if not specs:
        return []
    missing = {key: {day.isoformat() for day in window.days()} for key in contexts if contexts[key]}
    for key, days in missing.items():
        if SOURCES[key][0] in SNAPSHOT_KINDS:
            days.add((window.end + DAY).isoformat())
    root = state.settings.data_dir.resolve() / "results"
    candidates = []
    seen_intervals = defaultdict(set)
    has_intervals = bool(INTERVAL_SOURCES & missing.keys())
    with state.sessions() as db:
        jobs = db.scalars(
            select(Job)
            .where(
                Job.module.in_(tuple(specs)),
                Job.status == "completed",
                Job.options["kind"].as_string() == "download",
                Job.options["mode"].as_string() == "full",
                or_(
                    and_(
                        Job.options["end"].as_string() >= window.start.isoformat(),
                        Job.options["start"].as_string() <= window.end.isoformat(),
                    ),
                    Job.finished_at >= datetime.combine(window.start - DAY, datetime.min.time(), UTC),
                ),
            )
            .order_by(
                case((Job.id.in_({entry[0] for entry in pinned.values()}), 0), else_=1) if pinned else Job.finished_at.desc(),
                Job.finished_at.desc(), Job.id.desc(),
            )
            .execution_options(yield_per=32)
        )
        for job in jobs:
            if not has_intervals and not any(missing.values()):
                break
            if UUID(job.id).hex != job.id:
                continue
            sources = {row["source"]: row for row in (job.result or {}).get("sources", [])}
            for spec in specs[job.module]:
                interval_source = spec.key in INTERVAL_SOURCES
                if spec.key in pinned and job.id != pinned[spec.key][0] and (
                    (SOURCES[spec.key][0] not in SNAPSHOT_KINDS and not interval_source)
                    or job.finished_at > pinned[spec.key][2]
                ):
                    continue
                if (not missing[spec.key] and not interval_source) or not same_context(
                    spec, job, contexts[spec.key]
                ):
                    continue
                if job.options.get("requested_campaign_ids") or (
                    spec.model and spec.model not in job.options.get("models", ())
                ):
                    continue
                source = sources.get(spec.source, {})
                if source.get("completeness") != "complete" or source.get("status") not in {"ok", "empty"}:
                    continue
                if (
                    spec.model
                    and job.options.get("models") != [spec.model]
                    and spec.model.upper() not in source.get("models", ())
                ):
                    continue
                if spec.key == "wb-finance" and job.options.get("finance_period") not in {"daily", "weekly"}:
                    continue
                if spec.key == "wb-settlement" and job.options.get("finance_period") != "daily":
                    continue
                observed = None
                if SOURCES[spec.key][0] in SNAPSHOT_KINDS:
                    stamp = (
                        source.get("received_at")
                        or job.finished_at.replace(tzinfo=job.finished_at.tzinfo or UTC).isoformat()
                    )
                    observed = moscow_day(stamp)
                span = Window(observed, observed) if observed else source_window(source)
                if not span:
                    continue
                days = tuple(
                    sorted(
                        day
                        for day in missing[spec.key]
                        if span.start.isoformat() <= day <= span.end.isoformat()
                    )
                )
                if not days and not interval_source:
                    continue
                directory = root / job.id
                if spec.key in MARKET_ARCHIVES:
                    reports = report_index(directory, spec.source, source)
                    if not reports:
                        continue
                    event_days = None
                    if interval_source:
                        grouped = defaultdict(list)
                        for report in reports:
                            params = report.get("parameters") or {}
                            start, end = params.get("dateFrom"), params.get("dateTo")
                            if (
                                isinstance(start, str)
                                and isinstance(end, str)
                                and window.start.isoformat() <= start <= end <= window.end.isoformat()
                            ):
                                grouped[start, end].append(report)
                        ranges = set(grouped) - seen_intervals[spec.key]
                        if not ranges:
                            continue
                        reports = tuple(report for pair in sorted(ranges) for report in grouped[pair])
                        seen_intervals[spec.key].update(ranges)
                        event_days = tuple({end for _, end in ranges})
                        days = tuple(day for day in days if any(start <= day <= end for start, end in ranges))
                    digest = sha256(
                        json.dumps([report.get("sha256") for report in reports]).encode()
                    ).hexdigest()
                    candidates.append(
                        Input(
                            spec.key,
                            job.id,
                            job.options,
                            directory,
                            digest,
                            source.get("bytes", 0),
                            days,
                            reports=reports,
                            event_days=event_days,
                        )
                    )
                    missing[spec.key].difference_update(days)
                    continue
                path = directory / f"{spec.source}.json"
                digest, size = source.get("sha256"), source.get("bytes")
                if not isinstance(digest, str) or not source.get("download") or not artifact_size(path, size):
                    continue
                event_days = None
                if interval_source:
                    if (
                        not window.start <= span.start <= span.end <= window.end
                        or span in seen_intervals[spec.key]
                    ):
                        continue
                    seen_intervals[spec.key].add(span)
                    event_days = (span.end.isoformat(),)
                candidates.append(
                    Input(
                        spec.key,
                        job.id,
                        job.options,
                        path,
                        digest,
                        size,
                        days,
                        observed.isoformat() if observed else "",
                        stamp if observed else "",
                        event_days=event_days,
                        window_days=tuple(day.isoformat() for day in window.days()) if spec.key in {"ozon-fbo", "ozon-fbs"} else (),
                    )
                )
                missing[spec.key].difference_update(days)
    return candidates
