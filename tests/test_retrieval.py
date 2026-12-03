from evidence_qa.identifiers import identifier_set
from evidence_qa.ingestion import extract_document
from evidence_qa.models import EvidenceChunk, SourceLocation
from evidence_qa.retrieval.index import EvidenceIndex


def _index(pairs):
    return EvidenceIndex([EvidenceChunk(i, "d", "pdf", t, SourceLocation(i), identifiers=tuple(identifier_set(t)))
                          for i, t in pairs])


def test_exact_control_beats_prefix_sibling_and_title():
    ix = _index([("title", "Statement of Applicability ISO 27001:2022"),
                 ("5.10", "Nr. (A): 5.10 | Topic (C): Acceptable use of information"),
                 ("5.1", "Nr. (A): 5.1 | Topic (C): Policies for information security")])
    assert ix.search("What is the topic of control 5.1?")[0].chunk.id == "5.1"
    assert ix.search("What is the topic of control A.5.10?")[0].chunk.id == "5.10"


def test_annex_a_rows_found_with_either_notation():
    topics = ["Policies", "Roles", "Segregation", "Management", "Authorities", "Groups", "Threat intel",
              "Projects", "Inventory", "Acceptable use", "Return of assets", "Classification"]
    for prefix in ("A.5.", "5."):
        rows = [(f"{prefix}{i}", f"Nr.: {prefix}{i} | Topic: {t}") for i, t in enumerate(topics, 1)]
        ix = _index([("title", "Annex A controls")] + rows)
        for q_prefix in ("A.5.", "5."):
            for i in range(1, len(topics) + 1):
                assert ix.search(f"topic of control {q_prefix}{i}?")[0].chunk.id == f"{prefix}{i}"


def test_cross_reference_ranks_below_the_labelled_section():
    ix = _index([("xref", "Exceptions to 5.1 must be approved by the CISO and logged."),
                 ("real", "5.1 Password policy: passwords must be at least 14 characters.")])
    assert ix.search("What does section 5.1 require?")[0].chunk.id == "real"


def test_tls_version_is_not_matched_to_section_number():
    ix = _index([("sec", "1.3 Scope. This policy applies to all employees and contractors."),
                 ("tls", "Data in transit is encrypted using TLS 1.2 or higher.")])
    assert ix.search("Is TLS 1.3 used to encrypt data in transit?")[0].chunk.id == "tls"


def test_header_rows_are_not_retrievable(fixtures_dir):
    path = fixtures_dir / "control_register.xlsx"
    chunks, _ = extract_document(path.name, path.read_bytes())
    ix = EvidenceIndex(chunks)
    assert all(c.metadata.get("kind") != "header" for c in ix.chunks)
    top = ix.search("Is ISO control 5.15 implemented?")[0].chunk
    assert "A.5.15" in top.text
