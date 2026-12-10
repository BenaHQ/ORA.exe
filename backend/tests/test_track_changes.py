import asyncio
import tempfile
import unittest
from pathlib import Path

import docx
from docx.oxml.ns import qn

from lumen import office, rag, tools


def write_contract(path: Path) -> None:
    d = docx.Document()
    d.add_heading("Contratto di fornitura", 0)
    d.add_heading("Oggetto", 1)
    p = d.add_paragraph("Il fornitore consegna ")
    p.add_run("500 pezzi").bold = True
    p.add_run(" entro 30 giorni dall'ordine.")
    d.add_heading("Penali", 1)
    d.add_paragraph("Per ogni giorno di ritardo si applica una penale dello 0,5%.")
    d.add_paragraph("Clausola da togliere.")
    d.add_heading("Foro competente", 1)
    d.add_paragraph("Milano.")
    d.save(path)


def visible_text(path: Path) -> str:
    """Testo come apparirebbe accettando tutte le revisioni."""
    doc = docx.Document(str(path))
    lines = []
    for p in doc.element.body.iter(qn("w:p")):
        rpr = p.find(qn("w:pPr") + "/" + qn("w:rPr"))
        if rpr is not None and rpr.find(qn("w:del")) is not None:
            continue
        lines.append("".join(t.text or "" for t in p.iter(qn("w:t"))))
    return "\n".join(lines)


def original_text(path: Path) -> str:
    """Testo come apparirebbe rifiutando tutte le revisioni."""
    doc = docx.Document(str(path))
    lines = []
    for p in doc.element.body.iter(qn("w:p")):
        rpr = p.find(qn("w:pPr") + "/" + qn("w:rPr"))
        if rpr is not None and rpr.find(qn("w:ins")) is not None:
            continue
        parts = []
        for node in p.iter(qn("w:t"), qn("w:delText")):
            inserted = any(a.tag == qn("w:ins") for a in node.iterancestors())
            if not inserted:
                parts.append(node.text or "")
        lines.append("".join(parts))
    return "\n".join(lines)


