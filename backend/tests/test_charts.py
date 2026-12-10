import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from pptx import Presentation

from lumen import chart_svg, office
from lumen.office import OfficeError

SALES = {"type": "column", "categories": ["T1", "T2", "T3", "T4"],
         "series": [{"name": "2025", "values": [120, 135, 128, 160]}, {"name": "2026", "values": [131, 149, 142, 171]}],
         "number_format": '#,##0 "€"'}


class ChartSlideTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _deck(self):
        data = office.build_pptx([
            {"layout": "title", "title": "Vendite"},
            {"layout": "chart", "title": "Per trimestre", "chart": SALES, "bullets": ["+9%"]},
            {"layout": "chart", "title": "Aree", "chart": {"type": "torta", "categories": ["Nord", "Sud"], "values": ["60", "40"]}},
        ], theme="aziendale")
        path = self.dir / "deck.pptx"
        path.write_bytes(data)
        return path

    def test_native_charts_and_preview(self):
        path = self._deck()
        prs = Presentation(str(path))
        charts = [s.chart for slide in prs.slides for s in slide.shapes if s.has_chart]
        self.assertEqual(len(charts), 2)
        self.assertEqual([list(s.values) for s in charts[0].plots[0].series], [[120, 135, 128, 160], [131, 149, 142, 171]])
        self.assertEqual(list(charts[1].plots[0].categories), ["Nord", "Sud"])
        html = office.pptx_html(path)
        self.assertEqual(html.count('<svg xmlns="http://www.w3.org/2000/svg"'), 2)
        self.assertIn("160 €", html)  # formato dell'asse dei valori
        self.assertIn("60%", html)

    def test_chart_slide_added_to_existing_deck(self):
        path = self._deck()
        for title in ("Margini", "Clienti"):
            data, log = office.edit_pptx(path, [{"op": "add_slide", "layout": "chart", "title": title,
                                                 "chart": {"type": "bar", "categories": ["A", "B"], "values": [0.3, 0.4],
                                                           "number_format": "0%"}}])
            path.write_bytes(data)
        names = [n for n in zipfile.ZipFile(path).namelist() if n.startswith("ppt/charts/chart")]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(len(names), 4)
        prs = Presentation(io.BytesIO(path.read_bytes()))
        charts = [s.chart for slide in prs.slides for s in slide.shapes if s.has_chart]
        self.assertEqual([list(c.plots[0].series[0].values) for c in charts[2:]], [[0.3, 0.4], [0.3, 0.4]])

    def test_missing_data(self):
        with self.assertRaises(OfficeError):
            office.build_pptx([{"layout": "chart", "title": "Vuoto", "chart": {"type": "column"}}])


class WordChartTest(unittest.TestCase):
    MD = ('# Relazione\n\nTesto.\n\n```chart\n{"type": "column", "title": "Fatturato", "categories": ["T1", "T2"], '
          '"series": [{"name": "2026", "values": [412, 455]}], "number_format": "#,##0 \\"k€\\""}\n```\n\n'
          '```grafico\n{"type": "torta", "categories": ["A", "B"], "values": [60, 40]}\n```\n')

    def test_native_word_charts_create_edit_and_preview(self):
        import docx
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "r.docx"
            path.write_bytes(office.build_docx(self.MD))
            data, _ = office.edit_docx(path, [{"op": "append", "content": '```chart\n{"type": "line", "categories": '
                                                                         '["Gen", "Feb"], "values": [1, 2]}\n```'}])
            path.write_bytes(data)
            names = zipfile.ZipFile(path).namelist()
            self.assertEqual(sorted(n for n in names if n.startswith("word/charts/")),
                             ["word/charts/_rels/chart1.xml.rels", "word/charts/_rels/chart2.xml.rels",
                              "word/charts/_rels/chart3.xml.rels", "word/charts/chart1.xml", "word/charts/chart2.xml",
                              "word/charts/chart3.xml"])
            self.assertEqual(len([n for n in names if n.startswith("word/embeddings/")]), 3)
            types = zipfile.ZipFile(path).read("[Content_Types].xml").decode()
            self.assertIn("drawingml.chart+xml", types)
            d = docx.Document(str(path))
            ids = d.element.body.xpath("//wp:docPr/@id")
            self.assertEqual(len(ids), len(set(ids)))
            html = office.docx_html(path)
            self.assertEqual(html.count('class="doc-chart"'), 3)
            self.assertIn("455 k€", html)

    def test_invalid_chart_block(self):
        with self.assertRaises(OfficeError) as ctx:
            office.build_docx("```chart\nnon è json\n```")
        self.assertIn("```chart", str(ctx.exception))

    def test_number_format_literals(self):
        f = office.format_number
        self.assertEqual(f(500, '#,##0 "k€"'), "500 k€")
        self.assertEqual(f(1234.5, '"€ "#,##0.00'), "€ 1.234,50")
        self.assertEqual(f(0.123, '0.0" %"'), "0,1 %")
        self.assertEqual(f(0.25, "0.0%"), "25,0%")
        self.assertEqual(f(1234.5, "#,##0.00 €"), "1.234,50 €")


class ChartPreviewTest(unittest.TestCase):
    def test_render_kinds(self):
        for kind in ("column", "bar", "line", "area", "pie", "doughnut"):
            svg = chart_svg.render(kind, ["a", "b", "c"], [("x", [1, 2.5, None]), ("y", [3, -1, 2])], title="Prova")
            self.assertTrue(svg.startswith("<svg") and svg.endswith("</svg>"), kind)
            self.assertIn("Prova", svg)
        self.assertIn("Nessun dato", chart_svg.render("column", ["a"], [("x", [None])]))

    def test_excel_chart_in_preview(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "v.xlsx"
            path.write_bytes(office.build_xlsx([{"name": "Dati", "columns": ["Mese", "Importo"],
                                                 "rows": [["Gen", 100], ["Feb", 250], ["Mar", 175]],
                                                 "chart": {"type": "line", "title": "Andamento"}}]))
            html = office.xlsx_html(path)
            self.assertIn('class="charts"', html)
            self.assertIn("Andamento", html)
            self.assertIn("polyline", html)
            self.assertNotIn("aprilo in Excel", html)


if __name__ == "__main__":
    unittest.main()
