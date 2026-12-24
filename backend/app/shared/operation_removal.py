"""Validate ownership under the job admission lock before removing any persistent result."""

import logging
import re
import sqlite3
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from itertools import batched
from pathlib import Path
from shutil import rmtree

from app.core import jobs
from app.core.exceptions import BusinessError
from app.shared.models import (
    MARKETPLACE_ANALYTICS_MODULE,
    MARKETPLACE_DIAGNOSTICS,
    MASTER_DATA_MODULE,
    OZON_DIAGNOSTIC_MODULE,
    PRODUCT_MATCHING_MODULE,
    TECHNICAL_MODULES,
    FileRecord,
    Job,
    Setting,
)
from sqlalchemy import delete, select

logger = logging.getLogger(__name__)
FINISHED = {"completed", "failed"}
ACTIVE = "Операция еще выполняется или история изменилась. Обновите список."
CYCLE = "Выгрузка используется другим циклом получения данных. Удалите зависимый цикл первым."
ANALYTICS = (
    "Результат используется опубликованной витриной. Сначала опубликуйте витрину с другими исходными данными."
)
REGISTER = "Результат используется действующим регистром сопоставлений."
MANUAL = "Ручные соответствия и история их изменения защищены."
IN_USE = "Выполняется обновление данных. Дождитесь его завершения."
UNSAFE = "Не удалось подтвердить принадлежность файла операции. Удаление отменено."


def choose(candidates, selected):
    keys = set(candidates)
    if selected is None:
        return keys
    if not keys.issuperset(selected):
        raise BusinessError(ACTIVE)
    return set(selected)


def forget_exclusions(db, scope, ids):
    # Protected rows must also remain visible after an attempted full cleanup.
    for batch in batched(ids, 400):
        db.execute(
            delete(Setting)
            .where(Setting.key.startswith(f"journal:{scope}:"), Setting.value["id"].as_string().in_(batch))
            .execution_options(synchronize_session=False)
        )


def warning(reasons):
    return {"warning": " ".join(sorted(set(reasons)))} if reasons else {}


def checked(root, path):
    if not path.is_relative_to(root) or path.resolve() != path or path.is_symlink() or path.is_junction():
        raise BusinessError(UNSAFE)
    return path


def purge(path):
    if path.is_dir():
        rmtree(path)
    else:
        path.unlink(missing_ok=True)


@contextmanager
def staged_files(root, response):
    """Rename before commit, restore on transaction failure, unlink only after commit."""
    moved = {}

    def stage(path):
        checked(root, path)
        if not path.exists():
            return
        pending = checked(root, path.with_name(".removing-" + path.name))
        if pending.exists():
            raise BusinessError("Не завершено предыдущее удаление файлов.")
        path.rename(pending)
        moved[path] = pending

    try:
        yield stage
    except BaseException:
        for original, pending in reversed(moved.items()):
            pending.rename(original)
        raise
    else:
        for pending in moved.values():
            try:
                purge(pending)
            except OSError:
                logger.exception("Deferred removal of %s", pending)
                response["warning"] = (
                    response.get("warning", "") + " Закройте открытые файлы. Очистка повторится при запуске."
                ).strip()


def recover_files(state):
    """Finish interrupted purges or undo uncommitted moves before accepting jobs."""
    root = state.settings.data_dir.resolve()
    with state.sessions() as db:
        for folder, suffix in (
            ("results", ""),
            ("uploads", ".xlsx"),
            ("master_data/versions", ".sqlite"),
            ("master_data/imports", ".json"),
            ("master_data/staging", ".sqlite"),
        ):
            directory = checked(root, root / folder)
            for path in directory.glob(".removing-*"):
                name = path.name.removeprefix(".removing-")
                identifier = name[:32]
                if not re.fullmatch("[0-9a-f]{32}", identifier) or name != identifier + suffix:
                    continue
                checked(root, path)
                original = checked(root, directory / name)
                if db.get(FileRecord if folder == "uploads" else Job, identifier):
                    if not original.exists():
                        path.rename(original)
                else:
                    try:
                        purge(path)
                    except OSError:
                        logger.warning("File still locked during cleanup: %s", path)


