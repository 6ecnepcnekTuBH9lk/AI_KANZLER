import json
from contextlib import ExitStack
from datetime import UTC, date, datetime, timedelta
from decimal import localcontext
from functools import partial
from hashlib import sha256
from itertools import batched

from app.core.exceptions import BusinessError
from app.shared.export_names import report_day
from app.shared.models import MARKETPLACE_ANALYTICS_MODULE as MODULE
from app.shared.models import Job, Setting
from sqlalchemy import select

from .dependencies import MONTHLY, REQUIRED, classification, missing_days
from .domain import HistoricalCosts, Window, decimal, windows
from .inputs import (
    SOURCES,
    archived_inputs,
    archived_wb_originals,
    artifact_size,
    confirm_wb_order_currencies,
    discover,
)
from .lamoda_history import include_history, remember_events
from .market_reports import realized_partner_scopes
from .operational import (
    compare_yandex_closures,
    lamoda_operational,
    preserve_operational_basis,
    retain_yandex_operational,
    value_operational_costs,
    yandex_currency_evidence,
    yandex_operational,
)
from .ozon_costs import daily_controls, recover_returns, retain_movements
from .storage import Storage, published, refresh_daily_orders


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def digest(*values):
    return sha256(encode(values).encode()).hexdigest()


class PublicationBlocked(Exception):
    def __init__(self, missing):
        self.missing = missing


def blocked_result(missing, options):
    return (
        {
            "outcome": "blocked",
            "message": "Витрина не обновлена: отсутствуют обязательные данные.",
            "missing_sources": missing,
            "requested_day": options["today"],
        },
        {},
        None,
        None,
        [],
    )


def match_batch(events, matching, issues=None):
    keys = [
        [(row.scope.key, kind, value) for kind, value in row.identifiers if value.strip()] for row in events
    ]
    if matching is None:
        return [None] * len(events)
    hits = matching.resolve_external_identifiers_batch(value for variants in keys for value in variants)
    selections = []
    ambiguous = set()
    for variants in keys:
        found = [set(hits[value]) for value in variants if value in hits]
        common = set.intersection(*found) if found else set()
        if found and len(common) != 1:
            ambiguous.add(len(selections))
        selections.append(next(iter(common)) if len(common) == 1 else None)
    records = matching.get_mappings_batch(key for key in selections if key)
    mappings = [records.get(key) for key in selections]
    if issues is not None:
        for index, (event, record) in enumerate(zip(events, mappings, strict=True)):
            if event.kind not in {"report_sale", "report_return"} or (record or {}).get("mapping"):
                continue
            status = ((record or {}).get("decision") or {}).get("status")
            issues[event.scope.key, event.kind, event.key] = (
                "invalid_mapping"
                if index in ambiguous or status in {"stale", "conflict"}
                else "missing_mapping"
            )
    return mappings


def mapped_units(units, record, target, packages):
    package_ids = target.get("packages", ())
    if units is None or len(package_ids) != 1 or not (record or {}).get("decision", {}).get("quantity_valid"):
        return None
    numerator, denominator = packages.get(package_ids[0], (None, None))
    if numerator and denominator and numerator > 0 and denominator > 0:
        return numerator * units / denominator
    return None


def mapping_packages(master, targets):
    if master is None:
        return {}
    return {
        package: (decimal(numerator), decimal(denominator))
        for package, numerator, denominator in master.package_ratios(
            package for target in targets for package in target.get("packages", ())
        )
    }


