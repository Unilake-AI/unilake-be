"""Khung chung của các báo cáo định kỳ Phòng Đào tạo và bộ in PDF.

Mỗi báo cáo (kết quả học tập, tổ chức giảng dạy, quy mô đào tạo, chất lượng dữ liệu) chỉ cần dựng
một `PeriodicReport`: vài câu kết luận, 4 thẻ chỉ số, các mục trả lời một câu hỏi nghiệp vụ, và lưu
ý về dữ liệu. Giao diện xem trước (JSON) và file PDF dùng chung đúng đối tượng này nên luôn khớp nhau.

Quy ước nội dung (áp dụng cho mọi báo cáo):
- Câu kết luận do code tạo từ số liệu, không do mô hình ngôn ngữ viết.
- Mỗi con số đi kèm một so sánh (so với tổng, với mốc, hoặc với kỳ trước).
- Bảng chỉ liệt kê tối đa `TOP_N` dòng, phần còn lại ghi "và N ... khác".
"""

from __future__ import annotations

from datetime import UTC, datetime
from html import escape
from io import BytesIO
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

TOP_N = 10


class ReportKpi(BaseModel):
    """Một thẻ chỉ số: tên, con số, một dòng so sánh."""

    label: str
    value: str
    context: str


class ReportBand(BaseModel):
    """Một mức trong thanh phân bố (ví dụ "Đạt 100%: 8 học phần")."""

    label: str
    count: int
    unit: str = "học phần"  # đơn vị in sau con số
    tone: Literal["normal", "bad"] = "normal"  # "bad": tô đỏ khi có ít nhất 1 mục


class ReportTable(BaseModel):
    title: str
    columns: list[str]
    rows: list[list[str]]
    note: str | None = None  # ví dụ "và 7 học phần khác"
    empty_text: str | None = None  # hiện khi không có dòng nào (tin tốt hoặc thiếu dữ liệu)


class ReportSection(BaseModel):
    key: str
    title: str  # câu hỏi nghiệp vụ
    takeaway: str
    bands: list[ReportBand] = Field(default_factory=list)
    table: ReportTable | None = None


class PeriodicReport(BaseModel):
    """Một báo cáo định kỳ hoàn chỉnh; giao diện xem trước và file PDF dựng từ cùng dữ liệu này."""

    kind: str = "results"  # results | teaching | scale | quality
    title: str
    department: str
    period_label: str  # "HK1 · 2026-2027" hoặc "Tính đến 11/12/2026"
    faculty_label: str | None
    published_at: datetime | None
    generated_at: datetime
    conclusion: list[str]
    kpis: list[ReportKpi]
    sections: list[ReportSection]
    data_warnings: list[str]
    thresholds_note: str


def fmt_pct(value: float | None) -> str:
    """12.5 -> "12,5%"; None -> "—"."""
    if value is None:
        return "—"
    text = f"{value:.1f}".rstrip("0").rstrip(".")
    return f"{text.replace('.', ',')}%"


def fmt_num(value: int) -> str:
    """1234 -> "1.234" (dấu chấm ngăn hàng nghìn kiểu Việt Nam)."""
    return f"{value:,}".replace(",", ".")


def more_text(hidden: int, noun: str) -> str | None:
    """Ghi chú dưới bảng khi đã cắt bớt: "và 7 học phần khác"."""
    return f"và {fmt_num(hidden)} {noun} khác" if hidden > 0 else None


_VN = ZoneInfo("Asia/Ho_Chi_Minh")


def _local(moment: datetime) -> datetime:
    """Giờ in trên báo cáo theo giờ Việt Nam (DB và server lưu UTC)."""
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(_VN)


