"""Rule B (Antonelo's ingest reply of 1 Dec 2026): the line after «Art. N» is a rubrica only if it reads as one -- not a
comma's opening («1.», «1)», «a)») and within MAX_HEADING_LENGTH; otherwise the title is empty and the line stays in the
content. A rubrica printed on two lines is read whole (c.p. 734-bis, att. c.p.c. 196-decies kept only their first line).
Rule B2: _generate_section_title gives "" for a reply with non-Latin characters, a newline, a «Titolo:» prefix or more
than 12 words."""
import pytest

from lex_package.parsing_utils.parser_regolamento import (MAX_HEADING_LENGTH, RegulationParser, rubrica_lines,
                                                         untagged_document)
from lex_package.utils import post_process as pp


def _articles(*lines, name="Licenziamenti Individuali L. 604/1966 2026"):
    """An untagged document (a law), as batch_ingest names it; rule B reads its rubriche."""
    with untagged_document(name):
        got = RegulationParser().parse_from_lines([list(lines)], document_name="test.pdf")
    return {a["identificativo"]: (a["titolo"], a["contenuto"]) for a in got}


# --- rule B, Antonelo's two tests as he wrote them ---------------------------------------------------------------------

def test_art_5_then_a_comma_gives_an_empty_title_and_the_line_in_the_content():
    title, text = _articles("Art. 5", "1. Il datore di lavoro comunica per iscritto il licenziamento al prestatore "
                                      "di lavoro.", "Art. 6", "(Altro)", "testo 6")["Art. 5"]
    assert title == ""
    assert "1. Il datore di lavoro comunica per iscritto il licenziamento" in text


def test_art_18_then_its_rubrica_gives_that_rubrica():
    title, text = _articles("Art. 18", "(Contabilità semplificata per le imprese minori)",
                            "1. Le imprese individuali e le società di persone ...")["Art. 18"]
    assert title == "(Contabilità semplificata per le imprese minori)"
    assert "Contabilità semplificata" not in text and "1. Le imprese individuali" in text


# --- the comma markers and the length -------------------------------------------------------------------------------------

@pytest.mark.parametrize("line", ["1. Il datore di lavoro …", "1) Il datore di lavoro …", "a) i lavoratori …",
                                  "2-bis. Le disposizioni …", "1 . Il datore …", "bb) le imprese …"])
def test_a_comma_s_opening_is_never_a_rubrica(line):
    title, text = _articles("Art. 7", line, "segue il testo.")["Art. 7"]
    assert title == "" and line in text


def test_a_line_longer_than_a_heading_is_no_rubrica():
    long_line = "Il presente decreto disciplina " + "la materia degli obblighi di comunicazione " * 3
    assert len(long_line) > MAX_HEADING_LENGTH
    title, text = _articles("Art. 2", long_line, "Art. 3", "(Definizioni)", "testo 3")["Art. 2"]
    assert title == "" and long_line.strip() in text


def test_a_long_first_line_is_a_rubrica_in_parentheses_or_before_a_comma_and_else_the_body():
    # 1 Dec, the 23 Normattiva PDFs: rubriche and body lines alike ran 102-130 characters (the print's width)
    paren = ("(Compensi del difensore, dell'ausiliario del magistrato, del consulente tecnico di parte e dell'investigatore "
             "privato autorizzato)")
    plain = ("Delle controversie in materia di mancato riconoscimento del diritto di soggiorno sul territorio nazionale in "
             "favore dei cittadini")
    body = ("Il licenziamento deve essere impugnato a pena di decadenza entro sessanta giorni dalla ricezione della sua "
            "comunicazione in")
    assert len(paren) > MAX_HEADING_LENGTH and len(plain) > MAX_HEADING_LENGTH and len(body) > MAX_HEADING_LENGTH
    assert _articles("Art. 106-bis", paren, "1. Gli importi spettanti ...")["Art. 106-bis"][0] == paren
    assert _articles("Art. 16", plain, "dell'Unione europea e dei loro familiari", "1. Le controversie ...")[
        "Art. 16"][0] == plain + " dell'Unione europea e dei loro familiari"
    title, text = _articles("Art. 6", body, "forma scritta, ovvero dalla comunicazione, anche scritta, dei motivi,",
                            "ove non contestuale, con qualsiasi atto scritto ...")["Art. 6"]
    assert title == "" and body in text


def test_a_rubrica_on_two_lines_is_read_whole_and_the_body_kept():
    got = _articles("Art. 734-bis", "Divulgazione delle generalità o dell'immagine di persona offesa da atti di",
                    "violenza sessuale", "Chiunque, nei casi di delitti previsti dagli articoli 609-bis ...",
                    "Art. 735", "(Altro)", "testo")
    title, text = got["Art. 734-bis"]
    assert title == "Divulgazione delle generalità o dell'immagine di persona offesa da atti di violenza sessuale"
    assert text.strip().startswith("Chiunque, nei casi di delitti") and "violenza sessuale\n" not in text
    title, text = _articles("Art. 196-decies", "(Modalità di esecuzione dei", "lavori di pubblica utilità)",
                            "1. Il giudice ...")["Art. 196-decies"]
    assert title == "(Modalità di esecuzione dei lavori di pubblica utilità)" and "1. Il giudice" in text