def insert_events(db, source, matching, master, *, mapping_issues=None):
    for events in batched(source.events(), 500):
        mappings = match_batch(events, matching, mapping_issues)
        targets = [(record or {}).get("mapping") or {} for record in mappings]
        categories = (
            dict(master.item_categories(target["item"] for target in targets if target)) if master else {}
        )
        details = (
            {
                (row["item"], row["characteristic"]): row
                for row in master.matching_variants(
                    (target["item"], target["characteristic"]) for target in targets if target
                )
            }
            if master
            else {}
        )
        packages = mapping_packages(master, targets)
        for event, record, target in zip(events, mappings, targets, strict=True):
            product = (record or {}).get("product") or {}
            variant = details.get((target.get("item"), target.get("characteristic")), {})
            base_units = mapped_units(event.units, record, target, packages)
            listing = (
                target.get("item")
                or (record or {}).get("id")
                or digest(event.scope.key, event.identifiers, event.article, event.size)
            )
            order_key = digest(event.scope.key, event.order) if event.order else ""
            inserted = db.execute(
                "INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL) "
                "ON CONFLICT(scope,kind,operation) DO NOTHING",
                (
                    source.key,
                    event.scope.key,
                    event.day,
                    event.kind,
                    event.key,
                    order_key,
                    event.scope.market,
                    event.scope.model,
                    event.units,
                    str(event.amount) if event.amount is not None else None,
                    event.currency,
                    listing,
                    target.get("item", ""),
                    variant.get("code") or "",
                    variant.get("article") or event.article or product.get("article", ""),
                    variant.get("name") or event.name or product.get("name", ""),
                    variant.get("brand") or event.brand or product.get("brand", ""),
                    categories.get(target.get("item"), event.category or product.get("category", "")) or "",
                    variant.get("size") or event.size,
                    variant.get("collection") or "",
                    event.shop,
                    event.status,
                    event.original,
                    event.sale_day,
                    str(base_units) if base_units is not None else None,
                ),
            )
            if inserted.rowcount == 0:
                existing = db.execute(
                    "SELECT day,units,amount,currency,state,order_key FROM events WHERE scope=? AND kind=? AND operation=?",
                    (event.scope.key, event.kind, event.key),
                ).fetchone()
                if source.key in {"ozon-fbo", "ozon-fbs"}:
                    conflict = (
                        existing[0] != event.day or existing[1] != event.units or decimal(existing[2]) != event.amount
                        or existing[3] != event.currency or existing[4] != event.status or existing[5] != order_key
                    )
                else:
                    conflict = existing[0] == event.day and tuple(existing[1:4]) != (
                        event.units, str(event.amount) if event.amount is not None else None, event.currency
                    )
                if conflict:
                    raise ValueError("Conflicting copies of a source operation")


def preserve_sale_basis(
    db, scope, operation, reference, item, day, units, unit_cost, amount, master, revision
):
    return db.execute(
        "INSERT INTO sale_basis VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(scope,operation) DO NOTHING",
        (
            scope,
            operation,
            reference,
            item,
            day,
            units,
            str(unit_cost),
            str(amount),
            "RUB",
            master.version["id"],
            revision,
        ),
    ).rowcount


def preserve_wb_originals(db, events, matching, master, start):
    """Keep only required historical sale anchors, with the normal mapping and weighted cost."""
    requested = {
        (row["scope"], row["reference"]): row["first_return"]
        for row in db.execute(
            "SELECT scope,reference,min(day) first_return FROM events WHERE market='wb' AND kind='report_return' "
            "AND currency='RUB' AND reference<>'' GROUP BY scope,reference"
        )
    }
    grouped = {}
    for event in events:
        identity = (event.scope.key, event.original)
        if (
            event.kind == "report_sale"
            and event.scope.market == "wb"
            and event.currency == "RUB"
            and identity in requested
            and event.day < start
            and event.day <= requested[identity]
        ):
            grouped.setdefault(identity, set()).add(event)
    candidates = [next(iter(rows)) for rows in grouped.values() if len(rows) == 1]
    mappings = match_batch(candidates, matching)
    targets = [(mapping or {}).get("mapping") or {} for mapping in mappings]
    costs = HistoricalCosts(master.iter_item_costs(target["item"] for target in targets if target))
    packages = mapping_packages(master, targets)
    count = 0
    for event, mapping, target in zip(candidates, mappings, targets, strict=True):
        if not target or not event.sale_day or not event.units or event.amount is None:
            continue
        units = mapped_units(event.units, mapping, target, packages)
        cost = costs.get(target["item"], date.fromisoformat(event.sale_day))
        if units is not None and cost is not None:
            count += preserve_sale_basis(
                db,
                event.scope.key,
                event.key,
                event.original,
                target["item"],
                event.sale_day,
                event.units,
                cost * units / event.units,
                event.amount,
                master,
                matching.revision,
            )
    return count


