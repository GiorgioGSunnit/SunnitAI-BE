"""9 Dec 2026: a primary document with no tag in its name, printed like Costituzione 2026, gives one section per article
named by its number. The graph had «36_3», «114_9», «139_35_3» and most plain numbers missing, so a lookup of «97 Cost.»
found nothing. Three causes, all on untagged documents only:
- every other page is headed by its first article («Art. 97» alone), then the page number and a «Sezione» heading, then
  the real heading «Art. 97. Le pubbliche …»: the article opened at the header, and the heading went into its text;
- the text on the heading line («Art. 1. L'Italia è una Repubblica democratica, fondata sul» / «lavoro.») was read as an
  inline rubrica and lost from the content;
- a comma with no number of its own («Art» read from «Art. 97.», or an unnumbered paragraph) took the article's bare
  name, and the article's whole text, flattened after its commas, became «N_k».
Synthetic text only: the articles below are invented, shaped like that print."""
import asyncio
import contextlib
import io

import pytest

from lex_package.analisi import consolida_analisi
from lex_package.parsing_utils.parser_articolo import parser_articolo
from lex_package.parsing_utils.parser_regolamento import RegulationParser, untagged_document
from lex_package.utils import embeddings, graph_enrichment
from lex_package.utils.flatten import build_neo4j_graph_payload, flatten_analisi_invertito


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setattr(graph_enrichment, "enrich_neo4j_graph_payload", lambda payload, **_kw: payload)
    monkeypatch.setattr(embeddings, "embeddings_enabled", lambda: False)


# Two pages shaped like the print: articles with no rubrica, the even page headed by its first article.
PAGE_ODD = [
    "11",
    "Art. 95. Il Capo dell'ufficio di prova dirige la politica generale",
    "dell'ufficio e ne è responsabile.",
    "Art. 96. I componenti dell'ufficio di prova, anche se cessati, sono",
    "sottoposti alla giurisdizione ordinaria.",
]
PAGE_EVEN = [
    "Art. 97",
    "12",
    " ",
    "Sezione II - Gli uffici di prova",
    "Art. 97. Gli uffici di prova, in coerenza con",
    "l'ordinamento comune, assicurano l'equilibrio dei conti.",
    "Gli uffici sono organizzati secondo disposizioni di",
    "legge, in modo che sia assicurato il buon andamento.",
    "Art. 98. I dipendenti di prova sono al servizio esclusivo",
    "della comunità.",
    "Se sono eletti, non possono conseguire promozioni.",
]


def _parse(pages, name):
    with untagged_document(name):
        return RegulationParser().parse_from_lines([list(p) for p in pages], document_name="prova.pdf")


def _sections(pages, name):
    """parse -> parser_articolo -> consolida_analisi -> flatten -> payload, as parse.py's regolamento path, no model."""
    articoli = [{**a, "contenuto_parsato": [{**x, "titolo_articolo": a["titolo"]} for x in parser_articolo(a["contenuto"])]}
                for a in _parse(pages, name)]
    for a in articoli:
        for c in a["contenuto_parsato"]:
            c["contenuto_parsato_2"] = parser_articolo(c["contenuto"])
    with contextlib.redirect_stdout(io.StringIO()):
        flat = flatten_analisi_invertito(asyncio.run(consolida_analisi(articoli)))
        payload = build_neo4j_graph_payload(flat, document_name=name, document_hash="h")
    return {n["properties"]["name"]: " ".join(n["properties"]["plain_text"].split())
            for n in payload["nodes"] if "DOCUMENT_SECTION" in n["labels"]}


def _text(article):
    return " ".join(article["contenuto"].split())


# --- the parser -------------------------------------------------------------------------------------------------------

def test_the_page_header_does_not_open_the_article_its_heading_does():
    got = {a["identificativo"]: a for a in _parse([PAGE_ODD, PAGE_EVEN], "Costituzione di prova 2026")}
    assert list(got) == ["Art. 95", "Art. 96", "Art. 97", "Art. 98"]
    assert _text(got["Art. 97"]).startswith("Gli uffici di prova, in coerenza con l'ordinamento comune")
    assert "Sezione II" not in _text(got["Art. 97"]) and "12" not in _text(got["Art. 97"]).split()
    assert _text(got["Art. 97"]).endswith("sia assicurato il buon andamento.")
    # the lines between go back to the article before, as a page number at the top of the odd page does
    # (the page number «12» right under the header was read as the header's rubrica, as before: it is in neither)
    assert _text(got["Art. 96"]).endswith("giurisdizione ordinaria. Sezione II - Gli uffici di prova")
    assert got["Art. 97"]["page"] == 2


