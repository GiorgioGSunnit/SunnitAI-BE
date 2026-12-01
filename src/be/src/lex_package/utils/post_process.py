"""
Post-ingestion processing for Neo4j graph data.

Called after every successful document ingestion to:
  1. Set required properties on DOCUMENT_SECTION nodes (before relabeling)
  2. Relabel uppercase nodes to PascalCase (scoped to current document)
  2b. Fix Section node name and abstract, clear embeddings for re-generation
  3. Generate embeddings (qwen3-embedding-8b, plain text) for the document's
     Section/CommentatoSection/FiscalitaSection nodes

Each step is wrapped in try/except — a failure in one step does not abort
the others. Returns a summary dict for logging/debugging.
"""
from __future__ import annotations

import logging
import os
import re

from lex_package.utils.embeddings import embed_texts_batch_unconditional

logger = logging.getLogger("lex_package.post_process")

EXPECTED_EMBEDDING_DIM = 4096  # qwen3-embedding-8b; must match every vector index
EMBEDDABLE_LABELS = ("Section", "CommentatoSection", "FiscalitaSection")  # same abstract/plain_text fields
EMBED_BATCH_SIZE = 64          # texts per embedding request and per Neo4j write
# A node is embedded when it has text: the same rule as scripts/backfill_embeddings_v2.py and
# scripts/check_embedding_coverage.py, so new and backfilled documents end up alike.
HAS_TEXT = "(trim(coalesce(n.plain_text, '')) <> '' OR trim(coalesce(n.abstract, '')) <> '')"


def _generate_section_abstract(
    plain_text: str,
    section_name: str,
    existing_abstract: str,
    titolo_articolo: str = "",
    base_article_text: str = "",
) -> str:
    """Generate a rich abstract using the LLM for short sections.

    When base_article_text is provided (the parent article's own base
    paragraph, distinct from this fragment's comma/sottocomma text), it is
    used as mandatory grounding context: a fragment that is a narrow
    sub-clause (e.g. an age-threshold exception) must still be described in
    terms of the legal concept the parent article actually governs, not just
    the sub-clause's literal narrow content. This prevents fragments from
    drifting away from their article's real subject matter.

    Returns enriched abstract or existing one on any failure."""
    import os, requests
    llm_base = os.getenv("LLM_BASE_URL", "").rstrip("/")
    if not llm_base:
        return existing_abstract

    title_hint = f"Titolo: {titolo_articolo}\n" if titolo_articolo else ""
    base_hint = (
        f"Testo base dell'articolo (per contesto, NON il frammento da descrivere): "
        f"{base_article_text[:400]}\n"
        if base_article_text and base_article_text[:300] != plain_text[:300]
        else ""
    )
    grounding_note = (
        "ATTENZIONE: questo frammento potrebbe essere un comma o sottocomma "
        "specifico (es. un'eccezione, una circostanza aggravante, un limite "
        "di età) e non l'intero articolo. Usa il testo base dell'articolo "
        "sopra per capire il reato/istituto giuridico generale a cui questo "
        "frammento appartiene, e includilo nell'abstract.\n"
        if base_hint else ""
    )
    prompt = (
        f"Sei un esperto di diritto italiano. "
        f"Genera un abstract conciso (max 100 parole) per questa "
        f"sezione di un testo legale italiano. "
        f"Includi: il concetto legale principale, i termini tecnici "
        f"che un avvocato userebbe per cercare questa norma, e il "
        f"contenuto essenziale della disposizione. "
        f"Rispondi SOLO con l'abstract, senza prefissi.\n\n"
        f"Articolo: {section_name}\n"
        f"{title_hint}"
        f"{base_hint}"
        f"{grounding_note}"
        f"Testo: {plain_text[:300]}"
    )
    try:
        resp = requests.post(
            f"{llm_base}/chat/completions",
            json={
                "model": os.getenv("LLM_MODEL", ""),
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0,
                "max_tokens": 150,
            },
            headers={
                "Authorization": f"Bearer {os.getenv('LLM_API_KEY', '')}",
                "Content-Type": "application/json",
            },
            timeout=15,
        )
        resp.raise_for_status()
        generated = resp.json()["choices"][0]["message"]["content"].strip()
        if titolo_articolo and titolo_articolo not in generated:
            generated = f"{titolo_articolo} - {generated}"
        return generated
    except Exception:
        return existing_abstract