def test_a_one_line_rubrica_never_takes_the_body_s_first_line():
    assert rubrica_lines(["(Sequestro)", "Il sequestro è disposto ..."], 0) == ["(Sequestro)"]
    assert rubrica_lines(["Definizioni", "1. Ai fini del presente decreto ..."], 0) == ["Definizioni"]
    assert rubrica_lines(["Oggetto e finalità.", "il presente decreto ..."], 0) == ["Oggetto e finalità."]
    assert rubrica_lines(["1. Il datore ..."], 0) == [] and rubrica_lines(["Art. 5"], 1) == []
    # a heading line repeated with its rubrica inline (d.P.R. 600/1973's print) is read as main reads it
    assert rubrica_lines(["Art. 31-bis (Scambio di informazioni su richiesta).", "1. ..."], 0) == [
        "Art. 31-bis (Scambio di informazioni su richiesta)."]


def test_a_tagged_document_reads_the_next_line_as_main():
    for name in ("[CCNL] Commercio", "[PENALE] Cass. pen. Sez. IV"):
        title, text = _articles("Art. 5", "1. Il datore di lavoro ...", "testo", name=name)["Art. 5"]
        assert title == "1. Il datore di lavoro ..." and "1. Il datore" not in text, name
    with untagged_document("Legge"):
        pass
    got = RegulationParser().parse_from_lines([["Art. 5", "1. Il datore ...", "testo"]], document_name="x.pdf",
                                              normattiva_print=True)
    assert got[0]["titolo"] == "" and "1. Il datore" in got[0]["contenuto"]       # a Normattiva print: rule B


# --- rule B2 ------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("reply", ["Procedura di concordato预防措施不足，我将提供一个更合适的回答。", "Concordato预防 overposting",
                                   "Omicidio\nTitolo alternativo: Omicidio colposo", "Titolo: Omicidio colposo",
                                   "titolo : Furto", "Questo articolo disciplina in modo molto ampio e dettagliato la "
                                   "procedura che il giudice deve seguire nel processo"])
def test_a_generated_title_that_is_no_title_is_empty(reply):
    assert pp.usable_title(reply) == ""


@pytest.mark.parametrize("reply,title", [("Omicidio colposo", "Omicidio colposo"), ('"Resistenza a un pubblico '
                                         'ufficiale".', "Resistenza a un pubblico ufficiale"),
                                         ("Società à responsabilità limitata", "Società à responsabilità limitata")])
def test_a_title_is_kept_as_written(reply, title):
    assert pp.usable_title(reply) == title


def test_the_generator_returns_the_checked_reply(monkeypatch):
    class _Resp:
        def __init__(self, content):
            self._content = content

        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": self._content}}]}
    import requests
    monkeypatch.setenv("LLM_BASE_URL", "http://llm.invalid")
    for content, want in (("Concordato预防", ""), ("Titolo: Furto", ""), ("Furto aggravato", "Furto aggravato")):
        monkeypatch.setattr(requests, "post", lambda *a, _c=content, **k: _Resp(_c))
        assert pp._generate_section_title("testo", "Art. 1") == want


# --- 10 Dec 2026 (V2 79.19.40.14, item 7): an article whose whole text is one sentence ------------------------------------

def test_an_article_of_one_sentence_keeps_it_as_its_text():
    # TUE art. 47: «Articolo 47» / «L'Unione ha personalità giuridica.» / «Articolo 48»
    got = _articles("Articolo 46", "1.", "Gli Stati membri che desiderano partecipare …", "Articolo 47",
                    "L'Unione ha personalità giuridica.", "Articolo 48", "(ex articolo 48 del TUE)", "1.",
                    "I trattati possono essere modificati …", "Articolo 51",
                    "I protocolli e gli allegati ai trattati ne costituiscono parte integrante.", "Articolo 52",
                    "1.", "I trattati si applicano …", name="Trattato sull'Unione europea (versione consolidata)")
    assert got["Art. 47"][0] == "" and got["Art. 47"][1].strip() == "L'Unione ha personalità giuridica."
    assert got["Art. 51"][0] == "" and "parte integrante" in got["Art. 51"][1]
    assert got["Art. 48"][0] == "(ex articolo 48 del TUE)"


@pytest.mark.parametrize("line", ["Entrata in vigore.", "(Disposizioni finali)", "Abrogazioni"])
def test_a_short_rubrica_before_the_next_heading_stays_a_rubrica(line):
    # a rubrica of fewer than four words, or in parentheses, or with no full stop: still the article's rubrica
    assert rubrica_lines(["Art. 9", line, "Art. 10", "(Altro)"], 1) == [line]


def test_a_sentence_followed_by_its_article_s_text_stays_a_rubrica_read_as_before():
    # the rule needs the next heading right after it: a rubrica followed by a comma is read as before
    lines = ["Art. 3", "Il recesso del lavoratore dal contratto.", "1. Il lavoratore può recedere …", "Art. 4", "x"]
    assert rubrica_lines(lines, 1) == ["Il recesso del lavoratore dal contratto."]


def test_a_sentence_last_on_its_page_stays_as_before():
    # the next article's heading not on the page: the text may go on on the next one -- read as before
    assert rubrica_lines(["Art. 7", "Le parti possono recedere dal contratto."], 1) == \
        ["Le parti possono recedere dal contratto."]
