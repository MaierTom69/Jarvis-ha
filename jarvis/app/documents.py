"""Unterlagen des Haushalts: Suche, Lesen und Anhänge für Mail-Entwürfe (0.9).

Der Mac spiegelt die Ablage „Dokumente/NN …“ aus der iCloud auf die Freigabe (dokumente_index):
  <basis>/dateien/<Pfad>   die Dateien
  <basis>/index.json       Pfad, Datum, Seiten und erkannter Text je Dokument (auch Scans, per Texterkennung)

Jarvis sucht darin unscharf (Hörfehler bei Namen werden abgefangen), liest Texte abschnittsweise
und legt Dateien als Anhang für einen GMX-Entwurf bereit. Bankdaten werden vor der Ausgabe geschwärzt."""
from __future__ import annotations

import difflib
import json
import logging
import os
import re
import shutil
import time
import unicodedata
from pathlib import Path

log = logging.getLogger("jarvis.documents")

READ_CHUNK = 6000
SNIPPET = 260
STOP = {"der", "die", "das", "den", "dem", "des", "ein", "eine", "einen", "einer", "und", "oder", "von", "vom",
        "für", "fuer", "mit", "mein", "meine", "meinen", "meiner", "unser", "unsere", "über", "ueber", "zur", "zum",
        "auf", "aus", "bei", "nach", "wie", "was", "wo", "ist", "sind", "hat", "habe", "gibt", "es", "im", "in",
        "an", "am", "zu", "noch", "bitte", "alle", "welche", "welcher", "finde", "such", "suche", "schau",
        "dokument", "dokumente", "unterlagen", "datei"}
AMOUNT_KEYS = ("rechnungsbetrag", "gesamtbetrag", "endbetrag", "zu zahlen", "zahlbetrag", "summe", "gesamt",
               "betrag", "total")
AMOUNT_RE = re.compile(r"(?<![\d.,])(-?\d{1,3}(?:[.\s]\d{3})*[.,]\d{2}|-?\d+[.,]\d{2})(?![\d.,]?\d)\s*(?:€|eur\b|euro\b)?",
                       re.I)
TAX_RE = re.compile(r"(?i)mwst|mehrwertsteuer|ust\b|umsatzsteuer|\bsteuer\b|enthalten|\d\s?%")
MAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
REDACT = [
    (re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){3,7}(?:[ ]?[A-Z0-9]{1,4})?\b"), "[IBAN entfernt]"),
    (re.compile(r"(?i)(BIC|SWIFT)\s*:?\s*[A-Z]{6}[A-Z0-9]{2,5}"), r"\1 [entfernt]"),
    (re.compile(r"(?i)(Kontonummer|Konto-Nr\.?|Kto\.?-?Nr\.?)\s*:?\s*[\d ]{5,}"), r"\1 [entfernt]"),
    (re.compile(r"(?i)(Bankleitzahl|BLZ)\s*:?\s*[\d ]{8,10}"), r"\1 [entfernt]"),
    (re.compile(r"(?i)(Steuer-?ID|Identifikationsnummer|IdNr\.?)\s*:?\s*[\d ]{11,14}"), r"\1 [entfernt]"),
    (re.compile(r"\b(?:\d{4}[ -]){3}\d{1,4}\b"), "[Kartennummer entfernt]"),
]


