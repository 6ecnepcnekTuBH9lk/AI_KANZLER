from datetime import date
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from app.core.exceptions import InputError
from app.modules.merchandise import current, decisions, references, service
from openpyxl import load_workbook


def test_reference_versions_preserve_bound_set(tmp_path, updated_merchandise_files):
    _, _, archive = updated_merchandise_files
    root = tmp_path / "sets"
    first = references.bundle(root, archive)
    report = Path(tmp_path / "history/report.xlsx")
    second = references.publish(root, {"replacement.xlsx": report}, replacement="report")
    assert second["version"] != first["version"]
    assert references.get_version(root, first["version"]) == first
    assert references.active(root) == second
    malicious = tmp_path / "unsafe.zip"
    with ZipFile(malicious, "w") as z:
        z.writestr("../outside.xlsx", b"bogus")
    with pytest.raises(InputError, match="небезопасные пути"):
        references.bundle(root, malicious)
    assert references.active(root) == second


@pytest.mark.parametrize(
    ("cutoff", "expected"),
    [
        (date(2026, 9, 6), date(2026, 8, 30)),
        (date(2026, 9, 14), date(2026, 9, 13)),
        (date(2027, 1, 4), date(2027, 1, 3)),
    ],
)
def test_completed_week_always_excludes_fact_week(cutoff, expected):
    assert current.completed_sunday(cutoff) == expected


def test_partial_week_does_not_affect_accumulation_or_pace():
    weekly = {
        date(2026, 8, 3): 10,
        date(2026, 8, 10): 20,
        date(2026, 8, 17): 30,
        date(2026, 8, 24): 40,
        date(2026, 8, 31): 99999,
    }
    fact = {"weekly": weekly, "daily": {}}
    control = date(2026, 8, 30)
    assert current.facts_until(fact, date(2026, 8, 3), control)[0] == 100
    assert current.tempo(fact, control) == ([40, 30, 20, 10], 35, 15, 27)
    del weekly[date(2026, 8, 24)]
    assert current.facts_until(fact, date(2026, 8, 3), control)[0] is None
    assert current.tempo(fact, control)[-1] is None


@pytest.mark.parametrize(
    ("fact", "target", "forecast", "execution", "pace_ratio", "expected"),
    [
        (85, 75, 85, 1.12, None, "В ПЛАНЕ"),
        (78, 85, 96, 1.78, 1.1, "ХИТ"),
        (75, 85, 79, 1.05, 0.5, "РИСК"),
    ],
)
def test_sizes_do_not_override_commercial_status(fact, target, forecast, execution, pace_ratio, expected):
    assert (
        current.status(
            {
                "season_fact": fact,
                "season_plan": target,
                "forecast": forecast,
                "execution": execution,
                "pace_ratio": pace_ratio,
                "age": 35,
                "avg2": 4,
                "avg4": 4,
            },
            {"sizes_ok": False},
            {"type": "сезонный"},
            False,
        )
        == expected
    )


def test_status_inputs_and_revised_wb_fallback(updated_merchandise_files, tmp_path):
    commercial, wb_path, archive = updated_merchandise_files
    root = tmp_path / "references"
    saved = references.bundle(root, archive)
    article = load_workbook(commercial[0].path)
    template = [cell.value for cell in article.active[2]]
    for sku in ("6A-FULFILLED", "6A-NOBASE", "6A-WEEKABS"):
        article.active.append([sku, None, *template[2:]])
    article.save(commercial[0].path)
    article.close()
    category = load_workbook(commercial[1].path)
    for column in range(4, 10):
        cell = category.active.cell(2, column)
        cell.value /= 100
        cell.number_format = "0%"
    category.save(commercial[1].path)
    category.close()
    mp = load_workbook(wb_path)
    mp.active.append(["6A-NOTARGETWB", "Брюки", None, "сезонный", "6 месяцев"])
    mp.save(wb_path)
    mp.close()
    fact = load_workbook(commercial[2].path)
    for sku, base, weekly in (
        ("6A-FULFILLED", 100, [15] * 8),
        ("6A-NOBASE", None, [15] * 8),
        ("6A-WEEKABS", 100, [15] * 7 + [None]),
        ("6A-TESTWB", 100, [15] * 8),
        ("6A-NOTARGETWB", 100, [15] * 8),
    ):
        fact.active.append(
            [sku, "00042", "Брюки", "Брюки", base, -1, date(2026, 8, 3)]
            + [None] * 5
            + [-1, None, None, None, None]
            + weekly
            + [99999]
        )
    fact.save(commercial[2].path)
    fact.close()
    files = [
        SimpleNamespace(path=f, original_name=f.name, sha256=references.signature(f))
        for f in [*(entry.path for entry in commercial), wb_path]
    ]
    result, sections, _, _, _ = service.run(
        files,
        {"reference_root": str(root), "reference_version": saved["version"]},
        tmp_path / "result",
        lambda *_: None,
    )
    assert result["control_date"] == "2026-09-27"
    assert result["operational_snapshot_date"] == "2026-10-04"
    rows = {row["article"]: row for row in sections["articles"]}
    for sku, target in (("6A-FULFILLED", 0.7), ("6A-TESTWB", 0.8)):
        row = rows[sku]
        assert row["code"] == "00042"
        assert row["target"] == target
        assert row["season_fact"] == 120
        assert row["current_week"] == 15
        assert row["pace"] == 15
        assert row["status"] in {"ХИТ", "В ПЛАНЕ"}
        assert not row["status_blockers"]
        assert row["stock"] is None
        assert row["sizes"] is None
        assert row["historical"]["comparable_article"] is None
        assert row["trajectory_source"].startswith("Fallback: CATEGORY PLAN")
    for sku, clue in (
        ("6A-NOBASE", "начальный остаток"),
        ("6A-WEEKABS", "неделю W39"),
        ("6A-NOTARGETWB", "Target ST"),
    ):
        assert rows[sku]["status"] == "НЕДОСТАТОЧНО ДАННЫХ"
        assert any(clue in message for message in rows[sku]["status_blockers"])
    assert rows["6A-WEEKABS"]["season_fact"] is None
    assert rows["6A-WEEKABS"]["pace"] is None


@pytest.mark.parametrize("confirmed", [False, True])
def test_revised_second_wave_requires_first_batch_evidence(confirmed):
    result = decisions.second_wave(
        {"article": "TEST", "first_batch_sales": 99999, "second_not_arrived": confirmed},
        {"base": 100, "target": 0.8, "season_fact": 20, "preseason": 15, "pace": 2},
        {"target": 0.8, "second_date": date(2026, 9, 13), "second_qty": 20},
        date(2026, 8, 30),
        date(2027, 2, 28),
        revised=True,
    )
    assert result["first_sales"] == (20 if confirmed else None)
    assert result["forecast"] == (24 if confirmed else None)
    assert result["scenario_forecast"] == (None if confirmed else 24)
    assert result["risk"] is confirmed
    assert result["scenario_risk"] is not confirmed
