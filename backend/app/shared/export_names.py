"""Public report names, fixed at the time the report is generated."""

from datetime import date, datetime, timedelta, timezone

from app.shared.models import now

MOSCOW = timezone(timedelta(hours=3))


def report_day(instant: datetime | None = None) -> date:
    return (instant if instant is not None else now()).astimezone(MOSCOW).date()


def export_name(title: str, day: date, extension: str, *, language: str | None = None) -> str:
    label = f" {language.upper()}" if language else ""
    return f"{title}{label} {day.isoformat()}.{extension}"
