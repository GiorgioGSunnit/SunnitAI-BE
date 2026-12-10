"""9 Dec 2026 (A2): an inserted article that an untagged law prints without a plain «Art. N» line comes out as its own
article, never glued to its neighbour -- the three forms of the 2026 code prints (live graph: 391-bis c.p. inside 391,
518-duodecies inside 518-undecies, 127-ter c.p.c. inside 127, 281-decies inside 281-septies). Tagged documents keep
main's reading. The census (article_census) counts the same headings independently of the parser."""
import pytest

from lex_package.parsing_utils import article_census as A
from lex_package.parsing_utils.parser_regolamento import (RegulationParser, bare_inserted_heading,
                                                         join_split_headings, untagged_document)


def _parse(*lines, name="Codice Penale 2026"):
    with untagged_document(name):
        got = RegulationParser().parse_from_lines([list(lines)], document_name="test.pdf")
    return {a["identificativo"]: (a["titolo"], a["contenuto"]) for a in got}


def _ids(got):
    return list(got)


# --- the three forms ---------------------------------------------------------------------------------------------------

def test_a_bare_inserted_heading_after_its_base_article_is_an_article():
    got = _parse("Art. 391. Fuga di persona arrestata", "Chiunque, essendo arrestato, evade ...",
                 "391-bis. Agevolazione delle comunicazioni dei detenuti (1).",
                 "Chiunque consente a un detenuto ... è punito con la reclusione da due a cinque anni.",
                 "Art. 392. Esercizio arbitrario delle proprie ragioni", "Chiunque ...")
    assert _ids(got) == ["Art. 391", "Art. 391-bis", "Art. 392"]
    assert "Agevolazione" in got["Art. 391-bis"][0]
    assert "consente a un detenuto" in got["Art. 391-bis"][1]
    assert "consente a un detenuto" not in got["Art. 391"][1] and "391-bis" not in got["Art. 391"][1]


def test_art_alone_and_the_number_on_the_next_line_are_one_heading():
    got = _parse("Art. 518-undecies. Uscita o esportazione illecite di beni culturali", "Chiunque trasferisce ...",
                 "Art.", "518-duodecies. Distruzione, dispersione, deterioramento ... di beni culturali",
                 "Chiunque distrugge ...", "Art. 518-terdecies. Devastazione e saccheggio", "Chiunque ...")
    assert _ids(got) == ["Art. 518-undecies", "Art. 518-duodecies", "Art. 518-terdecies"]
    assert "Chiunque distrugge" in got["Art. 518-duodecies"][1]
    assert "518-duodecies" not in got["Art. 518-undecies"][1] and "distrugge" not in got["Art. 518-undecies"][1]


def test_the_code_s_sigla_before_a_lower_case_art_is_a_heading():
    got = _parse("Art. 127. Direzione dell'udienza", "L'udienza è diretta dal giudice ...",
                 "c.p.c. art. 127-bis. Udienza mediante collegamenti audiovisivi (1)", "Lo svolgimento ...",
                 "c.p.c. art. 127-ter. Deposito di note scritte in sostituzione dell'udienza (1)",
                 "L'udienza, anche se precedentemente fissata, può essere sostituita ...",
                 "Art. 128. Udienza pubblica", "L'udienza ...", name="Codice Civile - Procedura 2026")
    assert _ids(got) == ["Art. 127", "Art. 127-bis", "Art. 127-ter", "Art. 128"]
    assert "sostituita" in got["Art. 127-ter"][1] and "sostituita" not in got["Art. 127"][1]


# --- what stays a comma or a reference -----------------------------------------------------------------------------------

def test_an_inserted_comma_of_another_article_stays_in_its_article():
    # c.p.p. numbers inserted commas «1-bis.», «2-ter.»: never an article
    got = _parse("Art. 4. Regole per la determinazione della competenza", "1. Per determinare la competenza ...",
                 "1-bis. Ai fini ...", "Art. 5. Competenza della corte di assise", "1. La corte ...",
                 name="Codice Penale - Procedura 2026")
    assert _ids(got) == ["Art. 4", "Art. 5"] and "1-bis. Ai fini" in got["Art. 4"][1]


def test_an_inserted_comma_of_the_article_s_own_number_after_that_comma_stays_a_comma():
    got = _parse("Art. 2. Cognizione del giudice", "1. Il giudice penale risolve ...", "2. La decisione ...",
                 "2-bis. Le disposizioni del comma 2 si applicano ...", "Art. 3. Questioni pregiudiziali", "1. ...",
                 name="Codice Penale - Procedura 2026")
    assert _ids(got) == ["Art. 2", "Art. 3"] and "2-bis. Le disposizioni" in got["Art. 2"][1]


