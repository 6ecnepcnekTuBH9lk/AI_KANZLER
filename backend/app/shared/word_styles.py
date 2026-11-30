"""Corporate page, paragraph and table styles for generated Word reports."""

from app.shared.excel_styles import BLACK, BORDER, HEADER
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

FONT_NAME = "Times New Roman"


def _font(owner, size):
    font = owner.font
    font.name = FONT_NAME
    font.size = Pt(size)
    font.color.rgb = RGBColor.from_string(BLACK)
    props = owner.element.get_or_add_rPr().get_or_add_rFonts()
    for attribute in tuple(props.attrib):
        if attribute.lower().endswith("theme"):
            del props.attrib[attribute]
    for script in ("ascii", "hAnsi", "eastAsia", "cs"):
        props.set(qn(f"w:{script}"), FONT_NAME)


def style_document(document):
    section = document.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.left_margin, section.right_margin = Cm(3), Cm(1)
    section.top_margin = section.bottom_margin = Cm(2)
    for name in (
        "Normal",
        "Body Text",
        "Title",
        "Subtitle",
        "Caption",
        "List Paragraph",
        "List Bullet",
        "List Number",
        *(f"Heading {i}" for i in range(1, 10)),
    ):
        style = document.styles[name]
        main_heading = name == "Title" or name.startswith("Heading ")
        _font(style, 14 if name in {"Title", "Heading 1"} else 12)
        style.font.bold = main_heading
        style.font.italic = False
        fmt = style.paragraph_format
        fmt.first_line_indent = Cm(1.25 if name in {"Normal", "Body Text"} else 0)
        fmt.alignment = (
            WD_ALIGN_PARAGRAPH.CENTER
            if name == "Title"
            else WD_ALIGN_PARAGRAPH.JUSTIFY
            if name in {"Normal", "Body Text"}
            else WD_ALIGN_PARAGRAPH.LEFT
        )
        fmt.line_spacing = 1.5
        fmt.space_before = Pt(8 if name.startswith("Heading ") else 0)
        fmt.space_after = Pt(4 if main_heading else 0)
        fmt.keep_with_next = main_heading
        if name in {"List Bullet", "List Number"}:
            fmt.left_indent, fmt.first_line_indent = Cm(0.64), Cm(-0.32)
        for border in style.element.xpath("./w:pPr/w:pBdr"):
            border.getparent().remove(border)

    style = document.styles.add_style("KANZLER Table Text", WD_STYLE_TYPE.PARAGRAPH)
    style.base_style = document.styles["Normal"]
    _font(style, 12)
    style.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.LEFT
    style.paragraph_format.first_line_indent = Cm(0)
    style.paragraph_format.line_spacing = 1


def style_table(table, *, widths=None):
    table.style = "Table Grid"
    table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    if widths:
        table.autofit = False
        for column, width in zip(table.columns, widths, strict=True):
            column.width = Cm(width)
        margins = OxmlElement("w:tblCellMar")
        for edge in ("left", "right"):
            margin = OxmlElement(f"w:{edge}")
            margin.set(qn("w:w"), "48")
            margin.set(qn("w:type"), "dxa")
            margins.append(margin)
        table._tbl.tblPr.insert_element_before(margins, "w:tblLook")
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        border = OxmlElement(f"w:{edge}")
        border.set(qn("w:val"), "single")
        border.set(qn("w:sz"), "4")
        border.set(qn("w:color"), BORDER)
        borders.append(border)
    table._tbl.tblPr.insert_element_before(borders, "w:tblLayout", "w:tblCellMar", "w:tblLook")
    size = 11 if len(table.columns) >= 6 else 12
    for index, row in enumerate(table.rows):
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        for column, cell in enumerate(row.cells):
            if widths:
                cell.width = Cm(widths[column])
            if index == 0:
                shading = OxmlElement("w:shd")
                shading.set(qn("w:fill"), HEADER)
                cell._tc.get_or_add_tcPr().append(shading)
            for paragraph in cell.paragraphs:
                paragraph.style = "KANZLER Table Text"
                paragraph.paragraph_format.keep_with_next = index == 0
                for run in paragraph.runs:
                    _font(run, size)
                    run.bold = index == 0
