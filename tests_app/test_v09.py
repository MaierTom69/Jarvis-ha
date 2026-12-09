"""Tests für 0.9: Unterlagen durchsuchen, lesen, Mail-Entwurf mit Anhang."""
import asyncio
import json
from pathlib import Path

import documents
from documents import Documents, amounts, koelner, redact
from skills import DECLARATIONS, Skills

RECHNUNG = ("BERGMANN & FUCHS\nRe.-Nr.: 4711-0815\nRech.-Datum: 16.06.2026\nRECHNUNG\n"
            "für eine neue Gleitsichtbrille\nFassung: 419.00 EUR\nabzügl. Rabatt -237.00 EUR\n"
            "Rechnungsbetrag\n2000.00 EUR\nIBAN DE89 3704 0044 0532 0130 00 | BIC COBADEFFXXX\n")
POLICE = ("Musterversicherung AG\nVersicherungsschein\nVersicherungsnummer KV-1234-5678\n"
       "ZG plus (neu) 10% Risikozuschlag für Sehhilfen\nKontonummer 1234567\nBankleitzahl 12345678\n"
       "Leistungen bitte an leistung@muster.example\n")
DOCS = [
    {"pfad": "05 Gesundheit/Rechnungen/2026/2026-06-16 Rechnung – Gleitsichtbrille Bergmann & Fuchs.pdf",
     "datum": "2026-06-16", "seiten": 1, "ocr": True, "text": RECHNUNG, "groesse": 10, "mtime": 1},
    {"pfad": "01 Finanzen/Versicherungen/Kranken-Zusatz – Muster/Vertrag & Police/2003-03-11 Versicherungsschein.pdf",
     "datum": "2003-03-11", "seiten": 3, "ocr": False, "text": POLICE, "groesse": 10, "mtime": 1},
    {"pfad": "01 Finanzen/Rechnungen/2026/2026-12-08 REWE eBon.pdf", "datum": "2026-12-08", "seiten": 1,
     "ocr": False, "text": "REWE\nSumme EUR 23,45\n", "groesse": 10, "mtime": 1},
]


def _docs(tmp_path: Path) -> Documents:
    base = tmp_path / "dokumente"
    for d in DOCS:
        f = base / "dateien" / d["pfad"]
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"%PDF-1.4 test")
    (base / "index.json").write_text(json.dumps({"stand": "2026-12-09T10:00:00Z", "dokumente": DOCS}),
                                     encoding="utf-8")
    d = Documents(base, tmp_path / "entwuerfe")
    assert d.load()
    return d


def test_koelner_phonetik():
    assert koelner("Fuchs") == koelner("Fux")
    assert koelner("Maier") == koelner("Meyer")


def test_redact_bank_data():
    out = redact(RECHNUNG + POLICE)
    assert "DE89" not in out and "COBADEFFXXX" not in out and "1234567" not in out and "12345678" not in out
    assert "2000.00" in out and "KV-1234-5678" in out


def test_amounts():
    assert amounts(RECHNUNG)[0].endswith("2000.00 €")
    assert "23,45 €" in amounts("Summe EUR 23,45")[0]


def test_search_with_misheard_name(tmp_path):
    d = _docs(tmp_path)
    hits = d.search("Rechnung Brille Bergmann Fuxfinden")
    assert hits[0]["name"].startswith("2026-06-16")
    assert any("2000.00" in b for b in hits[0]["betraege"])
    assert "DE89" not in json.dumps(hits)
    ver = d.search("Versicherung Sehhilfen", folder="Versicherungen")
    assert len(ver) == 1 and ver[0]["mail_adressen"] == ["leistung@muster.example"]


def test_read_and_attachment(tmp_path):
    d = _docs(tmp_path)
    r = d.read("2026-06-16 Rechnung – Gleitsichtbrille Bergmann & Fuchs.pdf")   # nur Dateiname reicht
    assert "Rechnungsbetrag" in r["text"] and "[IBAN entfernt]" in r["text"] and "hinweis" in r
    assert d.read("gibt es nicht") is None
    a = d.attachment(DOCS[0]["pfad"])
    assert a.is_file() and str(a).startswith(str(tmp_path / "entwuerfe" / "jarvis"))
    assert "leistung@muster.example" in d.known_addresses()


class _HA:
    def __init__(self):
        self.calls = []

    async def services(self):
        return {"pyscript": {"gmx_mail_entwurf": {}}}

    async def call_service(self, domain, service, eid=None, data=None, return_response=False, timeout=20):
        self.calls.append((domain, service, data))
        return {"ok": True, "ordner": "Entwürfe", "anhaenge": [{"datei": Path(a).name} for a in data["anhaenge"]]}


def _skills(tmp_path):
    s = Skills.__new__(Skills)
    s.ha = _HA()
    s.documents = _docs(tmp_path)
    s.contracts_file = tmp_path / "fehlt.csv"
    return s


def test_draft_email(tmp_path):
    s = _skills(tmp_path)
    res = {"actions": []}
    out = asyncio.run(s.t_draft_email({"to": "leistung@muster.example", "subject": "Erstattung Brille",
                                       "text": "Sehr geehrte Damen und Herren …",
                                       "attachments": [DOCS[0]["pfad"]]}, res, "maier"))
    assert out["status"].startswith("Entwurf angelegt") and out["anhaenge"]
    data = s.ha.calls[0][2]
    assert data["an"] == "leistung@muster.example" and data["anhaenge"][0].endswith("Bergmann & Fuchs.pdf")
    assert res["actions"]


def test_draft_email_unknown_address_needs_confirmation(tmp_path):
    s = _skills(tmp_path)
    out = asyncio.run(s.t_draft_email({"to": "raten@example.com", "subject": "x", "text": "y"},
                                      {"actions": []}, None))
    assert "error" in out and not s.ha.calls
    out = asyncio.run(s.t_draft_email({"to": "raten@example.com", "subject": "x", "text": "y",
                                       "address_confirmed": True}, {"actions": []}, None))
    assert out["status"].startswith("Entwurf") and len(s.ha.calls) == 1
    assert "error" in asyncio.run(s.t_draft_email({"to": "kein-mail", "subject": "x", "text": "y"},
                                                  {"actions": []}, None))


def test_search_tool_without_index(tmp_path):
    s = Skills.__new__(Skills)
    s.documents = Documents(tmp_path / "leer", tmp_path)
    out = asyncio.run(s.t_search_documents({"query": "Brille"}, {}, None))
    assert out["error"].startswith("Die Unterlagen")


def test_declarations():
    names = {n for n, _, _ in DECLARATIONS}
    assert {"search_documents", "read_document", "draft_email"} <= names
    assert documents.READ_CHUNK <= 8000


def test_amounts_column_layout_and_tax():
    """Texterkennung liest Spalten getrennt: hinter 'Rechnungsbetrag' steht die MwSt-Zeile, die Summe kommt später."""
    text = ("Fassung:\nabzügl. Rabatt\nRechnungsbetrag\nIm obigen Betrag sind 19% Mwst - 319.33 EUR enthalten\n"
            "Lieferung am 18.11.2026\n419.00 EUR\n909.00 EUR\n-237.00 EUR\n2000.00 EUR\n")
    out = amounts(text)
    assert not any("319.33" in a for a in out)
    assert any("2000.00" in a for a in out)
    assert not any("18.11" in a for a in out)