def test_a_sigla_reference_inside_the_text_is_no_heading():
    got = _parse("Art. 183. Prima comparizione delle parti", "come previsto dal",
                 "c.p.c. art. 183, comma 6, per le memorie ...", "c.p.c. art. 184. si applica",
                 "Art. 184. Udienza di rimessione", "testo", name="Codice Civile - Procedura 2026")
    assert _ids(got) == ["Art. 183", "Art. 184"]


def test_a_tagged_document_keeps_main_s_reading():
    with untagged_document("[PENALE] Codice Penale"):
        pass
    got = {a["identificativo"] for a in RegulationParser().parse_from_lines(
        [["Art. 391. Fuga", "Chiunque ...", "391-bis. Agevolazione delle comunicazioni (1).", "Chiunque ...",
          "Art. 392. Esercizio", "Chiunque ..."]], document_name="[PENALE] test.pdf")}
    assert "Art. 391-bis" not in got


def test_join_split_headings_and_bare_inserted_heading_directly():
    assert join_split_headings(["Art.", "", "518-duodecies. Distruzione", "x"]) == [
        "Art. 518-duodecies. Distruzione", "x"]
    assert join_split_headings(["Art.", "Chiunque"]) == ["Art.", "Chiunque"]
    assert join_split_headings(["c.p.c. art. 281-decies. Ambito di applicazione (2)"]) == [
        "Art. 281-decies. Ambito di applicazione (2)"]
    assert bare_inserted_heading("391-bis. Agevolazione", 391, "Chiunque ...\n") == "Art. 391-bis. Agevolazione"
    assert bare_inserted_heading("391-bis. Agevolazione", 390, "") is None
    assert bare_inserted_heading("2-bis. Le disposizioni", 2, "1. Il giudice\n2. La decisione\n") is None
    assert bare_inserted_heading("391-bis. del", 391, "") is None


# --- the census -------------------------------------------------------------------------------------------------------

def test_the_census_reads_the_three_forms_and_skips_commas_and_references():
    pages = [["Art. 1. Uno", "1. testo", "1-bis. comma inserito", "Art. 2", "(Due)", "Art. 2-bis.", "testo",
              "Art. 3, comma 2, del decreto", "Art. 12 del decreto", "391-bis. Non dopo 2",
              "Art. 391. Fuga", "Chiunque", "391-bis. Agevolazione (1).", "testo"],
             ["Art.", "518-duodecies. Distruzione", "c.p.c. art. 127-ter. Deposito di note", "c.p.c. art. 183, comma 6",
              "Articolo 21 novies", "Art. 7 abrogato", "Art. 8 (Rubrica)"]]
    assert A.raw_headings(pages) == ["1", "2", "2-bis", "391", "391-bis", "518-duodecies", "127-ter", "21-nonies",
                                     "7", "8"]


def test_the_census_reports_the_headings_with_no_section():
    result = A.census(["Art. 1. Uno\nArt. 2. Due\nArt. 2-bis. Tre\nArt. 3. Quattro"],
                      ["1.0.0", "1_1", "att-2", "3"])
    assert result.missing == ["2-bis"] and not result.ok and result.sections == 4
    assert A.census(["Art. 1. Uno"], ["prel-1.0.0"]).ok


@pytest.mark.parametrize("name,number", [("391-bis", "391-bis"), ("391-bis.0.0", "391-bis"), ("all2-4", "4"),
                                         ("12_3", None)])
def test_section_numbers(name, number):
    assert A.section_numbers([name]) == ({number} if number else set())


def test_articles_printed_out_of_order_into_a_gap_each_get_their_own():
    # Codice Penale 2026 p. 82: the repealed 545, 546, then 555, then 547-554, then 556
    lines = ["Art. 545. (1)", "(1) ”Aborto di donna non consenziente.", "testo 545",
             "Art. 546. (1)", "(1) “Aborto di donna consenziente.", "testo 546",
             "Art. 555. (1)", "(1) “Circostanza aggravante e pena accessoria.", "testo 555"]
    for n in range(547, 555):
        lines += [f"Art. {n}. (1)", f"(1) “Rubrica {n}.", f"testo {n}"]
    lines += ["Art. 556. Bigamia", "Chiunque, essendo legato da un matrimonio ..."]
    got = _parse(*lines)
    assert sorted(got, key=lambda k: int(k.split()[1])) == [f"Art. {n}" for n in range(545, 557)]
    assert "testo 547" in got["Art. 547"][1] and "testo 547" not in got["Art. 555"][1]


