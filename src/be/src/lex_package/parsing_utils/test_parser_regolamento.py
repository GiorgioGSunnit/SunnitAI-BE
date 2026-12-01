"""Unit tests for parser_regolamento's article headings, numbering sequences and
Latin suffixes, and for the Section names flatten gives them (21 Oct: c.p.p.
2026 lost arts. 35-408 to a footnote, c.c. 2026 its arts. 1-31 to the preleggi,
c.p.c. 1-20 got a title in front of the number, "21-nonies" was dropped)."""
import pytest

from lex_package.parsing_utils.article_suffix import canonical_suffix, normalize_number, number_variants
from lex_package.parsing_utils.parser_regolamento import RegulationParser, article_heading_match
from lex_package.utils import graph_enrichment
from lex_package.utils.flatten import build_neo4j_graph_payload


@pytest.fixture(autouse=True)
def _no_enrichment_llm(monkeypatch):
    # build_neo4j_graph_payload always asks the graph-enrichment LLM: with no
    # LLM_BASE_URL set that was a real call to api.openai.com (401, key "EMPTY").
    monkeypatch.setattr(graph_enrichment, "enrich_neo4j_graph_payload", lambda payload, **_kw: payload)


def _parse(*pages):
    return RegulationParser().parse_from_lines([list(p) for p in pages], document_name="test.pdf")


def _ids(articles):
    return [a["identificativo"] for a in articles]


# --- cause 1: a reference is not a heading -------------------------------------

def test_a_footnote_reference_does_not_open_an_article():
    for line in ("art. 409, quinto comma, c.p.p. a partecipare", "Art. 409, quinto comma", "Art. 12 del decreto",
                 "Art. 5 c.p.p.", "art. 34. Incompatibilità"):
        assert article_heading_match(line) is None, line
    for line in ("Art. 34. Incompatibilità", "Art. 21-nonies Annullamento d'ufficio[156]", "ARTICOLO 3 - Oggetto",
                 "Articolo 2", "Art. 5 abrogato", "Art. 52 Termini", "Art. 7 (Definizioni)"):
        assert article_heading_match(line) is not None, line


def test_the_articles_after_a_footnote_reference_are_kept():
    articles = _parse(["Art. 34. Incompatibilità", "testo 34", "(1) Comma dichiarato illegittimo:",
                       "art. 409, quinto comma, c.p.p. a partecipare all'udienza", "Art. 35. Parentela", "testo 35",
                       "Art. 36. Astensione", "testo 36"])
    assert _ids(articles) == ["Art. 34", "Art. 35", "Art. 36"]
    assert "art. 409, quinto comma" in articles[0]["contenuto"]


# --- cause 2: a second numbering sequence ----------------------------------------

PRELEGGI_THEN_CODE = (
    ["CODICE CIVILE", "DISPOSIZIONI SULLA LEGGE IN GENERALE", "Art. 1. Indicazione delle fonti.", "Sono fonti...",
     "Art. 2. Leggi.", "La formazione delle leggi..."],
    ["LIBRO I - DELLE PERSONE E DELLA FAMIGLIA", "TITOLO I – DELLE PERSONE FISICHE", "Art. 1. Capacità giuridica.",
     "La capacità giuridica si acquista dal momento della nascita.", "Art. 2. Maggiore età.", "La maggiore età...",
     "Art. 3. Residenza.", "testo"],
    ["DISPOSIZIONI PER L'ATTUAZIONE DEL CODICE CIVILE", "CAPO I – DISPOSIZIONI DI ATTUAZIONE", "Art. 1. (1)",
     "attuazione"],
)


def test_a_restart_after_a_boundary_opens_a_new_sequence_and_the_largest_keeps_plain_numbers():
    articles = _parse(*PRELEGGI_THEN_CODE)
    assert _ids(articles) == ["prel-Art. 1", "prel-Art. 2", "Art. 1", "Art. 2", "Art. 3", "att-Art. 1"]
    assert articles[2]["titolo"] == "Capacità giuridica."
    assert "dal momento della nascita" in articles[2]["contenuto"]


def test_an_art_1_without_a_boundary_does_not_restart():
    articles = _parse(["Art. 1. Uno", "testo", "Art. 2. Due", "testo", "Art. 1. Uno di nuovo", "testo"])
    assert _ids(articles) == ["Art. 1", "Art. 2"]
    assert "Art. 1. Uno di nuovo" in articles[1]["contenuto"]


def test_a_single_sequence_has_no_prefix():
    assert _ids(_parse(["LIBRO I", "Art. 1. Uno", "testo", "Art. 2. Due", "testo"])) == ["Art. 1", "Art. 2"]


