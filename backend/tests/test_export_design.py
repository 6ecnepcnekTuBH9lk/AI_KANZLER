from datetime import UTC, date, datetime
from urllib.parse import unquote

import pytest
from app.core.config import Settings
from app.main import create_app
from app.modules.merchandise.workbook import style_report_sheet
from app.modules.shipment_documents.reporting import table
from app.shared.excel_styles import ERROR, HEADER, SUCCESS, WARNING, plain_number_format
from app.shared.export_names import export_name, report_day
from app.shared.models import Job
from app.shared.word_styles import style_document, style_table
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from openpyxl.formatting.rule import ColorScaleRule, FormulaRule
from openpyxl.styles import Font, PatternFill


@pytest.mark.parametrize(
    ("title", "language", "extension"),
    [
        ("Проверка отгрузочных документов", "ru", "xlsx"),
        ("Проверка отгрузочных документов", "en", "xlsx"),
        ("Артикулы коллекции с кодами ТНВЭД", None, "xlsx"),
        ("График отгрузок", None, "xlsx"),
        ("Проверка переноса", None, "csv"),
        ("Проверка переноса", None, "json"),
        ("Анализ продаж", None, "xlsx"),
        ("Сопоставление сертификатов", None, "xlsx"),
        ("Сверка заказов и инвойсов", "ru", "xlsx"),
        ("Сверка заказов и инвойсов", "en", "xlsx"),
        ("GMROI поставок и партий", None, "xlsx"),
        ("GMROI поставок и партий", None, "docx"),
        ("GMROI коллекций", None, "xlsx"),
        ("GMROI коллекций", None, "docx"),
    ],
)
def test_public_name_at_moscow_midnight(title, language, extension):
    assert report_day(datetime(2026, 11, 26, 20, 59, tzinfo=UTC)) == date(2026, 11, 26)
    day = report_day(datetime(2026, 11, 26, 21, tzinfo=UTC))
    stem = title + (" " + language.upper() if language else "")
    assert export_name(title, day, extension, language=language) == f"{stem} 2026-11-27.{extension}"


def test_generated_table_styles_roundtrip(tmp_path):
    book = Workbook()
    sheet = book.active
    table(
        sheet,
        ["Артикул", "Шт.", "Статус"],
        [(f"A{i}", i, status) for i, status in enumerate(("match", "mismatch", "missing"), -1)],
        (12, 12, 12),
        numeric=(2,),
        statuses=("match", "mismatch", "missing"),
    )
    path = tmp_path / "result.xlsx"
    book.save(path)
    result = load_workbook(path)
    sheet = result.active
    assert sheet.sheet_view.showGridLines
    assert sheet.freeze_panes == "A2" and sheet.auto_filter.ref == "A1:C4"
    assert sheet["A1"].font.bold and sheet["A1"].fill.fgColor.rgb[-6:] == HEADER
    assert sheet["B2"].fill.patternType is None
    assert sheet["B2"].value == -1 and sheet["B2"].data_type == "n"
    assert sheet["B2"].number_format == "#,##0;-#,##0;0"
    for cell, color in zip(sheet["C"][1:], (SUCCESS, ERROR, WARNING), strict=True):
        assert cell.fill.fgColor.rgb[-6:] == color and cell.font.color.rgb[-6:] == "000000"
    result.close()


def test_plain_number_format_keeps_literal_and_condition():
    assert plain_number_format('[Red][<0]-0.00;"[Red]"0.00;[Color12]0') == '[<0]-0.00;"[Red]"0.00;0'