def shared_outputs(db, root, identifiers):
    shared = set()
    for owner, output in db.execute(select(Job.id, Job.output_path).where(Job.output_path.is_not(None))):
        if owner in identifiers:
            continue
        path = Path(output).resolve()
        if path.is_relative_to(root / "results"):
            parts = path.relative_to(root / "results").parts
            if parts and parts[0] != owner:
                shared.add(parts[0])
    return shared


def stage_result(root, identifier, stage):
    if not re.fullmatch("[0-9a-f]{32}", identifier):
        # Historical rows can have non-file identifiers. Never follow one as a path.
        if not re.fullmatch("[a-zA-Z0-9_-]+", identifier) or (root / "results" / identifier).exists():
            raise BusinessError(UNSAFE)
        return
    stage(root / "results" / identifier)


def remove_uploads(db, root, identifiers, stage):
    used, released = set(), set()
    for owner, files in db.execute(select(Job.id, Job.file_ids)):
        (released if owner in identifiers else used).update(files)
    for batch in batched(released - used, 400):
        for record in db.scalars(select(FileRecord).where(FileRecord.id.in_(batch)).with_for_update()):
            if not re.fullmatch("[0-9a-f]{32}", record.id):
                continue
            path = root / "uploads" / (record.id + ".xlsx")
            if Path(record.path).absolute() != path:
                continue
            stage(path)
            db.delete(record)


def acquire(stack, store):
    guard = store.acquire()
    if not guard:
        raise BusinessError(IN_USE)
    stack.callback(guard.close)
    return stack.enter_context(store.transaction(write=True))


def publication(state):
    from app.modules.marketplace_analytics.storage import published

    with state.marketplace_analytics.storage.snapshot() as db:
        current = published(db) or {}
        if (
            current
            and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='coverage'").fetchone()
        ):
            current["input_jobs"] = set(current.get("input_jobs", ())) | {
                row[0] for row in db.execute("SELECT DISTINCT job FROM coverage")
            }
        return current


def registry_db(state, stack):
    from app.modules.product_matching.registry import Registry

    root = state.settings.data_dir / "product_matching"
    if state.matching:
        return acquire(stack, state.matching.registry)
    if (root / "registry.db").is_file():
        return acquire(stack, Registry(root))
    return None


def matching_protection(registry, current, product=None):
    """A register revision can outlive its run and be reused in a newer catalog."""
    protected = {}
    history_filter = " AND product_id=?" if product else ""
    args = (product,) if product else ()
    if current.get("mapping_revision") is not None:
        for row in registry.execute(
            "SELECT max(revision) FROM matching_history WHERE revision<=?"
            + history_filter
            + " GROUP BY product_id",
            (current["mapping_revision"], *args),
        ):
            protected[row[0]] = ANALYTICS
    for row in registry.execute(
        "SELECT revision FROM matching_products" + (" WHERE id=?" if product else ""), args
    ):
        protected[row[0]] = REGISTER
    for row in registry.execute(
        "SELECT revision FROM matching_history WHERE (source='manual' OR json_extract(decision,'$.method')='manual')"
        + history_filter,
        args,
    ):
        protected[row[0]] = MANUAL
    return protected


def matching_dependencies(registry, current):
    if registry is None:
        return {}
    protected = matching_protection(registry, current)
    blocked = {
        operation: protected[revision]
        for operation, revision in registry.execute(
            "SELECT operation,revision FROM matching_history WHERE operation IS NOT NULL"
        )
        if revision in protected
    }
    # A refresh with unchanged decisions still owns the current input set.
    last = registry.execute("SELECT id FROM matching_runs ORDER BY rowid DESC LIMIT 1").fetchone()
    if last and registry.execute("SELECT 1 FROM matching_scope_inputs LIMIT 1").fetchone():
        blocked.setdefault(last[0], REGISTER)
    return blocked