def link_costs(db, master, revision):
    costable = (
        "kind='report_sale' AND currency='RUB' AND item<>'' AND base_units IS NOT NULL AND sale_day<>''"
    )
    items = (row[0] for row in db.execute(f"SELECT DISTINCT item FROM events WHERE {costable}"))
    costs = HistoricalCosts(master.iter_item_costs(items))
    for row in db.execute(f"SELECT * FROM events WHERE {costable}"):
        unit = costs.get(row["item"], date.fromisoformat(row["sale_day"]))
        if unit is None or not row["reference"] or row["amount"] is None:
            continue
        per_market_unit = unit * decimal(row["base_units"]) / row["units"]
        preserve_sale_basis(
            db,
            row["scope"],
            row["operation"],
            row["reference"],
            row["item"],
            row["sale_day"],
            row["units"],
            per_market_unit,
            row["amount"],
            master,
            revision,
        )
    db.execute(
        "UPDATE events AS e SET book_cost=(SELECT unit_cost FROM sale_basis AS s "
        "WHERE s.scope=e.scope AND s.operation=e.operation AND s.units=e.units AND s.item=e.item "
        "AND s.currency=e.currency) WHERE e.kind='report_sale'"
    )
    for row in db.execute(
        "SELECT * FROM events WHERE kind='report_return' AND units>0 AND reference<>'' ORDER BY day,operation"
    ):
        matches = db.execute(
            "SELECT * FROM sale_basis WHERE scope=? AND reference=? AND currency=? AND day<=? LIMIT 2",
            (row["scope"], row["reference"], row["currency"], row["day"]),
        ).fetchall()
        if len(matches) != 1 or (row["item"] and matches[0]["item"] != row["item"]):
            continue
        sale = matches[0]
        if db.execute(
            "SELECT 1 FROM events WHERE scope=? AND kind='report_sale' AND reference=? AND currency=? "
            "AND operation<>? AND day<=? LIMIT 1",
            (row["scope"], row["reference"], row["currency"], sale["operation"], row["day"]),
        ).fetchone():
            continue
        prior = db.execute(
            "SELECT sale_operation,units FROM return_basis WHERE scope=? AND operation=?",
            (row["scope"], row["operation"]),
        ).fetchone()
        if prior and tuple(prior) != (sale["operation"], row["units"]):
            continue
        consumed = db.execute(
            "SELECT coalesce(sum(units),0) FROM return_basis WHERE scope=? AND sale_operation=? AND operation<>?",
            (row["scope"], sale["operation"], row["operation"]),
        ).fetchone()[0]
        if consumed + row["units"] > sale["units"]:
            continue
        db.execute(
            "INSERT INTO return_basis VALUES(?,?,?,?) ON CONFLICT(scope,operation) DO NOTHING",
            (row["scope"], row["operation"], sale["operation"], row["units"]),
        )
        db.execute(
            "UPDATE events SET book_cost=? WHERE scope=? AND kind='report_return' AND operation=?",
            (str(decimal(sale["unit_cost"]) * row["units"]), row["scope"], row["operation"]),
        )
    # Historical sales record a single marketplace unit cost, while the event carries its total.
    for row in db.execute(
        "SELECT scope,operation,units,book_cost FROM events WHERE kind='report_sale' AND book_cost IS NOT NULL"
    ):
        db.execute(
            "UPDATE events SET book_cost=? WHERE scope=? AND kind='report_sale' AND operation=?",
            (str(decimal(row["book_cost"]) * row["units"]), row["scope"], row["operation"]),
        )
    # The Ozon daily report aggregates sales by SKU and recognition day without an original posting ID.
    # Value the confirmed sale quantity, but do not manufacture a historical return link.
    for row in db.execute(
        f"SELECT * FROM events WHERE {costable} AND source='ozon-realization_daily' AND reference='' AND amount IS NOT NULL"
    ):
        unit = costs.get(row["item"], date.fromisoformat(row["sale_day"]))
        if unit is not None:
            db.execute(
                "UPDATE events SET book_cost=? WHERE scope=? AND operation=? AND kind='report_sale'",
                (str(unit * decimal(row["base_units"])), row["scope"], row["operation"]),
            )