def test_a_heading_back_to_an_article_already_opened_stays_in_the_text():
    got = _parse("Art. 10. Uno", "testo 10", "Art. 12. Due", "testo 12", "Art. 10. Ripetuto", "ancora", "Art. 13. Tre",
                 "testo 13")
    assert list(got) == ["Art. 10", "Art. 12", "Art. 13"] and "Art. 10. Ripetuto" in got["Art. 12"][1]


def test_a_reference_broken_across_two_lines_is_no_heading():
    lines = ["Art. 1. Giurisdizione", "Testo.", "(3) Comma sostituito dall'art. 1-ter, D.L. 138/2011, nel comma 2 del citato art.",
             "1-ter. Successivamente, il presente comma è stato così modificato.", "Art. 2. Altro", "testo"]
    assert list(_parse(*lines, name="Codice Civile - Procedura 2026")) == ["Art. 1", "Art. 2"]
    assert A.raw_headings([lines]) == ["1", "2"]


def test_an_article_heading_is_never_dropped_as_a_running_header_in_an_untagged_law():
    pages = [["Art. 3", "Direttore", "testo 3"], ["Art. 4", "Proprietario", "testo 4"], ["Art. 5", "Registrazione",
             "testo 5"], ["Art. 6", "Mutamenti", "testo 6"]]
    repeated = ["Art. 4", "Art. 5", "Art. 6"]          # identify_repeated_headers_footers' reading of such a print
    with untagged_document("L. 47/1948 - Disposizioni sulla stampa"):
        got = [a["identificativo"] for a in RegulationParser().parse_from_lines(
            pages, document_name="x.pdf", repeated_lines=repeated)]
    assert got == ["Art. 3", "Art. 4", "Art. 5", "Art. 6"]
    tagged = [a["identificativo"] for a in RegulationParser().parse_from_lines(
        pages, document_name="x.pdf", repeated_lines=repeated)]
    assert tagged == ["Art. 3"]                         # a tagged document: main's reading, unchanged


def test_a_testo_unico_s_approving_article_01_is_no_article_1():
    got = _parse("Art. 01", "1. È approvato l'unito testo unico delle disposizioni concernenti l'imposta di registro.",
                 "Titolo I", "Art. 1", "Oggetto dell'imposta", "1. L'imposta di registro si applica ...",
                 "Art. 2", "Atti soggetti a registrazione", "1. Sono soggetti a registrazione ...",
                 name="D.P.R. 131/1986 - Testo unico dell'imposta di registro")
    assert list(got) == ["Art. 01", "Art. 1", "Art. 2"]
    assert got["Art. 1"][0] == "Oggetto dell'imposta" and "L'imposta di registro" in got["Art. 1"][1]
    assert "approvato" in got["Art. 01"][1] and "approvato" not in got["Art. 1"][1]
    assert A.raw_headings([["Art. 01", "Art. 1", "Oggetto"]]) == ["01", "1"]


@pytest.mark.parametrize("note", ["((ARTICOLO ABROGATO DAL D.LGS. 18 DICEMBRE 1997, n.473))", "(Abrogato)",
                                  "[Soppresso]", "Articolo abrogato dall'art. 3 della L. 15/1968.",
                                  "((IL D.LGS. 16 GENNAIO 2008, N.4 HA CONFERMATO L'ABROGAZIONE DEL ",
                                  "(1) Articolo abrogato dall’art. 44 della L 16 dicembre 1999, n. 479."])
def test_a_repealed_article_keeps_its_note_as_text_and_its_section(note):
    got = _parse("Art. 69", "Rubrica", "1. testo 69", "Art. 70", note, "Art. 71", "Altra rubrica", "1. testo 71",
                 name="D.P.R. 131/1986 - Testo unico dell'imposta di registro")
    assert list(got) == ["Art. 69", "Art. 70", "Art. 71"]
    assert got["Art. 70"][0] == "" and note in got["Art. 70"][1]


@pytest.mark.parametrize("rubrica", ["Abrogazioni", "Soppressione dell'ente", "(( (Abrogazioni).))"])
def test_a_rubrica_about_repeals_stays_a_rubrica(rubrica):
    assert _parse("Art. 23", rubrica, "1. Sono abrogati ...")["Art. 23"][0] == rubrica