class TrackChanges(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        write_contract(self.root / "c.docx")
        self.ctx = tools.Ctx("chat-rev", {"id": "progetto-rev", "folder": str(self.root)})

    def test_tracked_edits_accept_and_reject(self):
        before = original_text(self.root / "c.docx")
        result = asyncio.run(tools.execute("edit_document", {
            "path": "c.docx", "destination": "c-rev.docx", "track_changes": True, "operations": [
                {"op": "replace", "find": "500 pezzi entro 30", "replace": "600 pezzi entro 20"},
                {"op": "replace", "find": "0,5%", "replace": "1%"},
                {"op": "delete", "contains": "Clausola da togliere"},
                {"op": "insert", "section": "Penali", "content": "Le penali non superano il **10%** del valore."},
                {"op": "replace_section", "section": "Foro competente", "content": "Roma."}]}, self.ctx))
        self.assertIn("revisioni di Word", result.text)
        out = self.root / "c-rev.docx"
        accepted = visible_text(out)
        self.assertIn("Il fornitore consegna 600 pezzi entro 20 giorni dall'ordine.", accepted)
        self.assertIn("penale dello 1%.", accepted)
        self.assertNotIn("Clausola da togliere", accepted)
        self.assertIn("Le penali non superano il 10% del valore.", accepted)
        self.assertIn("Roma.", accepted)
        self.assertNotIn("Milano.", accepted)
        self.assertEqual(original_text(out), before)  # rifiutando tutto torna l'originale
        doc = docx.Document(str(out))
        body = doc.element.body
        self.assertTrue(all(e.get(qn("w:author")) == "Lumen" for e in body.iter(qn("w:ins"), qn("w:del"))))
        ids = [e.get(qn("w:id")) for e in body.iter(qn("w:ins"), qn("w:del"))]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIsNotNone(doc.settings.element.find(qn("w:trackRevisions")))
        bold_inserted = [r for ins in body.iter(qn("w:ins")) for r in ins.iter(qn("w:r")) if r.find(qn("w:rPr") + "/" + qn("w:b")) is not None]
        self.assertTrue(bold_inserted)  # il testo nuovo eredita il grassetto di «500 pezzi»
        read = rag.extract_text(out)  # il modello rilegge il documento come se le revisioni fossero accettate
        self.assertIn("Il fornitore consegna 600 pezzi entro 20 giorni dall'ordine.", read)
        self.assertNotIn("Clausola da togliere", read)
        self.assertNotIn("Milano", read)
        self.assertIn("Le penali non superano il 10% del valore.", office.docx_paragraphs(out))
        again = asyncio.run(tools.execute("edit_document", {"path": "c-rev.docx", "track_changes": True, "operations": [
            {"op": "insert", "after": "Le penali non superano", "content": "Le penali si sommano."}]}, self.ctx))
        self.assertIn("inseriti 1 blocchi", again.text)
        # correggere un testo appena aggiunto (anche a cavallo con il testo originale), senza indicare op
        asyncio.run(tools.execute("edit_document", {"path": "c-rev.docx", "track_changes": True, "operations": [
            {"find": "1%.", "replace": "1% al giorno."}, {"find": "entro 20 giorni", "replace": "entro 15 giorni"}]},
            self.ctx))
        accepted = visible_text(out)
        self.assertIn("penale dello 1% al giorno.", accepted)
        self.assertIn("600 pezzi entro 15 giorni dall'ordine.", accepted)
        self.assertEqual(original_text(out), before)
        page = office.preview_html(out)
        self.assertIn('<del style="color:#C0392B">0,5%</del>', page)
        self.assertIn('<ins style="color:#1D6FD1">1% al giorno.</ins>', page)

    def test_comments(self):
        result = asyncio.run(tools.execute("edit_document", {
            "path": "c.docx", "destination": "c-comm.docx", "track_changes": True, "operations": [
                {"op": "replace", "find": "0,5%", "replace": "1%"},
                {"op": "comment", "on": "penale dello", "text": "Allineata alla prassi del settore."},
                {"op": "comment", "on": "500 pezzi entro 30 giorni", "text": "Il cliente chiede 15 giorni?"}]}, self.ctx))
        self.assertIn("commento su «penale dello»", result.text)
        out = self.root / "c-comm.docx"
        notes = office.docx_comments(docx.Document(str(out)))
        self.assertEqual([(c["author"], c["anchor"], c["text"]) for c in notes],
                         [("Lumen", "penale dello", "Allineata alla prassi del settore."),
                          ("Lumen", "500 pezzi entro 30 giorni", "Il cliente chiede 15 giorni?")])
        read = rag.extract_text(out)
        self.assertIn("Commenti a margine:\n- Lumen su «penale dello»: Allineata alla prassi del settore.", read)
        self.assertIn("Il fornitore consegna 500 pezzi entro 30 giorni dall'ordine.", read)  # il testo resta intero
        page = office.preview_html(out)
        self.assertIn('<mark style="background:#FFF2B3">penale dello</mark>', page)
        self.assertIn("Commenti (2)", page)
        with self.assertRaisesRegex(ValueError, "Non trovo"):
            asyncio.run(tools.execute("edit_document", {"path": "c.docx", "operations": [
                {"op": "comment", "on": "frase inesistente", "text": "x"}]}, self.ctx))

    def test_without_tracking_unchanged(self):
        asyncio.run(tools.execute("edit_document", {"path": "c.docx", "operations": [
            {"op": "replace", "find": "0,5%", "replace": "1%"}]}, self.ctx))
        doc = docx.Document(str(self.root / "c.docx"))
        self.assertFalse(list(doc.element.body.iter(qn("w:ins"), qn("w:del"))))
        self.assertIn("penale dello 1%.", "\n".join(p.text for p in doc.paragraphs))


if __name__ == "__main__":
    unittest.main()
