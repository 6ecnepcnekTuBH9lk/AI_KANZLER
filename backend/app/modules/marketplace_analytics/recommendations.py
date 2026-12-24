from decimal import Decimal

from .finance import PROFIT_AREAS, comparable_coverage, sufficient_coverage

MIN_PREVIOUS_UNITS = 20
DEMAND_CHANGE = Decimal(30)


def order_change(current, previous):
    if not current["units_complete"] or not previous["units_complete"]:
        return None
    a, b = current["order_units"], previous["order_units"]
    if a is None or b is None or b == 0:
        return None
    return (Decimal(a - b) / Decimal(b) * 100).quantize(Decimal("0.1"))


def demand_signals(markets, selected_market):
    signals = []
    for row in markets:
        change = row["change"]
        if (
            change is None
            or abs(change) < DEMAND_CHANGE
            or row["previous"]["order_units"] < MIN_PREVIOUS_UNITS
        ):
            continue
        if row["market"] == "lamoda" and selected_market != "lamoda":
            continue
        if selected_market == "lamoda" and row["market"] != "lamoda":
            continue
        decline = change < 0
        signals.append(
            {
                "title": f"{'Снижение' if decline else 'Рост'} числа заказанных единиц · {row['title']}",
                "market": row["title"],
                "market_key": row["market"],
                "category": "Ассортимент",
                "priority": "Высокая" if abs(change) >= 50 else "Средняя",
                "current": row["current"]["order_units"],
                "previous": row["previous"]["order_units"],
                "change": change,
                "action": "Проверьте изменение спроса по товарам в текущей выборке.",
                "reason": "Оба периода покрыты полностью. Изменение не менее 30%, в предыдущем периоде от 20 единиц.",
                "limit": "Короткий период. Использованы заказанные единицы в учете площадки.",
            }
        )
    return sorted(signals, key=lambda signal: (-abs(signal["change"]), signal["market_key"]))


def finance_signals(markets, comparable_periods=False):
    signals = []
    for row in markets:
        current, previous = row["current"], row["previous"]
        profit = current["profit"]
        if profit is None or row["market"] not in PROFIT_AREAS:
            continue
        coverage = current.get("financial_coverage")
        if coverage is not None and not sufficient_coverage(coverage):
            continue
        limits = []
        if current.get("basis") == "operational":
            limits.append("Оперативный расчет до закрытия периода.")
        if coverage:
            limits.append(f"Оценено {coverage['line_coverage']:.2f}% операций и {coverage['amount_coverage']:.2f}% оборота.")
        comparable = (
            comparable_periods
            and current.get("basis") == previous.get("basis")
            and comparable_coverage(current.get("evaluated", coverage),
                                    previous.get("evaluated", previous.get("financial_coverage")))
        )
        first = len(signals)
        if profit < 0:
            signals.append(
                {
                    "title": f"Отрицательная прибыль · {row['title']}",
                    "market_key": row["market"],
                    "category": "Финансы",
                    "priority": "Высокая",
                    "current": profit,
                    "previous": previous["profit"] if comparable else None,
                    "change": None,
                    "unit": "₽",
                    "tab": "finance",
                    "action": "Сверьте крупнейшие расходы периода с отчетами и разберите убыточность по товарам.",
                    "reason": "Сверенная реализация за вычетом себестоимости и расходов дала отрицательный результат.",
                    "limit": "Учитываются только расходы площадки в охвате сверенного источника.",
                }
            )
        if comparable and previous["profit"] is not None:
            signals.extend(finance_changes(row, current, previous))
        for signal in signals[first:]:
            signal["quality"] = (["operational"] if current.get("basis") == "operational" else []) + (
                ["partial"] if coverage else []
            ) or ["confirmed"]
            if limits:
                signal["limit"] = " ".join([*limits, signal["limit"]])
                signal["reason"] = "Проверить результат по доступной реализации с учетом расходов площадки."
    return signals


def finance_changes(row, current, previous):
    signals = []
    old_ros, new_ros = previous["ros"], current["ros"]
    if old_ros is not None and new_ros is not None and old_ros - new_ros >= 5:
        signals.append(
            {
                "title": f"Снизилась рентабельность продаж · {row['title']}",
                "market_key": row["market"],
                "category": "Финансы",
                "priority": "Средняя",
                "current": new_ros,
                "previous": old_ros,
                "change": new_ros - old_ros,
                "unit": "%",
                "change_unit": "п.п.",
                "tab": "finance",
                "action": "Сопоставьте доли себестоимости и расходов в чистой реализации по двум периодам.",
                "reason": "Сверенная ROS снизилась минимум на пять процентных пунктов.",
                "limit": "Сопоставлены завершенные непересекающиеся периоды одинаковой длительности.",
            }
        )
    old_expenses, new_expenses = previous.get("expenses"), current.get("expenses")
    if (
        new_expenses is not None
        and old_expenses
        and old_expenses > 0
        and new_expenses >= old_expenses * Decimal("1.20")
    ):
        signals.append(
            {
                "title": f"Выросли расходы площадки · {row['title']}",
                "market_key": row["market"],
                "category": "Финансы",
                "priority": "Средняя",
                "current": new_expenses,
                "previous": old_expenses,
                "change": (new_expenses / old_expenses - 1) * 100,
                "unit": "₽",
                "tab": "finance",
                "action": "Раскройте комиссии, логистику и удержания в финансовой витрине.",
                "reason": "Сверенный объем расходов вырос как минимум на 20%.",
                "limit": "Изменение оборота учитывается отдельно при сравнении рентабельности.",
            }
        )
    return signals