# --- cause 4: every Latin suffix spelling, written canonically ---------------------

def test_suffix_spellings_normalise_to_one_form():
    assert canonical_suffix("novies") == canonical_suffix("nonies") == "nonies"
    assert canonical_suffix("quattuordecies") == "quaterdecies"
    assert normalize_number("2545 octodecies") == "2545-octiesdecies"
    assert normalize_number("452-terdecies") == "452-terdecies"            # not 452-ter
    assert normalize_number("640ter") == "640-ter"
    assert number_variants("21-nonies") == ["21-nonies", "21-novies"]


def test_every_spelling_follows_in_order_and_is_written_canonically():
    articles = _parse(["Art. 21-septies Nullità", "testo", "Art. 21-octies Annullabilità", "testo",
                       "Art. 21 novies Annullamento d'ufficio", "testo", "Art. 21-decies Riesame", "testo",
                       "Art. 2545-quinquiesdecies Controllo", "testo", "Art. 2545-sexdecies Gestione", "testo"])
    assert _ids(articles) == ["Art. 21-septies", "Art. 21-octies", "Art. 21-nonies", "Art. 21-decies",
                              "Art. 2545-quinquiesdecies", "Art. 2545-sexiesdecies"]


def test_two_word_suffixes_and_a_heading_without_a_space_after_art():
    lines = []
    for suffix in ("duodecies", "ter decies", "quater decies", "quinquies decies", "sexies decies", "septies decies",
                   "octies decies", "novies decies", "vicies", "vicies semel", "vicies bis"):
        lines += [f"Art. 67-{suffix}. Rubrica", "testo"]
    lines += ["Art.2463-bis. Società a responsabilità limitata semplificata.", "testo"]
    assert _ids(_parse(lines))[-4:] == ["Art. 67-vicies", "Art. 67-unvicies", "Art. 67-duovicies", "Art. 2463-bis"]
    assert _ids(_parse(lines))[1] == "Art. 67-terdecies"


# --- cause 3 and the names flatten writes -------------------------------------------

def _record(articolo, titolo="", testo="testo dell'articolo abbastanza lungo"):
    return {"Tipo": "Articolo", "Articolo": articolo, "Titolo Articolo": titolo, "Contenuto Articolo": testo}


def _section_names(records, document_name, pdf_path=None):
    payload = build_neo4j_graph_payload(records, document_name=document_name, document_hash="h",
                                        pdf_path=pdf_path)
    return [n["properties"]["name"] for n in payload["nodes"] if "DOCUMENT_SECTION" in n["labels"]]


def _pdf(path, *lines):
    """A one-page PDF holding *lines*, one per text block."""
    import fitz
    doc = fitz.open()
    page = doc.new_page()
    for i, line in enumerate(lines):
        page.insert_text((40, 60 + 40 * i), line, fontsize=9)
    doc.save(str(path))
    doc.close()
    return str(path)


NORMATTIVA_URL = "https://www.normattiva.it/esporta/attoCompleto?atto.dataPubblicazioneGazzetta=1981-11-30"


def test_an_article_heading_never_gets_a_title_in_front_of_its_number():
    names = _section_names([_record("Articolo1.giurisdizionedeigiudiciordinari.", "Giurisdizione dei giudici ordinari")],
                           "xxx_Codice Civile - Procedura 2026")
    assert names == ["1"]


def test_a_low_chapter_number_of_a_dottrina_document_still_gets_its_prefix():
    for name in ("[PENALE] Manuale di diritto penale 2024", "[SPECIAL] Commentario 2024", "﻿[CCNL] Commercio"):
        names = _section_names([_record("1", "Disposizioni di carattere generale")], name)
        assert names == ["disposizioni_carattere.1"], name


def test_a_low_chapter_number_of_a_non_legal_document_still_gets_its_prefix(tmp_path):
    # An untagged circular, with or without a PDF that is not a Normattiva print: as on main.
    pdf = _pdf(tmp_path / "circolare.pdf", "Circolare interna 2024", NORMATTIVA_URL)
    for pdf_path in (None, pdf):
        names = _section_names([_record("1", "Disposizioni di carattere generale")], "Circolare interna 2024",
                               pdf_path)
        assert names == ["disposizioni_carattere.1"], pdf_path


