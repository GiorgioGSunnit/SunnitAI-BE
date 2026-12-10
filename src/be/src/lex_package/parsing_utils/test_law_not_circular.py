"""10 Dec 2026: a law loaded under its own name (untagged) that scores «banca» -- the Testo unico bancario's filename
and its «disposizioni», «parte prima», «capo» -- goes to the article parser when its first pages open lines with article
headings and parser_banca's start-page detector finds nothing. Tagged documents and the circulars keep their route."""
import pytest

from lex_package.parsing_utils import document_profiler as D
from lex_package.parsing_utils.parser_regolamento import untagged_document


def _profile(headings=14, start=None, hint=None):
    p = D.DocumentProfile(page_count=200)
    p.scores = {"banca": 6, "regolamento": 5, "boe": 1, "annex_tabular": 1, "gazzetta_ue": 4}
    p.article_headings_in_body, p.banca_start_page, p.template_hint = headings, start, hint
    return p


def test_an_untagged_law_scoring_banca_is_a_regolamento():
    with untagged_document("Testo Unico Bancario 2026"):
        assert D._select_parser(_profile()) == "regolamento"


@pytest.mark.parametrize("name,kw", [("[SPECIAL] Testo Unico Bancario", {}),          # tagged: as before
                                     ("Circolare 285", {"start": 3}),                 # the circular's start page
                                     ("Circolare 285", {"headings": 2})])             # no law-style headings
def test_the_circulars_and_the_tagged_documents_keep_banca(name, kw):
    with untagged_document(name):
        assert D._select_parser(_profile(**kw)) == "banca"


def test_no_decision_on_tags_keeps_banca():
    assert D._select_parser(_profile()) == "banca"


def test_the_count_of_line_opening_article_headings():
    text = "Art. 1 Definizioni\nIn vigore\n1. testo, ai sensi dell'art. 5\nArt. 2 Comitato\n  Articolo 3\nArt. 2 Comitato"
    assert sorted(set(D._LINE_ARTICLE_HEADING.findall(text))) == ["1", "2", "3"]