def test_the_text_on_the_heading_line_stays_in_the_article():
    got = {a["identificativo"]: a for a in _parse([PAGE_ODD, PAGE_EVEN], "Costituzione di prova 2026")}
    assert _text(got["Art. 95"]) == ("Il Capo dell'ufficio di prova dirige la politica generale dell'ufficio e ne è "
                                     "responsabile.")
    assert _text(got["Art. 98"]).startswith("I dipendenti di prova sono al servizio esclusivo della comunità.")
    # a rubrica inline, closed or followed by a comma's opening, stays out of the text as before
    plain = {a["identificativo"]: a for a in _parse([["Art. 5. Definizioni.", "1. Ai fini della presente legge.",
                                                     "Art. 6 (Abrogazioni)", "1. Sono abrogate le norme."]],
                                                   "Legge di prova 2026")}
    assert plain["Art. 5"]["titolo"] == "Definizioni." and _text(plain["Art. 5"]) == "1. Ai fini della presente legge."
    assert plain["Art. 6"]["titolo"] == "(Abrogazioni)" and _text(plain["Art. 6"]) == "1. Sono abrogate le norme."


def test_art_97_alone_on_its_line_then_numbered_paragraphs():
    got = {a["identificativo"]: a for a in _parse([[
        "Art. 97.",
        "1. Gli uffici di prova assicurano l'equilibrio dei conti.",
        "2. Gli uffici sono organizzati secondo disposizioni di legge.",
        "Art. 98.",
        "1. I dipendenti di prova sono al servizio esclusivo della comunità.",
    ]], "Costituzione di prova 2026")}
    assert list(got) == ["Art. 97", "Art. 98"]
    assert _text(got["Art. 97"]) == ("1. Gli uffici di prova assicurano l'equilibrio dei conti. 2. Gli uffici sono "
                                     "organizzati secondo disposizioni di legge.")


def test_a_header_far_from_a_second_heading_is_left_as_it_was():
    # the same number again many lines after a bare heading is not the page's header: the content keeps it
    body = [f"riga {i} del testo." for i in range(8)]
    got = {a["identificativo"]: a for a in _parse([["Art. 7", *body, "Art. 7. Il testo prosegue qui."]],
                                                 "Legge di prova 2026")}
    assert list(got) == ["Art. 7"] and _text(got["Art. 7"]).endswith("riga 7 del testo. Art. 7. Il testo prosegue qui.")


def test_a_tagged_document_reads_as_before():
    got = {a["identificativo"]: a for a in _parse([PAGE_ODD, PAGE_EVEN], "[SPECIAL] Costituzione di prova")}
    assert "Art. 97. Gli uffici di prova" in got["Art. 97"]["contenuto"]
    assert got["Art. 95"]["titolo"].startswith("Il Capo dell'ufficio")
    assert not got["Art. 95"]["contenuto"].startswith("Il Capo")


# --- the sections the graph gets ----------------------------------------------------------------------------------------

def test_each_article_is_one_section_named_by_its_number():
    names = _sections([PAGE_ODD, PAGE_EVEN], "Costituzione di prova 2026")
    assert not [n for n in names if "_" in n], names
    for n in ("95", "96", "97", "98"):
        assert n in names
    assert names["97"].startswith("Gli uffici di prova, in coerenza con l'ordinamento comune")
    assert "buon andamento." in names["97"] and "Sezione" not in names["97"]


def test_numbered_paragraphs_keep_their_sections_and_the_article_its_number():
    names = _sections([[
        "Art. 97.",
        "1. Gli uffici di prova assicurano l'equilibrio dei conti.",
        "2. Gli uffici sono organizzati secondo disposizioni di legge.",
        "Art. 98.",
        "I dipendenti di prova sono al servizio esclusivo della comunità.",
        "Se sono eletti, non possono conseguire promozioni.",
    ]], "Costituzione di prova 2026")
    assert not [n for n in names if "_" in n], names
    assert "equilibrio dei conti" in names["97"] and "disposizioni di legge" in names["97"]
    assert [n for n in names if n.startswith("97.")] == ["97.1.0", "97.2.0"]     # the commas, named as in any law
    assert "promozioni" in names["98"]


def _records(name):
    """Flatten's records for one article whose commas have no number of their own, as the model splits them."""
    rows = [{"Tipo": "Comma", "Articolo": "Articolo114", "Identificativo Comma": cid, "Contenuto Comma": text}
            for cid, text in (("Art", "Primo paragrafo di prova."), ("", "Secondo paragrafo di prova."),
                              ("", "Terzo paragrafo di prova."))]
    rows.append({"Tipo": "Articolo", "Articolo": "Articolo114", "Titolo Articolo": "",
                 "Contenuto Articolo": "Primo paragrafo di prova. Secondo paragrafo di prova. Terzo paragrafo di prova."})
    with contextlib.redirect_stdout(io.StringIO()):
        payload = build_neo4j_graph_payload(rows, document_name=name, document_hash="h")
    return {n["properties"]["name"]: n["properties"]["plain_text"]
            for n in payload["nodes"] if "DOCUMENT_SECTION" in n["labels"]}


def test_commas_with_no_number_are_no_sections_of_their_own():
    assert _records("Costituzione di prova 2026") == {
        "114": "Primo paragrafo di prova. Secondo paragrafo di prova. Terzo paragrafo di prova."}


@pytest.mark.parametrize("name", ["[SPECIAL] Costituzione di prova", "[CCNL] Contratto di prova",
                                  "[PENALE] Cass. pen. prova"])
def test_a_tagged_document_keeps_main_s_names(name):
    assert list(_records(name)) == ["114", "114_2", "114_3", "114_4"]