def test_primary_law_printed_from_normattiva_never_gets_a_prefix_whatever_its_name_says(tmp_path):
    # No legal-code word in the name (L. 689/1981's sidecar name): a Normattiva print is primary law.
    pdf = _pdf(tmp_path / "l_ 689-1981.pdf", "26/11/26, 17:00", "Normattiva - Export", NORMATTIVA_URL, "1/46")
    for name in ("Depenalizzazione e Sanzioni Amministrative 2026", "Riti Civili Semplificati 2026"):
        names = _section_names([_record("1", "Disposizioni di carattere generale")], name, pdf)
        assert names == ["1"], name
        # the same name without the print: as before
        assert _section_names([_record("1", "Disposizioni di carattere generale")], name) == [
            "disposizioni_carattere.1"], name


# --- the rubrica inline: the number and the estensione whole (Normattiva prints) ------

NUMBERED = (["Art. 17", "(Obbligo del rapporto)", "testo 17", "Art. 18", "(Ordinanza-ingiunzione)", "testo 18",
             "Art. 18-bis", "(Pagamento in misura ridotta)", "testo 18-bis", "Art. 19 (Sequestro)", "testo 19"],)


def _titles(normattiva_print):
    articles = RegulationParser().parse_from_lines([list(p) for p in NUMBERED], document_name="test.pdf",
                                                   normattiva_print=normattiva_print)
    return {a["identificativo"]: (a["titolo"], a["contenuto"]) for a in articles}


def test_on_a_normattiva_print_the_rubrica_is_never_a_piece_of_the_number():
    titles = _titles(True)
    assert list(titles) == ["Art. 17", "Art. 18", "Art. 18-bis", "Art. 19"]
    for ident, rubrica in (("Art. 17", "(Obbligo del rapporto)"), ("Art. 18", "(Ordinanza-ingiunzione)"),
                           ("Art. 18-bis", "(Pagamento in misura ridotta)"), ("Art. 19", "(Sequestro)")):
        title, text = titles[ident]
        assert rubrica in title, ident
        assert rubrica not in text, ident
        assert f"testo {ident[5:]}" in text, ident


def test_elsewhere_the_rubrica_inline_is_read_as_before():
    # Rulings, dottrina and CCNL reach this parser too: nothing changes for them.
    titles = _titles(False)
    assert list(titles) == ["Art. 17", "Art. 18", "Art. 18-bis", "Art. 19"]
    assert "(Ordinanza-ingiunzione)" in titles["Art. 18"][1]            # the "8" of the number took its place
    assert "(Pagamento in misura ridotta)" in titles["Art. 18-bis"][1]  # "-bis" took its place
    assert "(Obbligo del rapporto)" in titles["Art. 17"][1]
    assert "(Sequestro)" in titles["Art. 19"][0]


def test_an_untagged_document_reads_the_rubrica_inline_with_the_whole_number():
    # 1 Dec 2026: a law outside Normattiva, a circular -- any document with no tag in its name.
    from lex_package.parsing_utils.parser_regolamento import untagged_document
    for name in ("Statuto dei Lavoratori 2026", "Circolare n. 285 del 17 dicembre 2013"):
        with untagged_document(name):
            titles = _titles(False)
        assert list(titles) == ["Art. 17", "Art. 18", "Art. 18-bis", "Art. 19"], name
        assert "(Ordinanza-ingiunzione)" in titles["Art. 18"][0], name
        assert "(Ordinanza-ingiunzione)" not in titles["Art. 18"][1], name
        assert "(Pagamento in misura ridotta)" in titles["Art. 18-bis"][0], name


def test_a_tagged_document_reads_it_as_main_and_the_first_decision_holds():
    from lex_package.parsing_utils.parser_regolamento import tagged_name, untagged_document
    for name in ("[PENALE] Cass. pen. Sez. IV", "\ufeff[CIVILE] Cass. civ. Sez. III", "[SPECIAL] Manuale",
                 " [ccnl] Commercio"):
        assert tagged_name(name), name
        with untagged_document(name):
            assert "(Ordinanza-ingiunzione)" in _titles(False)["Art. 18"][1], name      # as main
    with untagged_document("[CCNL] Commercio"):         # batch_ingest's decision, by the document's name
        with untagged_document("ccnl_commercio.pdf"):   # parse's, by the file name: the first holds
            assert "(Ordinanza-ingiunzione)" in _titles(False)["Art. 18"][1]
    assert "(Ordinanza-ingiunzione)" in _titles(False)["Art. 18"][1]                    # reset after


def test_sequence_prefixes_and_canonical_suffixes_survive_flatten():
    names = _section_names([_record("prel-Articolo1"), _record("Articolo21-noviesannullamentod'ufficio"),
                            _record("att-Articolo111-bis"), _record("Articolo52termini")], "Codice")
    assert names == ["prel-1", "21-nonies", "att-111-bis", "52"]