def test_approved_template_keeps_predicates_formulas_and_number_formats(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.append(["Итог", "Статус"])
    sheet.append(["=SUM(A3:A4)", "РИСК"])
    sheet.append([1.125])
    sheet.append([-1.125])
    sheet.merge_cells("C1:E1")
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = "A1:B4"
    sheet["A1"].fill = PatternFill("solid", fgColor="FF17365D")
    sheet["A3"].fill = PatternFill("solid", fgColor="FFFFFFFF")
    sheet["A2"].number_format = "#,##0.000;[Red]-#,##0.000"
    formula = FormulaRule(
        formula=['B2="РИСК"'],
        stopIfTrue=True,
        fill=PatternFill(bgColor="FFFFF2CC"),
        font=Font(color="FFFF0000"),
    )
    sheet.conditional_formatting.add("B2:B4", formula)
    sheet.conditional_formatting.add(
        "A3:A4",
        ColorScaleRule(
            start_type="min",
            start_color="FFF8696B",
            mid_type="percentile",
            mid_value=40,
            mid_color="FFFFEB84",
            end_type="max",
            end_color="FF63BE7B",
        ),
    )
    style_report_sheet(sheet)
    path = tmp_path / "styled.xlsx"
    book.save(path)
    result = load_workbook(path)
    sheet = result.active
    assert sheet.sheet_view.showGridLines
    assert sheet["A3"].fill.patternType is None
    assert sheet["A1"].fill.fgColor.rgb[-6:] == HEADER
    assert sheet["A2"].value == "=SUM(A3:A4)" and sheet["A2"].data_type == "f"
    assert sheet["A2"].number_format == "#,##0.000;-#,##0.000"
    assert sheet["A4"].value == -1.125 and sheet["A4"].data_type == "n"
    assert str(sheet.merged_cells) == "C1:E1"
    assert sheet.freeze_panes == "A2" and sheet.auto_filter.ref == "A1:B4"
    rule = sheet.conditional_formatting["B2:B4"][0]
    assert rule.formula == ['B2="РИСК"'] and rule.priority == 1 and rule.stopIfTrue
    assert rule.dxf.fill.bgColor.rgb[-6:] == WARNING and rule.dxf.font.color.rgb[-6:] == "000000"
    scale = sheet.conditional_formatting["A3:A4"][0].colorScale
    assert [entry.type for entry in scale.cfvo] == ["min", "percentile", "max"]
    assert scale.cfvo[1].val == 40
    assert [color.rgb[-6:] for color in scale.color] == [ERROR, WARNING, SUCCESS]
    result.close()


def test_word_styles_roundtrip(tmp_path):
    document = Document()
    style_document(document)
    document.add_heading("Анализ GMROI", 0)
    document.add_paragraph("Текст")
    table = document.add_table(rows=2, cols=6)
    table.cell(0, 0).text = "Заголовок"
    table.cell(1, 0).text = "Значение"
    style_table(table)
    path = tmp_path / "report.docx"
    document.save(path)
    document = Document(path)
    page = document.sections[0]
    assert abs(page.page_width.cm - 21) < 0.01 and abs(page.page_height.cm - 29.7) < 0.01
    assert tuple(
        round(x.cm) for x in (page.left_margin, page.right_margin, page.top_margin, page.bottom_margin)
    ) == (3, 1, 2, 2)
    normal = document.styles["Normal"]
    assert normal.font.size == Pt(12) and normal.paragraph_format.line_spacing == 1.5
    assert abs(normal.paragraph_format.first_line_indent - Cm(1.25)) < 700
    assert normal.paragraph_format.alignment == WD_ALIGN_PARAGRAPH.JUSTIFY
    for name in ("Normal", "Title", "Heading 1", "Heading 2", "List Bullet", "List Number", "Caption"):
        style = document.styles[name]
        assert style.font.name == "Times New Roman" and str(style.font.color.rgb) == "000000"
        fonts = style.element.rPr.rFonts
        assert {fonts.get(qn(f"w:{script}")) for script in ("ascii", "hAnsi", "eastAsia", "cs")} == {
            "Times New Roman",
        }
        assert not any(key.lower().endswith("theme") for key in fonts.attrib)
    assert document.styles["Title"].paragraph_format.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert document.styles["Title"].font.size == Pt(14) and document.styles["Title"].font.bold
    table = document.tables[0]
    assert table.rows[0]._tr.xpath("./w:trPr/w:tblHeader")
    assert table.cell(0, 0)._tc.xpath("./w:tcPr/w:shd")[0].get(qn("w:fill")) == HEADER
    assert not table.cell(1, 0)._tc.xpath("./w:tcPr/w:shd")
    headline = table.cell(0, 0).paragraphs[0]
    assert headline.paragraph_format.keep_with_next
    assert headline.runs[0].font.size == Pt(11)
    assert headline.style.paragraph_format.first_line_indent == 0


def test_history_keeps_published_names_and_serves_legacy_download(tmp_path, monkeypatch):
    storage = tmp_path / "storage"
    settings = Settings(storage, f"sqlite:///{(storage / 'database' / 'test.db').as_posix()}")
    app = create_app(settings)
    dates = [
        datetime(2026, 11, 26, 21, tzinfo=UTC),
        datetime(2026, 12, 1, tzinfo=UTC),
    ]
    with TestClient(app) as client:
        folder = storage / "results"
        monkeypatch.setattr("app.shared.export_names.now", lambda: dates[0])
        name = export_name("График отгрузок", report_day(), "xlsx")
        for identifier, result in (
            ("old", {}),
            ("new", {"report_names": {"csv": "Проверка переноса 2026-11-27.csv"}}),
        ):
            path = folder / identifier / "source-storage.xlsx"
            path.parent.mkdir()
            path.write_bytes(b"xlsx-bytes")
            path.with_name("report.csv").write_bytes(b"csv-bytes")
            with app.state.sessions.begin() as session:
                session.add(
                    Job(
                        id=identifier,
                        module="shipment_schedule",
                        title="График отгрузок",
                        status="completed",
                        file_ids=[],
                        result=result,
                        output_path=str(path),
                        output_name=name if identifier == "new" else "Раньше.xlsx",
                    )
                )
        monkeypatch.setattr("app.shared.export_names.now", lambda: dates[1])
        for op in client.get("/api/history").json()["items"]:
            url = f"/api/shipment-schedule/runs/{op['id']}"
            download = client.get(url + "/export")
            assert download.content == b"xlsx-bytes"
            assert op["output_name"] in unquote(download.headers["Content-Disposition"])
            csv = client.get(url + "/report")
            expected = "Проверка переноса 2026-11-27.csv" if op["id"] == "new" else "Проверка переноса.csv"
            assert csv.content == b"csv-bytes" and expected in unquote(csv.headers["Content-Disposition"])
