import asyncio
import tempfile
import unittest
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, FloatObject, NameObject, NumberObject, TextStringObject

from lumen import pdf_tools, tools


def _name(value):
    return NameObject(value)


def write_form(path: Path) -> None:
    """Modulo di una pagina con un campo di testo «Nome» e una casella «Privacy»."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=595, height=842)

    def widget(kind, title, rect, **extra):
        data = {_name("/FT"): _name(kind), _name("/T"): TextStringObject(title), _name("/Type"): _name("/Annot"),
                _name("/Subtype"): _name("/Widget"), _name("/F"): NumberObject(4),
                _name("/Rect"): ArrayObject(FloatObject(v) for v in rect)}
        data.update(extra)
        return writer._add_object(DictionaryObject(data))

    text = widget("/Tx", "Nome", (100, 700, 400, 720), **{_name("/DA"): TextStringObject("/Helv 12 Tf 0 g")})
    box = widget("/Btn", "Privacy", (100, 650, 115, 665), **{
        _name("/V"): _name("/Off"), _name("/AS"): _name("/Off"),
        _name("/AP"): DictionaryObject({_name("/N"): DictionaryObject({_name("/Si"): DictionaryObject(),
                                                                       _name("/Off"): DictionaryObject()})})})
    page[_name("/Annots")] = ArrayObject([text, box])
    helv = DictionaryObject({_name("/Type"): _name("/Font"), _name("/Subtype"): _name("/Type1"),
                             _name("/BaseFont"): _name("/Helvetica")})
    writer._root_object[_name("/AcroForm")] = DictionaryObject({
        _name("/Fields"): ArrayObject([text, box]), _name("/DA"): TextStringObject("/Helv 0 Tf 0 g"),
        _name("/DR"): DictionaryObject({_name("/Font"): DictionaryObject({_name("/Helv"): helv})})})
    writer.write(path)


def write_blank(path: Path, pages: int, rotate: int = 0) -> None:
    writer = PdfWriter()
    for _ in range(pages):
        page = writer.add_blank_page(width=595, height=842)
        if rotate:
            page.rotate(rotate)
    writer.write(path)


class PdfHelpers(unittest.TestCase):
    def test_parse_pages(self):
        self.assertEqual(pdf_tools.parse_pages("1-3, 5", 6), [0, 1, 2, 4])
        self.assertEqual(pdf_tools.parse_pages("4-fine", 6), [3, 4, 5])
        self.assertEqual(pdf_tools.parse_pages("3-1", 6), [2, 1, 0])
        self.assertEqual(pdf_tools.parse_pages([1, "ultima"], 4), [0, 3])
        self.assertEqual(pdf_tools.parse_pages(None, 2), [0, 1])
        with self.assertRaisesRegex(pdf_tools.PdfError, "non esiste"):
            pdf_tools.parse_pages("9", 3)
        with self.assertRaises(pdf_tools.PdfError):
            pdf_tools.parse_pages("abc", 3)


class PdfTools(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ctx = tools.Ctx("chat-pdf", {"id": "progetto-pdf", "folder": str(self.root)})
        write_form(self.root / "modulo.pdf")
        write_blank(self.root / "a.pdf", 3)
        write_blank(self.root / "b.pdf", 2, rotate=90)

    def run_tool(self, name, args):
        return asyncio.run(tools.execute(name, args, self.ctx))

    def text(self, result):
        return result if isinstance(result, str) else result.text

    def test_form_fields_and_fill(self):
        listing = self.text(self.run_tool("pdf_form_fields", {"path": "modulo.pdf"}))
        self.assertIn("«Nome» (testo)", listing)
        self.assertIn("«Privacy» (casella) · valori: Si", listing)
        result = self.run_tool("edit_pdf", {"path": "modulo.pdf", "destination": "compilato.pdf", "operations": [
            {"op": "fill", "fields": {"Nome": "Mario Rossi", "Privacy": "sì"}}]})
        self.assertIn("compilati 2 campi", result.text)
        self.assertEqual(result.artifacts[0]["path"], "compilato.pdf")
        fields = PdfReader(self.root / "compilato.pdf").get_fields()
        self.assertEqual(fields["Nome"]["/V"], "Mario Rossi")
        self.assertEqual(fields["Privacy"]["/V"], "/Si")
        self.assertNotIn("/V", PdfReader(self.root / "modulo.pdf").get_fields()["Nome"])
        with self.assertRaisesRegex(ValueError, "Cognome"):
            self.run_tool("edit_pdf", {"path": "modulo.pdf", "operations": [{"op": "fill", "fields": {"Cognome": "x"}}]})
        with self.assertRaisesRegex(ValueError, "accetta: Si"):
            self.run_tool("edit_pdf", {"path": "modulo.pdf", "operations": [{"op": "fill", "fields": {"Privacy": "forse"}}]})

    def test_flatten_and_password(self):
        self.run_tool("edit_pdf", {"path": "modulo.pdf", "destination": "chiuso.pdf", "operations": [
            {"op": "fill", "fields": {"Nome": "Anna"}, "flatten": True}, {"op": "password", "password": "segreta"}]})
        reader = PdfReader(self.root / "chiuso.pdf")
        self.assertTrue(reader.is_encrypted)
        self.assertTrue(reader.decrypt("segreta"))
        self.assertFalse(reader.get_fields())
        self.assertIn("Anna", reader.pages[0].extract_text())
        with self.assertRaisesRegex(ValueError, "password"):
            self.run_tool("pdf_form_fields", {"path": "chiuso.pdf"})
        result = self.run_tool("edit_pdf", {"path": "chiuso.pdf", "password": "segreta", "destination": "aperto.pdf",
                                            "operations": [{"op": "metadata", "title": "Aperto"}]})
        self.assertIn("1 pagine", result.text)
        self.assertFalse(PdfReader(self.root / "aperto.pdf").is_encrypted)

    def test_pages_numbers_and_stamps(self):
        result = self.run_tool("edit_pdf", {"path": "a.pdf", "operations": [
            {"op": "append", "path": "b.pdf", "pages": "2"},
            {"op": "insert", "path": "modulo.pdf", "position": 1},
            {"op": "delete", "pages": "3"},
            {"op": "rotate", "pages": "1", "degrees": 180},
            {"op": "page_numbers", "format": "Pagina {n} di {totale}"},
            {"op": "watermark", "text": "BOZZA"},
            {"op": "stamp", "text": "Ricevuto – città", "pages": "1"}]})
        self.assertIn("aggiunte in fondo 1 pagine di b.pdf", result.text)
        reader = PdfReader(self.root / "a.pdf")
        self.assertEqual(len(reader.pages), 4)
        texts = [page.extract_text() for page in reader.pages]
        self.assertIn("Pagina 1 di 4", texts[0])
        self.assertIn("Ricevuto – città", texts[0])
        self.assertTrue(all("BOZZA" in text for text in texts))
        self.assertEqual(reader.pages[0].rotation, 0)  # la rotazione passa nel contenuto per scrivere diritto
        with self.assertRaisesRegex(ValueError, "tutte le pagine"):
            self.run_tool("edit_pdf", {"path": "b.pdf", "operations": [{"op": "delete", "pages": "1-fine"}]})
        self.run_tool("edit_pdf", {"path": "a.pdf", "destination": "estratto.pdf",
                                   "operations": [{"op": "keep", "pages": "4, 1"}]})
        self.assertEqual(len(PdfReader(self.root / "estratto.pdf").pages), 2)

    def test_combine_and_split(self):
        result = self.run_tool("combine_pdfs", {"sources": ["a.pdf", {"path": "b.pdf", "pages": "1"}],
                                                "destination": "unito.pdf"})
        self.assertIn("4 pagine", result.text)
        with self.assertRaisesRegex(ValueError, "diversa"):
            self.run_tool("combine_pdfs", {"sources": ["a.pdf", "b.pdf"], "destination": "a.pdf"})
        result = self.run_tool("split_pdf", {"path": "unito.pdf", "every": 3})
        self.assertIn("in 2 file in unito", result.text)
        self.assertEqual(sorted(p.name for p in (self.root / "unito").iterdir()),
                         ["unito - pagina 4.pdf", "unito - pagine 1-3.pdf"])
        self.run_tool("split_pdf", {"path": "unito.pdf", "destination": "parti", "ranges": ["1", "2-fine"]})
        self.assertEqual(len(list((self.root / "parti").iterdir())), 2)
        with self.assertRaises(PermissionError):
            asyncio.run(tools.execute("combine_pdfs", {"sources": ["a.pdf", "../x.pdf"], "destination": "u.pdf"}, self.ctx))

    def test_registry(self):
        for name in ("pdf_form_fields", "edit_pdf", "combine_pdfs", "split_pdf"):
            self.assertEqual(tools.TOOLS[name].group, "files")


if __name__ == "__main__":
    unittest.main()