def forget_runs(db, registry, identifiers):
    if registry is not None and identifiers:
        has_exclusions = db.scalar(
            select(Setting.key).where(Setting.key.startswith("journal:decisions:")).limit(1)
        )
        for batch in batched(identifiers, 400):
            marks = ",".join("?" for _ in batch)
            if has_exclusions:
                forget_exclusions(
                    db,
                    "decisions",
                    (
                        str(row[0])
                        for row in registry.execute(
                            f"SELECT revision FROM matching_history WHERE operation IN ({marks})", batch
                        )
                    ),
                )
            registry.execute(f"DELETE FROM matching_history WHERE operation IN ({marks})", batch)
            registry.executemany("DELETE FROM matching_runs WHERE id=?", ((key,) for key in batch))
    forget_exclusions(db, "matching", identifiers)


def remove_decisions(db, registry, current, product, selected):
    rows = registry.execute("SELECT revision FROM matching_history WHERE product_id=?", (product,))
    keys = choose((str(row[0]) for row in rows), selected)
    protected = matching_protection(registry, current, product)
    removable = keys - {str(key) for key in protected}
    registry.executemany(
        "DELETE FROM matching_history WHERE product_id=? AND revision=?",
        ((product, key) for key in removable),
    )
    forget_exclusions(db, "decisions", keys)
    return {"deleted": len(removable), **warning([protected[int(key)] for key in keys - removable])}


def master_results(state, stack, registry, current, identifiers, stage):
    from app.modules.master_data.store import Store

    root = state.settings.data_dir.resolve()
    store = state.master.store if state.master else Store(root / "master_data")
    control = acquire(stack, store)
    blocked = {
        store.get(
            control, "active"
        ): "Действующая версия справочника 1С защищена. Сначала активируйте другую версию.",
        store.get(control, "pending_review"): "Версия справочника ожидает проверки.",
        current.get("master_version"): ANALYTICS,
    }
    if registry is not None:
        for row in registry.execute(
            "SELECT master FROM matching_products UNION SELECT master FROM matching_history UNION SELECT master FROM matching_scope_inputs UNION SELECT master FROM matching_runs"
        ):
            blocked[row[0]] = "Версия справочника используется при сопоставлении номенклатуры."
    for identifier in identifiers - blocked.keys():
        if not re.fullmatch("[0-9a-f]{32}", identifier):
            continue
        path = checked(root, store.version_path(identifier).absolute())
        if path.exists() and not store.try_exclusive(path):
            blocked[identifier] = "Снимок справочника открыт другой операцией."
            continue
        if store.get(control, "previous") == identifier:
            store.set(control, "previous", None)
        control.execute("DELETE FROM versions WHERE id=?", (identifier,))
        stage(path)
        stage(store.imports.absolute() / (identifier + ".json"))
        stage(store.staging.absolute() / (identifier + ".sqlite"))
    return blocked


