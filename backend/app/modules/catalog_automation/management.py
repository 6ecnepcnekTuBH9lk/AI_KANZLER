from datetime import date, timedelta

from app.modules.lamoda_diagnostics import router as lamoda
from app.modules.ozon_diagnostics import router as ozon
from app.modules.ozon_diagnostics.service import period_for as ozon_period
from app.modules.wildberries_diagnostics import router as wb
from app.modules.yandex_market_diagnostics import router as yandex
from app.shared.connection_settings import LAMODA_FIELDS
from app.shared.export_names import report_day
from app.shared.marketplaces.lamoda.sources import MODELS
from app.shared.marketplaces.wildberries.client import ENDPOINTS
from app.shared.marketplaces.yandex_market.sources import applicable, shop_available
from app.shared.marketplaces.yandex_market.sources import period_for as yandex_period
from app.shared.models import Job, Setting
from fastapi import HTTPException
from sqlalchemy import func, select

from .service import ALL_SCHEDULES, SCHEDULES, SETTINGS_KEY, context_for, instant, priority, start_times

CONNECTORS = {"wb": wb, "ozon": ozon, "yandex": yandex, "lamoda": lamoda}
NO_CREDENTIALS = "Заполните реквизиты в настройках подключения."
NO_PERMISSION = "У действующих реквизитов нет подтвержденного права на этот источник."


def connector_check(state, db, connector, contexts):
    if not any(contexts.values()):
        return {}
    if connector == "wb":
        return (
            wb.last_connection(
                db, current=True, revision=None if contexts["wb"] == "legacy" else contexts["wb"]
            )
            or {}
        )
    if connector == "yandex":
        return yandex.last_connection(db, contexts["yandex"]) or {}
    if connector == "ozon":
        return ozon.connection_result(state, db) or {}
    return lamoda.connection_result(state, db) or {}


def access_issue(connector, source, model, configured, check):
    if not configured:
        return NO_CREDENTIALS
    if "permitted_sources" in check and source not in check["permitted_sources"]:
        return NO_PERMISSION
    categories = check.get("categories", {})
    if connector == "wb":
        info = categories.get(ENDPOINTS[source].category, {})
        return NO_PERMISSION if info.get("http_status") in {401, 403} else ""
    if connector == "ozon":
        if check.get("key_state") == "expired":
            return "Срок действия ключа истек."
        if categories.get("authorization", {}).get("http_status") in {401, 403}:
            return NO_PERMISSION
        return NO_PERMISSION if categories.get(source, {}).get("code") == "missing_permission" else ""
    if connector == "yandex":
        if check.get("outcome") != "complete":
            return "Сначала проверьте подключение к Яндекс Маркету."
        shops = [shop for shop in check.get("shops", ()) if shop_available(shop)]
        return "" if applicable(source, shops) else "Нет доступных магазинов подходящей модели."
    for row in check.get("checks", ()):
        if row.get("model") == model.upper() and row.get("http_status") in {401, 403}:
            return NO_PERMISSION
    return ""


def configured(parent, flags):
    if parent.model:
        return all(flags[f"lamoda_{parent.model}_{field}"] for field in LAMODA_FIELDS)
    keys = {
        "wb": ("wb_token",),
        "ozon": ("ozon_client_id", "ozon_api_key"),
        "yandex": ("yandex_market_api_key",),
    }
    return all(flags[key] for key in keys[parent.key])