class AnalyticsService:
    def __init__(self, state):
        self.state = state
        self.storage = Storage(state.settings.data_dir)
        from .view_cache import ViewCache

        self.views = ViewCache(self.storage)

    def recover_publication(self):
        from app.modules.catalog_automation.cycles import record_cycle

        with self.storage.snapshot() as db:
            publication = published(db)
        if not publication or "input_jobs" not in publication:
            return
        with self.state.sessions.begin() as db:
            job = db.get(Job, publication["id"])
            if (
                job
                and job.status == "failed"
                and not job.result
                and job.options.get("batch") == publication.get("batch")
            ):
                job.status = "completed"
                job.progress = 100
                job.message = "Публикация восстановлена после перезапуска."
                job.result = {"outcome": "complete", "message": job.message, "publication": publication}
                if (job.error or {}).get("execution"):
                    job.result = {**job.result, "_execution": job.error["execution"]}
                job.finished_at = datetime.fromisoformat(publication["published_at"])
                job.error = None
                record_cycle(db, job)

    def resume_manual(self):
        """Recover an interrupted local refresh. Cycles own their own retry policy."""
        with self.state.sessions() as db:
            job = db.scalar(
                select(Job).where(Job.module == MODULE).order_by(Job.created_at.desc(), Job.id.desc()).limit(1)
            )
            if not job or job.status != "failed" or not (job.error or {}).get("interrupted"):
                return
            if job.options.get("trigger") != "manual" or job.options.get("today") != report_day().isoformat():
                return
        try:
            self.submit()
        except BusinessError:
            # A frozen cycle has priority and will publish its own inputs.
            return

    def active(self, db):
        return db.scalar(
            select(Job)
            .where(Job.module == MODULE, Job.status.in_(("queued", "running")))
            .order_by(Job.created_at.desc(), Job.id.desc())
            .limit(1)
        )

    def submit(
        self,
        *,
        today=None,
        trigger="manual",
        batch=None,
        historical_sales=(),
        closure_evidence=(),
        market_partners=None,
        cycle_sources=None,
        failed_sources=None,
        cycle_state=None,
        control_jobs=None,
        control_claim=None,
        identifier=None,
    ):
        from app.modules.catalog_automation.cycles import record_cycle
        from app.modules.catalog_automation.service import ALL_SCHEDULES, SETTINGS_KEY

        today = today or report_day()
        previous, current = windows(today)
        if control_jobs:
            from app.modules.catalog_automation.control import verify_control_archives

            invalid = verify_control_archives(self.state, control_jobs, today, allow_covering=trigger == "automatic")
            if invalid:
                if trigger == "control_rebuild":
                    raise BusinessError("Не прошла проверка сохраненных источников: " + ", ".join(sorted(invalid)))
                failed_sources = set(failed_sources or ()) | invalid
                control_jobs = {key: None if key in invalid else job for key, job in control_jobs.items()}
        inputs = discover(self.state, Window(previous.start, current.end), control_jobs=control_jobs)
        for source in inputs:
            if source.key.startswith("yandex-"):
                source.currency_evidence = closure_evidence
                source.market_partners = market_partners or {}
        identifiers = sorted({source.job for source in inputs})
        if cycle_sources is None:
            with self.state.sessions() as db:
                setting = db.get(Setting, SETTINGS_KEY)
                cycle_sources = sorted(
                    key for key, row in (setting.value if setting else {}).items() if key in ALL_SCHEDULES and row.get("enabled")
                )
        failures = set(failed_sources or ())
        if control_jobs:
            failures.update(
                key
                for key, job in control_jobs.items()
                if key in SOURCES and key not in MONTHLY and job and job not in identifiers
            )
        options = {
            "today": today.isoformat(),
            "trigger": trigger,
            "batch": batch,
            "_input_jobs": identifiers,
            "cycle_sources": sorted(cycle_sources),
            "failed_sources": sorted(failures),
            "cycle_state": cycle_state or {},
        }
        if control_jobs is not None:
            options["control_jobs"] = control_jobs
        if trigger == "control" or control_claim is not None:
            options["control_cycle"] = batch

        def claim(db, _identifier):
            existing = set(
                db.scalars(select(Job.id).where(Job.id.in_(identifiers), Job.status == "completed"))
            )
            if existing != set(identifiers):
                raise BusinessError("Состав исходных выгрузок изменился. Повторите сборку витрины.")
            if any(
                (
                    not source.path.is_dir()
                    or any(
                        not artifact_size(source.path / report["filename"], report["bytes"])
                        for report in source.reports
                        if report.get("state") == "saved"
                    )
                )
                if source.reports
                else not artifact_size(source.path, source.size)
                for source in inputs
            ):
                raise BusinessError("Исходные файлы изменились. Повторите сборку витрины.")
            if control_claim:
                control_claim(db, _identifier)

        return self.state.jobs.submit(
            MODULE,
            [],
            options,
            identifier=identifier,
            deduplicate=True,
            max_active=1,
            runner=partial(self.run, inputs=inputs, historical_sales=historical_sales),
            claim=claim,
            on_terminal=record_cycle if trigger == "automatic" else None,
        )

    def refresh_after_downloads(self, at, setting_key):
        from app.modules.catalog_automation.service import ALL_SCHEDULES, WINDOW, ZONE, instant, slot_day

        today = report_day(at)
        with self.state.sessions() as db:
            setting = db.get(Setting, setting_key)
            if not setting or self.active(db):
                return
            enabled = {
                key: row for key, row in setting.value.items() if key in ALL_SCHEDULES and row.get("enabled")
            }
            cycle = max(
                (
                    max(filter(None, (slot_day(row.get("slot")), slot_day(row.get("evaluated_slot")))))
                    for row in enabled.values()
                    if (row.get("slot") or row.get("evaluated_slot"))
                    and row.get("state") in {"completed", "failed", "unavailable"}
                ),
                default=today,
            )
            if not today - timedelta(days=1) <= cycle <= today:
                return
            schedules = {
                key: row
                for key, row in enabled.items()
                if slot_day(row.get("slot")) == cycle or (slot_day(row.get("first_at")) or cycle) <= cycle
            }
            if not schedules or any(row.get("job") or row.get("retry_at") for row in schedules.values()):
                return
            if any(
                slot_day(row.get("slot")) != cycle
                and not (
                    slot_day(row.get("evaluated_slot")) == cycle
                    and row.get("state") in {"failed", "unavailable"}
                )
                for row in schedules.values()
            ):
                return
            sources = sorted(
                {
                    row["last_success_job"]
                    for row in schedules.values()
                    if row.get("last_success_job")
                    and slot_day(row.get("slot")) == cycle
                    and row.get("state") == "completed"
                }
            )
            # The old version used another batch hash. A completed daily publication is
            # still final after an upgrade unless a newer successful source appeared.
            previous = db.scalar(
                select(Job)
                .where(
                    Job.module == MODULE,
                    Job.status == "completed",
                    Job.options["trigger"].as_string() == "automatic",
                    Job.options["today"].as_string() == cycle.isoformat(),
                )
                .order_by(Job.finished_at.desc())
                .limit(1)
            )
            if (
                previous
                and "cycle_sources" not in previous.options
                and all(
                    not row.get("last_success_at")
                    or instant(row["last_success_at"]) <= instant(previous.finished_at)
                    for row in schedules.values()
                )
            ):
                return
            failed = sorted(
                key
                for key, row in schedules.items()
                if row.get("state") != "completed" or slot_day(row.get("slot")) != cycle
            )
            # Use the original day identifier so existing publications keep their identity.
            batch = digest(
                instant(datetime.combine(cycle, WINDOW, ZONE)).isoformat(), sources, failed, sorted(schedules)
            )
            attempts = db.execute(
                select(Job.status, Job.finished_at, Job.result)
                .where(Job.module == MODULE, Job.options["batch"].as_string() == batch)
                .order_by(Job.finished_at.desc(), Job.id.desc())
                .limit(3)
            ).all()
            if (
                any(
                    job.status == "completed" or (job.result or {}).get("outcome") == "blocked"
                    for job in attempts
                )
                or len(attempts) >= 3
            ):
                return
            latest = attempts[0].finished_at if attempts else None
            if latest is not None and at < latest.replace(tzinfo=latest.tzinfo or UTC) + timedelta(
                minutes=30 * len(attempts)
            ):
                return
        try:
            self.submit(
                today=cycle,
                trigger="automatic",
                batch=batch,
                cycle_sources=sorted(schedules),
                failed_sources=failed,
                cycle_state={
                    key: {name: row.get(name) for name in ("state", "slot", "last_success_job", "error")}
                    for key, row in schedules.items()
                },
            )
        except BusinessError:
            # A manual build can win admission between the check and submission.
            pass

    def run(self, _files, options, directory, progress, _sessions, *, inputs, historical_sales=()):
        previous, current = windows(date.fromisoformat(options["today"]))
        days = tuple(day.isoformat() for day in Window(previous.start, current.end).days())
        required = options.get("cycle_sources", ())
        failed = set(options.get("failed_sources", ()))
        unavailable = {key: ["cycle_failed"] for key in failed & REQUIRED}
        unavailable.update(
            missing_days({(source.key, day) for source in inputs for day in source.days}, required, days)
        )
        if unavailable:
            result = blocked_result(unavailable, options)
            with self.storage.snapshot() as db:
                result[0]["retained_publication"] = published(db)
            return result
        try:
            matcher = self.state.matching
            if matcher:
                progress(2, "Проверяем справочник 1С и сопоставления")
                preparation = matcher.check("automatic", inline_operation=directory.name)
                if preparation["state"] in {"busy", "failed"}:
                    raise BusinessError("Проверьте состояние справочника 1С и сопоставлений. Обновление не завершено.")
                options = {**options, "matching_check": preparation}
            return self.publish(options, directory, progress, inputs, historical_sales, days)
        except PublicationBlocked as error:
            result = blocked_result(error.missing, options)
            with self.storage.snapshot() as db:
                result[0]["retained_publication"] = published(db)
            return result

    def publish(self, options, directory, progress, inputs, historical_sales, days, *, history=None):
        previous, current = windows(date.fromisoformat(options["today"]))
        progress(5, "Проверяем полноту выгрузок API.")
        if not inputs:
            raise BusinessError("За выбранные 14 дней нет полных выгрузок для аналитики.")
        if history is None:
            history = archived_inputs(self.state, {
                "ozon-finance", "yandex-realization", "lamoda-fbo-orders", "lamoda-fbs-orders",
                "lamoda-fbo-order_statuses", "lamoda-fbs-order_statuses",
            })
        market_partners = realized_partner_scopes([*history, *inputs])
        confirm_wb_order_currencies(inputs)
        business_currencies = yandex_currency_evidence(inputs)
        for source in inputs:
            if source.key.startswith("yandex-"):
                source.market_partners = {**market_partners, **source.market_partners}
                source.business_currencies = business_currencies
        matcher = self.state.matching
        preparation = options.get("matching_check")
        with ExitStack() as stack, localcontext(prec=48):
            master = matching = None
            active = matcher.master.get_active_version() if matcher else None
            if active:
                master = stack.enter_context(matcher.master.snapshot(active["id"]))
                matching = stack.enter_context(
                    matcher.registry.snapshot(
                        active_master=active["id"], unavailable_scopes=matcher.current_unavailable_scopes()
                    )
                )
            db = stack.enter_context(self.storage.snapshot(write=True))
            existing = published(db)
            if existing and existing["current"]["end"] > current.end.isoformat():
                raise BusinessError("Уже опубликован более свежий аналитический период.")
            remember_events(db, db, existing)
            preserve_operational_basis(db)
            db.execute("DELETE FROM events")
            db.execute("DELETE FROM coverage")
            db.execute("DELETE FROM stock_observations")
            failures = set(options.get("failed_sources", ()))
            for index, source in enumerate(inputs):
                progress(10 + index * 60 // len(inputs), "Нормализуем операции маркетплейсов.")
                db.execute("SAVEPOINT ingest")
                try:
                    insert_events(db, source, matching, master)
                except (OSError, ValueError, TypeError, KeyError, IndexError):
                    db.execute("ROLLBACK TO ingest")
                    if source.key in REQUIRED and source.key in options.get("cycle_sources", ()):
                        raise PublicationBlocked({source.key: ["invalid_artifact"]}) from None
                    if SOURCES[source.key][0] == "order":
                        raise BusinessError(
                            f"Выгрузка не прошла проверку: {SOURCES[source.key][1]}."
                        ) from None
                    failures.add(source.key)
                    continue
                finally:
                    db.execute("RELEASE ingest")
                db.executemany(
                    "INSERT INTO coverage VALUES(?,?,?,?)",
                    ((source.key, day, source.job, source.digest) for day in source.days),
                )
                if source.observed:
                    db.execute(
                        "INSERT INTO stock_observations VALUES(?,?,?)",
                        (source.key, source.observed, source.observed_at),
                    )
            if not db.execute("SELECT 1 FROM coverage LIMIT 1").fetchone():
                raise BusinessError("Выгрузки за период не прошли проверку.")
            coverage = {(row[0], row[1]) for row in db.execute("SELECT source,day FROM coverage")}
            if missing := missing_days(coverage, options.get("cycle_sources", ()), days):
                raise PublicationBlocked(missing)
            available = [source for source in inputs if source.key not in failures]
            archived = {(source.key, source.job) for source in history}
            all_sources = [*history, *(source for source in available if (source.key, source.job) not in archived)]
            retain_movements(db, all_sources)
            daily_controls(db, available)
            for source in [*yandex_operational(available), *lamoda_operational(all_sources, days)]:
                insert_events(db, source, matching, master)
            include_history(db, days)
            # Missing optional sources are visible even when no artifact reached normalization.
            failures.update(
                key
                for key in options.get("cycle_sources", ())
                if key in SOURCES and key not in MONTHLY and not any(source == key for source, _ in coverage)
            )
            if master:
                progress(75, "Проверяем исторические связи и себестоимость.")
                cutoff = previous.start.isoformat()
                wanted = {
                    row[0]
                    for row in db.execute(
                        "SELECT DISTINCT e.reference FROM events e WHERE e.market='wb' AND e.kind='report_return' "
                        "AND e.currency='RUB' AND e.reference<>'' "
                        "AND NOT EXISTS(SELECT 1 FROM events s WHERE s.kind='report_sale' "
                        "AND s.scope=e.scope AND s.reference=e.reference AND s.currency=e.currency AND s.day<=e.day) "
                        "AND NOT EXISTS(SELECT 1 FROM sale_basis b WHERE b.scope=e.scope AND b.reference=e.reference "
                        "AND b.currency=e.currency AND b.day<=e.day)"
                    )
                }
                preserve_wb_originals(
                    db,
                    (*archived_wb_originals(self.state, cutoff, wanted), *historical_sales),
                    matching,
                    master,
                    cutoff,
                )
                link_costs(db, master, matching.revision)
                recover_returns(db, available, master, matching.revision)
                value_operational_costs(db, master)
                preserve_operational_basis(db)
            retain_yandex_operational(db)
            compare_yandex_closures(db, all_sources)
            progress(85, "Формируем дневные итоги витрины.")
            refresh_daily_orders(db)
            meta = {
                "id": directory.name,
                "published_at": datetime.now(UTC).isoformat(),
                "previous": previous.payload(),
                "current": current.payload(),
                "master_version": active["id"] if active else None,
                "mapping_revision": matching.revision if matching else None,
                "matching_check": preparation,
                "master_formed_at": active.get("formed_at") if active else None,
                "batch": options.get("batch"),
                "source_failures": sorted(failures),
                "source_dependencies": {key: classification(key) for key in options.get("cycle_sources", ())},
                "input_jobs": options.get("_input_jobs", ()),
                "ozon_order_method": "postings_v1",
                "wb_order_method": "seller_price_v1",
            }
            from .finance import FINANCIAL_AREAS, report_finance
            from .queries import Filters, filter_options, metrics

            meta["filter_options"] = filter_options(db)

            def summary(market, span):
                filters = Filters(market=market)
                finance = report_finance(db, filters, span, include_details=False)
                orders = metrics(db, filters, span, coverage)
                return {
                    **{
                        key: finance.get(key)
                        for key in (
                            "state",
                            "covered_days",
                            "required_days",
                            "valued_lines",
                            "goods_lines",
                            "gross_sales",
                            "refunds",
                            "net_sales",
                            "cost",
                            "mup",
                            "gross_profit",
                            "expenses",
                            "profit",
                            "ros",
                            "payout",
                            "reasons",
                            "basis",
                            "evaluated",
                            "ozon_reconciliation",
                        )
                    },
                    **{
                        key: orders.get(key)
                        for key in ("order_units", "order_amount", "lines", "mapped", "coverage", "expected")
                    },
                }

            meta["metric_summary"] = json.loads(
                json.dumps(
                    {
                        market: {"current": summary(market, current), "previous": summary(market, previous)}
                        for market in FINANCIAL_AREAS
                    },
                    default=str,
                )
            )
            db.execute("INSERT OR REPLACE INTO publication VALUES(1,?)", (encode(meta),))
            progress(96, "Готовим стандартные представления аналитики")
            self.views.prepare(db, meta, matcher.master if matcher else None)
        self.views.published(meta)
        return (
            {"outcome": "complete", "message": "Аналитическая витрина обновлена.", "publication": meta},
            {},
            None,
            None,
            [],
        )
