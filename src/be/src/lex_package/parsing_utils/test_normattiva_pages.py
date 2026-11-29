"""Normattiva prints (26 Nov 2026 exports): the running header and footer on every
page are dropped before the lines are joined, and an "Art. N" opening a page is not
taken for a running header (L. 689/1981 art. 18 was inside art. 17).

The PDFs are built here with the layout of those exports: one block with the print
date and "Normattiva - Export" at the top, one block with the esporta URL and "N/M"
at the bottom, the article heading as the first body block."""
import fitz

from lex_package.parsing_utils.parser_banca import identify_repeated_headers_footers
from lex_package.parsing_utils.parser_regolamento import RegulationParser
from lex_package.utils.pdf_extract import extract_page_blocks, extract_page_text

URL = ("https://www.normattiva.it/esporta/attoCompleto?atto.dataPubblicazioneGazzetta=1981-11-30"
       "&atto.codiceRedazionale=081U0689")
RUNNING = ("26/11/26, 17:00", "Normattiva - Export", URL)


def _normattiva_pdf(path, pages):
    doc = fitz.open()
    for number, body in enumerate(pages, start=1):
        page = doc.new_page(width=842, height=1191)
        page.insert_text((24, 22), "26/11/26, 17:00", fontsize=8)
        page.insert_text((400, 22), "Normattiva - Export", fontsize=8)
        for i, line in enumerate(body):
            page.insert_text((50, 60 + 20 * i), line, fontsize=11)
        page.insert_text((24, 1173), URL, fontsize=8)
        page.insert_text((790, 1173), f"{number}/{len(pages)}", fontsize=8)
    doc.save(str(path))
    return str(path)


def _footer_lines(text, page_count):
    lines = [line.strip() for line in text.split("\n")]
    return [line for line in lines
            if line in RUNNING or line.endswith(f"/{page_count}") and line.split("/")[0].isdigit()]


def test_a_footer_between_art_17_and_art_18_leaves_two_clean_articles(tmp_path):
    pdf = _normattiva_pdf(tmp_path / "l_689-1981.pdf", [
        ["Art. 16", "(Pagamento in misura ridotta)", "testo dell'articolo sedici.",
         "Art. 17", "(Obbligo del rapporto)", "Qualora non sia stato effettuato il pagamento in misura ridotta."],
        ["Art. 18", "(Ordinanza-ingiunzione)", "Entro il termine di trenta giorni dalla contestazione."],
    ])
    articles = RegulationParser().parse_file(pdf)
    assert [a["identificativo"] for a in articles] == ["Art. 16", "Art. 17", "Art. 18"]
    art17, art18 = articles[1], articles[2]
    assert "pagamento in misura ridotta" in art17["contenuto"]
    assert "trenta giorni" not in art17["contenuto"]
    assert "trenta giorni" in art18["contenuto"]
    for article in articles:
        assert _footer_lines(f"{article['titolo']}\n{article['contenuto']}", 2) == [], article["identificativo"]


def test_an_article_heading_opening_every_page_is_not_a_running_header(tmp_path):
    # Without its number every "Art. N" reads "art.": on >= 5 pages it was removed
    # as a header from all of them, and the articles merged.
    pdf = _normattiva_pdf(tmp_path / "six.pdf",
                          [[f"Art. {n}", f"(Rubrica {n})", f"Testo dell'articolo {n}."] for n in range(17, 23)])
    articles = RegulationParser().parse_file(pdf)
    assert [a["identificativo"] for a in articles] == [f"Art. {n}" for n in range(17, 23)]
    assert all(f"articolo {a['identificativo'][5:]}." in a["contenuto"] for a in articles)


def test_the_running_lines_are_dropped_from_text_and_blocks_alike(tmp_path):
    pdf = _normattiva_pdf(tmp_path / "one.pdf", [["Art. 1", "(Oggetto)", "Testo."], ["Testo seguito."]])
    with fitz.open(pdf) as doc:
        for page in doc:
            text = extract_page_text(page)
            blocks = "\n".join(b["text"] for b in extract_page_blocks(page))
            for running in RUNNING + (f"{page.number + 1}/2",):
                assert running not in text and running not in blocks
        assert extract_page_text(doc[0]).split("\n") == ["Art. 1", "(Oggetto)", "Testo."]


def test_lines_like_the_running_ones_stay_on_a_page_that_is_not_a_normattiva_print(tmp_path):
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((50, 60), "26/11/26, 17:00", fontsize=11)
    page.insert_text((50, 80), "1/1", fontsize=11)
    doc.save(str(tmp_path / "other.pdf"))
    with fitz.open(str(tmp_path / "other.pdf")) as doc:
        assert extract_page_text(doc[0]).split("\n") == ["26/11/26, 17:00", "1/1"]


def test_elsewhere_an_art_heading_opening_every_page_is_still_a_running_head(tmp_path):
    # Not a Normattiva print: "Art. N" alone at the top of every page stays a
    # running-head candidate, as before (only Normattiva's layout is known).
    doc = fitz.open()
    for n in range(17, 23):
        page = doc.new_page(width=842, height=1191)
        page.insert_text((50, 60), f"Art. {n}", fontsize=11)
        page.insert_text((50, 80), f"Testo che continua dalla pagina precedente {n}.", fontsize=11)
    doc.save(str(tmp_path / "heads.pdf"))
    with fitz.open(str(tmp_path / "heads.pdf")) as doc:
        repeated = set(identify_repeated_headers_footers(doc, 5))
    assert {f"Art. {n}" for n in range(17, 23)} <= repeated


def test_one_normattiva_line_alone_does_not_make_a_normattiva_page(tmp_path):
    # A ruling or a book quoting the esporta link, or the title, is read as before:
    # the drop needs both on the page, as every page of a print has them.
    from lex_package.utils.pdf_extract import is_normattiva_page, is_normattiva_print
    for quoted in (URL, "Normattiva - Export"):
        doc = fitz.open()
        page = doc.new_page(width=842, height=1191)
        for i, line in enumerate(("26/11/26, 17:00", quoted, "Art. 18", "testo", "1/1")):
            page.insert_text((24, 60 + 20 * i), line, fontsize=8)
        path = str(tmp_path / "quoted.pdf")
        doc.save(path)
        with fitz.open(path) as doc:
            assert extract_page_text(doc[0]).split("\n") == ["26/11/26, 17:00", quoted, "Art. 18", "testo", "1/1"]
            assert "\n".join(b["text"] for b in extract_page_blocks(doc[0])).count("1/1") == 1
            assert not is_normattiva_print(doc)
    assert is_normattiva_page(["Normattiva - Export", URL])
    assert is_normattiva_print(_normattiva_pdf(tmp_path / "print.pdf", [["Art. 1", "(Oggetto)", "Testo."]]))
