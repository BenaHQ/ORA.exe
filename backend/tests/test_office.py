import asyncio
import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lumen import office, rag, tools, workspace


class OfficeBuilders(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_markdown_blocks_cover_common_structures(self):
        blocks = office.markdown_blocks(
            "# Titolo\n\nUn paragrafo\nsu due righe.\n\n- uno\n  - due\n1. primo\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n"
            "> citazione\n\n---\n\n<!-- pagebreak -->\n\n```\ncodice\n```\n\n![Grafico](img.png)")
        kinds = [b["type"] for b in blocks]
        self.assertEqual(kinds, ["heading", "paragraph", "item", "item", "item", "table", "quote", "rule", "pagebreak",
                                 "code", "image"])
        self.assertEqual(blocks[1]["text"], "Un paragrafo su due righe.")
        self.assertEqual(blocks[3]["level"], 1)
        self.assertTrue(blocks[4]["ordered"])
        self.assertEqual(blocks[5]["rows"], [["1", "2"]])

    def test_inline_runs(self):
        runs = office.inline_runs("a **b** *c* `d` [e](https://x.it)")
        self.assertIn({"text": "b", "bold": True}, runs)
        self.assertIn({"text": "c", "italic": True}, runs)
        self.assertIn({"text": "d", "code": True}, runs)
        self.assertIn({"text": "e", "url": "https://x.it"}, runs)

    def test_docx_roundtrip_and_preview(self):
        path = self.root / "r.docx"
        path.write_bytes(office.build_docx("# Relazione\n\nTesto **forte**.\n\n- punto\n\n| Voce | Euro |\n|---|---|\n| A | 3 |"))
        text = rag.extract_text(path)
        self.assertIn("Relazione", text)
        self.assertIn("Voce | Euro", text)
        html = office.preview_html(path)
        self.assertIn('<h1 class="title">', html)
        self.assertIn("<b>forte</b>", html)
        self.assertIn("<ul>", html)
        self.assertNotIn("<script", html)

    def test_docx_rejects_empty_and_missing_images(self):
        with self.assertRaises(office.OfficeError):
            office.build_docx("   ")
        with self.assertRaises(office.OfficeError):
            office.build_docx("![x](manca.png)", resolve_image=lambda rel: self.root / rel)

    def test_cell_values_follow_italian_conventions(self):
        self.assertEqual(office._cell_value("12"), (12, None))
        self.assertEqual(office._cell_value("12,5"), (12.5, None))
        self.assertEqual(office._cell_value("9.100"), (9100, "#,##0"))
        self.assertEqual(office._cell_value("1.234,50")[0], 1234.5)
        self.assertEqual(office._cell_value("12%"), (0.12, "0.0%"))
        self.assertEqual(office._cell_value("1.200 €"), (1200.0, '#,##0.00 "€"'))
        self.assertEqual(office._cell_value("2026-12-08"), (dt.date(2026, 12, 8), "dd/mm/yyyy"))
        self.assertEqual(office._cell_value("08/12/2026"), (dt.date(2026, 12, 8), "dd/mm/yyyy"))
        self.assertEqual(office._cell_value("=SUM(A1:A2)"), ("=SUM(A1:A2)", None))
        self.assertEqual(office._cell_value("testo"), ("testo", None))

    def test_xlsx_totals_chart_and_text(self):
        from openpyxl import load_workbook
        path = self.root / "v.xlsx"
        path.write_bytes(office.build_xlsx([
            {"name": "Vendite: Q4?", "columns": ["Mese", "Ricavi"], "rows": [["Ott", 10], ["Nov", "20"]], "totals": True,
             "chart": {"type": "line", "categories": "Mese", "values": ["Ricavi"]}},
            {"name": "Vendite: Q4?", "rows": [["x"]]},
        ]))
        wb = load_workbook(path)
        self.assertEqual(wb.sheetnames, ["Vendite  Q4", "Vendite  Q4 (2)"])
        ws = wb.worksheets[0]
        self.assertEqual(ws["B3"].value, 20)
        self.assertEqual(ws["A4"].value, "Totale")
        self.assertEqual(ws["B4"].value, "=SUM(B2:B3)")
        self.assertEqual(ws.freeze_panes, "A2")
        self.assertEqual(len(ws._charts), 1)
        text = office.extract_text(path)
        self.assertIn("Foglio «Vendite  Q4»", text)
        self.assertIn("=SUM(B2:B3)", text)
        html = office.preview_html(path)
        self.assertIn('href="#s1"', html)
        self.assertIn('class="charts"', html)  # il grafico è disegnato nell'anteprima
        self.assertNotIn(">None<", html)  # un titolo vuoto non diventa «None»

    def test_formulas_are_computed_for_preview_and_reading(self):
        path = self.root / "calcoli.xlsx"
        path.write_bytes(office.build_xlsx([
            {"name": "Dati", "columns": ["Voce", "Importo", "Quota"],
             "rows": [["A", 10, "=B2/B$5"], ["B", 30, "=B3/B$5"], ["C", "=B2*2+1", "=ROUND(B4/B5;2)"]], "totals": True,
             "number_formats": {"Quota": "0.0%"}},
            {"name": "Riepilogo", "rows": [["Media", "=AVERAGE(Dati!B2:B4)"], ["Max", "=MAX(Dati!B2:B4)"],
                                           ["Se", '=IF(B1>20,"alto","basso")'], ["Testo", '="Tot: "&Dati!B5'],
                                           ["Zero", "=1/0"], ["Ignota", "=VLOOKUP(1,A1:B2,2)"], ["Ciclo", "=B7+1"]]},
        ]))
        text = office.extract_text(path)
        self.assertIn("| 5 | Totale | 61 (=SUM(B2:B4))", text)
        self.assertIn("0.4918032787 (=B3/B$5)", text)
        self.assertIn("0.34 (=ROUND(B4/B5;2))", text)
        html = office.preview_html(path)
        self.assertIn(">16,4%<", html)  # 10/61
        self.assertIn(">alto<", html)
        self.assertIn(">Tot: 61<", html)
        self.assertIn("#DIV/0!", html)
        self.assertIn("=VLOOKUP(1,A1:B2,2)", html)
        self.assertIn("=B7+1", html)

    def test_format_number_italian(self):
        self.assertEqual(office.format_number(1234567.891, "#,##0.00"), "1.234.567,89")
        self.assertEqual(office.format_number(0.125, "0.0%"), "12,5%")
        self.assertEqual(office.format_number(1200, '#,##0.00 "€"'), "1.200,00 €")
        self.assertEqual(office.format_number(-5, "#,##0"), "-5")
        self.assertEqual(office.format_number(2026, "General"), "2026")
        self.assertEqual(office.format_number(2.5, "General"), "2,5")
        self.assertEqual(office.format_number(True, "General"), "VERO")

    def test_brand_settings_are_validated_and_applied(self):
        from PIL import Image
        self.assertIsNone(office.brand_from({}))
        self.assertIsNone(office.brand_from({"company": "", "accent": "rosso", "logo": str(self.root / "manca.png")}))
        logo = self.root / "logo.png"
        Image.new("RGB", (60, 20), "red").save(logo)
        brand = office.brand_from({"company": "Studio Rossi", "accent": "#b41e3c", "font": "Georgia<script>",
                                   "footer": "Riservato", "logo": str(logo)})
        self.assertEqual((brand.accent, brand.font, brand.logo), ("B41E3C", "Georgiascript", logo))
        docx_path = self.root / "b.docx"
        docx_path.write_bytes(office.build_docx("# Titolo\n\nTesto", brand=brand))
        import docx
        d = docx.Document(str(docx_path))
        self.assertEqual(d.styles["Normal"].font.name, "Georgiascript")
        self.assertIn("Studio Rossi", d.sections[0].header.paragraphs[0].text)
        self.assertIn("Riservato", d.sections[0].footer.paragraphs[0].text)
        self.assertEqual(str(d.styles["Heading 1"].font.color.rgb), "B41E3C")
        xlsx_path = self.root / "b.xlsx"
        xlsx_path.write_bytes(office.build_xlsx([{"columns": ["A"], "rows": [[1]]}], brand=brand))
        from openpyxl import load_workbook
        self.assertEqual(load_workbook(xlsx_path).active["A1"].fill.fgColor.rgb, "00B41E3C")
        pptx_path = self.root / "b.pptx"
        pptx_path.write_bytes(office.build_pptx([{"title": "Uno", "bullets": ["a"]}, {"title": "Due"}], brand=brand))
        from pptx import Presentation
        slide = Presentation(str(pptx_path)).slides[0]
        self.assertTrue(any(s.shape_type == 13 for s in slide.shapes))
        self.assertIn("Riservato", office.pptx_text(pptx_path))
        self.assertEqual(office._FONT.get(), "Calibri")

    def test_xlsx_rejects_bad_input(self):
        for bad in ([], [{"rows": "no"}], ["foglio"]):
            with self.assertRaises(office.OfficeError):
                office.build_xlsx(bad)

    def test_pptx_layouts_text_and_preview(self):
        path = self.root / "p.pptx"
        path.write_bytes(office.build_pptx([
            {"layout": "title", "title": "Piano", "subtitle": "2027"},
            {"title": "Punti", "bullets": ["Uno", "  Sotto"], "notes": "Ricorda"},
            {"layout": "two_columns", "title": "Confronto", "left": {"title": "Pro", "bullets": ["A"]}, "right": ["B"]},
            {"layout": "table", "title": "Dati", "table": {"columns": ["X"], "rows": [[1]]}},
            {"layout": "stats", "title": "KPI", "stats": [{"value": "9", "label": "NPS"}]},
            {"layout": "quote", "quote": "Citazione", "author": "Io"},
            {"layout": "inesistente", "title": "Ripiego", "bullets": ["ok"]},
            {"layout": "closing", "title": "Grazie"},
        ], theme="scuro"))
        text = office.extract_text(path)
        self.assertIn("## Diapositiva 8", text)
        self.assertIn("Note del relatore: Ricorda", text)
        self.assertIn("Ripiego", text)
        html = office.preview_html(path)
        self.assertEqual(html.count('class="slide"'), 8)
        self.assertIn("cqw", html)
        self.assertEqual(office.summary(path), "8 diapositive")

    def test_pptx_image_requires_existing_file(self):
        with self.assertRaises(office.OfficeError):
            office.build_pptx([{"layout": "image", "title": "x", "image": "no.png"}], resolve_image=lambda rel: self.root / rel)

    def test_preview_escapes_document_text(self):
        path = self.root / "x.docx"
        path.write_bytes(office.build_docx("<script>alert(1)</script>"))
        self.assertNotIn("<script>alert", office.preview_html(path))

    def test_export_pdf_reports_missing_office(self):
        source = self.root / "a.docx"
        source.write_bytes(office.build_docx("ciao"))
        with patch.object(office, "office_available", return_value={"word": False, "excel": False, "powerpoint": False}):
            with self.assertRaisesRegex(office.OfficeError, "Microsoft Office"):
                office.export_pdf(source, self.root / "a.pdf")
        with self.assertRaises(office.OfficeError):
            office.export_pdf(self.root / "a.txt", self.root / "a.pdf")


class OfficeTools(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.project = {"id": "progetto-office", "folder": str(self.root)}
        self.ctx = tools.Ctx("chat-office", self.project)

    def run_tool(self, name, args):
        return asyncio.run(tools.execute(name, args, self.ctx))

    def test_create_tools_write_files_and_report_artifacts(self):
        result = self.run_tool("create_document", {"path": "out/relazione.docx", "content": "# Ciao\n\nTesto"})
        self.assertTrue((self.root / "out" / "relazione.docx").is_file())
        self.assertEqual(result.artifacts, [{"kind": "document", "path": "out/relazione.docx", "name": "relazione.docx"}])
        self.run_tool("create_spreadsheet", {"path": "f.xlsx", "sheets": [{"columns": ["A"], "rows": [[1]]}]})
        self.run_tool("create_presentation", {"path": "p.pptx", "slides": [{"title": "Uno"}]})
        self.assertEqual(sorted(p.name for p in self.root.glob("*.*")), ["f.xlsx", "p.pptx"])
        self.assertFalse(list(self.root.rglob("*.tmp")))
        text = asyncio.run(tools.read_file(self.ctx, "f.xlsx"))
        self.assertIn("Foglio", text)
        preview = workspace.read_preview(self.root, "f.xlsx")
        self.assertEqual(preview["kind"], "document")
        self.assertIn("Foglio", preview["text"])

    def test_create_tools_validate_paths_and_content(self):
        with self.assertRaises(ValueError):
            self.run_tool("create_document", {"path": "nota.txt", "content": "x"})
        with self.assertRaises(ValueError):
            self.run_tool("create_spreadsheet", {"path": "f.xlsx", "sheets": []})
        with self.assertRaises(PermissionError):
            self.run_tool("create_document", {"path": "../fuori.docx", "content": "x"})
        with self.assertRaises(ValueError):
            self.run_tool("create_presentation", {"path": str(self.root / "assoluto.pptx"), "slides": [{"title": "x"}]})

    def test_move_file_never_overwrites(self):
        (self.root / "a.txt").write_text("a", encoding="utf-8")
        (self.root / "b.txt").write_text("b", encoding="utf-8")
        message = self.run_tool("move_file", {"source": "a.txt", "destination": "archivio/2026/a.txt"})
        self.assertIn("archivio/2026/a.txt", message)
        self.assertTrue((self.root / "archivio" / "2026" / "a.txt").is_file())
        with self.assertRaises(FileExistsError):
            self.run_tool("move_file", {"source": "b.txt", "destination": "archivio/2026/a.txt"})
        with self.assertRaises(ValueError):
            self.run_tool("move_file", {"source": "archivio", "destination": "altro"})
        self.assertEqual((self.root / "b.txt").read_text(encoding="utf-8"), "b")

    def test_edit_spreadsheet_keeps_totals_chart_and_copy(self):
        self.run_tool("create_spreadsheet", {"path": "f.xlsx", "sheets": [{
            "name": "Fatture", "title": "Fatture", "columns": ["Cliente", "Importo", "Stato"],
            "rows": [["Rossi", 100, "Aperta"], ["Bianchi", 200, "Aperta"]], "totals": True,
            "chart": {"type": "column", "categories": "Cliente", "values": ["Importo"]}}]})
        result = self.run_tool("edit_spreadsheet", {"path": "f.xlsx", "operations": [
            {"op": "append_rows", "rows": [["Verdi", 300, "Aperta"], {"Cliente": "Neri", "Importo": "1.000"}]},
            {"op": "update_rows", "match": {"Cliente": "rossi"}, "set": {"Stato": "Pagata"}},
            {"op": "delete_rows", "match": {"Cliente": "Bianchi"}},
            {"op": "set", "cells": {"E1": "Aggiornato"}}]})
        self.assertIn("sopra la riga dei totali", result.text)
        text = asyncio.run(tools.read_file(self.ctx, "f.xlsx"))
        self.assertIn("| 4 | Rossi | 100 | Pagata |", text)
        self.assertNotIn("Bianchi", text)
        self.assertIn("1400 (=SUM(B4:B6))", text)
        import re
        import zipfile
        chart = zipfile.ZipFile(self.root / "f.xlsx").read("xl/charts/chart1.xml").decode()
        self.assertIn("$B$4:$B$6", chart)
        self.run_tool("edit_spreadsheet", {"path": "f.xlsx", "destination": "copia.xlsx",
                                           "operations": [{"op": "rename_sheet", "sheet": "Fatture", "name": "2026"}]})
        self.assertIn("«Fatture»", asyncio.run(tools.read_file(self.ctx, "f.xlsx")))
        self.assertIn("«2026»", asyncio.run(tools.read_file(self.ctx, "copia.xlsx")))
        with self.assertRaisesRegex(ValueError, "Cognome"):
            self.run_tool("edit_spreadsheet", {"path": "f.xlsx", "operations": [
                {"op": "update_rows", "match": {"Cognome": "x"}, "set": {"Stato": "y"}}]})
        self.assertTrue(re.search(r"Modifica 1", str(self._error(
            {"path": "f.xlsx", "operations": [{"op": "boh"}]}))))

    def _error(self, args):
        try:
            self.run_tool("edit_spreadsheet", args)
        except ValueError as e:
            return e
        self.fail("attesa un'eccezione")

    def test_shift_formula_follows_excel_rules(self):
        self.assertEqual(office._shift_formula("=SUM(B2:B9)+C10", "S", True, 5, 2), "=SUM(B2:B11)+C12")
        self.assertEqual(office._shift_formula("=B5+'Altro'!B9+LOG10(2)", "S", True, 5, -1), "=#REF!+'Altro'!B9+LOG10(2)")
        self.assertEqual(office._shift_formula("=Dati!A7&\"A7\"", "Dati", False, 3, 1), "=Dati!A8&\"A7\"")

    def test_fill_template_single_and_series(self):
        import docx
        template = docx.Document()
        paragraph = template.add_paragraph()
        for part in ("Gentile {{", "Nome", "}}, importo {{Importo}} €, data {{Data}}. {{Firma}}"):
            paragraph.add_run(part)
        template.save(self.root / "modello.docx")
        self.assertIn("Nome", self.run_tool("template_fields", {"template": "modello.docx"}))
        result = self.run_tool("fill_template", {"template": "modello.docx", "destination": "out/anna.docx",
                                                 "values": {"nome": "Anna", "Importo": 1234.5, "Data": "2026-12-31"}})
        self.assertIn("Firma", result.text)
        text = docx.Document(self.root / "out" / "anna.docx").paragraphs[0].text
        self.assertEqual(text, "Gentile Anna, importo 1.234,50 €, data 2026-12-31. {{Firma}}")
        self.run_tool("create_spreadsheet", {"path": "clienti.xlsx", "sheets": [{"columns": ["Nome", "Importo"],
                                                                                 "rows": [["Anna", 10], ["Luca", 20], ["Luca", 30]]}]})
        result = self.run_tool("fill_template", {"template": "modello.docx", "destination": "lettere", "data": "clienti.xlsx",
                                                 "file_name": "Lettera {{Nome}}", "values": {"Firma": "Ufficio"}})
        names = sorted(p.name for p in (self.root / "lettere").iterdir())
        self.assertEqual(names, ["Lettera Anna.docx", "Lettera Luca (2).docx", "Lettera Luca.docx"])
        self.assertEqual(len(result.artifacts), 3)
        self.assertIn("Ufficio", docx.Document(self.root / "lettere" / "Lettera Luca.docx").paragraphs[0].text)
        with self.assertRaises(ValueError):
            self.run_tool("fill_template", {"template": "modello.docx", "destination": "modello.docx", "values": {}})

    def test_email_draft_with_attachment_and_preview(self):
        (self.root / "nota.txt").write_text("ciao", encoding="utf-8")
        result = self.run_tool("create_email_draft", {"subject": "Offerta 2027", "to": "a@example.com, b@example.com",
                                                      "body": "Buongiorno,\n\n- punto **uno**\n- punto due\n\nSaluti,\nUfficio",
                                                      "attachments": ["nota.txt"]})
        self.assertEqual(result.artifacts[0]["path"], "email/Offerta 2027.eml")
        raw = (self.root / "email" / "Offerta 2027.eml").read_bytes()
        self.assertIn(b"X-Unsent: 1", raw)
        self.assertIn(b"<li>punto <b>uno</b></li>", raw.replace(b"=\r\n", b""))
        page = office.preview_html(self.root / "email" / "Offerta 2027.eml")
        self.assertIn("nota.txt", page)
        self.assertIn("Saluti,\nUfficio", page)
        self.run_tool("create_email_draft", {"subject": "Offerta 2027", "body": "x"})
        self.assertTrue((self.root / "email" / "Offerta 2027 (2).eml").is_file())
        with self.assertRaises(ValueError):
            self.run_tool("create_email_draft", {"subject": "x", "body": "y", "to": "non-un-indirizzo"})
        with self.assertRaises(PermissionError):
            self.run_tool("create_email_draft", {"subject": "x", "body": "y", "attachments": ["../segreto.txt"]})

    def test_edit_document_sections_and_replacements(self):
        import docx
        self.run_tool("create_document", {"path": "c.docx", "content": "# Contratto\n\n## Prezzo\n\nCosto **5.000** euro.\n\n"
                                                                    "## Recesso\n\nPreavviso di 30 giorni.\n\n## Firme\n\nData"})
        outline = self.run_tool("document_outline", {"path": "c.docx"})
        self.assertIn("## Recesso (1 paragrafi)", outline)
        result = self.run_tool("edit_document", {"path": "c.docx", "destination": "c-rev.docx", "operations": [
            {"op": "replace", "find": "5.000", "replace": "5.500"},
            {"op": "insert", "section": "Prezzo", "content": "- IVA esclusa"},
            {"op": "replace_section", "section": "Recesso", "content": "Preavviso di **60** giorni.\n\n| A | B |\n|---|---|\n| 1 | 2 |"},
            {"op": "append", "content": "Allegato A"},
            {"op": "delete", "contains": "Data"}]})
        self.assertIn("sostituite 1 occorrenze", result.text)
        doc = docx.Document(self.root / "c-rev.docx")
        texts = [p.text for p in doc.paragraphs]
        self.assertEqual(texts, ["Contratto", "Prezzo", "Costo 5.500 euro.", "IVA esclusa", "Recesso",
                                 "Preavviso di 60 giorni.", "Firme", "Allegato A"])
        self.assertEqual(doc.paragraphs[3].style.name, "List Bullet")
        self.assertEqual(len(doc.tables), 1)
        self.assertTrue(doc.paragraphs[2].runs[1].bold)
        self.assertIn("5.000", "".join(p.text for p in docx.Document(self.root / "c.docx").paragraphs))
        with self.assertRaisesRegex(ValueError, "non compare"):
            self.run_tool("edit_document", {"path": "c.docx", "operations": [{"op": "replace", "find": "assente", "replace": "x"}]})
        # Una sezione senza contenuto si riscrive senza toccare le sezioni successive.
        self.run_tool("edit_document", {"path": "c-rev.docx", "operations": [
            {"op": "delete", "contains": "Preavviso"}, {"op": "replace_section", "section": "Recesso", "content": "Nuovo"}]})
        texts = [p.text for p in docx.Document(self.root / "c-rev.docx").paragraphs]
        self.assertEqual(texts[4:], ["Recesso", "Nuovo", "Firme", "Allegato A"])

    def test_edit_presentation_lumen_and_standard_decks(self):
        from pptx import Presentation
        self.run_tool("create_presentation", {"path": "d.pptx", "theme": "aziendale", "slides": [
            {"layout": "title", "title": "Piano"}, {"title": "Obiettivi", "bullets": ["Crescita 10%"]},
            {"layout": "closing", "title": "Grazie"}]})
        result = self.run_tool("edit_presentation", {"path": "d.pptx", "operations": [
            {"op": "replace", "find": "10%", "replace": "12%"},
            {"op": "add_slide", "layout": "stats", "title": "Numeri", "stats": [{"value": "40", "label": "clienti"}], "position": 3},
            {"op": "set_text", "slide": 2, "title": "Obiettivi 2027", "bullets": ["Crescita 12%", "  Italia"]},
            {"op": "notes", "slide": 2, "notes": "Due minuti"},
            {"op": "move_slide", "slide": 3, "to": 2}]})
        self.assertIn("aggiunta la diapositiva 3", result.text)
        text = office.pptx_text(self.root / "d.pptx")
        self.assertIn("## Diapositiva 2\nNumeri", text)
        self.assertIn("•  Crescita 12%\n  –  Italia", text)
        self.assertIn("Note del relatore: Due minuti", text)
        self.assertIn("3 / 4", text)
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text = "Titolo"
        deck.save(self.root / "std.pptx")
        self.run_tool("edit_presentation", {"path": "std.pptx", "destination": "std2.pptx", "operations": [
            {"op": "add_slide", "title": "Nuova", "bullets": ["a", "  b"]}, {"op": "delete_slide", "slide": 1}]})
        self.assertEqual(office.pptx_text(self.root / "std2.pptx"), "## Diapositiva 1\nNuova\na\n  b")
        self.assertEqual(len(Presentation(self.root / "std.pptx").slides), 1)
        with self.assertRaisesRegex(ValueError, "non esiste"):
            self.run_tool("edit_presentation", {"path": "std.pptx", "operations": [{"op": "delete_slide", "slide": 9}]})

    def test_compare_documents_redline(self):
        import docx
        self.run_tool("create_document", {"path": "v1.docx", "content": "Il prezzo è 5.000 euro.\n\nClausola da togliere.\n\nFine."})
        self.run_tool("create_document", {"path": "v2.docx", "content": "Il prezzo è 5.500 euro.\n\nFine.\n\nNuova clausola."})
        result = self.run_tool("compare_documents", {"original": "v1.docx", "revised": "v2.docx"})
        self.assertIn("1 paragrafi modificati, 1 aggiunti, 1 eliminati", result.text)
        self.assertIn("tolto: 5.000", result.text)
        doc = docx.Document(self.root / "confronto-v2.docx")
        struck = [r.text for p in doc.paragraphs for r in p.runs if r.font.strike]
        underlined = [r.text for p in doc.paragraphs for r in p.runs if r.underline and r.text != "testo aggiunto"]
        self.assertIn("5.000", struck)
        self.assertIn("Clausola da togliere.", struck)
        self.assertIn("Nuova clausola.", underlined)
        self.assertEqual(office._group_parts([("del", "a"), ("same", " "), ("del", "b"), ("ins", "c"), ("same", " x")]),
                         [("del", "a b"), ("ins", " c"), ("same", " x")])

    def test_tools_are_registered_in_files_group(self):
        names = {s["function"]["name"] for s in tools.available_specs(["files"], "full")}
        self.assertTrue({"create_document", "create_spreadsheet", "create_presentation", "export_pdf", "move_file",
                         "edit_spreadsheet", "fill_template", "template_fields", "create_email_draft"} <= names)
        self.assertEqual(tools.risk_of("create_spreadsheet"), "write")
        self.assertEqual(tools.decision("create_document", "ask"), "ask")


class Library(unittest.TestCase):
    def setUp(self):
        from lumen import config, db
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(db, "DB_PATH", self.data / "test.db"))
        self.enterContext(patch.object(config, "SETTINGS_PATH", self.data / "settings.json"))
        db.init()
        workspace.init()
        self.addCleanup(self.close_db)
        self.db = db
        self.root = self.data / "lavoro"
        self.root.mkdir()

    def close_db(self):
        self.db.conn().close()
        del self.db._local.conn

    def record(self, chat_id, path, kind, created, undone=None):
        self.db.execute("INSERT INTO file_changes(id, chat_id, path, kind, created, workspace_root, undone) VALUES (?,?,?,?,?,?,?)",
                        (self.db.new_id(), chat_id, path, kind, created, str(self.root), undone))

    def test_items_keep_latest_existing_documents(self):
        from lumen import library
        self.db.execute("INSERT INTO projects(id, name, created) VALUES ('p1', 'Clienti', 1)")
        self.db.execute("INSERT INTO chats(id, project_id, title, created, updated) VALUES ('c1', 'p1', 'Offerta', 1, 1)")
        self.db.execute("INSERT INTO chats(id, title, created, updated) VALUES ('c2', 'Altro', 1, 1)")
        (self.root / "offerta.docx").write_bytes(b"x")
        (self.root / "conti.xlsx").write_bytes(b"x")
        (self.root / "note.txt").write_text("x", encoding="utf-8")
        self.record("c1", "offerta.docx", "added", 10)
        self.record("c1", "offerta.docx", "modified", 20)
        self.record("c2", "conti.xlsx", "added", 15)
        self.record("c2", "sparito.pptx", "added", 16)
        self.record("c2", "note.txt", "added", 17)
        self.record("c2", "annullato.docx", "added", 18, undone=19)
        self.record("c1", "eliminato.pdf", "deleted", 21)
        items = library.items()
        self.assertEqual([(i["chat_id"], i["name"], i["kind"]) for i in items],
                         [("c1", "offerta.docx", "word"), ("c2", "conti.xlsx", "excel")])
        self.assertEqual(items[0]["project_name"], "Clienti")
        self.assertEqual([i["name"] for i in library.items(kind="excel")], ["conti.xlsx"])
        self.assertEqual([i["name"] for i in library.items(query="offer")], ["offerta.docx"])
        self.assertEqual([i["name"] for i in library.items(project_id="p1")], ["offerta.docx"])


if __name__ == "__main__":
    unittest.main()
