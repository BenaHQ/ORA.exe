import datetime as dt
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook, load_workbook

from lumen import office
from lumen.office import OfficeError

TODAY = dt.date.today()


def _invoices(path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Fatture"
    ws.append(["Numero", "Cliente", "Scadenza", "Importo", "Stato"])
    rows = [("F-1", "Rossi", TODAY - dt.timedelta(days=10), 1200, "Aperta"),
            ("F-2", "Bianchi", TODAY + dt.timedelta(days=3), 800, "Aperta"),
            ("F-3", "Verdi", TODAY + dt.timedelta(days=40), 2500, "Pagata"),
            ("F-4", "Rossi", TODAY - dt.timedelta(days=2), 300, "Pagata"),
            ("F-2", "Neri", TODAY, 50, "Aperta")]
    for r in rows:
        ws.append(list(r))
    ws.append(["Totale", None, None, "=SUM(D2:D6)", None])
    wb.save(path)


class HighlightTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "fatture.xlsx"
        _invoices(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def _apply(self, ops):
        data, log = office.edit_xlsx(self.path, ops)
        self.path.write_bytes(data)
        return log

    def test_rules_count_and_stay_out_of_total_row(self):
        log = self._apply([
            {"op": "highlight", "column": "Scadenza", "when": "scaduto", "whole_row": True},
            {"op": "highlight", "column": "Scadenza", "when": "in_scadenza", "value": 7, "style": "giallo"},
            {"op": "highlight", "column": "Importo", "when": ">", "value": 1000, "style": "verde"},
            {"op": "highlight", "column": "Numero", "when": "duplicati"},
            {"op": "highlight", "column": "Stato", "when": "contiene", "value": "pag"},
            {"op": "highlight", "column": "Importo", "when": "top", "value": 2},
        ])
        self.assertIn("A2:E6", log[0])
        for line, hits in zip(log, [2, 2, 2, 2, 2, 2]):
            self.assertIn(f"Oggi corrispondono {hits} righe", line)
        ws = load_workbook(self.path).active
        self.assertEqual(len(list(ws.conditional_formatting)), 5)

    def test_rules_follow_added_and_deleted_rows(self):
        self._apply([{"op": "highlight", "column": "Importo", "when": ">", "value": 1000},
                     {"op": "dropdown", "column": "Stato", "options": ["Aperta", "Pagata"]}])
        self._apply([{"op": "append_rows", "rows": [["F-6", "Gialli", TODAY.isoformat(), 5000, "Aperta"]]}])
        ws = load_workbook(self.path).active
        self.assertEqual([str(cf.sqref) for cf in ws.conditional_formatting], ["D2:D7"])
        self.assertEqual(str(ws.data_validations.dataValidation[0].sqref), "E2:E7")
        self._apply([{"op": "delete_rows", "row": 2, "count": 1}])
        ws = load_workbook(self.path).active
        self.assertEqual([str(cf.sqref) for cf in ws.conditional_formatting], ["D2:D6"])
        self.assertEqual(str(ws.data_validations.dataValidation[0].sqref), "E2:E6")

    def test_dropdown_and_number_validation(self):
        log = self._apply([
            {"op": "dropdown", "column": "Stato", "options": ["Aperta", "Pagata", "Sollecitata"]},
            {"op": "dropdown", "column": "Stato", "options": ["Aperta", "Chiusa"]},
            {"op": "dropdown", "column": "Importo", "type": "number", "min": 0, "max": 100000},
            {"op": "dropdown", "column": "Cliente", "options": ["Rossi, Mario", "Bianchi"]},
        ])
        self.assertIn("Aperta, Chiusa", log[1])
        wb = load_workbook(self.path)
        dvs = {str(dv.sqref): dv for dv in wb["Fatture"].data_validations.dataValidation}
        self.assertEqual(dvs["E2:E6"].formula1, '"Aperta,Chiusa"')  # la seconda regola sostituisce la prima
        self.assertEqual((dvs["D2:D6"].type, dvs["D2:D6"].formula1, dvs["D2:D6"].formula2), ("decimal", "0", "100000"))
        # Le scelte con la virgola vanno in un foglio nascosto.
        self.assertEqual(wb["Elenchi"].sheet_state, "hidden")
        self.assertIn("Elenchi", dvs["B2:B6"].formula1)

    def test_preview_shows_fills(self):
        self._apply([{"op": "highlight", "column": "Scadenza", "when": "past", "whole_row": True},
                     {"op": "highlight", "column": "Importo", "when": "bars"},
                     {"op": "format", "range": "A1:E1", "fill": "#1F3A5F", "color": "#FFFFFF"}])
        html = office.xlsx_html(self.path)
        self.assertIn("background:#FFC7CE", html)
        self.assertIn("color:#9C0006", html)
        self.assertIn("linear-gradient(90deg,#638EC655", html)
        self.assertIn("background:#1F3A5F", html)

    def test_where_and_clear(self):
        log = self._apply([
            {"op": "highlight", "column": "Scadenza", "when": "past", "whole_row": True},
            {"op": "clear_highlights", "column": "Scadenza"},
            {"op": "highlight", "column": "Scadenza", "when": "past", "whole_row": True, "where": {"Stato": "<>Pagata"}},
            {"op": "highlight", "column": "Importo", "when": ">", "value": 100, "where": {"Stato": ["Aperta", "Sollecitata"]}},
        ])
        self.assertIn("righe 2 (F-1), 5 (F-4)", log[0])
        self.assertIn("tolte 1 regole", log[1])
        self.assertIn("Oggi corrispondono 1 righe: righe 2 (F-1)", log[2])
        self.assertIn("Oggi corrispondono 2 righe: righe 2 (F-1), 3 (F-2)", log[3])
        ws = load_workbook(self.path).active
        formulas = [r.formula[0] for cf in ws.conditional_formatting for r in cf.rules]
        self.assertEqual(formulas, ['AND(AND(ISNUMBER($C2),$C2<TODAY()),$E2<>"Pagata")',
                                    'AND(AND(ISNUMBER(D2),D2>100),OR($E2="Aperta",$E2="Sollecitata"))'])
        self._apply([{"op": "clear_highlights"}])
        self.assertEqual(len(list(load_workbook(self.path).active.conditional_formatting)), 0)

    def test_errors(self):
        with self.assertRaises(OfficeError):
            office.edit_xlsx(self.path, [{"op": "highlight", "column": "Importo", "when": "boh"}])
        with self.assertRaises(OfficeError):
            office.edit_xlsx(self.path, [{"op": "highlight", "column": "Inesistente", "when": "empty"}])
        with self.assertRaises(OfficeError):
            office.edit_xlsx(self.path, [{"op": "dropdown", "column": "Stato"}])

    def test_formula_functions(self):
        wb = Workbook()
        ws = wb.active
        ws.append([TODAY - dt.timedelta(days=1), "Fattura pagata", None, 5, 9])
        ws["F1"] = '=AND(ISNUMBER(A1),A1<TODAY())'
        ws["G1"] = '=ISNUMBER(SEARCH("PAG*",B1))'
        ws["H1"] = '=IF(C1="","vuoto","pieno")'
        ws["I1"] = '=LARGE(D1:E1,1)+LEN(B1)'
        ws["J1"] = '=DATE(2026,2,30)'
        path = Path(self.tmp.name) / "f.xlsx"
        wb.save(path)
        text = office.xlsx_text(path)
        self.assertIn("True (=AND", text)
        self.assertIn("True (=ISNUMBER(SEARCH", text)
        self.assertIn("vuoto (=IF", text)
        self.assertIn("23 (=LARGE", text)
        self.assertIn("02/03/2026 (=DATE", text)


if __name__ == "__main__":
    unittest.main()