def source_cards(state, db, connector):
    provider = CONNECTORS.get(connector)
    if provider is None:
        raise HTTPException(404, "Маркетплейс не найден.")
    parents = [spec for spec in SCHEDULES.values() if spec.module == provider_module(connector)]
    contexts = {parent.key: context_for(state, parent, create=False) for parent in parents}
    flags = state.connections.status()
    check = connector_check(state, db, connector, contexts)
    setting = db.get(Setting, SETTINGS_KEY)
    schedules = setting.value if setting else {}
    times = start_times(db)
    cards = []
    for source, label in provider.LABELS.items():
        scoped = [
            parent
            for parent in parents
            if connector != "lamoda" or parent.model in MODELS.get(source, ("fbo", "fbs"))
        ]
        if not scoped:
            cards.append(
                {
                    "source": source,
                    "label": label,
                    "model": "",
                    "available": False,
                    "reason": "Получение источника через API недоступно.",
                    "schedule": None,
                }
            )
        for parent in scoped:
            key = parent.key if source == "products" else f"{parent.key}-{source}"
            spec = ALL_SCHEDULES.get(key)
            ready = getattr(state.settings, parent.flag) and configured(parent, flags)
            issue = access_issue(connector, source, parent.model, ready, check)
            cards.append(
                {
                    "source": source,
                    "label": "Каталог товаров" if source == "products" else label,
                    "model": parent.model,
                    "available": not issue,
                    "reason": issue,
                    "schedule": state.catalog_automation.status_payload(db, spec, schedules, times)
                    if spec
                    else None,
                }
            )
    return cards, parents, contexts


def provider_module(connector):
    return SCHEDULES["lamoda-fbo" if connector == "lamoda" else connector].module


def management_status(state, connector):
    with state.sessions() as db:
        cards, parents, contexts = source_cards(state, db, connector)
        if any(contexts.values()):
            add_latest_receipts(db, parents, contexts, cards)
    return cards


def add_latest_receipts(db, parents, contexts, cards):
    rows = func.json_each(Job.result, "$.sources").table_valued("value", joins_implicitly=True)
    source = func.json_extract(rows.c.value, "$.source")
    for parent in parents:
        context = contexts[parent.key]
        if not context:
            continue
        if parent.key == "wb":
            revision = func.coalesce(Job.options["_wb_revision"].as_string(), "legacy")
        elif parent.model:
            revision = Job.options["_revisions"][parent.model].as_string()
        else:
            revision = Job.options["_key_revision"].as_string()
        query = (
            select(source, func.max(Job.finished_at))
            .select_from(Job, rows)
            .where(
                Job.module == parent.module,
                Job.status == "completed",
                Job.finished_at.is_not(None),
                Job.options["kind"].as_string() == "download",
                revision == context,
                func.json_extract(rows.c.value, "$.status").in_(("ok", "empty")),
                func.json_extract(rows.c.value, "$.download") == 1,
            )
            .group_by(source)
        )
        if parent.model:
            models = func.json_each(rows.c.value, "$.models").table_valued("value")
            query = query.where(
                select(1).select_from(models).where(models.c.value == parent.model.upper()).exists()
            )
        latest = dict(db.execute(query).all())
        for card in cards:
            if card["model"] == parent.model and (received := latest.get(card["source"])):
                card["last_received_at"] = instant(received).isoformat()


def toggle_connector(state, connector, enabled):
    with state.sessions() as db:
        cards, _, _ = source_cards(state, db, connector)
    state.catalog_automation.toggle_many(
        (ALL_SCHEDULES[card["schedule"]["key"]] for card in cards if card["available"] and card["schedule"]),
        enabled,
    )
    return management_status(state, connector)


def change_connector_time(state, connector, value):
    if connector not in CONNECTORS:
        raise HTTPException(404, "Маркетплейс не найден.")
    state.catalog_automation.change_time(connector, value)
    return management_status(state, connector)


def date_range(start, end):
    return {"start": start.isoformat(), "end": end.isoformat()}


def batch_period(provider, source, options, selected):
    if provider is ozon:
        return ozon_period(source, options)
    if provider is yandex:
        return yandex_period(source, options)
    if source not in provider.DATED:
        return None
    applied = {key: options[key] for key in selected}
    if options["mode"] == "trial" and (provider is lamoda or source in wb.STATISTICS):
        applied["start"] = applied["end"]
    return applied