def _generate_section_title(
    plain_text: str,
    section_name: str,
    titolo_articolo: str = "",
    existing_abstract: str = "",
    base_article_text: str = "",
) -> str:
    """Generate a short title (3-8 words) describing what this
    legal section is about.

    base_article_text, when provided, is the parent article's own base
    paragraph — used to anchor the title to the article's actual legal
    subject (e.g. 'Omicidio') even when this specific fragment only covers
    a narrow sub-clause (e.g. an age-threshold exception), preventing
    titles that accurately describe the fragment but mislabel the article.

    Returns empty string on any failure."""
    import os, requests
    llm_base = os.getenv("LLM_BASE_URL", "").rstrip("/")
    if not llm_base:
        return ""
    title_hint = f"Titolo articolo (se noto): {titolo_articolo}\n" if titolo_articolo else ""
    abstract_hint = f"Contesto/abstract esistente: {existing_abstract[:300]}\n" if existing_abstract else ""
    base_hint = (
        f"Testo base dell'articolo (per contesto, NON il frammento da titolare): "
        f"{base_article_text[:400]}\n"
        if base_article_text and base_article_text[:300] != plain_text[:300]
        else ""
    )
    prompt = (
        f"Sei un esperto di diritto italiano. "
        f"Genera un titolo brevissimo (massimo 8 parole) che descriva "
        f"l'argomento di questa sezione di un testo legale italiano. "
        f"Il titolo deve essere il nome dell'istituto giuridico o reato "
        f"trattato (es. 'Resistenza a un pubblico ufficiale', 'Omicidio colposo'). "
        f"ATTENZIONE: il testo della sezione potrebbe essere un frammento "
        f"incompleto di un articolo più ampio (es. un'eccezione, una "
        f"circostanza aggravante, un limite di età, un rinvio a circostanze "
        f"elencate altrove). Se è fornito il testo base dell'articolo, usalo "
        f"per identificare il reato/istituto giuridico GENERALE a cui questo "
        f"frammento appartiene, e usa quello come titolo principale — non "
        f"titolare il frammento isolatamente con un dettaglio troppo specifico "
        f"(es. preferisci 'Omicidio' a 'Omicidio per chi ha meno di 21 anni' "
        f"se il frammento è solo un'eccezione di età all'interno dell'articolo "
        f"sull'omicidio). Non inventare dettagli non presenti nel testo o nel "
        f"contesto. "
        f"Rispondi SOLO con il titolo, senza virgolette, senza punteggiatura finale, "
        f"senza prefissi come 'Titolo:'.\n\n"
        f"Articolo: {section_name}\n"
        f"{title_hint}"
        f"{abstract_hint}"
        f"{base_hint}"
        f"Testo: {plain_text[:300]}"
    )
    try:
        resp = requests.post(
            f"{llm_base}/chat/completions",
            json={
                "model": os.getenv("LLM_MODEL", ""),
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0,
                "max_tokens": 50,
            },
            headers={
                "Authorization": f"Bearer {os.getenv('LLM_API_KEY', '')}",
                "Content-Type": "application/json",
            },
            timeout=15,
        )
        resp.raise_for_status()
        return usable_title(resp.json()["choices"][0]["message"]["content"])
    except Exception:
        return ""


TITLE_MAX_WORDS = 12


def usable_title(reply: str) -> str:
    """1 Dec 2026 (rule B2, Antonelo's ingest reply): the generated title as written, or "" when the reply is not one
    -- a letter outside the Latin script (321 titles held Chinese or Japanese model chatter: «Procedura di concordato
    预防措施不足 …»), a newline, a «Titolo:» prefix, more than TITLE_MAX_WORDS words."""
    import unicodedata
    title = (reply or "").strip()
    if not title or "\n" in title or "\r" in title:
        return ""
    if re.match(r"titolo\s*:", title, re.IGNORECASE):
        return ""
    if any(c.isalpha() and not unicodedata.name(c, "").startswith("LATIN") for c in title):
        return ""
    if len(title.split()) > TITLE_MAX_WORDS:
        return ""
    return title.strip('"\'.,')


# ── Label conversion (SCREAMING_SNAKE_CASE → PascalCase) ──────────────────────

_LABEL_OVERRIDES = {
    "DOCUMENT_SECTION": "Section",
    "LEGAL_DOC": "Document",
}

def _to_pascal_case(label: str) -> str:
    if label in _LABEL_OVERRIDES:
        return _LABEL_OVERRIDES[label]
    if "_" not in label:
        return label
    return "".join(word.capitalize() for word in label.split("_"))


def _get_driver():
    from neo4j import GraphDatabase
    uri = os.environ.get("NEO4J_URI")
    if not uri:
        raise RuntimeError("NEO4J_URI is not set — cannot run post-processing.")
    user = os.environ.get("NEO4J_USER", "neo4j")
    password = os.environ.get("NEO4J_PASSWORD", "")
    return GraphDatabase.driver(uri, auth=(user, password))


# ── Step 1 ─────────────────────────────────────────────────────────────────────