def cycle_links(db):
    """Separate the creator of an export from cycles which merely referenced it."""
    from app.modules.catalog_automation.control import record_key

    rows = list(
        db.scalars(
            select(Setting)
            .where(
                Setting.key.startswith("marketplace_control:") | Setting.key.startswith("marketplace_cycle:")
            )
            .with_for_update()
        )
    )
    controls = {row.key for row in rows if row.key.startswith("marketplace_control:")}
    owners, consumers, records = {}, defaultdict(set), defaultdict(list)
    legacy = {}
    for row in rows:
        value = row.value
        if row.key in controls:
            key = value["id"]
            for source in value["sources"].values():
                for attempt in source.get("attempts", ()):
                    owners[attempt["id"]] = key
                for field in ("success_job", "job"):
                    if identifier := source.get(field):
                        consumers[identifier].add(key)
            check = value.get("matching_check") or {}
            if check.get("state") == "queued" and check.get("id"):
                owners[check["id"]] = key
            for identifier in [value.get("analytics_job"), *value.get("publication_retries", ())]:
                if identifier:
                    owners[identifier] = key
        else:
            key = value.get("batch") if record_key(value.get("batch")) in controls else row.key
            for source in value.get("sources", {}).values():
                if identifier := source.get("last_success_job"):
                    consumers[identifier].add(key)
            for attempt in value.get("attempts", ()):
                legacy[attempt["job"]] = (key, attempt.get("source"), attempt.get("slot"))
            for build in [value.get("publication", {}), *value.get("publication_attempts", ())]:
                if build.get("job"):
                    owners[build["job"]] = key
        records[key].append(row)
    tasks = list(
        db.execute(
            select(Job.id, Job.module, Job.options, Job.status).where(
                Job.module.in_(
                    (*MARKETPLACE_DIAGNOSTICS, MARKETPLACE_ANALYTICS_MODULE, PRODUCT_MATCHING_MODULE)
                )
            )
        )
    )
    for identifier, module, options, _ in tasks:
        owner = options.get("control_cycle")
        if owner:
            owners[identifier] = owner
        elif identifier in legacy and module in MARKETPLACE_DIAGNOSTICS:
            key, source, slot = legacy[identifier]
            if (
                options.get("trigger") == "automatic"
                and source
                and slot
                and options.get("_schedule") == source
                and options.get("_slot") == slot
            ):
                owners[identifier] = key
        if options.get("trigger") == "manual":
            owners.pop(identifier, None)
    for identifier, module, options, _ in tasks:
        if module == PRODUCT_MATCHING_MODULE and options.get("inline") in owners:
            owners[identifier] = owners[options["inline"]]
        if module == MARKETPLACE_ANALYTICS_MODULE and identifier in owners:
            for source in [*options.get("_input_jobs", ()), *options.get("control_jobs", {}).values()]:
                if source:
                    consumers[source].add(owners[identifier])
    return records, owners, consumers, tasks


def dependencies(registry, current, tasks):
    blocked = {}
    if registry is not None:
        for row in registry.execute(
            "SELECT source_job FROM matching_catalogs WHERE id IN (SELECT catalog FROM matching_products UNION SELECT catalog FROM matching_scope_inputs UNION SELECT catalog FROM matching_history)"
        ):
            blocked[row[0]] = REGISTER
    # Historical sales for returns are read during a build, outside the current input window.
    building = any(
        module == MARKETPLACE_ANALYTICS_MODULE and status not in FINISHED for _, module, _, status in tasks
    )
    for identifier, module, options, status in tasks:
        if building and module in MARKETPLACE_DIAGNOSTICS and options.get("kind") == "download":
            blocked[identifier] = "Дождитесь завершения сборки витрины, использующей архив выгрузок."
        if status not in FINISHED:
            blocked[identifier] = IN_USE
        if module == MARKETPLACE_ANALYTICS_MODULE and (
            status not in FINISHED or current.get("id") == identifier
        ):
            for source in [*options.get("_input_jobs", ()), *options.get("control_jobs", {}).values()]:
                blocked[source] = (
                    ANALYTICS if status in FINISHED else "Выгрузка используется при формировании витрины."
                )
    if current:
        blocked[current["id"]] = ANALYTICS
        blocked.update(dict.fromkeys(current.get("input_jobs", ()), ANALYTICS))
    return blocked


def remove_checkpoints(root, stack, tasks, identifiers):
    """Ozon retries can share daily pages. Drop only the final owner's scope."""
    from app.shared.marketplaces.ozon.checkpoint import checkpoint_scope

    path = root / "ozon_checkpoints" / "analytics.sqlite3"
    if not path.is_file():
        return
    released, used = set(), set()
    for identifier, module, options, _ in tasks:
        if module != OZON_DIAGNOSTIC_MODULE or not options.get("analytics_daily"):
            continue
        if not all(options.get(key) for key in ("_account_ref", "_key_revision", "start", "end")):
            continue
        key = checkpoint_scope(options["_account_ref"], options["_key_revision"], options)
        (released if identifier in identifiers else used).add(key)
    scopes = [(key,) for key in released - used]
    if scopes:
        connection = sqlite3.connect(checked(root, path), timeout=5)
        stack.callback(connection.close)
        stack.enter_context(connection)
        for table in ("pages", "completed", "runs"):
            connection.executemany(f"DELETE FROM {table} WHERE scope=?", scopes)


