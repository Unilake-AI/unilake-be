"""Render the same business report as an Excel workbook or a Vietnamese A4 PDF."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from functools import lru_cache
from html import escape
from io import BytesIO
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.modules.manager.report_center import display_date

BRAND = "B5122B"
ASSETS = Path(__file__).with_name("report_assets")


def excel(document):
    workbook = Workbook()
    summary = workbook.active
    summary.title = "Tổng quan"
    detail = workbook.create_sheet("Chi tiết dữ liệu")
    filters = workbook.create_sheet("Thông tin báo cáo")
    metadata = [
        ("Tên báo cáo", document["report"]["title"]),
        ("Phòng ban", document["department"]),
        ("Thời điểm tạo", document["created_at"]),
        *document["filters"].items(),
    ]
    write_sheet(summary, ["Chỉ số", "Giá trị"], document["summary"])
    write_sheet(detail, document["columns"], document["rows"])
    write_sheet(filters, ["Thông tin", "Giá trị"], metadata)
    if document["note"]:
        write_cell(summary.cell(summary.max_row + 2, 1), document["note"])
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def write_cell(cell, value):
    if isinstance(value, str):
        cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)[:32767]
        # A text cell never executes an expression, even when its value starts with '='.
        cell.data_type = "s"
    elif isinstance(value, datetime):
        cell.value = value.replace(tzinfo=None)
        cell.number_format = "dd/mm/yyyy hh:mm"
    else:
        cell.value = value
        if isinstance(value, date):
            cell.number_format = "dd/mm/yyyy"
        elif isinstance(value, int):
            cell.number_format = "#,##0"


def write_sheet(sheet, headers, rows):
    for row_id, row in enumerate([headers, *rows], start=1):
        for column_id, value in enumerate(row, start=1):
            cell = sheet.cell(row_id, column_id)
            write_cell(cell, value)
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            if row_id == 1:
                cell.fill = PatternFill("solid", fgColor=BRAND)
                cell.font = Font(color="FFFFFF", bold=True)
            elif row_id % 2 == 0:
                cell.fill = PatternFill("solid", fgColor="FAF1F3")
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for i, header in enumerate(headers, start=1):
        sheet.column_dimensions[get_column_letter(i)].width = min(45, max(16, len(header) * 1.2))


@lru_cache(maxsize=1)
def register_font():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    pdfmetrics.registerFont(TTFont("UniLakeInter", str(ASSETS / "InterVariable.ttf")))


def pdf(document):
    from reportlab.graphics.shapes import Drawing, Rect, String
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import (
        Image,
        LongTable,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        TableStyle,
    )

    register_font()
    red = colors.HexColor("#" + BRAND)
    styles = {
        "title": ParagraphStyle(
            "title", fontName="UniLakeInter", fontSize=23, leading=29, textColor=red
        ),
        "header": ParagraphStyle(
            "header", fontName="UniLakeInter", fontSize=8, leading=12, textColor=colors.white
        ),
        "body": ParagraphStyle(
            "body", fontName="UniLakeInter", fontSize=9, leading=13, splitLongWords=True
        ),
    }

    def paragraph(value, style="body"):
        return Paragraph(escape(display_date(value)), styles[style])

    buffer = BytesIO()
    layout = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        topMargin=35,
        bottomMargin=48,
        leftMargin=36,
        rightMargin=36,
        title=document["report"]["title"],
    )
    logo = Image(str(ASSETS / "logo.png"), width=30, height=30, kind="proportional")
    logo.hAlign = "LEFT"
    story = [logo, Spacer(1, 9), paragraph(document["report"]["title"], "title"), Spacer(1, 12)]
    story.extend(
        paragraph(f"{k}  {display_date(v)}")
        for k, v in [
            ("Phòng ban", document["department"]),
            ("Thời điểm tạo", document["created_at"]),
            *[(key, value) for key, value in document["filters"].items() if value is not None],
            *document["summary"],
        ]
    )
    if document["note"]:
        story.append(paragraph(document["note"]))
    story.append(Spacer(1, 14))
    chart_rows = document.get("chart_rows", document["rows"])
    chart_column = document.get("chart_column", 1)
    if (
        document["report"].get("chart")
        and "Lần nạp" not in document["columns"]
        and 2 <= len(chart_rows) <= 10
    ):
        values = [
            float(row[chart_column])
            for row in chart_rows
            if isinstance(row[chart_column], (int, float, Decimal))
        ]
        if len(values) == len(chart_rows) and max(values) > 0:
            chart = Drawing(480, 15 * len(values) + 12)
            for idx, (row, amount) in enumerate(zip(chart_rows, values, strict=True)):
                y = 15 * (len(values) - idx - 1) + 3
                label = display_date(row[0])
                chart.add(
                    String(
                        0,
                        y,
                        label if len(label) <= 38 else label[:35] + "...",
                        fontName="UniLakeInter",
                        fontSize=8,
                    )
                )
                chart.add(
                    Rect(191, y, 225 * amount / max(values), 9, fillColor=red, strokeColor=None)
                )
                chart.add(
                    String(
                        425, y, display_date(row[chart_column]), fontName="UniLakeInter", fontSize=8
                    )
                )
            story.extend([chart, Spacer(1, 12)])
    if document["rows"]:
        width = (A4[0] - 84) / len(document["columns"])
        table = LongTable(
            [
                [paragraph(cell, "header") for cell in document["columns"]],
                *[[paragraph(cell) for cell in row] for row in document["rows"]],
            ],
            colWidths=[width] * len(document["columns"]),
            repeatRows=1,
            splitInRow=1,
        )
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), red),
                    (
                        "ROWBACKGROUNDS",
                        (0, 1),
                        (-1, -1),
                        [colors.white, colors.HexColor("#FAF1F3")],
                    ),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 6),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        story.append(table)

    def footer(canvas, doc):
        canvas.setStrokeColor(red)
        canvas.line(42, 39, A4[0] - 42, 39)
        canvas.setFont("UniLakeInter", 8)
        canvas.drawString(42, 26, "UniLake AI")
        canvas.drawRightString(A4[0] - 42, 26, f"Trang {doc.page}")

    layout.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()