def test_a_testo_unico_marker_is_no_rubrica():
    got = _parse("Art. 7", "(L) ", "Redazione e stesura di atti pubblici", "1. I decreti, gli atti ricevuti dai notai ...",
                 "Art. 8", "(R)", "1. Le operazioni ...", name="D.P.R. 445/2000 - Testo unico sulla documentazione amministrativa")
    assert got["Art. 7"][0] == "Redazione e stesura di atti pubblici"
    assert "(L)" not in got["Art. 7"][1] and "Redazione" not in got["Art. 7"][1] and "I decreti" in got["Art. 7"][1]
    assert got["Art. 8"][0] == "" and "Le operazioni" in got["Art. 8"][1]


def test_a_testo_unico_s_approving_decree_is_a_numbering_of_its_own():
    decree = ["Art. 1.", "1. È approvato l'unito testo unico delle disposizioni concernenti l'imposta di registro.",
              "Il presente decreto, munito del sigillo dello Stato, sarà inserto nella Raccolta ufficiale.",
              "Dato a Roma, addì 26 aprile 1986", "COSSIGA", "CRAXI, Presidente del Consiglio dei Ministri",
              "Art. 01", "1. È approvato l'unito testo unico ...", "Titolo I", "DISPOSIZIONI GENERALI"]
    code = ["Art. 1", "Oggetto dell'imposta", "1. L'imposta di registro si applica ...", "Art. 2",
            "Atti soggetti a registrazione", "1. Sono soggetti ...", "Art. 3", "Contratti verbali", "1. Sono soggetti ..."]
    with untagged_document("D.P.R. 131/1986 - Testo unico dell'imposta di registro"):
        got = {a["identificativo"]: a for a in RegulationParser().parse_from_lines([decree + code],
                                                                                 document_name="x.pdf")}
    assert list(got) == ["decreto-Art. 1", "Art. 1", "Art. 2", "Art. 3"]
    assert got["decreto-Art. 1"]["titolo"] == "" and "approvato" in got["decreto-Art. 1"]["contenuto"]
    one = [a for k, a in got.items() if a["titolo"] == "Oggetto dell'imposta"]
    assert one and "approvato" not in one[0]["contenuto"] and "L'imposta di registro" in one[0]["contenuto"]
    assert A.census([decree + code], ["decreto-1", "1", "2", "3"]).ok
    assert A.census([["Art. 01", "x", "Art. 1", "y"]], ["1"]).missing == ["01"]      # no decree numbering: strict


def test_an_article_an_amending_law_quotes_stays_in_the_amending_article():
    # D.Lgs. 95/2017: «Art. 1 Modifiche …» quotes the articles it inserts as «Art. N (Rubrica). - 1. …»
    got = _parse("Art. 1", "Modifiche al decreto", "1. Al decreto sono apportate le seguenti modificazioni:",
                 "a) dopo l'articolo 20 è inserito il seguente:", "«Art. 20-quinquies (Dimissione dal corso). - 1. È",
                 "dimesso dal corso il personale che: …».", "Art. 2196-quater (Disposizioni transitorie in materia",
                 "", "di reclutamento). - 1. Fino all'anno 2021 …", "Art. 2", "Disposizioni transitorie",
                 "1. testo 2", "Art. 3", "Disposizioni comuni", "1. testo 3", name="D.Lgs. 95/2017 - Riordino")
    assert list(got) == ["Art. 1", "Art. 2", "Art. 3"]
    assert "Dimissione dal corso" in got["Art. 1"][1] and "2196-quater" in got["Art. 1"][1]
    assert A.raw_headings([["Art. 1", "Modifiche", "Art. 20-quinquies (Dimissione). - 1. È dimesso", "Art. 2",
                            "Rubrica"]]) == ["1", "2"]


def test_a_rubrica_in_parentheses_is_no_quoted_article():
    got = _parse("Art. 1. (Ambito di applicazione).", "1. testo 1", "Art. 2 (Definizioni)", "1. testo 2",
                 name="L. 431/1998 - Locazioni")
    assert list(got) == ["Art. 1", "Art. 2"]
    assert A.raw_headings([["Art. 1. (Ambito di applicazione).", "1. testo", "Art. 2 (Definizioni)"]]) == ["1", "2"]


def test_vicies_semel_and_bis_written_as_one_word():
    # D.Lgs. 152/2006: «Articolo 29-vicies», «Articolo 29-viciessemel», «Articolo 29-viciesbis»
    got = _parse("Articolo 29-vicies", "(( (Inadempienza).))", "1. testo", "Articolo 29-viciessemel",
                 "(( (Informazione).))", "1. testo semel", "Articolo 29-viciesbis", "(( (Norme operative).))",
                 "1. testo bis", name="D.Lgs. 152/2006 - Norme in materia ambientale")
    assert list(got) == ["Art. 29-vicies", "Art. 29-unvicies", "Art. 29-duovicies"]
    assert "testo semel" in got["Art. 29-unvicies"][1]
    assert A.raw_headings([["Articolo 29-viciessemel", "(( (Informazione).))"]]) == ["29-unvicies"]


