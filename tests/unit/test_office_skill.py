"""The office-documents skill's helpers build what they promise and check what they claim to check.

The helpers live in the skill directory and are imported from there, as an agent copying them would.
Everything that needs LibreOffice is skipped where it is not installed; the libraries come with the
``office`` extra.
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "skills" / "office-documents" / "scripts"
sys.path.insert(0, str(SCRIPTS))

pytest.importorskip("docx")
pytest.importorskip("openpyxl")
pytest.importorskip("pptx")
pytest.importorskip("matplotlib")
pytest.importorskip("reportlab")

import office_check  # noqa: E402
import office_common  # noqa: E402

needs_office = pytest.mark.skipif(office_common.soffice() is None, reason="LibreOffice is not installed")


def _chart(path: Path) -> Path:
    import charts

    charts.use("docx")
    fig, ax = charts.figure("docx-half")
    ax.bar(["2023", "2024"], [1.5, 2.5])
    ax.set_ylabel("Выручка, млн руб.")
    return charts.save(fig, path)


def _report(tmp_path: Path, long_table: bool = False):
    from docx_builder import Report, frac, sup

    doc = Report(author="Автор")
    doc.title_page(top=["Университет"], title=["КУРСОВАЯ РАБОТА"], right=["Выполнил: студент"], bottom="Город 2026")
    doc.contents()
    doc.heading("Введение", structural=True)
    doc.paragraph("Цель работы {cite:book}. Рисунок {fig:growth}, таблица {tab:data}.{note:Пояснение в сноске.}")
    doc.heading("Анализ")
    doc.heading("Данные", level=2)
    rows = [[f"Строка {i}", i * 1000.5] for i in range(1, 60 if long_table else 4)]
    doc.table(rows, header=["Показатель", "Значение, руб."], caption="Исходные данные", label="data", widths_cm=[10, 5])
    doc.figure(_chart(tmp_path / "growth.png"), "Рост выручки", label="growth")
    doc.formula(["K = ", frac("A", sup("B", "2"))], label="k")
    doc.paragraph("По формуле {eq:k} и источнику {cite:article|с. 12}.")
    doc.heading("Заключение", structural=True)
    doc.source("book", "Иванов, И. И. Финансовый анализ : учебник. — Москва : Юрайт, 2023. — 320 с.")
    doc.source("article", "Петров, П. П. Статья // Финансы. — 2024. — № 2. — С. 10–20.")
    doc.bibliography()
    return doc


def test_docx_has_real_headings_numbers_footnotes_and_clean_properties(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from docx import Document
    from docx.oxml.ns import qn

    monkeypatch.setattr(office_common, "soffice", lambda: None)
    result = _report(tmp_path).save(tmp_path / "work.docx")
    assert any("LibreOffice is not installed" in warning for warning in result.warnings)
    doc = Document(str(tmp_path / "work.docx"))
    headings = [(p.style.name, p.text) for p in doc.paragraphs if p.style.name.startswith("Heading")]
    assert ("Heading 1", "1 Анализ") in headings and ("Heading 2", "1.1 Данные") in headings
    assert ("Heading 1", "ВВЕДЕНИЕ") in headings and ("Heading 1", "СПИСОК ИСПОЛЬЗОВАННЫХ ИСТОЧНИКОВ") in headings
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "Цель работы [1]. Рисунок 1, таблица 1." in text
    assert "По формуле 1 и источнику [2, с. 12]." in text
    assert "1. Иванов" in text and "2. Петров" in text
    assert "{" not in text
    assert [p.text for p in doc.paragraphs if p.style.name == "Caption"] == ["Таблица 1 — Исходные данные", "Рисунок 1 — Рост выручки"]
    assert len(doc.tables) == 1 and doc.tables[0].rows[0]._tr.trPr.find(qn("w:tblHeader")) is not None
    assert len(doc.element.body.findall(".//" + qn("w:drawing"))) == 1
    assert doc.element.body.find(".//{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath") is not None
    with zipfile.ZipFile(tmp_path / "work.docx") as archive:
        assert "Пояснение в сноске." in archive.read("word/footnotes.xml").decode()
    props = doc.core_properties
    assert props.author == "Автор" and props.created.year >= 2026
    heading_font = doc.styles["Heading 1"].element.rPr.find(qn("w:rFonts"))
    assert heading_font.get(qn("w:ascii")) == "Times New Roman" and heading_font.get(qn("w:asciiTheme")) is None
    section = doc.sections[0]
    assert round(section.left_margin.cm, 1) == 3.0 and round(section.page_width.cm, 1) == 21.0
    assert office_check.check_docx(tmp_path / "work.docx") == 0


def test_a_placeholder_naming_nothing_stops_the_save(tmp_path: Path) -> None:
    from docx_builder import Report

    doc = Report()
    doc.paragraph("См. рисунок {fig:missing}.")
    with pytest.raises(ValueError, match="fig:missing"):
        doc.save(tmp_path / "bad.docx", fill_contents=False)


@needs_office
def test_docx_contents_get_page_numbers_and_a_long_table_is_continued(tmp_path: Path) -> None:
    from docx import Document

    result = _report(tmp_path, long_table=True).save(tmp_path / "work.docx", pdf=True)
    assert result.contents_filled, result
    assert result.continued_tables >= 1
    assert result.pdf is not None and result.pages and result.pages >= 5
    doc = Document(str(tmp_path / "work.docx"))
    entries = [p.text for p in doc.paragraphs if p.style.name.startswith("toc")]
    assert entries[0].startswith("ВВЕДЕНИЕ\t") and entries[0].split("\t")[1].isdigit()
    assert any(p.text == "Продолжение таблицы 1" for p in doc.paragraphs)
    pages = office_common.pdf_page_texts(result.pdf)
    assert "КУРСОВАЯ РАБОТА" in pages[0] and "СОДЕРЖАНИЕ" in pages[1]
    assert office_check.check_pdf(result.pdf) == 0


def _workbook(path: Path, broken: bool = False) -> Path:
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, Reference

    wb = Workbook()
    ws = wb.active
    ws.title = "Исходные данные"
    ws.append(["Год", "Выручка", "Расходы"])
    for year, revenue, costs in ((2023, 120, 100), (2024, 150, 0 if broken else 110)):
        ws.append([year, revenue, costs])
    calc = wb.create_sheet("Расчёт")
    calc["A1"] = "Рентабельность 2024"
    calc["B1"] = "='Исходные данные'!B3/'Исходные данные'!C3-1"
    calc["B2"] = "=SUM('Исходные данные'!B2:B3)"
    chart = BarChart()
    chart.add_data(Reference(ws, min_col=2, min_row=1, max_row=3), titles_from_data=True)
    ws.add_chart(chart, "E2")
    wb.save(path)
    return path


@needs_office
def test_xlsx_check_finds_a_formula_error_by_cell(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert office_check.check_xlsx(_workbook(tmp_path / "bad.xlsx", broken=True)) == 1
    assert "Расчёт!B1 = #DIV/0!" in capsys.readouterr().out


@needs_office
def test_xlsx_recalc_stores_results_in_the_file_and_keeps_the_chart(tmp_path: Path) -> None:
    from openpyxl import load_workbook

    path = _workbook(tmp_path / "book.xlsx")
    assert load_workbook(path, data_only=True)["Расчёт"]["B2"].value is None
    assert office_check.recalc(path) == 0
    values = load_workbook(path, data_only=True)["Расчёт"]
    assert values["B2"].value == 270 and abs(values["B1"].value - (150 / 110 - 1)) < 1e-9
    assert load_workbook(path)["Расчёт"]["B2"].value == "=SUM('Исходные данные'!B2:B3)"
    assert office_check._charts_in(path) == 1
    assert not (tmp_path / "book.formulas-only.xlsx").exists()


def test_pptx_deck_is_wide_and_refuses_an_overfull_slide(tmp_path: Path) -> None:
    from pptx import Presentation
    from pptx_builder import Deck

    deck = Deck()
    deck.title("Курсовая работа", "2026", notes="Вступление")
    deck.bullets("Задачи", ["Собрать данные", ("за два года", 1), "Посчитать"], notes="Пояснить")
    deck.picture("Рост", _chart(tmp_path / "growth.png"), caption="Рисунок 1 — Рост")
    deck.chart("Выручка", ["2023", "2024"], {"Выручка": [1.5, 2.5]})
    deck.table("Итоги", [["ROE", "19,1 %"]], header=["Показатель", "2024"])
    with pytest.raises(ValueError, match="split it"):
        deck.bullets("Слишком много", [str(n) for n in range(9)])
    path = deck.save(tmp_path / "deck.pptx")
    prs = Presentation(str(path))
    assert len(prs.slides) == 5 and abs(prs.slide_width / prs.slide_height - 16 / 9) < 0.01
    assert prs.slides[1].notes_slide.notes_text_frame.text == "Пояснить"
    assert office_check.check_pptx(path) == 0


def test_reportlab_pdf_keeps_cyrillic_text(tmp_path: Path) -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas

    font = office_common.find_font("serif") or office_common.find_font("sans")
    if font is None:
        pytest.skip("no TrueType font with Cyrillic on this machine")
    pdfmetrics.registerFont(TTFont("Body", str(font)))
    path = tmp_path / "ru.pdf"
    page = canvas.Canvas(str(path), pagesize=A4)
    page.setFont("Body", 14)
    page.drawString(72, 750, "Съешь же ещё этих мягких французских булок")
    page.save()
    text = office_common.pdf_page_texts(path)[0]
    assert "Съешь же ещё этих мягких французских булок" in " ".join(text.split())
    assert office_check.check_pdf(path) == 0


def test_render_pages_draws_every_page_and_a_contact_sheet(tmp_path: Path) -> None:
    import render_pages
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    path = tmp_path / "two.pdf"
    page = canvas.Canvas(str(path), pagesize=A4)
    for number in (1, 2):
        page.drawString(72, 750, f"page {number}")
        page.showPage()
    page.save()
    try:
        assert render_pages.main([str(path), "--dpi", "30"]) == 0
    except office_common.OfficeUnavailable:
        pytest.skip("neither pdftoppm nor pypdfium2 here")
    out = tmp_path / "two-pages"
    assert sorted(p.name for p in out.iterdir()) == ["page-1.png", "page-2.png", "sheet-1.png"]


def test_render_pages_says_plainly_when_nothing_can_convert(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    import render_pages

    monkeypatch.setattr(office_common, "soffice", lambda: None)
    (tmp_path / "x.docx").write_bytes(b"")
    assert render_pages.main([str(tmp_path / "x.docx")]) == 2
    assert "LibreOffice is not installed" in capsys.readouterr().err
