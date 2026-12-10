import datetime as dt
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook, load_workbook

from lumen import office
from lumen.office import OfficeError, _FormulaParser


def _sample(path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Vendite 2026"
    ws.append(["Data", "Cliente", "Regione", "Importo", "Pezzi"])
    rows = [("Rossi", "Nord", 1200.5, 3), ("Bianchi", "Sud", 800, 2), ("Rossi", "Nord", 300, 1),
            ("Verdi", "Centro", 2500, 7), ("bianchi", "Sud", 100, 1)]
    for i, (c, r, a, p) in enumerate(rows):
        ws.append([dt.date(2026, 1, i + 1), c, r, a, p])
        ws.cell(ws.max_row, 4).number_format = '#,##0.00 "€"'
    ws.append(["Totale", None, None, "=SUM(D2:D6)", "=SUM(E2:E6)"])
    wb.save(path)


class PivotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "vendite.xlsx"
        _sample(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def _apply(self, ops):
        data, log = office.edit_xlsx(self.path, ops)
        self.path.write_bytes(data)
        return log

    def test_sum_and_average_with_live_formulas(self):
        log = self._apply([{"op": "pivot", "sheet": "Vendite 2026", "group_by": "Cliente",
                            "values": ["Importo", {"column": "Pezzi", "function": "media"}], "chart": "bar"}])
        self.assertIn("Riepilogo Cliente", log[0])
        # I totali calcolati sono nel resoconto, così il modello li cita senza eseguire codice.
        self.assertIn("Verdi: 2.500,00 €; Rossi: 1.500,50 €; Bianchi: 900,00 € (totale 4.900,50 €)", log[0])
        wb = load_workbook(self.path)
        ws = wb["Riepilogo Cliente"]
        self.assertEqual([c.value for c in ws[1]], ["Cliente", "Totale Importo", "Media Pezzi"])
        # Ordinati per importo decrescente; «bianchi» e «Bianchi» sono lo stesso gruppo, come in Excel.
        self.assertEqual([ws.cell(r, 1).value for r in range(2, 5)], ["Verdi", "Rossi", "Bianchi"])
        self.assertTrue(ws["B2"].value.startswith("=SUMIFS('Vendite 2026'!$D:$D"))
        self.assertEqual(ws["B2"].number_format, '#,##0.00 "€"')
        self.assertEqual(len(ws._charts), 1)
        text = office.xlsx_text(self.path)
        self.assertIn("2500 (=SUMIFS", text)
        self.assertIn("1500.5 (=SUMIFS", text)
        self.assertIn("900 (=SUMIFS", text)
        self.assertIn("1.5 (=IFERROR(AVERAGEIFS", text)
        # Le medie non si sommano: nessuna riga dei totali.
        self.assertNotEqual(ws.cell(5, 1).value, "Totale")

    def test_count_percent_sorted_by_name_and_replace(self):
        self._apply([{"op": "pivot", "group_by": "Regione", "function": "conteggio", "percent": True, "sort": "nome"}])
        self._apply([{"op": "pivot", "group_by": "Regione", "function": "conteggio", "percent": True, "sort": "nome"}])
        wb = load_workbook(self.path)
        self.assertEqual(wb.sheetnames, ["Vendite 2026", "Riepilogo Regione"])
        ws = wb["Riepilogo Regione"]
        self.assertEqual([ws.cell(r, 1).value for r in range(2, 6)], ["Centro", "Nord", "Sud", "Totale"])
        text = office.xlsx_text(self.path)
        self.assertIn("0.4 (=IFERROR(B3/B$5,0))", text)
        self.assertIn("5 (=SUM(B2:B4))", text)

    def test_errors(self):
        with self.assertRaises(OfficeError):
            office.edit_xlsx(self.path, [{"op": "pivot", "group_by": "Inesistente"}])
        with self.assertRaises(OfficeError):
            office.edit_xlsx(self.path, [{"op": "pivot", "group_by": "Cliente", "name": "Vendite 2026"}])

    def test_criteria(self):
        m = _FormulaParser.matches
        self.assertTrue(m(5, ">3"))
        self.assertFalse(m(2, ">3"))
        self.assertTrue(m("Rossi", "ro*"))
        self.assertTrue(m("Rossi", "ROSSI"))
        self.assertFalse(m("x", "<>x"))
        self.assertTrue(m(None, ""))
        self.assertTrue(m(10, "10"))
        self.assertTrue(m(dt.datetime(2026, 1, 1), dt.datetime(2026, 1, 1)))


if __name__ == "__main__":
    unittest.main()