def reset_sources(db, registry, identifiers):
    from app.modules.catalog_automation.service import SETTINGS_KEY

    if not identifiers:
        return
    setting = db.get(Setting, SETTINGS_KEY, with_for_update=True)
    if setting and any(row.get("last_success_job") in identifiers for row in setting.value.values()):
        # Preserve completed slots so deletion cannot trigger another download.
        setting.value = {
            key: {**row, "last_success_job": None, "last_success_at": None}
            if row.get("last_success_job") in identifiers
            else row
            for key, row in setting.value.items()
        }
    if registry is not None:
        registry.executemany(
            "DELETE FROM matching_catalogs WHERE source_job=?", ((key,) for key in identifiers)
        )


def remove_cycles(db, registry, current, selected, links, blocked):
    from app.modules.catalog_automation.control import CURRENT, completed_cycles, cycle_id

    records, owners, consumers, tasks = links
    keys = choose(db.scalars(select(cycle_id()).where(completed_cycles(include_hidden=True))), selected)
    blocked.update(matching_dependencies(registry, current))
    reasons = {}
    if current.get("batch") in keys:
        reasons[current["batch"]] = ANALYTICS
    for identifier, owner in owners.items():
        if owner in keys and identifier in blocked:
            reasons[owner] = blocked[identifier]
    # A protected cycle can itself depend on an older cycle selected in the same request.
    while True:
        removable = keys - reasons.keys()
        for identifier, users in consumers.items():
            owner = owners.get(identifier)
            if owner in removable and users - removable:
                reasons[owner] = CYCLE
        if removable == keys - reasons.keys():
            break
    children = {identifier for identifier, module, _, _ in tasks if owners.get(identifier) in removable}
    matching = {
        identifier
        for identifier, module, _, _ in tasks
        if identifier in children and module in (PRODUCT_MATCHING_MODULE, MARKETPLACE_ANALYTICS_MODULE)
    }
    forget_runs(db, registry, matching)
    reset_sources(db, registry, children)
    pointer = db.get(Setting, CURRENT, with_for_update=True)
    if pointer and pointer.value["id"] in removable:
        db.delete(pointer)
    for key in removable:
        for row in records[key]:
            db.delete(row)
    return removable, children, reasons


def remove_technical(state, db, registry, module, selected, links, blocked, stage):
    records, owners, consumers, tasks = links
    active = jobs.marketplace_active(db, module)
    if active and selected is None:
        return {"deleted_ids": [], "failed": 0, "active": active}
    candidates = [
        identifier for identifier, kind, _, status in tasks if kind == module and status in FINISHED
    ]
    available = set(candidates)
    requested = candidates if selected is None else selected
    failed, removed, skipped, reasons = [], [], [], []
    root = state.settings.data_dir.resolve()
    blocked.update(
        dict.fromkeys(shared_outputs(db, root, set()), "Файл результата используется другой операцией.")
    )
    for identifier in requested:
        if identifier not in available:
            skipped.append(identifier)
            continue
        if identifier in blocked or identifier in consumers or owners.get(identifier) in records:
            skipped.append(identifier)
            reasons.append(
                blocked.get(
                    identifier, "Операция связана с циклом получения данных. Удалите ее вместе с циклом."
                )
            )
            continue
        try:
            stage_result(root, identifier, stage)
        except (BusinessError, OSError, RuntimeError, ValueError) as error:
            logger.warning("Could not remove job %s files (%s)", identifier, type(error).__name__)
            failed.append(identifier)
        else:
            removed.append(identifier)
    reset_sources(db, registry, set(removed))
    jobs.delete_history_jobs(db, removed)
    return {
        "deleted_ids": removed,
        "failed": len(failed),
        "failed_ids": failed,
        "skipped_ids": skipped,
        "active": active,
        **warning(reasons),
    }