def bulk_plan(state, connector, mode, start=None, end=None):
    with state.sessions() as db:
        cards, parents, _ = source_cards(state, db, connector)
    eligible = [card for card in cards if card["available"]]
    if not eligible:
        raise HTTPException(409, "Нет доступных источников. Проверьте подключение.")
    sources = sorted(
        dict.fromkeys(card["source"] for card in eligible),
        key=lambda src: 0 if src == "products" else priority_for(parents[0], src),
    )
    today = report_day()
    yesterday = today - timedelta(days=1)
    start, end = start or today - timedelta(days=14), end or yesterday
    if not date(2000, 1, 1) <= start <= end < today:
        raise HTTPException(422, "Выберите завершенные календарные дни по Москве.")
    selected = date_range(start, end)
    last_day = today.replace(day=1) - timedelta(days=1)
    closed = date_range(last_day.replace(day=1), last_day)
    provider = CONNECTORS[connector]
    options = {"kind": "download", "mode": mode, "trigger": "manual_batch", "sources": []}
    notices = []
    overrides = {}
    for source in sources:
        dates = {}
        reason = ""
        if source in provider.DATED:
            dates = selected
            floor = None
            if provider is wb:
                floor = wb.history_floor(source, today)
            elif provider is ozon and source == "realization_daily":
                floor = ozon.realization_history_floor(today)
            if provider is ozon and source == "realization_postings":
                dates, reason = closed, "Последний закрытый календарный месяц."
            elif floor and start < floor:
                if end < floor:
                    notices.append(
                        {"source": source, "period": None, "reason": "Выбранные даты вне доступной истории."}
                    )
                    continue
                dates, reason = date_range(floor, end), "Период ограничен доступной историей API."
        extras = {}
        if provider is wb and source in {"finance", "settlement"}:
            extras["finance_period"] = "daily"
        if provider is yandex and source in {"stocks_market", "turnover"}:
            extras["stocks_date" if source == "stocks_market" else "turnover_date"] = yesterday
            reason = "Отчет на последнюю завершенную дату."
        if provider is yandex and source == "realization":
            reason = "Последний закрытый календарный месяц."
        if provider is lamoda:
            validated = {"mode": mode, **dates}
        else:
            validated = provider.DownloadRequest(sources=[source], mode=mode, **dates, **extras).options(
                today
            )
        period = batch_period(provider, source, validated, selected)
        if period and (period != selected or reason):
            notices.append(
                {"source": source, "period": period, "reason": reason or "Один день в пробном режиме."}
            )
        if provider is ozon and source == "realization_postings":
            options["posting_period"] = closed
        elif dates:
            options.update(selected)
            if dates != selected:
                overrides[source] = dates
        options.update(
            {
                field: validated[field]
                for field in (
                    "finance_period",
                    "stocks_date",
                    "turnover_date",
                    "report_month",
                )
                if field in validated
            }
        )
        options["sources"].append(source)
    if not options["sources"]:
        raise HTTPException(422, "Выбранный период вне доступной истории источников.")
    if overrides:
        options["source_periods"] = overrides
    if connector == "lamoda":
        options["source_models"] = {
            source: [card["model"] for card in eligible if card["source"] == source]
            for source in options["sources"]
        }
    return options, notices


def bulk_download(state, connector, mode, start=None, end=None):
    options, _ = bulk_plan(state, connector, mode, start, end)
    if connector == "lamoda":
        scopes = options["source_models"]
        body = lamoda.DownloadRequest(
            sources=options["sources"],
            models=sorted({model for group in scopes.values() for model in group}),
            mode=mode,
            start=options.get("start"),
            end=options.get("end"),
        )
        return lamoda.submit(state, body, origin={"trigger": options["trigger"], "source_models": scopes})
    provider = CONNECTORS[connector]
    return wb.submit_download(state, options) if connector == "wb" else provider.submit(state, options)


def priority_for(parent, source):
    spec = ALL_SCHEDULES.get(f"{parent.key}-{source}")
    return priority(spec) if spec else 4
