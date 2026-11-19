from datetime import UTC, datetime, timedelta, timezone

from app.modules.certificates import importers, reporting
from app.modules.certificates.matching import CONFLICT, LIMITED, MISSING, REVIEW, Matcher

TITLE = "Сопоставление сертификатов"


def run(files, options, output_dir, progress, sessions=None):
    orders_file, registry_file = files
    progress(10, "Проверка файла заказов")
    orders = importers.read(orders_file.path, "orders")
    progress(26, "Проверка загруженного реестра")
    registry = importers.read(registry_file.path, "registry")
    matcher = Matcher(registry)
    rows = []
    for i, order in enumerate(orders, 1):
        rows.append(matcher.decide(order))
        if i == len(orders) or i % 50 == 0:
            progress(30 + i * 58 // len(orders), f"Проверено {i} из {len(orders)} строк")
    counts = {
        "total": len(rows),
        "added": sum(row["action"] == "Добавлен" for row in rows),
        "kept": sum(row["action"] == "Подтверждён существующий" for row in rows),
        "corrected": sum(row["action"] == "Исправлен" for row in rows),
        "limited": sum(row["status"] == LIMITED for row in rows),
        "review": sum(row["status"] == REVIEW for row in rows),
        "missing": sum(row["status"] == MISSING for row in rows),
        "conflict": sum(row["status"] == CONFLICT for row in rows),
    }
    today = datetime.now(UTC).astimezone(timezone(timedelta(hours=3))).date().isoformat()
    name = f"Заказы_с_сертификатами_{today}.xlsx"
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / name
    progress(92, "Сохранение заказов и контрольного отчёта")
    reporting.export(orders_file.path, path, rows, counts)
    summary = {"title": TITLE, "counts": counts, "registry_count": len(matcher.rows)}
    return summary, {"items": rows}, path, name, []