def plan(state, db, stack, scope, selected, product, stage):
    active = 0
    if scope == "general":
        rows = db.execute(
            select(Job.id, Job.status).where(Job.module.not_in(TECHNICAL_MODULES)).with_for_update()
        ).all()
        active = sum(status not in FINISHED for _, status in rows)
        keys = choose((key for key, status in rows if status in FINISHED), selected)
        return keys, keys, {}, active

    current = publication(state)
    registry = registry_db(state, stack)
    if scope == "decisions":
        return remove_decisions(db, registry, current, product, selected)
    if scope == "master":
        keys = choose(
            db.scalars(
                select(Job.id)
                .where(Job.module == MASTER_DATA_MODULE, Job.status.in_(FINISHED))
                .with_for_update()
            ),
            selected,
        )
        blocked = master_results(state, stack, registry, current, keys, stage)
    else:
        links = cycle_links(db)
        records, owners, _, tasks = links
        blocked = dependencies(registry, current, tasks)
        if scope in MARKETPLACE_DIAGNOSTICS:
            result = remove_technical(state, db, registry, scope, selected, links, blocked, stage)
            remove_checkpoints(state.settings.data_dir.resolve(), stack, tasks, set(result["deleted_ids"]))
            return result
        if scope == "cycles":
            cycles = remove_cycles(db, registry, current, selected, links, blocked)
            remove_checkpoints(state.settings.data_dir.resolve(), stack, tasks, cycles[1])
            return (*cycles, active)
        if scope != "matching":
            raise ValueError("Unsupported journal")
        finished = {
            key
            for key, module, _, status in tasks
            if module == PRODUCT_MATCHING_MODULE and status in FINISHED
        }
        runs = {row[0] for row in registry.execute("SELECT id FROM matching_runs")} if registry else set()
        keys = choose(finished | runs, selected)
        blocked.update(
            {
                key: "Сопоставление связано с циклом получения данных."
                for key, owner in owners.items()
                if owner in records
            }
        )
        blocked.update(matching_dependencies(registry, current))
        forget_runs(db, registry, keys - blocked.keys())
        return (
            keys - blocked.keys(),
            (keys - blocked.keys()) & finished,
            {key: blocked[key] for key in keys & blocked.keys()},
            active,
        )
    return (
        keys - blocked.keys(),
        keys - blocked.keys(),
        {key: blocked[key] for key in keys & blocked.keys()},
        active,
    )


def remove_operations(state, scope, selected=None, *, product=None):
    root = state.settings.data_dir.resolve()
    response = {}
    try:
        with (
            state.jobs._submit_lock,
            staged_files(root, response) as stage,
            state.sessions.begin() as db,
            ExitStack() as stack,
        ):
            jobs.lock_history(db)
            result = plan(state, db, stack, scope, selected, product, stage)
            if isinstance(result, dict):
                response.update(result)
                return response
            keys, identifiers, reasons, active = result
            if shared_outputs(db, root, identifiers) & identifiers:
                raise BusinessError("Файл результата используется другой операцией.")
            for identifier in identifiers:
                stage_result(root, identifier, stage)
            if scope == "general":
                remove_uploads(db, root, identifiers, stage)
            forget_exclusions(db, scope, keys | reasons.keys())
            jobs.delete_history_jobs(db, identifiers)
            db.flush()
            response.update(deleted=len(keys), **warning(list(reasons.values())))
            if scope == "general":
                response.update(deleted_ids=sorted(identifiers), active=active)
            return response
    except sqlite3.Error as error:
        raise BusinessError(
            "Хранилище результатов недоступно. Повторите удаление после завершения обновления."
        ) from error
    except OSError:
        raise BusinessError(
            "Не удалось удалить файлы. Закройте открытые отчеты и повторите попытку."
        ) from None