def boost_signal(now, before):
    if not now or not before or (now.get("clicks") or 0) < 100 or (before.get("clicks") or 0) < 100:
        return []
    current, previous = now.get("cost_share"), before.get("cost_share")
    if current is None or previous is None or current - previous < 5:
        return []
    return [
        {
            "title": "Выросла доля расходов на буст · Яндекс Маркет",
            "market_key": "yandex",
            "category": "Реклама",
            "priority": "Средняя",
            "current": current,
            "previous": previous,
            "change": current - previous,
            "unit": "%",
            "change_unit": "п.п.",
            "tab": "extended",
            "action": "Проверьте ставки и товары, по которым росли расходы относительно выручки с бустом.",
            "reason": "Расходы к атрибутированной выручке выросли на пять процентных пунктов или больше.",
            "limit": "В каждом периоде от 100 кликов. Атрибуция площадки оценивает охват буста.",
        }
    ]


def size_signals(db, filters, current, markets):
    if filters.size or filters.shop:
        return []
    signals = []
    for market in markets:
        if market["market"] == "lamoda" or not market["current"]["units_complete"]:
            continue
        scoped = filters.model_copy(update={"market": market["market"]})
        where, args = scoped.where(current)
        rows = db.execute(
            "WITH sizes AS (SELECT product,size,max(name) name,max(article) article,sum(units) units "
            f"FROM events WHERE {where} AND kind='order' AND item<>'' GROUP BY product,size), "
            "ranked AS (SELECT *,sum(units) OVER(PARTITION BY product) total,"
            "count(*) OVER(PARTITION BY product) size_count,"
            "max(CASE WHEN size='' THEN 1 ELSE 0 END) OVER(PARTITION BY product) unknown_size,"
            "row_number() OVER(PARTITION BY product ORDER BY units DESC,size) rank FROM sizes) "
            "SELECT * FROM ranked WHERE rank=1 AND unknown_size=0 AND size_count>1 "
            "AND total>=30 AND units*100>=60*total ORDER BY units DESC,product LIMIT 3",
            args,
        )
        for row in rows:
            signals.append(
                {
                    "title": f"Размер {row['size']} лидирует по заказам · {row['name'] or row['article']}",
                    "market_key": market["market"],
                    "category": "Размеры",
                    "priority": "Средняя",
                    "current": row["units"],
                    "previous": None,
                    "change": None,
                    "unit": "ед.",
                    "tab": "extended",
                    "action": "Сравните заказы по размерам с остатками по этому товару.",
                    "reason": f"На этот размер приходится {row['units']} из {row['total']} заказанных единиц.",
                    "limit": "Учитываются сопоставленные позиции. Источник заказов покрывает весь период.",
                }
            )
    return signals


def stock_signals(db, filters, current, bounds, coverage):
    if filters.market not in {"", "lamoda", "lamoda-fbo", "lamoda-fbs"} or filters.shop:
        return []
    wh, args = filters.where(current)
    signals = []
    for model, stock_source in (("FBO", "lamoda-fbo-stocks_market"), ("FBS", "lamoda-fbs-stocks_seller")):
        market = "lamoda-" + model.lower()
        if filters.market not in {"", "lamoda", market}:
            continue
        scope = f"{market}-orders"
        if not all((scope, day.isoformat()) in coverage for day in current.days()):
            continue
        observed = db.execute(
            "SELECT max(day) FROM stock_observations WHERE source=? AND day>=? AND day<=?",
            (stock_source, current.end.isoformat(), bounds.end.isoformat()),
        ).fetchone()[0]
        if not observed:
            continue
        rows = db.execute(
            "WITH demand AS (SELECT scope,product,max(name) name,max(article) article,sum(units) units FROM events "
            f"WHERE {wh} AND source=? AND kind='order' AND item<>'' GROUP BY scope,product "
            "HAVING count(units)=count(*) AND sum(units)>=20), stock AS (SELECT scope,product,sum(units) units "
            "FROM events WHERE source=? AND day=? AND item<>'' GROUP BY scope,product HAVING count(units)=count(*)) "
            "SELECT d.name,d.article,d.units demand,s.units stock FROM demand d JOIN stock s USING(scope,product) "
            "WHERE s.units=0 ORDER BY d.units DESC,d.product LIMIT 5",
            (*args, scope, stock_source, observed),
        )
        for row in rows:
            signals.append(
                {
                    "title": f"Нулевой опубликованный остаток · Lamoda {model} · {row['name'] or row['article']}",
                    "market_key": market,
                    "category": "Остатки",
                    "priority": "Высокая",
                    "current": row["stock"],
                    "previous": None,
                    "change": None,
                    "unit": "ед.",
                    "tab": "extended",
                    "action": "Проверьте остатки по размерам и ближайшее пополнение по этой модели продаж.",
                    "reason": f"В выбранном периоде заказано {row['demand']} единиц. В опубликованном остатке за {observed} — 0.",
                    "limit": "Показан остаток на время наблюдения. Спрос измерен заказами площадки.",
                }
            )
    return signals