def _step1_set_properties(session, document_hash: str) -> str:
    """
    Ensure every DOCUMENT_SECTION node for this document has plain_text,
    abstract, and name populated before relabeling.
    """
    try:
        prefix = f"DOCUMENT_SECTION::{document_hash}"
        session.run(
            """
            MATCH (n:DOCUMENT_SECTION)
            WHERE n.id STARTS WITH $prefix
            SET n.plain_text = coalesce(n.plain_text, n.text, n.content, n.body, ""),
                n.abstract   = coalesce(n.abstract,   n.summary, n.text, n.content, ""),
                n.name       = coalesce(n.name,        n.title,  n.id,   "")
            """,
            prefix=prefix,
        )
        logger.info("post_process step1: properties set for document %s", document_hash)
        return "ok"
    except Exception as exc:
        logger.error("post_process step1 failed: %s", exc)
        return f"error: {exc}"


# ── Step 2 ─────────────────────────────────────────────────────────────────────

def _step2_relabel(session, document_hash: str) -> str:
    """
    Relabel all uppercase nodes belonging to this document using _LABEL_MAPPING.
    Any uppercase label not in the mapping is auto-converted to PascalCase.
    """
    try:
        # Collect all labels currently on nodes that belong to this document
        result = session.run(
            """
            MATCH (n)
            WHERE n.id CONTAINS $document_hash
            UNWIND labels(n) AS lbl
            RETURN DISTINCT lbl
            """,
            document_hash=document_hash,
        )
        existing_labels = [row["lbl"] for row in result]

        # Build effective mapping for this document's labels
        effective: dict[str, str] = {}
        for lbl in existing_labels:
            effective[lbl] = _to_pascal_case(lbl)

        relabeled = 0
        skipped = 0
        for old_label, new_label in effective.items():
            if old_label == new_label:
                continue
            try:
                session.run(
                    f"""
                    MATCH (n:{old_label})
                    WHERE n.id CONTAINS $document_hash
                    REMOVE n:{old_label}
                    SET n:{new_label}
                    """,
                    document_hash=document_hash,
                )
                logger.debug("post_process step2: %s → %s", old_label, new_label)
                relabeled += 1
            except Exception as exc:
                # Constraint violation: node already has the target label from a previous run
                logger.warning(
                    "post_process step2: skipped %s → %s (constraint or error: %s)",
                    old_label, new_label, exc,
                )
                skipped += 1

        logger.info(
            "post_process step2: relabeled %d label type(s) for document %s",
            relabeled, document_hash,
        )
        return "ok"
    except Exception as exc:
        logger.error("post_process step2 failed: %s", exc)
        return f"error: {exc}"


# ── Step 2b helpers ────────────────────────────────────────────────────────────

def _clean_plain_text(text: str) -> str:
    if not text or len(text) < 100:
        return text

    lines = text.split("\n")

    # Strip only very short header/navigation lines at the top (page numbers,
    # section labels under 30 chars with no legal content).
    # Never strip lines that end with ":" — they introduce content that follows.
    skip_until = 0
    for i, line in enumerate(lines):
        stripped = line.strip()
        # Stop skipping as soon as we hit a substantive line
        if len(stripped) > 30:
            skip_until = i
            break
        # Skip truly empty or very short non-content lines (page numbers etc)
        if len(stripped) == 0 or (len(stripped) < 10 and stripped.isdigit()):
            skip_until = i + 1
            continue
        # Stop skipping if line ends with colon — it introduces content
        if stripped.endswith(":"):
            skip_until = i
            break

    return "\n".join(lines[skip_until:]).strip()


# Wraps the real title, e.g. "Analisi del comma dell'articolo 'Definizioni'".
_TITOLO_PREFIX_RE = re.compile(
    r"""^analisi\s+del\s+comma\s+dell['’]\s*articolo\s*[:\-]?\s*['"‘“]?(.*?)['"’”]?\s*$""",
    re.IGNORECASE,
)
# Footnote markers the parser leaves in titles: "(1) (6)" in round parens
# (the format Antonelo's handover named), but also "[4]", "[277][279]" in
# square brackets — the only form actually seen on Codice Appalti (real-
# world PDF with rubriche), checked with no LLM and no DB write against a
# local copy of the PDF.
_TITOLO_FOOTNOTE_RE = re.compile(r"\(\s*\d{1,3}\s*\)|\[\s*\d{1,3}\s*\]")


