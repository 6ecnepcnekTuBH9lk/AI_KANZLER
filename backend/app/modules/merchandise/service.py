from collections import defaultdict
from datetime import timedelta
from pathlib import Path

from app.core.exceptions import InputError
from app.modules.merchandise import (
    current,
    decisions,
    evidence,
    history,
    importers,
    metrics,
    norms,
    planning,
    presentation,
    references,
    reporting,
    workbook,
)
from app.shared.excel import norm


def run(files, options, output_dir, progress, sessions=None):
    progress(5, "Определение структуры и ролей файлов")
    revised = bool(options.get("reference_version"))
    roles = importers.detect_roles(files, revised)
    user_options = {key: value for key, value in options.items() if not key.startswith("reference_")}
    season, cutoff, start, end, metadata_qa = importers.metadata(roles, user_options, revised)
    control = current.completed_sunday(cutoff) if revised else cutoff
    plans = importers.read_plans(roles["article"][1], revised=revised)
    wb_plans = importers.read_plans(roles["wb"][1], revised=True) if revised else []
    plans += wb_plans
    wb_articles = {plan["article"] for plan in wb_plans}
    category_plans = importers.read_plans(roles["category"][1], category=True)
    facts = importers.read_fact(roles["fact"][1], season, {p["article"] for p in plans}, revised)
    if not facts:
        raise InputError("В фактических продажах не найдены артикулы текущей коллекции.")
    if revised:
        root = Path(options["reference_root"])
        manifest = references.get_version(root, options["reference_version"])
        folder = references.folder_for(root, manifest["version"])
        template = folder / references.filename("report")
        profiles = current.load_profiles(template, start)
        historical_index = history._read_index(folder)
        control_monday = control - timedelta(days=6)
        if not any(d == control_monday for _, d in importers.weekly_columns(roles["fact"][1])):
            metadata_qa.append(
                (
                    f"В FACT отсутствует колонка завершённой недели W{control.isocalendar().week:02d}.",
                    "Ошибка",
                )
            )
    else:
        historical_index = history.historical_index()
    plan_duplicates = importers.duplicate_keys(plans, lambda p: p["article"])
    code_duplicates = importers.duplicate_keys(plans, lambda p: p["code"])
    fact_duplicates = importers.duplicate_keys(facts, lambda f: f["article"])
    by_article = {p["article"]: p for p in plans}
    by_code = {p["code"]: p for p in plans if p["code"]}
    categories = defaultdict(list)
    for p in category_plans:
        categories[(norm(p["kind"]), norm(p["assortment"]))].append(p)
    sections = {key: [] for key in reporting.SHEETS if key != "summary"}
    qa = sections["data-quality"]
    for message, severity in metadata_qa:
        qa.append(
            {
                "severity": severity,
                "article": None,
                "source": "Параметры запуска",
                "source_row": None,
                "message": message,
            }
        )
    weekly_rows = []
    total = len(facts)
    processed = set()
    for i, f in enumerate(facts):
        article = f["article"]
        for detail in f["provenance"].values():
            detail["file"] = roles["fact"][0].original_name
        if article in processed:
            continue
        processed.add(article)
        notes = []
        critical_issues = []
        critical = False
        p = by_article.get(article)
        is_wb = revised and (article.upper().endswith("WB") or article in wb_articles)
        if is_wb and article not in wb_articles:
            p = None
        cp = by_code.get(f["code"]) if not revised else None
        if revised:
            if p and not is_wb:
                if f["code"] and p["code"] and f["code"] != p["code"]:
                    notes.append("Код FACT отличается от ARTICLE PLAN; использован FACT.")
                if not f["code"]:
                    f["code"] = p["code"]
            entry = f["store_date"] or f["sales_date"] or f["warehouse_date"]
            if p:
                p = {**p, "entry": entry}
                p["deadline"] = metrics.deadline_for(p, entry, end)
            f["weekly"] = {week: value for week, value in f["weekly"].items() if week <= control_monday}
            f["daily"] = {day: value for day, value in f["daily"].items() if day <= control}
        if p and cp and p["article"] != cp["article"]:
            notes.append("Артикул и код дают противоречивое соответствие поартикульному плану.")
            critical = True
            p = None
        elif not p and cp and f["code"] not in code_duplicates:
            p = cp
            notes.append("Поартикульный план сопоставлен по коду; обозначение артикула отличается.")
        if article in plan_duplicates or article in fact_duplicates or f["code"] in code_duplicates:
            critical_issues.append(
                "Повторяющийся артикул или конфликтующий код: строки не объединены автоматически, расчёт заблокирован."
            )
            critical = True
        if article in fact_duplicates:
            # Neither duplicate is a trustworthy article-level denominator.
            f["base"] = None
        for key in ("base", "stock", "sizes", "avg_sizes", "stores", "effective_stores", "price"):
            if f.get(key) is not None and f[key] < 0:
                issue = (
                    "Обнаружено отрицательное значение показателя «"
                    + importers.ALIASES[key][0]
                    + "». Требуется сверка источника."
                )
                f[key] = None
                if key == "base" or not revised:
                    critical_issues.append(issue)
                    critical = True
                else:
                    notes.append(issue)
                    if key in ("sizes", "avg_sizes") and f["provenance"]["size_availability"]["raw"] is None:
                        f["size_availability"] = None
        notes.extend(critical_issues)
        cat_matches = categories.get((norm(f["kind"]), norm(f["assortment"])), [])
        cat = cat_matches[0] if len(cat_matches) == 1 else None
        if cat is None:
            notes.append(
                "Не найден однозначный точный категорийный норматив по виду номенклатуры и виду ассортимента."
            )
        if revised:
            trajectory, plan_notes = current.make_plan(p, cat, f, start, end, profiles[is_wb], is_wb)
            pct = sum(v for day, v in trajectory["daily"].items() if day <= control) if trajectory else None
            units = pct * f["base"] if pct is not None else None
        else:
            trajectory, plan_notes = planning.build_plan(p, cat, f["base"], start, end)
            pct, units = planning.plan_at(trajectory, f["base"], control, start, end)
        notes += plan_notes
        m, metric_notes = metrics.calculate(
            f, p, trajectory, control, start, end, pct, units, revised=revised
        )
        if revised:
            week_units = (
                sum(v for day, v in trajectory["daily"].items() if control_monday <= day <= control)
                * f["base"]
                if trajectory
                else None
            )
            st_week = metrics.ratio(m["current_week"], m["base"])
            m.update(
                plan_week=week_units,
                st_week=st_week,
                tempo_signal="Нет базы"
                if st_week is None
                else "Сильный кандидат"
                if st_week >= 0.06
                else "Кандидат"
                if st_week >= 0.05
                else "",
                channel="WB" if is_wb else "regular",
                trajectory_source=trajectory["source"] if trajectory else None,
                original_plan=trajectory["original_units"] if trajectory else None,
                gate_plan_st=trajectory["gate_plan_st"] if trajectory else None,
            )
        notes += metric_notes
        m["norms"] = norms.resolve(p, cat, control.month)
        m["strategy"] = norms.strategy(f, p)
        m["economics"] = norms.comparisons(f, m["norms"], m)
        m["cover_interpretation"] = norms.cover_interpretation(f, m, m["norms"], m["strategy"])
        if m["strategy"]["limitation"]:
            notes.append(m["strategy"]["limitation"])
        if decisions.observation_rule(m, p)["minimum_days"] is None:
            notes.append(
                "Не задан утверждённый срок основной оценки: значение из диапазона наблюдения не выбирается; ХИТ/АУТСАЙДЕР ограничены."
            )
        for key, detail in m["norms"].items():
            if detail.get("invalid"):
                notes.append(
                    "Некорректный явный норматив «"
                    + norms.LABELS[key]
                    + "»; категорийная замена не выполнена."
                )
        if f.get("warehouse") is None and f.get("warehouse_known") is not None:
            notes.append(
                "Часть складских остатков отсутствует; известная часть не выдана за полный складской остаток."
            )
        if critical:
            for key in (
                "season_fact",
                "st",
                "execution",
                "gap_pp",
                "gap_units",
                "forecast",
                "forecast_st",
                "plan_units",
                "plan_pct",
                "season_plan",
            ):
                m[key] = None
            if revised:
                m["forecast_unconstrained"] = None
                m["forecast_stock_cap_applied"] = False
            trajectory = None
        for key, label in [
            ("stock", "текущий остаток"),
            ("store_date", "дата поступления в магазины"),
            ("price", "текущая цена"),
            ("discount", "скидка"),
            ("markup", "наценка"),
            ("margin", "маржа"),
            ("sizes", "размеры"),
            ("stores", "представленность"),
            ("distribution", "распределение"),
        ]:
            if f.get(key) is None:
                notes.append(f"Отсутствует показатель: {label}.")
        operations = decisions.operational_evidence(f, m, p)
        m.update(decisions.commercial_context(m, p, control))
        m["operational_risk"] = any(
            f.get(k) is True
            for k in (
                "replenishment_needed",
                "stop_needed",
                "stores_reduction_needed",
                "warehouse_transfer_needed",
                "alternate_channel_needed",
                "warehouse_skew_confirmed",
            )
        )
        unknown = [label for key, label in decisions.OPERATION_ORDER if operations[key] is None]
        if unknown:
            notes.append(
                "Нет подтверждения операционных условий: "
                + ", ".join(unknown)
                + ". Ценовое действие ограничено."
            )
        second = decisions.second_wave(f, m, p, control, end, revised=revised) if not is_wb else None
        if second:
            second["user_comment"] = (
                "Подтверждённый расчёт по данным партии."
                if second["first_sales"] is not None
                else "Нет подтверждённого факта по партии; прогноз показан только как условный сценарий."
                if not revised or second["scenario_forecast"] is not None
                else "Нет подтверждённого факта по партии."
            )
            sections["second-wave"].append(second)
            if second["first_sales"] is None:
                notes.append(second["comment"])
        s = (
            current.status(m, operations, p, critical)
            if revised
            else decisions.status(m, operations, second, control, start, p, critical)
        )
        m.update(decisions.operational_summary(f, operations, p, second))
        m["status_reason"] = decisions.status_reason(m, p, s, critical)
        if revised:
            m["operational_snapshot_date"] = cutoff.isoformat()
            m["status_blockers"] = (
                current.blocking_reasons(m, p, trajectory, plan_notes, f, control, critical_issues)
                if s == "НЕДОСТАТОЧНО ДАННЫХ"
                else []
            )
            if m["status_blockers"]:
                m["status_reason"] = m["status_blockers"][0]
        if (
            revised
            and m["st"] is not None
            and m["season_plan"] is not None
            and m["season_fact"] >= m["season_plan"]
        ):
            m["status_reason"] = "Цель сезона выполнена."
        elif (
            revised
            and s == "РИСК"
            and m["forecast_st"] is not None
            and m["target"] is not None
            and m["forecast_st"] < m["target"]
        ):
            m["status_reason"] = (
                f"Прогноз ниже Target ST на {(m['target'] - m['forecast_st']) * 100:.1f} п.п."
            )
        if revised and m["forecast_stock_cap_applied"]:
            m["status_reason"] += f" Прогноз ограничен остатком из снимка FACT на {cutoff:%d.%m.%Y}."
        causes = decisions.diagnose(f, m, p, operations, second, s)
        notes += causes["missing_evidence"]
        price = decisions.pricing(f, m, p, s, operations, second, control)
        if price["review_limitation"] and price["decision"] in (
            "снизить цену",
            "повысить цену",
            "уменьшить скидку",
        ):
            notes.append(price["review_limitation"])
        action = decisions.recommend(f, m, p, s, causes, operations, price, second, control)
        action.update(
            evidence_text=evidence.display(causes), missing_evidence=" ".join(causes["missing_evidence"])
        )
        price["norms_text"] = norms.display(m["norms"])
        price["economics_text"] = (
            "; ".join(
                f"{x['label']}: факт {x['actual_text']}, норматив {x['norm_text']}, отклонение {x['difference_text']}"
                for x in m["economics"]
            )
            + ". Наценка, маржа, доходность и оборачиваемость требуют сверки периода и состава товаров."
        )
        historical = history.context(f, historical_index)
        if not historical["weekly_shares"]:
            notes.append(historical["text"])
        for note in dict.fromkeys(notes):
            qa.append(
                {
                    "severity": "Ошибка" if critical else "Предупреждение",
                    "article": article,
                    "source": "Актуальные входные файлы",
                    "source_row": f["source_row"],
                    "message": note,
                }
            )
        details = {
            k: f.get(k)
            for k in (
                "sizes",
                "avg_sizes",
                "size_availability",
                "stores",
                "effective_stores",
                "broken_ratio",
                "distribution",
                "price",
                "discount",
                "markup",
                "margin",
            )
        }
        a = {
            **m,
            **details,
            "article": article,
            "code": f["code"],
            "category": p["category"] if p and p["category"] else f["kind"] or f["category"],
            "kind": f["kind"],
            "assortment": f["assortment"],
            "type": p["type"] if p else None,
            "status": s,
            "primary_cause": causes["primary"],
            "secondary_cause": causes["secondary"],
            "diagnosis": causes,
            "input_provenance": f["provenance"],
            "norms_text": price["norms_text"],
            "strategy_label": m["strategy"]["label"],
            "plan_sources": {
                "article": {"sheet": p.get("source_sheet"), "row": p.get("source_row")} if p else None,
                "category": {"sheet": cat.get("source_sheet"), "row": cat.get("source_row")} if cat else None,
            },
            "recommendation": action["recommendation"],
            "recommendation_detail": action["recommendation_detail"],
            "owner": action["owner"],
            "review_date": action["review_date"],
            "review_window": action["review_window"],
            "warehouse_share": metrics.ratio(f["warehouse"], f["stock"]),
            "historical_text": historical["text"],
            "historical": historical,
            "qa_text": " ".join(dict.fromkeys(notes)),
            "second_date": second["second_date"] if second else None,
            "second_qty": second["second_qty"] if second else None,
            "weekly_actual": [
                {"week_start": d.isoformat(), "quantity": v} for d, v in sorted(f["weekly"].items())
            ],
            "weekly_plan": trajectory["weekly"] if trajectory else [],
            "operations": price["checks"],
            "channel_distribution": f["channel_distribution"],
            "pricing": price,
            "second_wave": second,
        }
        sections["articles"].append(a)
        monthly = defaultdict(float)
        for d, share in (trajectory or {}).get("daily", {}).items():
            monthly[d.strftime("%Y-%m")] += share
        for month, share in monthly.items():
            sections["monthly-plan"].append(
                {
                    "article": article,
                    "category": a["category"],
                    "base": a["base"],
                    "target": a["target"],
                    "month": month,
                    "plan_pct": share,
                    "monthly_units": a["base"] * share,
                }
            )
        snapshot = historical.get("final_snapshot")
        context = (
            f"ОЗ25: {snapshot['articles']} сопоставимых артикулов категории; период среза шире сезона. Только контекст."
            if snapshot
            else "Нет сопоставимого итогового среза; доступную недельную историю см. в карточке."
        )
        sections["history"].append({"article": article, "category": a["category"], "context": context})
        sections["pricing"].append(price)
        sections["actions"].append(action)
        week_row = {k: a[k] for k in ("article", "code", "base", "target")}
        for point in a["weekly_plan"]:
            week_row[point["week_start"]] = point["pct"]
            weekly_rows.append(
                {
                    "article": article,
                    "week_start": point["week_start"],
                    "kind": "plan_pct",
                    "quantity": point["pct"],
                }
            )
        sections["weekly-plan"].append(week_row)
        weekly_rows.extend(
            {"article": article, "week_start": d.isoformat(), "kind": "fact", "quantity": v}
            for d, v in f["weekly"].items()
        )
        if i % 10 == 0:
            progress(15 + int((i + 1) / total * 70), f"Рассчитано артикулов: {i + 1} из {total}")
    for p in plans:
        if p["article"] not in processed:
            qa.append(
                {
                    "severity": "Предупреждение",
                    "article": p["article"],
                    "source": "Поартикульный план",
                    "source_row": p["source_row"],
                    "message": "Артикул плана не найден в фактических продажах текущей коллекции.",
                }
            )
    grouped = defaultdict(list)
    qa[:] = presentation.deduplicate_quality(qa)
    sections["methodology"] = presentation.methodology(start, end)
    regular = [a for a in sections["articles"] if not revised or a["channel"] == "regular"]
    for a in regular:
        grouped[(a["category"], "" if revised else a["assortment"])].append(a)
    for (category, assortment), rows in grouped.items():
        c = aggregate(rows)
        c.update(
            category=category,
            assortment=assortment,
            conclusion="План и факт агрегированы из рассчитанных артикулов. Неполные показатели не подменяются нулём.",
        )
        sections["categories"].append(c)
    summary = aggregate(regular)
    counts = {s: sum(a["status"] == s for a in regular) for s in decisions.STATUSES}
    display = {
        "Сезон": season,
        "Контрольная дата анализа": control.strftime("%d.%m.%Y"),
        "Официальный период выполнения плана": f"{start:%d.%m.%Y}–{end:%d.%m.%Y}",
        "Количество анализируемых артикулов": summary["count"],
        "Суммарный начальный остаток": summary["base"],
        "План на дату, ед.": summary["plan_units"],
        "План на дату, %": summary["plan_pct"] * 100 if summary["plan_pct"] is not None else None,
        "Факт продаж сезона, ед.": summary["season_fact"],
        "Факт реализации сезона, %": summary["st"] * 100 if summary["st"] is not None else None,
        "Выполнение плана на дату, %": summary["execution"] * 100
        if summary["execution"] is not None
        else None,
        "Прогноз продаж, ед.": summary["forecast"],
        "Продажи до начала сезона, ед. — оценка": summary["preseason"],
        **counts,
        "Риски второй поставки": sum(s["risk"] for s in sections["second-wave"]),
        "Условные риски второй поставки без подтверждения партии": sum(
            s["scenario_risk"] for s in sections["second-wave"]
        ),
        "Кандидаты на повышение цены": sum(
            p["decision"] in ("повысить цену", "уменьшить скидку") for p in sections["pricing"]
        ),
        "Кандидаты на снижение цены": sum(p["decision"] == "снизить цену" for p in sections["pricing"]),
        "Артикулы с проблемой размеров": sum(
            a["diagnosis"]["sizes"]["problem"] for a in sections["articles"]
        ),
        "Артикулы с проблемой распределения": sum(
            a["primary_cause"] == "ошибочное распределение" for a in sections["articles"]
        ),
        "Сообщения качества данных": len(qa),
    }
    for field, prefix in (("preliminary_band", "Предварительно"), ("operational_state", "Операционно")):
        for value in dict.fromkeys(a[field] for a in sections["articles"]):
            display[f"{prefix}: {value or 'нет данных'}"] = sum(
                a[field] == value for a in sections["articles"]
            )
    quality_summary = presentation.group_quality(qa)
    display["Группы сообщений качества данных"] = len(quality_summary)
    management_rows = presentation.summary_rows(summary, display)
    week_columns = []
    for d in planning.weekly_ends(start, end):
        monday = d - planning.timedelta(days=d.weekday())
        iso = d.isocalendar()
        week_columns.append(
            {"week_start": monday.isoformat(), "label": f"План неделя {iso.week} {iso.year}, % накоп."}
        )
    result = {
        "title": f"{season} · {control:%d.%m.%Y}",
        "season": season,
        "control_date": control.isoformat(),
        "season_start": start.isoformat(),
        "season_end": end.isoformat(),
        "summary": summary,
        "counts": counts,
        "display_summary": display,
        "summary_rows": management_rows,
        "quality_summary": quality_summary,
        "presentation_version": 2,
        "unit_keys": sorted(presentation.UNIT_KEYS),
        "week_columns": week_columns,
        "schemas": reporting.SCHEMAS,
        "sources": {role: f.original_name for role, (f, t) in roles.items()},
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    if revised:
        week = f"W{control.isocalendar().week:02d}"
        sections["methodology"] = [
            {"topic": "Контроль", "rule": f"{week}; факт по {control:%d.%m.%Y} включительно."},
            {
                "topic": "План",
                "rule": "База FACT × Target ST. Утверждённый профиль распределяется по активным дням.",
            },
            {
                "topic": "Факт",
                "rule": "Полные недели со дня входа, включая предсезон. Пропуски отражены в проверке данных.",
            },
            {
                "topic": "Вторая волна и WB",
                "rule": "Вторая волна учитывает порог min(70%, Target ST); WB считается отдельным контуром.",
            },
            {
                "topic": "Статус",
                "rule": "Учитываются PLAN, Target ST, прогноз и достоверность темпа. Недельный ST сам по себе статус не меняет.",
            },
            {
                "topic": "Снимок остатков и цены",
                "rule": f"Остаток, цена, размеры и распределение отражают FACT на {cutoff:%d.%m.%Y}. "
                "Этот снимок используется для Stock Cover, ограничения прогноза и операционных решений.",
            },
        ]
        result["schemas"] = {
            **reporting.SCHEMAS,
            "articles": [
                *reporting.SCHEMAS["articles"][:2],
                ("channel", "Канал"),
                *reporting.SCHEMAS["articles"][2:],
            ],
        }
        result.update(
            fact_cutoff=cutoff.isoformat(),
            operational_snapshot_date=cutoff.isoformat(),
            control_week=week,
            reference_set=manifest,
            input_sha256={role: f.sha256 for role, (f, _) in roles.items()},
            wb_summary=aggregate([row for row in sections["articles"] if row["channel"] == "WB"]),
        )
        output_name = f"KANZLER_{week}_{cutoff:%d.%m.%Y}_ИСПРАВЛЕНО_PLAN_ИЗ_МЕСЯЦЕВ.xlsx"
    else:
        output_name = f"KANZLER_Контроль_ассортимента_{control.isoformat()}.xlsx"
    path = output_dir / output_name
    progress(92, "Формирование и проверка Excel")
    if revised:
        workbook.export(template, result, sections, path)
    else:
        reporting.export(result, sections, path)
    return result, sections, path, output_name, weekly_rows


def aggregate(rows):
    def total(key):
        values = [r[key] for r in rows if r.get(key) is not None]
        return sum(values) if values else None

    result = {
        k: total(k)
        for k in (
            "base",
            "plan_units",
            "season_fact",
            "previous_week",
            "current_week",
            "avg2",
            "forecast",
            "season_plan",
            "stock",
            "preseason",
        )
    }
    result.update(
        count=len(rows),
        plan_pct=metrics.ratio(result["plan_units"], result["base"]),
        st=metrics.ratio(result["season_fact"], result["base"]),
        execution=metrics.ratio(result["season_fact"], result["plan_units"]),
    )
    result.update(
        {
            key: sum(r["status"] == s for r in rows)
            for key, s in [
                ("hits", "ХИТ"),
                ("on_plan", "В ПЛАНЕ"),
                ("risks", "РИСК"),
                ("outsiders", "АУТСАЙДЕР"),
            ]
        }
    )
    result["planned_count"] = sum(r["plan_units"] is not None for r in rows)
    # Totals are known subtotals, explicitly accompanied by their own coverage.
    result["coverage"] = {
        k: {
            "known_count": sum(r.get(k) is not None for r in rows),
            "known_sum": total(k),
        }
        for k in ("base", "plan_units", "season_fact", "forecast", "preseason")
    }
    result["total_articles"] = len(rows)
    for name, key in (
        ("base", "base"),
        ("plan", "plan_units"),
        ("fact", "season_fact"),
        ("forecast", "forecast"),
    ):
        result[f"{name}_known_articles"] = result["coverage"][key]["known_count"]
        result[f"known_{name}_units"] = total(key)
    for metric, numerator, denominator in (
        ("st", "season_fact", "base"),
        ("execution", "season_fact", "plan_units"),
        ("plan_pct", "plan_units", "base"),
    ):
        subset = [r for r in rows if r.get(numerator) is not None and r.get(denominator) is not None]
        result[metric] = (
            metrics.ratio(sum(r[numerator] for r in subset), sum(r[denominator] for r in subset))
            if subset
            else None
        )
        result[metric + "_comparable_articles"] = len(subset)
    comparable = [r for r in rows if all(r.get(k) is not None for k in ("plan_units", "season_fact"))]
    result["comparable_articles"] = len(comparable)
    result["comparable"] = {
        "count": len(comparable),
        "plan_units": sum(r["plan_units"] for r in comparable) if comparable else None,
        "season_fact": sum(r["season_fact"] for r in comparable) if comparable else None,
    }
    result["comparable"]["execution"] = metrics.ratio(
        result["comparable"]["season_fact"], result["comparable"]["plan_units"]
    )
    return result