@pytest.mark.parametrize("raw,canonical", [("29-duodevicies", "29-octiesdecies"), ("29-undevicies", "29-noviesdecies"),
                                           ("98-sedecies", "98-sexiesdecies"), ("98-vicies quater", "98-quattuorvicies"),
                                           ("98- duodetricies", "98-octovicies"), ("98-undetricies", "98-novenvicies")])
def test_the_latin_spellings_of_18_19_and_24_to_29(raw, canonical):
    # D.Lgs. 152/2006 art. 29-duodevicies; Codice comunicazioni elettroniche 2026 art. 98-sedecies … 98-tricies
    assert A.heading_number(f"Art. {raw} Rubrica") == canonical


def test_a_run_of_vicies_articles_up_to_tricies_each_get_their_own():
    lines = []
    for ext in ("vicies", "vicies semel", "vicies bis", "vicies ter", "vicies quater", "vicies quinquies", "vicies sexies",
                "vicies septies", "duodetricies", "undetricies", "tricies"):        # the print's own run
        lines += [f"Art. 98-{ext} Rubrica {ext}", f"1. testo {ext}"]
    got = _parse("Art. 98-novies decies Offerte", "1. testo", *lines, "Art. 99 Altro", "1. testo 99",
                 name="Codice comunicazioni elettroniche 2026")
    assert list(got) == ["Art. 98-noviesdecies", "Art. 98-vicies", "Art. 98-unvicies", "Art. 98-duovicies",
                         "Art. 98-tervicies", "Art. 98-quattuorvicies", "Art. 98-quinvicies", "Art. 98-sexvicies",
                         "Art. 98-septenvicies", "Art. 98-octovicies", "Art. 98-novenvicies", "Art. 98-tricies",
                         "Art. 99"]


def test_tricies_and_triciessemel_are_two_articles():
    # 10 Dec 2026 (V2 79.19.40.14, item 6): the testi unici tributari 2024-2026 print «Art. 69-tricies» then
    # «Art. 69-triciessemel» -- 30 and 31, never one article
    got = _parse("Art. 69-novenvicies Rubrica 29", "1. testo 29", "Art. 69-tricies Rubrica 30", "1. testo 30",
                 "Art. 69-triciessemel Rubrica 31", "1. testo 31", "Art. 70 Altro", "1. testo 70",
                 name="D.Lgs. 9/2031 - Testo unico inventato")
    assert list(got) == ["Art. 69-novenvicies", "Art. 69-tricies", "Art. 69-triciessemel", "Art. 70"]
    assert "testo 31" in got["Art. 69-triciessemel"][1] and "testo 31" not in got["Art. 69-tricies"][1]
    assert A.raw_headings([["Art. 69-tricies semel Rubrica"]]) == ["69-triciessemel"]


def test_the_testi_unici_tributari_run_of_one_word_suffixes_each_get_their_own():
    # D.Lgs. 173/2024 and 141/2026 print «Articolo 69-viciessepties - …» … «69-triciester»: 27 to 33, one word each
    exts = ("viciessepties", "viciesocties", "viciesnovies", "tricies", "triciessemel", "triciesbis", "triciester")
    lines = []
    for ext in exts:
        lines += [f"Articolo 69-{ext} - Rubrica {ext}", f"1. testo {ext}"]
    got = _parse("Articolo 69-viciessexies - Rubrica", "1. testo", *lines, "Articolo 70 - Altro", "1. testo 70",
                 name="D.Lgs. 9/2031 - Testo unico inventato")
    assert list(got) == ["Art. 69-sexvicies", "Art. 69-septenvicies", "Art. 69-octovicies", "Art. 69-novenvicies",
                         "Art. 69-tricies", "Art. 69-triciessemel", "Art. 69-triciesbis", "Art. 69-triciester",
                         "Art. 70"]


def test_a_comma_number_alone_on_its_line_makes_n_bis_a_comma():
    # TU previdenza complementare art. 1: «1.» on a line of its own, later «1-bis. Ai fini …»
    lines = ["Art. 1. Ambito di applicazione", "1.", "Il presente decreto disciplina …", "1-bis. Ai fini del presente",
             "decreto si intende …", "Art. 2. Destinatari", "1. Alle forme …"]
    assert A.raw_headings([lines]) == ["1", "2"]
    assert list(_parse(*lines, name="D.Lgs. 252/2005 - Previdenza complementare")) == ["Art. 1", "Art. 2"]
