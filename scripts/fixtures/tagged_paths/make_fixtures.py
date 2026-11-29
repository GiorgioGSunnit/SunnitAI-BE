#!/usr/bin/env python3
"""Writes the four synthetic PDFs scripts/check_tagged_paths.py ingests: a penal and a civil
ruling, a dottrina book and a CCNL, each a few pages long with a running header and a page
footer, and each holding what the 29 Nov 2026 ingestion changes look at -- "Art. N" lines
with the rubrica on the next line ("Art. 18", "Art. 18-bis"), a Normattiva esporta URL on
one page and the title "Normattiva - Export" on another (never both on one page), a print
date and an "N/M" counter. Invented text only. Run once; the PDFs are committed, so every
checkout reads the same bytes:
    venv/bin/python scripts/fixtures/tagged_paths/make_fixtures.py"""
from pathlib import Path

import fitz

HERE = Path(__file__).resolve().parent
URL = "https://www.normattiva.it/esporta/attoCompleto?atto.dataPubblicazioneGazzetta=1981-11-30"
FILLER = ("La Corte osserva che la doglianza non coglie nel segno, poiché il giudice del merito ha dato conto "
          "delle ragioni della decisione con motivazione congrua e priva di vizi logici.")


def _write(name, header, pages):
    doc = fitz.open()
    for number, body in enumerate(pages, start=1):
        page = doc.new_page(width=595, height=842)
        page.insert_text((40, 30), header, fontsize=8)
        y = 70
        for line in body:
            for chunk in [line[i:i + 95] for i in range(0, len(line), 95)] or [""]:
                page.insert_text((40, y), chunk, fontsize=9)
                y += 14
        page.insert_text((40, 815), f"Pagina {number} di {len(pages)}", fontsize=8)
        page.insert_text((520, 815), f"{number}/{len(pages)}", fontsize=8)
    doc.set_metadata({})
    doc.save(str(HERE / name), garbage=4, deflate=True, no_new_id=True)
    doc.close()


def ruling(kind, section, articles):
    head = f"CORTE SUPREMA DI CASSAZIONE — SEZIONE {section}"
    pages = [
        ["REPUBBLICA ITALIANA", "IN NOME DEL POPOLO ITALIANO", f"LA CORTE SUPREMA DI CASSAZIONE {kind}",
         "ha pronunciato la seguente SENTENZA", "sul ricorso proposto da Tizio, nato a Roma il 1/1/1970,",
         "avverso la sentenza della Corte d'appello di Milano del 10/03/2024;", "RITENUTO IN FATTO",
         f"1. Il ricorrente deduce la violazione dell'{articles[0]} e il vizio di motivazione.", FILLER, FILLER,
         "26/11/26, 17:00", FILLER],
        [f"{articles[1]} e successive modificazioni, come vigente al tempo dei fatti.", FILLER, URL, FILLER,
         "CONSIDERATO IN DIRITTO", "2. Il primo motivo è infondato.", FILLER, FILLER, FILLER],
        ["Art. 18", "(Ordinanza-ingiunzione)", "Così riportata la norma, il Collegio ne trae la conseguenza.",
         FILLER, "Normattiva - Export", FILLER, "Articolo 12", "Disposizioni comuni", FILLER, FILLER],
        ["3. Il secondo motivo resta assorbito.", FILLER, "P.Q.M.", "Rigetta il ricorso e condanna il ricorrente "
         "al pagamento delle spese processuali.", "Così deciso in Roma, il 12 giugno 2025.", FILLER],
    ]
    return head, pages


def dottrina():
    head = "Manuale di diritto penale — Parte generale"
    body = lambda n: [f"Il principio esposto al paragrafo {n} si collega alla disciplina della colpevolezza.", FILLER]
    pages = [
        ["Capitolo 1", "Disposizioni di carattere generale", "1. Le fonti", *body(1), "Art. 1", "(Reati e pene)",
         *body(2), "26/11/26, 17:00"],
        ["Titolo II", "Del reato", "Art. 18", "(Concorso di circostanze)", *body(3), URL, *body(4)],
        ["Capitolo 2", "La legittima difesa", "Art. 52", "(Difesa legittima)", *body(5), "Art. 18-bis",
         "(Circostanze aggravanti)", *body(6), "Normattiva - Export"],
        ["Capitolo 3", "Le pene", *body(7), "Art. 20", "Pene principali", *body(8)],
    ]
    return head, pages


def ccnl():
    head = "CCNL Commercio — Rinnovo del 22/03/2024"
    pages = [
        ["CONTRATTO COLLETTIVO NAZIONALE DI LAVORO PER I DIPENDENTI DEL TERZIARIO", "Decorrenza: 01/04/2024",
         "Scadenza: 31/03/2027", "Art. 1 Sfera di applicazione", "Il presente contratto si applica ai dipendenti.",
         FILLER, "Art. 2", "Decorrenza e durata", FILLER, "26/11/26, 17:00"],
        ["Art. 18", "Ferie", "Il lavoratore ha diritto a ventisei giorni lavorativi di ferie.", FILLER, URL,
         "Art. 18-bis", "Permessi retribuiti", FILLER],
        ["Articolo 20 - Malattia", "Durante la malattia il lavoratore conserva il posto.", FILLER,
         "Normattiva - Export", "Art. 21", "(Infortunio)", FILLER],
        ["Art. 22", "Preavviso", FILLER, FILLER, "Letto, confermato e sottoscritto."],
    ]
    return head, pages


if __name__ == "__main__":
    _write("ruling_penale.pdf", *ruling("SEZIONE QUARTA PENALE", "QUARTA PENALE", ["art. 52 c.p.", "Art. 55 c.p."]))
    _write("ruling_civile.pdf", *ruling("SEZIONE TERZA CIVILE", "TERZA CIVILE", ["art. 2043 c.c.", "Art. 1218 c.c."]))
    _write("dottrina_special.pdf", *dottrina())
    _write("ccnl.pdf", *ccnl())
    print("written:", sorted(p.name for p in HERE.glob("*.pdf")))
