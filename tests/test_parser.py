import zipfile

import pytest

from pageforge.parser import InvalidDocument, parse


def test_multipage_pdf(tmp_path):
    from reportlab.pdfgen.canvas import Canvas

    src = tmp_path / "file.pdf"
    pdf = Canvas(str(src))
    for line in ["Batch 14", "Invoice 42", ""]:
        pdf.drawString(110, 700, line)
        pdf.showPage()
    pdf.save()
    rows = list(parse(src, "pdf"))
    assert [r.text for r in rows] == ["Batch 14", "Invoice 42", ""]
    assert rows[-1].method == "blank" and rows[-1].number == rows[-1].total == 3


def test_docx_order_and_table(tmp_path):
    from docx import Document

    doc = Document()
    doc.add_paragraph("交付统计")
    t = doc.add_table(rows=2, cols=2)
    for row, pair in zip(t.rows, [["城市", "数量"], ["广州", "12"]], strict=True):
        for cell, value in zip(row.cells, pair, strict=True):
            cell.text = value
    doc.add_paragraph("结束")
    path = tmp_path / "in.docx"
    doc.save(path)
    unit = next(parse(path, "docx"))
    assert unit.text.index("交付") < unit.text.index("| 广州 | 12 |") < unit.text.index("结束")


def test_spreadsheet_separates_sheets(tmp_path):
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.append(["name", "count"])
    sheet.append(["A|B", 0])
    book.create_sheet("备注").append(["无"])
    path = tmp_path / "in.xlsx"
    book.save(path)
    a, b = parse(path, "xlsx")
    assert "A\\|B | 0" in a.text and b.title == "备注"


def test_presentation(tmp_path):
    from pptx import Presentation

    slides = Presentation()
    for i in range(3):
        s = slides.slides.add_slide(slides.slide_layouts[0])
        s.shapes.title.text = f"标题 {i}"
    path = tmp_path / "in.pptx"
    slides.save(path)
    assert [u.text for u in parse(path, "pptx")] == ["标题 0", "标题 1", "标题 2"]


def test_bad_format_and_invalid_encoding(tmp_path):
    path = tmp_path / "x"
    path.write_bytes(b"\xff\x01")
    for kind, error in [
        ("txt", "invalid_utf8"),
        ("pdf", "format_mismatch"),
        ("docx", "invalid_archive"),
        ("exe", "unsupported_format"),
    ]:
        with pytest.raises(InvalidDocument, match=error):
            list(parse(path, kind))


def test_rejects_dangerous_container_before_open(tmp_path):
    path = tmp_path / "x"
    with zipfile.ZipFile(path, "w") as f:
        for name in ["../nope", "[Content_Types].xml", "word/document.xml"]:
            f.writestr(name, "test")
    with pytest.raises(InvalidDocument, match="unsafe_archive"):
        list(parse(path, "docx"))


def test_table_ceiling_and_unit_limit(tmp_path):
    from openpyxl import Workbook

    book = Workbook()
    book.active.cell(row=20000, column=1, value="sparse")
    path = tmp_path / "file.xlsx"
    book.save(path)
    with pytest.raises(InvalidDocument, match="table_limit"):
        list(parse(path, "xlsx"))
    path.write_text("\f" * 501)
    with pytest.raises(InvalidDocument, match="unit_limit"):
        list(parse(path, "txt"))