def _clean_titolo_articolo(raw: str) -> str:
    """Clean the parser's "Titolo Articolo" for use as a Section title:
    unwrap "Analisi del comma dell'articolo '…'"-style prefixes, strip
    footnote markers like "(1) (6)" or "[4]", and drop a trailing period."""
    t = (raw or "").strip()
    if not t:
        return ""
    m = _TITOLO_PREFIX_RE.match(t)
    if m:
        t = m.group(1).strip()
    t = _TITOLO_FOOTNOTE_RE.sub("", t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    t = t.rstrip(".").strip()
    return t


# ── Step 2b ────────────────────────────────────────────────────────────────────

def _step2b_fix_section_properties(session, document_hash: str) -> str:
    """
    Fix name and abstract on Section nodes after relabeling:
    - name: replace "0" with a sequential index based on elementId order
    - abstract: strip noise prefixes like "0 Testo significativo:"
    - clear embeddings so Step 3 re-generates them with clean text
    """
    try:
        # Fix name — assign sequential index only to sections with invalid names
        session.run(
            """
            MATCH (d:Document)-[:CONTAINS]->(s:Section)
            WHERE d.hash = $document_hash
              AND (s.name IS NULL OR s.name = "" OR s.name = "0")
            WITH s ORDER BY elementId(s)
            WITH collect(s) AS sections
            UNWIND range(0, size(sections)-1) AS i
            WITH sections[i] AS s, i+1 AS idx
            SET s.name = toString(idx)
            """,
            document_hash=document_hash,
        )

        # Fix abstract — strip noise text
        session.run(
            """
            MATCH (d:Document)-[:CONTAINS]->(s:Section)
            WHERE d.hash = $document_hash
            SET s.abstract = trim(
                replace(
                    replace(
                        replace(s.abstract, "Testo significativo:", ""),
                        "0 ", ""
                    ),
                    "  ", " "
                )
            )
            """,
            document_hash=document_hash,
        )

        # Fall back to plain_text if abstract is too short after cleaning
        session.run(
            """
            MATCH (d:Document)-[:CONTAINS]->(s:Section)
            WHERE d.hash = $document_hash
              AND size(trim(s.abstract)) < 20
            SET s.abstract = left(s.plain_text, 200)
            """,
            document_hash=document_hash,
        )

        # Fetch base-article text once per document: a map of
        # {article_number: plain_text} for every Section whose name has no
        # "." or "_" suffix (i.e. the Articolo-level row, not a
        # comma/sottocomma fragment). Used to ground title/abstract
        # generation for fragments so they stay anchored to the article's
        # actual legal subject rather than drifting to a narrow sub-clause.
        # Base article text is the article's own main paragraph — used to
        # ground fragment titles/abstracts. A "base" node is either:
        #   (a) the bare article number itself (e.g. "640"), or
        #   (b) a single ".0.0"-suffixed node when no other variant of that
        #       article exists (e.g. "21.0.0" — simple articles with no real
        #       comma/sottocomma structure are still named with this suffix
        #       by the flatten step, even though they ARE the complete article).
        # NOTE: this is a heuristic, not a guarantee of completeness — a small
        # number of articles may have only a narrow fragment surviving under
        # ".0.0" rather than the true main paragraph (known ingestion gap,
        # tracked separately, not fixable from post-processing alone).
        all_section_rows = session.run(
            """
            MATCH (d:Document)-[:CONTAINS]->(s:Section)
            WHERE d.hash = $document_hash
              AND s.name IS NOT NULL AND s.plain_text IS NOT NULL AND s.plain_text <> ""
            RETURN s.name AS name, s.plain_text AS plain_text
            """,
            document_hash=document_hash,
        ).data()
        _base_re = re.compile(
            r'^(\d+(?:-(?:bis|ter|quater|quinquies|sexies|septies|octies|novies|decies))?)'
        )
        _by_base: dict[str, list[tuple[str, str]]] = {}
        for r in all_section_rows:
            m = _base_re.match(r["name"])
            if not m:
                continue
            _by_base.setdefault(m.group(1), []).append((r["name"], r["plain_text"]))

        base_article_text_map: dict[str, str] = {}
        for base, variants in _by_base.items():
            names = {n for n, _ in variants}
            if base in names:
                base_article_text_map[base] = next(t for n, t in variants if n == base)
            elif len(variants) == 1 and variants[0][0] == f"{base}.0.0":
                base_article_text_map[base] = variants[0][1]
            # else: genuinely fragmented with no single clean node — leave
            # ungrounded rather than guessing which fragment is the "real" one.

        def _base_article_number(section_name: str) -> str:
            """Extract the base article number from a section name,
            e.g. '640.2_3' -> '640', '575.0.0' -> '575', '50-bis.4_2' -> '50-bis'."""
            m = re.match(r'^(\d+(?:-(?:bis|ter|quater|quinquies|sexies|septies|octies|novies|decies))?)', section_name)
            return m.group(1) if m else ""

        # Clean plain_text — strip short header/navigation lines in Python
        rows = session.run(
            """
            MATCH (d:Document)-[:CONTAINS]->(s:Section)
            WHERE d.hash = $document_hash
              AND s.plain_text IS NOT NULL AND s.plain_text <> ""
            RETURN elementId(s) AS eid, s.plain_text AS plain_text,
                   s.name AS name, s.abstract AS abstract,
                   coalesce(s.titolo_articolo, '') AS titolo_articolo
            """,
            document_hash=document_hash,
        ).data()
        for row in rows:
            cleaned = _clean_plain_text(row["plain_text"])
            if cleaned != row["plain_text"]:
                session.run(
                    "MATCH (s) WHERE elementId(s) = $eid SET s.plain_text = $text",
                    eid=row["eid"],
                    text=cleaned,
                )
            if len(cleaned.strip()) < 200:
                section_name = row.get("name", "") or ""
                if section_name and re.match(r'^\d+(\.\d+)+$', section_name.strip()):
                    abstract = row.get("abstract", "") or ""
                    if not abstract.startswith(section_name):
                        session.run(
                            "MATCH (s) WHERE elementId(s) = $eid SET s.abstract = $abstract",
                            eid=row["eid"],
                            abstract=f"{section_name} - {abstract}",
                        )
            # LLM abstract enrichment for short sections only
            if len(cleaned.strip()) < 150:
                titolo = row.get("titolo_articolo", "") or ""
                current_abstract = row.get("abstract", "") or ""
                _base_num = _base_article_number(row.get("name", "") or "")
                _base_text = base_article_text_map.get(_base_num, "")
                enriched = _generate_section_abstract(
                    cleaned, row.get("name", "") or "", current_abstract, titolo,
                    base_article_text=_base_text,
                )
                if enriched and enriched != current_abstract:
                    session.run(
                        "MATCH (s:Section) WHERE elementId(s) = $eid "
                        "SET s.abstract = $abstract",
                        eid=row["eid"], abstract=enriched,
                    )
            # Title — prefer the parser's own "Titolo Articolo" (cleaned, no
            # LLM call) over anything generated. It is only missing for
            # documents with no official rubriche, or for sections the
            # parser didn't attach a title to (most Comma/Sottocomma
            # fragments) — those always fall back to the LLM, same as
            # before titolo_articolo existed on the node. (A regex used to
            # sit here to skip the LLM when the abstract already "looked
            # like" it had a heading, but it matched on any abstract that
            # merely contained an early " - " — ordinary prose, not
            # necessarily a heading — and skipped without ever setting
            # s.title, which both defeated its own purpose and regressed
            # titles that only the LLM ever produced. Reading
            # titolo_articolo directly made the whole shortcut redundant.)
            cleaned_titolo = _clean_titolo_articolo(row.get("titolo_articolo", "") or "")
            if cleaned_titolo:
                session.run(
                    "MATCH (s:Section) WHERE elementId(s) = $eid "
                    "SET s.title = $title",
                    eid=row["eid"], title=cleaned_titolo,
                )
            else:
                current_abstract_for_title = row.get("abstract", "") or ""
                _base_num = _base_article_number(row.get("name", "") or "")
                _base_text = base_article_text_map.get(_base_num, "")
                generated_title = _generate_section_title(
                    cleaned, row.get("name", "") or "", "",
                    existing_abstract=current_abstract_for_title,
                    base_article_text=_base_text,
                )
                if generated_title:
                    session.run(
                        "MATCH (s:Section) WHERE elementId(s) = $eid "
                        "SET s.title = $title",
                        eid=row["eid"], title=generated_title,
                    )
        logger.debug("post_process step2b: cleaned plain_text for %d sections", len(rows))

        # Clear embeddings so Step 3 re-generates with clean text
        session.run(
            """
            MATCH (d:Document)-[:CONTAINS]->(s:Section)
            WHERE d.hash = $document_hash
            REMOVE s.embedding, s.embedding_v2
            """,
            document_hash=document_hash,
        )

        logger.info("post_process step2b: fixed name/abstract and cleared embeddings for document %s", document_hash)
        return "ok"
    except Exception as exc:
        logger.error("post_process step2b failed: %s", exc)
        return f"error: {exc}"


# ── Step 3 ─────────────────────────────────────────────────────────────────────

def _pending_embeddings_match(label: str) -> str:
    """The document's nodes of `label` that have text but no embedding_v2 yet."""
    return f"""
        MATCH (d:Document)-[:CONTAINS]->(n:`{label}`)
        WHERE (d.hash = $document_hash OR d.id CONTAINS $document_hash)
          AND n.embedding_v2 IS NULL
          AND {HAS_TEXT}
    """


# embedding_v2 is what V2 searches in text mode. `embedding` gets the same vector
# only where it is empty: an existing (token-ID) vector stays until the cleanup,
# so V2 can still be switched back to token_ids mode.
_WRITE_EMBEDDINGS = """
    UNWIND $rows AS row
    MATCH (n) WHERE elementId(n) = row.eid
    SET n.embedding_v2 = row.emb,
        n.embedding = CASE WHEN n.embedding IS NULL OR size(n.embedding) = 0
                           THEN row.emb ELSE n.embedding END
"""


def _write_embeddings(session, label: str, rows: list[dict]) -> list[str]:
    """Write a batch in one query; if that fails, node by node. Returns the eids not written."""
    if not rows:
        return []
    try:
        session.run(_WRITE_EMBEDDINGS, rows=rows).consume()
        return []
    except Exception as exc:
        logger.warning(
            "post_process step3 (%s): batch write of %d failed (%s) — writing one by one", label, len(rows), exc,
        )
    failed = []
    for row in rows:
        try:
            session.run(_WRITE_EMBEDDINGS, rows=[row]).consume()
        except Exception as exc:
            logger.error("post_process step3 (%s) write failed for %s: %s", label, row["eid"], exc)
            failed.append(row["eid"])
    return failed


def _count_missing_embeddings(session, document_hash: str) -> int | None:
    """Nodes of the document that have text but still no embedding_v2; None if the count failed."""
    try:
        missing = 0
        for label in EMBEDDABLE_LABELS:
            record = session.run(
                _pending_embeddings_match(label) + "RETURN count(DISTINCT n) AS missing",
                document_hash=document_hash,
            ).single()
            missing += record["missing"] if record else 0
        return missing
    except Exception as exc:
        logger.error("post_process step3: missing-embeddings check failed for document %s: %s", document_hash, exc)
        return None


_SUMMARY_OK = re.compile(r"\d+ embeddings generated")


def embedding_summary_ok(summary: str) -> bool:
    """True when step 3 left no node of the document without embedding_v2.

    Any problem adds a clause to the summary ("..., 3 failed", "..., errors on
    Section", "..., 3 still without embedding_v2") or makes it "error: ...".
    """
    return bool(_SUMMARY_OK.fullmatch(summary or ""))


def _step3_generate_embeddings(session, document_hash: str) -> str:
    """
    Embed the current document's Section/CommentatoSection/FiscalitaSection
    nodes that have text (plain_text or abstract) but no embedding_v2. Step 2b
    clears Section's vectors before this runs; the other two labels are picked
    up here directly since nothing upstream clears them.

    Nodes are embedded and written EMBED_BATCH_SIZE at a time: a slow or failed
    request only affects its own batch, and a large document (Codice Penale has
    14,000 sections) never holds all its vectors in memory at once. Each label
    is processed independently so a failure on one doesn't stop the others.

    Returns "N embeddings generated", plus a clause for every problem
    (see embedding_summary_ok).
    """
    total = 0
    failed_ids: list[str] = []
    label_errors: list[str] = []

    for label in EMBEDDABLE_LABELS:
        done = 0
        label_failed: list[str] = []
        try:
            nodes = session.run(
                _pending_embeddings_match(label) + """
                RETURN DISTINCT elementId(n) AS element_id,
                       coalesce(n.abstract, "") + " " + coalesce(n.plain_text, "") AS text
                """,
                document_hash=document_hash,
            ).data()
            if not nodes:
                continue

            for start in range(0, len(nodes), EMBED_BATCH_SIZE):
                batch = nodes[start:start + EMBED_BATCH_SIZE]
                embeddings = embed_texts_batch_unconditional([node["text"] for node in batch])
                rows = []
                for node, embedding in zip(batch, embeddings):
                    if embedding and len(embedding) == EXPECTED_EMBEDDING_DIM:
                        rows.append({"eid": node["element_id"], "emb": embedding})
                    else:
                        label_failed.append(node["element_id"])
                not_written = _write_embeddings(session, label, rows)
                label_failed.extend(not_written)
                done += len(rows) - len(not_written)

            if label_failed:
                logger.warning(
                    "post_process step3 (%s): %d/%d nodes failed to embed for document %s — first eids: %s",
                    label, len(label_failed), len(nodes), document_hash, label_failed[:20],
                )
            logger.info("post_process step3 (%s): %d embeddings generated", label, done)
        except Exception as exc:
            logger.error("post_process step3 (%s) failed after %d embeddings: %s", label, done, exc)
            label_errors.append(label)
        finally:
            total += done
            failed_ids.extend(label_failed)

    summary = f"{total} embeddings generated"
    if failed_ids:
        summary += f", {len(failed_ids)} failed"
    if label_errors:
        summary += f", errors on {'/'.join(label_errors)}"
    missing = _count_missing_embeddings(session, document_hash)
    if missing is None:
        summary += ", missing-embeddings check failed"
    elif missing:
        summary += f", {missing} still without embedding_v2"
    return summary


# ── Public entry points ────────────────────────────────────────────────────────

def post_process_fast_steps(document_hash: str) -> dict[str, str]:
    """
    Run only the fast graph-fixup steps (0 → 2b) for a successfully ingested
    document. Does NOT generate embeddings.

    Intended to be called synchronously inside the ingestion job so the job
    can be marked Completed before the CPU-heavy embedding step runs.

    Returns a summary dict with keys: step0, step1, step2, step2c, step2b.
    """
    logger.info("post_process_fast_steps START — document_hash=%s", document_hash)
    summary: dict[str, str] = {}

    try:
        driver = _get_driver()
    except Exception as exc:
        logger.error("post_process: cannot connect to Neo4J: %s", exc)
        return {k: f"error: {exc}" for k in ("step0", "step1", "step2", "step2c", "step2b")}

    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    try:
        with driver.session(database=database) as session:
            try:
                session.run(
                    """
                    MATCH (d)-[:CONTAINS]->(s:Section)
                    WHERE d.hash = $document_hash
                    DETACH DELETE s
                    """,
                    document_hash=document_hash,
                )
                logger.info("post_process step0: deleted existing sections for document %s", document_hash)
                summary["step0"] = "ok"
            except Exception as exc:
                logger.error("post_process step0 failed: %s", exc)
                summary["step0"] = f"error: {exc}"

            summary["step1"] = _step1_set_properties(session, document_hash)
            summary["step2"] = _step2_relabel(session, document_hash)

            try:
                remaining = session.run(
                    """
                    MATCH (n)
                    WHERE n.hash = $hash OR n.id CONTAINS $hash
                    UNWIND labels(n) AS label
                    WITH label WHERE label = toUpper(label)
                    RETURN count(*) AS uppercase_remaining
                    """,
                    hash=document_hash,
                ).single()
                count = remaining["uppercase_remaining"] if remaining else 0
                if count > 0:
                    logger.warning(
                        "post_process: relabeling incomplete — %d uppercase nodes still exist for %s",
                        count, document_hash,
                    )
                else:
                    logger.info("post_process: relabeling verified — no uppercase nodes remaining for %s", document_hash)
            except Exception as exc:
                logger.error("post_process: relabeling verification failed: %s", exc)

            try:
                result = session.run(
                    """
                    MATCH (d:Document)-[:CONTAINS]->(s:Section)
                    WHERE d.hash = $hash OR d.id CONTAINS $hash
                    RETURN count(s) AS section_count
                    """,
                    hash=document_hash,
                ).single()
                count = result["section_count"] if result else 0
                logger.info("post_process: sections linked to Document node: %d", count)
                if count == 0:
                    logger.warning(
                        "post_process: no sections linked to Document node for %s — CONTAINS relationships may be on wrong node",
                        document_hash,
                    )
            except Exception as exc:
                logger.error("post_process: section verification failed: %s", exc)

            try:
                result = session.run(
                    """
                    MATCH (d:Document)
                    WHERE d.hash = $document_hash OR d.id CONTAINS $document_hash
                    MATCH (s:Section)
                    WHERE s.id CONTAINS $document_hash
                      AND NOT EXISTS { MATCH (d)-[:CONTAINS]->(s) }
                    MERGE (d)-[:CONTAINS]->(s)
                    RETURN count(s) AS repaired
                    """,
                    document_hash=document_hash,
                ).single()
                repaired = result["repaired"] if result else 0
                if repaired > 0:
                    logger.warning(
                        "post_process step2c: repaired %d missing CONTAINS relationships for document %s",
                        repaired, document_hash,
                    )
                else:
                    logger.info("post_process step2c: all CONTAINS relationships intact for document %s", document_hash)
                summary["step2c"] = f"repaired {repaired}" if repaired > 0 else "ok"
            except Exception as exc:
                logger.error("post_process step2c failed: %s", exc)
                summary["step2c"] = f"error: {exc}"

            summary["step2b"] = _step2b_fix_section_properties(session, document_hash)
    finally:
        driver.close()

    logger.info("post_process_fast_steps COMPLETE — document_hash=%s summary=%s", document_hash, summary)
    return summary


def post_process_embeddings(document_hash: str) -> str:
    """
    Generate embeddings for Section/CommentatoSection/FiscalitaSection nodes
    of the given document.

    Intended to be submitted to a background executor *after* the ingestion
    job has already been marked Completed, so CPU-heavy encoding does not
    block the job lifecycle or API responses.

    Returns a status string (e.g. "42 embeddings generated"); use
    embedding_summary_ok() to tell whether anything was left without embedding_v2.
    """
    logger.info("post_process_embeddings START — document_hash=%s", document_hash)
    try:
        driver = _get_driver()
    except Exception as exc:
        logger.error("post_process_embeddings: cannot connect to Neo4J: %s", exc)
        return f"error: {exc}"

    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    result = "error: unknown"
    try:
        # Brief pause to ensure step 2b's cleared embeddings are committed
        # and visible before step 3 queries for NULL/empty embeddings.
        import time as _time
        _time.sleep(1.0)
        with driver.session(database=database) as session:
            result = _step3_generate_embeddings(session, document_hash)
    except Exception as exc:
        logger.error("post_process_embeddings: session error for document %s: %s", document_hash, exc)
        result = f"error: {exc}"
    finally:
        driver.close()

    if embedding_summary_ok(result):
        logger.info("post_process_embeddings COMPLETE — document_hash=%s result=%s", document_hash, result)
    else:
        # The document is in the graph either way; the backfill fills the gaps.
        logger.error(
            "post_process_embeddings INCOMPLETE — document_hash=%s result=%s — "
            "run scripts/backfill_embeddings_v2.py to fill the gaps",
            document_hash, result,
        )
    return result


def post_process_ingestion(document_hash: str) -> dict[str, str]:
    """
    Run post-ingestion processing for a successfully ingested document.

    Steps run in order; a failure in one step is logged and skipped —
    it does not abort the remaining steps.

    Args:
        document_hash: SHA256 hash of the ingested PDF (used to scope all queries
                       to nodes belonging to the current document only).

    Returns:
        {
            "step0":  "ok" | "error: ...",
            "step1":  "ok" | "error: ...",
            "step2":  "ok" | "error: ...",
            "step2c": "ok" | "repaired N" | "error: ...",
            "step2b": "ok" | "error: ...",
            "step3":  "N embeddings generated[, <problems>]" | "error: ...",
        }
    """
    logger.info("post_process_ingestion START — document_hash=%s", document_hash)
    summary: dict[str, str] = {}

    try:
        driver = _get_driver()
    except Exception as exc:
        logger.error("post_process: cannot connect to Neo4J: %s", exc)
        return {"step0": f"error: {exc}", "step1": f"error: {exc}", "step2": f"error: {exc}", "step2b": f"error: {exc}", "step3": f"error: {exc}"}

    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    try:
        with driver.session(database=database) as session:
            # ── Step 0 — Delete existing sections to prevent duplicates on re-ingestion
            try:
                session.run(
                    """
                    MATCH (d)-[:CONTAINS]->(s:Section)
                    WHERE d.hash = $document_hash
                    DETACH DELETE s
                    """,
                    document_hash=document_hash,
                )
                logger.info("post_process step0: deleted existing sections for document %s", document_hash)
                summary["step0"] = "ok"
            except Exception as exc:
                logger.error("post_process step0 failed: %s", exc)
                summary["step0"] = f"error: {exc}"

            summary["step1"]  = _step1_set_properties(session, document_hash)
            summary["step2"]  = _step2_relabel(session, document_hash)

            # ── Fix 3 — Verify relabeling completed
            try:
                remaining = session.run(
                    """
                    MATCH (n)
                    WHERE n.hash = $hash OR n.id CONTAINS $hash
                    UNWIND labels(n) AS label
                    WITH label WHERE label = toUpper(label)
                    RETURN count(*) AS uppercase_remaining
                    """,
                    hash=document_hash,
                ).single()
                count = remaining["uppercase_remaining"] if remaining else 0
                if count > 0:
                    logger.warning("post_process: relabeling incomplete — %d uppercase nodes still exist for %s", count, document_hash)
                else:
                    logger.info("post_process: relabeling verified — no uppercase nodes remaining for %s", document_hash)
            except Exception as exc:
                logger.error("post_process: relabeling verification failed: %s", exc)

            # ── Fix 4 — Verify sections are linked to Document node
            try:
                result = session.run(
                    """
                    MATCH (d:Document)-[:CONTAINS]->(s:Section)
                    WHERE d.hash = $hash OR d.id CONTAINS $hash
                    RETURN count(s) AS section_count
                    """,
                    hash=document_hash,
                ).single()
                count = result["section_count"] if result else 0
                logger.info("post_process: sections linked to Document node: %d", count)
                if count == 0:
                    logger.warning("post_process: no sections linked to Document node for %s — CONTAINS relationships may be on wrong node", document_hash)
            except Exception as exc:
                logger.error("post_process: section verification failed: %s", exc)

            # ── Step 2c — Repair missing CONTAINS relationships
            try:
                result = session.run(
                    """
                    MATCH (d:Document)
                    WHERE d.hash = $document_hash OR d.id CONTAINS $document_hash
                    MATCH (s:Section)
                    WHERE s.id CONTAINS $document_hash
                      AND NOT EXISTS { MATCH (d)-[:CONTAINS]->(s) }
                    MERGE (d)-[:CONTAINS]->(s)
                    RETURN count(s) AS repaired
                    """,
                    document_hash=document_hash,
                ).single()
                repaired = result["repaired"] if result else 0
                if repaired > 0:
                    logger.warning("post_process step2c: repaired %d missing CONTAINS relationships for document %s", repaired, document_hash)
                else:
                    logger.info("post_process step2c: all CONTAINS relationships intact for document %s", document_hash)
                summary["step2c"] = f"repaired {repaired}" if repaired > 0 else "ok"
            except Exception as exc:
                logger.error("post_process step2c failed: %s", exc)
                summary["step2c"] = f"error: {exc}"

            summary["step2b"] = _step2b_fix_section_properties(session, document_hash)
            summary["step3"]  = _step3_generate_embeddings(session, document_hash)
    finally:
        driver.close()

    logger.info("post_process_ingestion COMPLETE — document_hash=%s summary=%s", document_hash, summary)
    return summary
