import asyncio
import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook, load_workbook

from lumen import sheet_compare, tools


def write_sheet(path: Path, rows: list[list]) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Listino"
    for row in rows:
        ws.append(row)
    wb.save(path)


HEADER = ["Codice", "Prodotto", "Prezzo", "Disponibile"]


class SheetCompare(unittest.TestCase):
    def test_auto_key_changes_added_removed(self):
        old = [{"Codice": "A1", "Prodotto": "Penna", "Prezzo": 1.5}, {"Codice": "A2", "Prodotto": "Matita", "Prezzo": 0.8},
               {"Codice": "A3", "Prodotto": "Gomma", "Prezzo": 0.5}]
        new = [{"Codice": "A2", "Prodotto": "Matita HB", "Prezzo": "0,80"}, {"Codice": "A1", "Prodotto": "Penna", "Prezzo": 1.75},
               {"Codice": "A4", "Prodotto": "Righello", "Prezzo": 2}]
        result = sheet_compare.compare(old, new)
        self.assertEqual(result["key"], "Codice")
        self.assertEqual([k for k, _ in result["added"]], ["A4"])
        self.assertEqual([k for k, _ in result["removed"]], ["A3"])
        self.assertEqual([(c["key"], c["column"]) for c in result["changes"]], [("A2", "Prodotto"), ("A1", "Prezzo")])
        self.assertEqual(result["changes"][1]["delta"], 0.25)
        text = sheet_compare.summary_text(result, "vecchio.xlsx", "nuovo.xlsx")
        self.assertIn("1 righe aggiunte, 1 eliminate, 2 modificate", text)
        self.assertIn("Codice A1, Prezzo: 1,50 → 1,75 (+0,25)", text)

    def test_position_and_errors(self):
        result = sheet_compare.compare([{"Nota": "x"}, {"Nota": "x"}], [{"Nota": "x"}, {"Nota": "y"}, {"Nota": "z"}])
        self.assertIsNone(result["key"])
        self.assertEqual([(c["key"], c["new"]) for c in result["changes"]], [("2", "y")])
        self.assertEqual([k for k, _ in result["added"]], ["3"])
        with self.assertRaisesRegex(Exception, "valori ripetuti"):
            sheet_compare.compare([{"C": 1}, {"C": 1}], [{"C": 1}], key="c")
        with self.assertRaisesRegex(Exception, "non c'è"):
            sheet_compare.compare([{"C": 1}], [{"C": 1}], key="Codice")


class CompareTool(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ctx = tools.Ctx("chat-xls", {"id": "progetto-xls", "folder": str(self.root)})
        write_sheet(self.root / "listino-2025.xlsx", [HEADER, ["P-01", "Carta A4", 4.2, "sì"], ["P-02", "Toner", 59, "sì"],
                                                      ["P-03", "Cucitrice", 12.5, "no"]])
        write_sheet(self.root / "listino-2026.xlsx", [HEADER + ["Fornitore"], ["P-01", "Carta A4", 4.5, "sì", "Rossi"],
                                                      ["P-02", "Toner", 59, "no", "Bianchi"], ["P-04", "Evidenziatore", 1.2, "sì", "Rossi"]])

    def test_tool_report(self):
        result = asyncio.run(tools.execute("compare_spreadsheets", {"original": "listino-2025.xlsx",
                                                                     "revised": "listino-2026.xlsx"}, self.ctx))
        self.assertEqual(result.artifacts[0]["path"], "confronto-listino-2026.xlsx")
        self.assertIn("righe abbinate per «Codice»", result.text)
        self.assertIn("Colonne nuove: Fornitore", result.text)
        self.assertIn("Codice P-01, Prezzo: 4,20 → 4,50 (+0,30)", result.text)
        wb = load_workbook(self.root / "confronto-listino-2026.xlsx")
        self.assertEqual(wb.sheetnames, ["Riepilogo", "Modifiche", "Aggiunte", "Eliminate", "Nuova versione evidenziata"])
        marked = wb["Nuova versione evidenziata"]
        self.assertEqual(marked["C2"].fill.fgColor.rgb[-6:], "FFF2B3")
        self.assertIn("Prima: 4,20", marked["C2"].comment.text)
        self.assertEqual(marked["A4"].fill.fgColor.rgb[-6:], "DDF3E1")
        self.assertEqual(wb["Eliminate"]["A2"].value, "P-03")
        ignored = asyncio.run(tools.execute("compare_spreadsheets", {
            "original": "listino-2025.xlsx", "revised": "listino-2026.xlsx", "destination": "c2.xlsx",
            "ignore": ["Disponibile"]}, self.ctx))
        self.assertIn("1 modificate (1 celle)", ignored.text)
        with self.assertRaisesRegex(ValueError, "diversa"):
            asyncio.run(tools.execute("compare_spreadsheets", {"original": "listino-2025.xlsx", "revised": "listino-2026.xlsx",
                                                               "destination": "listino-2026.xlsx"}, self.ctx))


if __name__ == "__main__":
    unittest.main()