def fold(s: str) -> str:
    """Kleinbuchstaben, Umlaute aufgelöst, Akzente weg: 'Gebühr' → 'gebuehr'."""
    s = s.lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def words(s: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", fold(s)) if len(w) > 2]


def koelner(word: str) -> str:
    """Kölner Phonetik: gleich klingende deutsche Wörter bekommen denselben Code ('Fuchs' ~ 'Fux')."""
    w = fold(word).replace("ae", "a").replace("oe", "o").replace("ue", "u")
    w = re.sub(r"[^a-z]", "", w)
    out = []
    for i, c in enumerate(w):
        prev = w[i - 1] if i else ""
        nxt = w[i + 1] if i + 1 < len(w) else ""
        if c in "aeijouy":
            code = "0"
        elif c == "h":
            code = ""
        elif c == "b" or (c == "p" and nxt != "h"):
            code = "1"
        elif c in "dt":
            code = "8" if nxt in ("c", "s", "z") else "2"
        elif c in "fvw" or (c == "p" and nxt == "h"):
            code = "3"
        elif c in "gkq":
            code = "4"
        elif c == "c":
            if i == 0:
                code = "4" if nxt in "ahkloqrux" else "8"
            else:
                code = "8" if prev in "sz" or nxt not in "ahkoqux" else "4"
        elif c == "x":
            code = "8" if prev in "ckq" else "48"
        elif c == "l":
            code = "5"
        elif c in "mn":
            code = "6"
        elif c == "r":
            code = "7"
        elif c in "sz":
            code = "8"
        else:
            code = ""
        out.append(code)
    s = "".join(out)
    s = re.sub(r"(.)\1+", r"\1", s)
    return s[:1] + s[1:].replace("0", "") if s else ""


def redact(text: str) -> str:
    for rx, repl in REDACT:
        text = rx.sub(repl, text)
    return text


def _num(val: str) -> float | None:
    v = val.replace(" ", "")
    if re.search(r"[.,]\d{2}$", v):
        v = re.sub(r"[.,]", "", v[:-3]) + "." + v[-2:]
    try:
        return float(v)
    except ValueError:
        return None


def amounts(text: str, limit: int = 3) -> list[str]:
    """Beträge mit Bezeichnung, z. B. 'Rechnungsbetrag: 2000.00 €'. Steuerzeilen ('19 % MwSt … enthalten') zählen
    nicht. Weil die Texterkennung Spalten getrennt liest (erst alle Bezeichnungen, dann alle Beträge), kommt
    zusätzlich der größte Betrag im Dokument dazu; bei Rechnungen ist das meist die Summe."""
    lines = text.splitlines()
    found = []

    def tax(line):
        return bool(TAX_RE.search(line))

    for i, line in enumerate(lines):
        low = line.lower()
        if tax(line) or not any(k in low for k in AMOUNT_KEYS):
            continue
        for cand in (line, lines[i + 1] if i + 1 < len(lines) else ""):
            if tax(cand):
                continue
            m = AMOUNT_RE.findall(cand)
            if m:
                val = m[-1].replace(" ", "")
                label = re.sub(r"\s+", " ", line.strip())[:40]
                entry = f"{label}: {val} €" if label and val not in label else f"{val} €"
                if entry not in found:
                    found.append(entry)
                break
        if len(found) >= limit:
            break
    values = [(n, v) for line in lines if not tax(line) for v in AMOUNT_RE.findall(line)
              if (n := _num(v)) is not None and n > 0]
    if values:
        n, v = max(values)
        entry = f"größter Betrag im Dokument: {v.replace(' ', '')} €"
        if not any(v.replace(" ", "") in f for f in found):
            found.append(entry)
    return found


class Documents:
    def __init__(self, base: str | Path = "/share/jarvis/dokumente", drafts: str | Path = "/share/gmx_entwuerfe"):
        self.base = Path(base)
        self.files = self.base / "dateien"
        self.index_file = self.base / "index.json"
        self.drafts = Path(drafts)
        self._mtime = None
        self.docs: list[dict] = []
        self.stand = None
        self._vocab: dict[str, set[int]] = {}
        self._phon: dict[str, set[str]] = {}

    # ---------- Index ----------
    def load(self) -> bool:
        try:
            mtime = self.index_file.stat().st_mtime
        except OSError:
            return False
        if mtime == self._mtime:
            return True
        try:
            data = json.loads(self.index_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            log.warning("Dokumenten-Index nicht lesbar: %s", err)
            return bool(self.docs)
        self.set_docs(data.get("dokumente") or [], data.get("stand"))
        self._mtime = mtime
        log.info("Dokumenten-Index geladen: %d Dokumente (Stand %s)", len(self.docs), self.stand)
        return True

    def set_docs(self, docs: list[dict], stand: str | None = None):
        self.docs, self.stand = docs, stand
        self._vocab, self._phon = {}, {}
        for i, d in enumerate(docs):
            for w in set(words(d.get("pfad", "")) + words(d.get("text", ""))):
                self._vocab.setdefault(w, set()).add(i)
        for w in self._vocab:
            if len(w) > 3 and not w.isdigit():
                self._phon.setdefault(koelner(w), set()).add(w)

    # ---------- Suche ----------
    def _matches(self, token: str) -> dict[str, float]:
        """Wörter aus dem Index, die zum Suchwort passen, mit Gewicht (exakt > Teilwort > ähnlich > Klang)."""
        out = {}
        if token in self._vocab:
            out[token] = 1.0
        if len(token) >= 4:
            for w in self._vocab:
                if w != token and token in w:
                    out.setdefault(w, 0.8)
            for w in difflib.get_close_matches(token, self._vocab.keys(), n=6, cutoff=0.78):
                out.setdefault(w, 0.6)
            for w in self._phon.get(koelner(token), ()):
                out.setdefault(w, 0.5)
            # Hörfehler am Wortende ('Fuxberger' → 'Fuchs'): Wortanfang 3–5 Buchstaben, gleicher Klang
            for n in (5, 4):
                code = koelner(token[:n])
                for w in self._phon.get(code, ()):
                    if w[:2] == token[:2]:
                        out.setdefault(w, 0.4)
        return out

    def search(self, query: str, folder: str | None = None, limit: int = 8) -> list[dict]:
        tokens = [t for t in words(query) if t not in STOP]
        if not tokens and not folder:
            return []
        fold_folder = fold(folder or "")
        scores: dict[int, float] = {}
        hits: dict[int, list[str]] = {}
        for t in tokens:
            best: dict[int, tuple[float, str]] = {}
            for w, weight in self._matches(t).items():
                for i in self._vocab.get(w, ()):
                    path_bonus = 1.5 if w in words(self.docs[i].get("pfad", "")) else 1.0
                    s = weight * path_bonus
                    if s > best.get(i, (0, ""))[0]:
                        best[i] = (s, w)
            for i, (s, w) in best.items():
                scores[i] = scores.get(i, 0) + s
                hits.setdefault(i, []).append(w)
        if not tokens:
            scores = {i: 1.0 for i in range(len(self.docs))}
        if fold_folder:
            scores = {i: s for i, s in scores.items() if fold_folder in fold(self.docs[i].get("pfad", ""))}
        # Dokumente, die mehr Suchwörter treffen, zuerst; dann neuere
        ranked = sorted(scores, key=lambda i: (len(hits.get(i, [])), scores[i], self.docs[i].get("datum", "")),
                        reverse=True)
        return [self.summary(i, hits.get(i, [])) for i in ranked[:limit]]

    def summary(self, i: int, hit_words: list[str] | None = None) -> dict:
        d = self.docs[i]
        text = d.get("text", "")
        parts = d.get("pfad", "").split("/")
        out = {"pfad": d.get("pfad"), "name": parts[-1], "ordner": "/".join(parts[:-1]), "datum": d.get("datum"),
               "seiten": d.get("seiten")}
        b = amounts(text)
        if b:
            out["betraege"] = b
        mails = sorted(set(MAIL_RE.findall(text)))[:4]
        if mails:
            out["mail_adressen"] = mails
        snip = self.snippet(text, hit_words or [])
        if snip:
            out["auszug"] = snip
        if d.get("ocr"):
            out["hinweis"] = "Scan, Text per Texterkennung (kann Lesefehler enthalten)"
        return out

    @staticmethod
    def snippet(text: str, hit_words: list[str]) -> str:
        if not text:
            return ""
        ft = fold(text)
        pos = min((p for p in (ft.find(w) for w in hit_words) if p >= 0), default=0)
        start = max(0, pos - SNIPPET // 3)
        s = re.sub(r"\s+", " ", text[start:start + SNIPPET]).strip()
        return redact(("… " if start else "") + s + (" …" if start + SNIPPET < len(text) else ""))

    # ---------- Lesen ----------
    def find(self, path: str) -> dict | None:
        p = str(path or "").strip().lstrip("/")
        for d in self.docs:
            if d.get("pfad") == p:
                return d
        names = [d for d in self.docs if d.get("pfad", "").endswith("/" + p) or d.get("pfad", "").split("/")[-1] == p]
        return names[0] if len(names) == 1 else None

    def read(self, path: str, offset: int = 0) -> dict | None:
        d = self.find(path)
        if d is None:
            return None
        text = d.get("text", "")
        offset = max(0, int(offset or 0))
        part = text[offset:offset + READ_CHUNK]
        out = {"pfad": d["pfad"], "datum": d.get("datum"), "seiten": d.get("seiten"), "zeichen": len(text),
               "text": redact(part)}
        if offset + READ_CHUNK < len(text):
            out["weiter_ab"] = offset + READ_CHUNK
        if d.get("ocr"):
            out["hinweis"] = "Scan, Text per Texterkennung (kann Lesefehler enthalten)"
        if not text.strip():
            out["hinweis"] = "Kein Text erkannt (z. B. Foto ohne Schrift)"
        return out

    # ---------- Anhänge ----------
    def attachment(self, path: str) -> Path:
        """Kopiert ein Dokument in den Entwurfsordner und gibt den Pfad für gmx_mail_entwurf zurück."""
        d = self.find(path)
        if d is None:
            raise FileNotFoundError(f"Dokument nicht im Index: {path}")
        src = (self.files / d["pfad"]).resolve()
        if not str(src).startswith(str(self.files.resolve()) + os.sep) or not src.is_file():
            raise FileNotFoundError(f"Datei fehlt auf der Freigabe: {d['pfad']}")
        self.cleanup()
        target_dir = self.drafts / "jarvis" / time.strftime("%Y%m%d-%H%M%S")
        target_dir.mkdir(parents=True, exist_ok=True)
        dst = target_dir / src.name
        shutil.copy2(src, dst)
        return dst

    def cleanup(self, days: int = 30):
        root = self.drafts / "jarvis"
        if not root.is_dir():
            return
        limit = time.time() - days * 86400
        for sub in root.iterdir():
            try:
                if sub.is_dir() and sub.stat().st_mtime < limit:
                    shutil.rmtree(sub)
            except OSError:
                pass

    def known_addresses(self) -> set[str]:
        found = set()
        for d in self.docs:
            found.update(m.lower() for m in MAIL_RE.findall(d.get("text", "")))
        return found