def render_pdf(report: PeriodicReport) -> bytes:
    """In báo cáo ra PDF khổ A4: logo, kết luận, thẻ chỉ số, từng mục, lưu ý dữ liệu."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import (
        Image,
        KeepTogether,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    from app.modules.manager.report_exports import ASSETS, BRAND, register_font

    register_font()
    red = colors.HexColor("#" + BRAND)
    ink = colors.HexColor("#172033")
    muted = colors.HexColor("#64748B")
    font = "UniLakeInter"

    def style(name: str, size: float, color=ink, leading: float | None = None) -> ParagraphStyle:
        return ParagraphStyle(
            name, fontName=font, fontSize=size, leading=leading or size * 1.4, textColor=color
        )

    st = {
        "title": style("title", 20, red, 26),
        "meta": style("meta", 8.5, muted),
        "h2": style("h2", 12, ink, 17),
        "body": style("body", 9.5),
        "small": style("small", 8, muted),
        "kpi_label": style("kpi_label", 8, muted),
        "kpi_value": style("kpi_value", 16, ink, 20),
        "cell": style("cell", 8.5),
        "head": style("head", 8, colors.white),
    }

    def p(text: str, key: str = "body") -> Paragraph:
        return Paragraph(escape(text), st[key])

    width = A4[0] - 72
    story: list = []
    logo = Image(str(ASSETS / "logo.png"), width=28, height=28, kind="proportional")
    logo.hAlign = "LEFT"
    story += [logo, Spacer(1, 8), p(report.title, "title"), Spacer(1, 4)]
    scope = f"{report.period_label}" + (
        f" · {report.faculty_label}" if report.faculty_label else ""
    )
    meta = f"{report.department} · {scope}"
    if report.published_at:
        meta += f" · Số liệu công bố {_local(report.published_at):%d/%m/%Y}"
    meta += f" · Tạo lúc {_local(report.generated_at):%d/%m/%Y %H:%M}"
    story += [p(meta, "meta"), Spacer(1, 12)]

    box = Table(
        [[p("Kết luận", "h2")], *[[p(f"• {line}")] for line in report.conclusion]],
        colWidths=[width],
    )
    box.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#FFF7ED")),
                ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#FED7AA")),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    story += [box, Spacer(1, 12)]

    kpi_cells = [
        [p(k.label, "kpi_label"), p(k.value, "kpi_value"), p(k.context, "small")]
        for k in report.kpis
    ]
    kpi_table = Table(
        [[Table([[c] for c in cell]) for cell in kpi_cells]],
        colWidths=[width / len(kpi_cells)] * len(kpi_cells),
    )
    kpi_table.setStyle(
        TableStyle(
            [
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    story += [kpi_table, Spacer(1, 14)]

    for idx, section in enumerate(report.sections, start=1):
        block: list = [p(f"{idx}. {section.title}", "h2"), Spacer(1, 2)]
        if section.takeaway:
            block += [p(section.takeaway), Spacer(1, 6)]
        if section.bands:
            biggest = max((b.count for b in section.bands), default=0) or 1
            band_rows = []
            for band in section.bands:
                bar = Table([[""]], colWidths=[max(2, 220 * band.count / biggest)], rowHeights=[8])
                tone = red if band.tone == "bad" and band.count else colors.HexColor("#94A3B8")
                bar.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), tone)]))
                band_rows.append(
                    [p(band.label, "cell"), bar, p(f"{fmt_num(band.count)} {band.unit}", "cell")]
                )
            bands = Table(band_rows, colWidths=[130, 240, 80])
            bands.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
            block += [bands, Spacer(1, 8)]
        table = section.table
        if table:
            if table.rows:
                col = width / len(table.columns)
                widths = [
                    col * 1.8,
                    *([(width - col * 1.8) / (len(table.columns) - 1)] * (len(table.columns) - 1)),
                ]
                grid = Table(
                    [
                        [p(h, "head") for h in table.columns],
                        *[[p(c, "cell") for c in row] for row in table.rows],
                    ],
                    colWidths=widths,
                    repeatRows=1,
                )
                grid.setStyle(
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
                        ]
                    )
                )
                block.append(grid)
                if table.note:
                    block += [Spacer(1, 3), p(table.note, "small")]
            elif table.empty_text:
                block.append(p(table.empty_text, "small"))
        story += [KeepTogether(block), Spacer(1, 14)]

    if report.data_warnings:
        story += [
            p("Lưu ý về dữ liệu", "h2"),
            *[p(f"• {w}", "small") for w in report.data_warnings],
            Spacer(1, 8),
        ]
    story.append(p(report.thresholds_note, "small"))

    def footer(canvas, doc) -> None:
        canvas.setStrokeColor(red)
        canvas.line(36, 36, A4[0] - 36, 36)
        canvas.setFont(font, 8)
        canvas.drawString(36, 24, f"UniLake AI · {report.title} · {scope}")
        canvas.drawRightString(A4[0] - 36, 24, f"Trang {doc.page}")

    buffer = BytesIO()
    SimpleDocTemplate(
        buffer,
        pagesize=A4,
        topMargin=32,
        bottomMargin=48,
        leftMargin=36,
        rightMargin=36,
        title=report.title,
    ).build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()
